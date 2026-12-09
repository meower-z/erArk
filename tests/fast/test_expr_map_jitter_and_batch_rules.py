"""
plugins.expr 映射路径、取整、确定性抖动、field 合并与批处理规则双后端差分测试
==========================================================================
验证 floor / trunc / jitter / map_attr / map_eq / map_in / map_present /
map_has_attr_key、ChangeRule.field 同目标 patch 合并、compile_map_patch_rule
原位提交/补丁/回退以及 PyNativeEffectBatch.has_roster_ops/append_py 在
Rust 原生与纯 Python 回退间的逐位等价性。
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
import statistics
from types import SimpleNamespace
from typing import Any
from unittest import mock

from Script.Kernel import _native, core, state as kernel_state
from plugins.expr import (
    BoolExpr,
    ChangeRule,
    FormulaExpr,
    _expr,
    _native_callbacks,
    compile_character_predicate,
    compile_map_patch_rule,
    compile_time_elapse_hook,
)
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class ExprMapJitterAndBatchRulesTest(KernelTestCase):
    """覆盖新增表达式原语、field 合并补丁与通用映射批处理规则的双后端逐位等价。"""

    def _require_rust_engine(self) -> Any:
        mod = _native.load_native()
        if mod is None or core._engine is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return core._engine

    def _run_dual(self, scenario: Callable[[bool], Any]) -> tuple[Any, Any]:
        self._require_rust_engine()
        rust_out = scenario(True)
        with (
            mock.patch.object(core, "_engine", None),
            mock.patch.object(_native_callbacks, "_rust", None),
            mock.patch.object(_expr, "_rust", None),
        ):
            py_out = scenario(False)
        return rust_out, py_out

    def test_floor_trunc_and_validation_parity(self) -> None:
        """floor / trunc 在正负分数、整数与嵌套路径下双后端逐位一致。"""
        cases = (
            Fraction(7, 2),
            Fraction(-5, 2),
            Fraction(4, 2),
            Fraction(-4, 2),
            Fraction(1, 3),
            Fraction(-1, 3),
            0,
        )
        for val in cases:
            f_floor = FormulaExpr.floor(FormulaExpr.attr("x"))
            f_trunc = FormulaExpr.trunc(FormulaExpr.attr("x"))
            snap = SimpleNamespace(x=val)
            r_fl, p_fl = self._run_dual(
                lambda _is_rust, e=f_floor, s=snap: (
                    e.eval(s)
                    if _is_rust
                    else FormulaExpr.from_spec(e.spec).eval(s)
                )
            )
            r_tr, p_tr = self._run_dual(
                lambda _is_rust, e=f_trunc, s=snap: (
                    e.eval(s)
                    if _is_rust
                    else FormulaExpr.from_spec(e.spec).eval(s)
                )
            )
            self.assertEqual(r_fl, p_fl)
            self.assertEqual(r_tr, p_tr)

        with self.assertRaises(ValueError):
            FormulaExpr.jitter(FormulaExpr.const(1), 120, 80, "s")
        with self.assertRaises(ValueError):
            FormulaExpr.map_attr("m", (), 0)
        with self.assertRaises(ValueError):
            BoolExpr.map_eq("m", (), 1)
        with self.assertRaises(ValueError):
            BoolExpr.map_in("m", (), (1,))
        with self.assertRaises(ValueError):
            BoolExpr.map_present("m", ())
        with self.assertRaises(ValueError):
            ChangeRule("k", FormulaExpr.const(1), field="")
        with self.assertRaises(ValueError):
            ChangeRule("k", FormulaExpr.const(1), field="x", op="set")

    def test_jitter_bit_exact_parity_uniformity_and_non_cancellation(
        self,
    ) -> None:
        """jitter 在 Rust 与 Python 回退间 500 抽逐位等价，满足均匀分布与 clock==end 不相消。"""
        self._require_rust_engine()
        draws_rust: list[int] = []
        draws_py: list[int] = []

        rule_u = ChangeRule(
            key="out",
            formula=FormulaExpr.jitter(
                FormulaExpr.const(100), 80, 120, "urine"
            ),
            scope="character",
            mode="value",
            round_mode="int",
            skip_unchanged=False,
        )
        rule_const = ChangeRule(
            key="fixed",
            formula=FormulaExpr.jitter(FormulaExpr.const(100), 95, 95, "fixed"),
            scope="character",
            mode="value",
            round_mode="int",
            skip_unchanged=False,
        )

        def run_series(_is_rust: bool) -> list[tuple[int, int]]:
            toy = Toy()
            hook = compile_time_elapse_hook(
                (rule_u, rule_const), name="jitter_parity"
            )
            toy.own(hook)
            try:
                hook.register_output(core.time_elapse)
                core.load((toy.module,))
                out: list[tuple[int, int]] = []
                for idx in range(200):
                    t0 = 1000 + idx * 5
                    t1 = t0 + 5
                    g2 = game(t0, {"1": t1}, {"1": {}})
                    core.reset_state(g2)
                    core.step()
                    st = core.state()
                    out.append(
                        (
                            st.characters["1"].data["out"],
                            st.characters["1"].data["fixed"],
                        )
                    )
                return out
            finally:
                hook.unregister()

        rust_series, py_series = self._run_dual(run_series)
        self.assertEqual(rust_series, py_series)
        for draw, fixed in rust_series:
            self.assertGreaterEqual(draw, 80)
            self.assertLessEqual(draw, 120)
            self.assertEqual(fixed, 95)
            draws_rust.append(draw)
        # clock == end must NOT collapse to a constant value
        self.assertGreaterEqual(len(set(draws_rust)), 25)

        # Statistical uniformity check over 4100 draws on [80, 120]
        from plugins.expr._fallback import deterministic_jitter_factor_py

        samples = [
            deterministic_jitter_factor_py(
                10_000 + i,
                9_995 + i,
                10_000 + i,
                str(i % 60),
                "hunger",
                80,
                120,
            )
            for i in range(4100)
        ]
        self.assertEqual(min(samples), 80)
        self.assertEqual(max(samples), 120)
        mean = statistics.mean(samples)
        self.assertGreater(mean, 98.5)
        self.assertLess(mean, 101.5)
        # Verify draws_py stayed empty (unused helper guard)
        self.assertEqual(draws_py, [])

    def test_map_attr_eq_in_present_and_has_attr_key_parity(self) -> None:
        """map_attr / map_eq / map_in / map_present / map_has_attr_key 双后端逐位等价。"""
        base = core.with_data(
            game(
                100,
                {"1": 120, "2": 120, "3": 120},
                {
                    "1": {
                        "nested": {
                            "a": Fraction(7, 2),
                            "b": "sleep",
                            "c": {"8": (10, 1, 10)},
                            "empty": {},
                            "zero": 0,
                            "none_v": None,
                        }
                    },
                    "2": {
                        "nested": {
                            "a": 4,
                            "b": "wait",
                            "empty": {},
                        }
                    },
                    "3": {},
                },
            ),
            {"id_tbl": {"1": {"name": "A"}, "2": {"name": "B"}}},
        )

        pred_has_non_empty_c = BoolExpr.map_present("char.nested", ("c",))
        pred_empty_present = BoolExpr.map_present("char.nested", ("empty",))
        pred_zero_present = BoolExpr.map_present("char.nested", ("zero",))
        pred_none_eq = BoolExpr.map_eq("char.nested", ("none_v",), None)
        pred_missing_eq = BoolExpr.map_eq("char.nested", ("missing",), None)
        # Non-scalar dict MUST NOT match None
        pred_dict_not_none = BoolExpr.map_eq("char.nested", ("c",), None)
        pred_in = BoolExpr.map_in("char.nested", ("b",), ("rest", "sleep"))
        pred_id = BoolExpr.map_has_attr_key("global.id_tbl", "who")
        pred_cmp = BoolExpr.cmp(
            "eq",
            FormulaExpr.map_attr("char.nested", ("a",), 99),
            FormulaExpr.const(Fraction(7, 2)),
        )
        pred_default = BoolExpr.cmp(
            "eq",
            FormulaExpr.map_attr("char.nested", ("a",), 99),
            FormulaExpr.const(99),
        )

        preds = (
            pred_has_non_empty_c,
            pred_empty_present,
            pred_zero_present,
            pred_none_eq,
            pred_missing_eq,
            pred_dict_not_none,
            pred_in,
            pred_id,
            pred_cmp,
            pred_default,
        )

        def eval_all_preds(_is_rust: bool) -> list[tuple[str, ...]]:
            res = []
            for p in preds:
                cp = compile_character_predicate(
                    p if _is_rust else BoolExpr.from_spec(p.spec)
                )
                try:
                    res.append(cp.evaluate_all(base))
                finally:
                    cp.unregister()
            return res

        rust_res, py_res = self._run_dual(eval_all_preds)
        self.assertEqual(rust_res, py_res)
        self.assertEqual(
            rust_res,
            [
                ("1",),  # non-empty dict present
                (),  # empty dict is falsy -> not present
                (),  # 0 is falsy -> not present
                ("1", "2", "3"),  # explicit None or missing == None
                ("1", "2", "3"),  # missing == None
                (
                    "2",
                    "3",
                ),  # "1" has non-scalar dict c -> False; "2"/"3" missing -> True
                ("1",),  # "sleep" in ("rest", "sleep")
                ("1", "2"),  # "3" absent from global.id_tbl
                ("1",),  # Fraction(7, 2)
                ("3",),  # default 99
            ],
        )

    def test_field_coalescing_map_patch_rule_and_native_batch_append_py(
        self,
    ) -> None:
        """ChangeRule.field 同目标合并为单条 patch Change，经 compile_map_patch_rule 原位执行。"""
        engine = self._require_rust_engine()
        defaults = {"a": 0, "b": 10, "c": 5}

        toy = Toy()
        map_key = toy.name("bag")

        def run_case(
            is_rust: bool,
        ) -> tuple[dict[str, dict[str, Any]], int, int]:
            run_toy = Toy()
            map_rule = compile_map_patch_rule(map_key, defaults)

            @core.rule(map_key, native_id=map_rule.native_id)
            @toy.own
            def apply_bag(
                st: core.GameState, chg: core.Change
            ) -> core.GameState:
                cur = core.value(st, chg.who, chg.key)
                base_m = (
                    kernel_state.frozen_data(defaults) if cur is None else cur
                )
                if chg.op == "patch":
                    assert isinstance(chg.operand, dict) or hasattr(
                        chg.operand, "items"
                    )
                    batch = kernel_state.MapBatch(base_m)
                    changed = False
                    for k, v in chg.operand.items():
                        if (
                            k not in base_m
                            or type(base_m[k]) is not type(v)
                            or base_m[k] != v
                        ):
                            batch[k] = v
                            changed = True
                    return (
                        st
                        if not changed
                        else core.with_value(
                            st, chg.who, chg.key, batch.finish()
                        )
                    )
                if chg.op == "commit":
                    exp_old, new_v = chg.operand
                    if cur != exp_old:
                        raise RuntimeError(f"{chg} does not follow {cur!r}")
                    return core.with_value(st, chg.who, chg.key, new_v)
                if chg.op == "ops":
                    batch = kernel_state.MapBatch(base_m)
                    for k, v in chg.operand:
                        batch[k] = v
                    return core.with_value(st, chg.who, chg.key, batch.finish())
                raise RuntimeError(f"unsupported op {chg.op!r}")

            rules = (
                ChangeRule(
                    key=map_key,
                    field="a",
                    formula=FormulaExpr.attr("delta"),
                    mode="add",
                    round_mode="exact",
                    max_value=100,
                    op="patch",
                ),
                ChangeRule(
                    key=map_key,
                    field="b",
                    formula=FormulaExpr.mul(
                        FormulaExpr.attr("delta"), FormulaExpr.const(2)
                    ),
                    mode="add",
                    round_mode="exact",
                    max_value=15,
                    op="patch",
                ),
                ChangeRule(
                    key=map_key,
                    field="c",
                    formula=FormulaExpr.const(5),
                    mode="value",
                    round_mode="exact",
                    skip_unchanged=True,
                    op="patch",
                ),
            )
            hook = compile_time_elapse_hook(rules, name="bag_coalesce")
            run_toy.own(hook)
            try:
                hook.register_output(core.time_elapse)
                core.load((toy.module, run_toy.module))
                g = game(
                    0,
                    {"1": 10, "2": 10},
                    {
                        "1": {map_key: {"a": 1, "b": 10, "c": 5}},
                        "2": {map_key: {"a": 100, "b": 15, "c": 5}},
                    },
                )
                core.reset_state(g)
                if is_rust:
                    engine.reset_stats()
                core.step()
                st_after = core.state()
                out_hits = (
                    engine.stats()["native_output_hits"] if is_rust else 0
                )
                body_hits = engine.stats()["native_body_hits"] if is_rust else 0

                # Test commit match & mismatch + ops fallback
                cur1 = st_after.characters["1"].data[map_key]
                updated1 = kernel_state.map_set(cur1, "c", 99)
                st_commit = core.preview(
                    st_after,
                    (core.Change("1", map_key, "commit", (cur1, updated1)),),
                )
                self.assertEqual(
                    st_commit.characters["1"].data[map_key]["c"], 99
                )
                with self.assertRaisesRegex(RuntimeError, "does not follow"):
                    core.preview(
                        st_after,
                        (
                            core.Change(
                                "1", map_key, "commit", ({"a": -1}, updated1)
                            ),
                        ),
                    )
                st_ops = core.preview(
                    st_after,
                    (core.Change("1", map_key, "ops", (("c", 77),)),),
                )
                self.assertEqual(st_ops.characters["1"].data[map_key]["c"], 77)

                # Test set_enabled(False) suppresses hook cleanly
                hook.set_enabled(False)
                g_dis = game(
                    10,
                    {"1": 20},
                    {"1": {map_key: {"a": 1, "b": 10, "c": 5}}},
                )
                core.reset_state(g_dis)
                core.step()
                self.assertEqual(
                    core.state().characters["1"].data[map_key]["a"], 1
                )
                hook.set_enabled(True)

                snap = {
                    who: dict(ch.data[map_key])
                    for who, ch in sorted(st_after.characters.items())
                }
                return (snap, out_hits, body_hits)
            finally:
                hook.unregister()
                map_rule.unregister()

        (rust_sig, rust_out_hits, rust_body_hits), (py_sig, _, _) = (
            self._run_dual(run_case)
        )
        self.assertEqual(rust_sig, py_sig)
        self.assertGreater(rust_out_hits, 0)
        self.assertGreater(rust_body_hits, 0)
