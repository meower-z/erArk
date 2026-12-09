"""
plugins.expr 按需原生回调封装层的核心校验与双后端批量演化差分测试
==================================================================
验证 ChangeRule、compile_action_end_hook 与 compile_time_elapse_hook 在 Rust 原生
派发与纯 Python 回退间的逐位等价性，覆盖规则校验、显式 native_id= / register_output
挂接、四类精确取整、上下界夹紧、60 角色 time_elapse 批量演化与零宿主输出穿越。
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, cast
from unittest import mock

from Script.Kernel import _native, core
from plugins import expr
from plugins.expr import (
    BoolExpr,
    ChangeRule,
    FormulaExpr,
    _native_callbacks,
    compile_action_end_hook,
    compile_character_predicate,
    compile_time_elapse_hook,
)
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _game_with_global(
    clock: int,
    ends: dict[str, int],
    char_data: dict[str, dict[str, Any]],
    global_data: dict[str, Any],
) -> core.GameState:
    """构造带角色数据与全局数据的测试 GameState。"""
    return core.with_data(game(clock, ends, char_data), global_data)


def _state_sig(state: core.GameState) -> tuple[Any, ...]:
    """将 GameState 规范化为可严格比较的确定性签名元组。"""
    chars = tuple(
        (who, ch.action, tuple(sorted(ch.data.items())))
        for who, ch in sorted(state.characters.items())
    )
    return (state.clock, chars, tuple(sorted(state.data.items())))


class ExprNativeCallbacksTest(KernelTestCase):
    """覆盖按需编译原生回调的规格校验、行动结束与批量时间演化双后端差分等价。"""

    def _require_rust_engine(self) -> Any:
        """获取激活的 Rust KernelEngine，未编译原生扩展时跳过。"""
        mod = _native.load_native()
        if mod is None or core._engine is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return core._engine

    def _run_dual(self, scenario: Callable[[bool], Any]) -> tuple[Any, Any]:
        """分别在 Rust 原生模式与纯 Python 回退模式下运行同一场景。"""
        self._require_rust_engine()
        rust_out = scenario(True)
        with (
            mock.patch.object(core, "_engine", None),
            mock.patch.object(_native_callbacks, "_rust", None),
        ):
            py_out = scenario(False)
        return rust_out, py_out

    def test_change_rule_validation_and_zero_expr_in_engine_bridge(
        self,
    ) -> None:
        """验证 ChangeRule 校验、无隐式魔术属性及 engine_bridge 零 expr 耦合。"""
        one = FormulaExpr.const(1)
        with self.assertRaises(ValueError):
            ChangeRule("", one)
        with self.assertRaises(ValueError):
            ChangeRule("k", FormulaExpr.callback("cb"))
        with self.assertRaises(ValueError):
            ChangeRule("k", one, condition=BoolExpr.callback("cb"))
        with self.assertRaises(ValueError):
            ChangeRule("k", one, scope=cast(Any, "bad"))
        with self.assertRaises(ValueError):
            ChangeRule("k", one, mode=cast(Any, "bad"))
        with self.assertRaises(ValueError):
            ChangeRule("k", one, round_mode=cast(Any, "bad"))
        with self.assertRaises(ValueError):
            ChangeRule("k", one, min_value=10, max_value=5)
        with self.assertRaises(TypeError):
            ChangeRule("k", one, min_value=True)
        with self.assertRaises(TypeError):
            ChangeRule("k", one, max_value=cast(Any, 1.5))
        with self.assertRaises(TypeError):
            ChangeRule("k", one, action_ids=cast(Any, "a"))
        with self.assertRaises(ValueError):
            ChangeRule("k", one, op="")
        with self.assertRaises(ValueError):
            compile_time_elapse_hook(
                (
                    ChangeRule(
                        "g",
                        one,
                        scope="global",
                        action_ids=frozenset(("act.a",)),
                    ),
                )
            )
        with self.assertRaises(ValueError):
            compile_character_predicate(BoolExpr.callback("cb"))
        with self.assertRaises(TypeError):
            compile_action_end_hook((), action_ids="act.a")

        with compile_action_end_hook((ChangeRule("k", one),)) as hook:
            self.assertFalse(hasattr(hook, "__erark_native_id__"))
            self.assertTrue(hasattr(hook, "native_id"))
            self.assertTrue(callable(hook.register_output))

        bridge = Path("rust/erark_py/src/engine_bridge.rs").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("expr", bridge)
        self.assertIs(expr.ChangeRule, ChangeRule)

    def test_action_end_hook_parity_modes_rounding_clamping_and_native_hits(
        self,
    ) -> None:
        """action_end 钩子覆盖全部取整/模式/夹紧/过滤/缺失属性与零宿主穿越。"""
        engine = self._require_rust_engine()
        toy = Toy()
        pool_key = toy.name("pool")

        @toy.rule("pool")
        def apply_pool(st: core.GameState, chg: core.Change) -> core.GameState:
            old = core.value(st, chg.who, chg.key)
            base = old if isinstance(old, (int, Fraction)) else 0
            opnd = chg.operand
            assert isinstance(opnd, (int, Fraction))
            return core.with_value(st, chg.who, chg.key, base + opnd)

        @toy.action("TaskA")
        def task_a(_act: core.Action) -> core.Effects:
            return ()

        @core.action_end(task_a)
        @toy.own
        def task_a_end(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("TaskB")
        def task_b(_act: core.Action) -> core.Effects:
            return ()

        @core.action_end(task_b)
        @toy.own
        def task_b_end(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            if who == "a":
                return core.Intercept(core.new_action(task_a, who, 3))
            return core.Intercept(core.new_action(task_b, who, 3))

        rules = (
            ChangeRule(
                key="exact_v",
                formula=FormulaExpr.div(
                    FormulaExpr.attr("action_duration"),
                    FormulaExpr.const(2),
                ),
                mode="value",
                round_mode="exact",
            ),
            ChangeRule(
                key="round_even_pos",
                formula=FormulaExpr.const(Fraction(5, 2)),
                mode="value",
                round_mode="int",
            ),
            ChangeRule(
                key="round_even_neg",
                formula=FormulaExpr.const(Fraction(-7, 2)),
                mode="value",
                round_mode="int",
            ),
            ChangeRule(
                key="floor_neg",
                formula=FormulaExpr.const(Fraction(-5, 2)),
                mode="value",
                round_mode="floor",
            ),
            ChangeRule(
                key="trunc_neg",
                formula=FormulaExpr.const(Fraction(-5, 2)),
                mode="value",
                round_mode="trunc",
            ),
            ChangeRule(
                key="meter",
                formula=FormulaExpr.add(
                    FormulaExpr.attr("missing_bonus"),
                    FormulaExpr.const(5),
                ),
                condition=BoolExpr.and_(
                    BoolExpr.attr_eq("action_status", "finished"),
                    BoolExpr.attr_eq("missing_flag", None),
                    BoolExpr.not_(BoolExpr.attr_contains("no_tags", "x")),
                ),
                mode="add",
                round_mode="int",
                min_value=0,
                max_value=20,
                skip_unchanged=True,
            ),
            ChangeRule(
                key="meter",
                formula=FormulaExpr.const(10),
                mode="add",
                round_mode="int",
                min_value=0,
                max_value=20,
                skip_unchanged=True,
            ),
            ChangeRule(
                key="capped",
                formula=FormulaExpr.const(5),
                mode="add",
                round_mode="int",
                max_value=10,
                skip_unchanged=True,
            ),
            ChangeRule(
                key="zero_skipped",
                formula=FormulaExpr.const(0),
                mode="value",
                round_mode="int",
                skip_zero=True,
            ),
            ChangeRule(
                key=pool_key,
                formula=FormulaExpr.mul(
                    FormulaExpr.attr("rate"),
                    FormulaExpr.attr("action_elapsed"),
                ),
                mode="value",
                round_mode="exact",
                op="add",
                reason="end_bonus",
            ),
            ChangeRule(
                key="global_done",
                formula=FormulaExpr.const(1),
                scope="global",
                mode="add",
                round_mode="int",
                action_ids=frozenset((task_a.name,)),
            ),
        )

        def scenario(use_rust: bool) -> dict[str, Any]:
            hook_toy = Toy()
            with compile_action_end_hook(
                rules, action_ids=frozenset((task_a.name,)), name="end_parity"
            ) as hook:
                core.output_hook(core.end_action, native_id=hook.native_id)(
                    hook_toy.own(hook)
                )
                init = _game_with_global(
                    0,
                    {"a": 0, "b": 0},
                    {
                        "a": {
                            "meter": 10,
                            "capped": 10,
                            "rate": Fraction(1, 3),
                        },
                        "b": {
                            "meter": 10,
                            "capped": 10,
                            "rate": Fraction(1, 3),
                        },
                    },
                    {"global_done": 2},
                )
                core.load((toy.module, hook_toy.module))
                core.reset_state(init)
                if use_rust:
                    engine.reset_stats()
                for _ in range(5):
                    core.step()
                stats = engine.stats() if use_rust else None
                return {"sig": _state_sig(core.state()), "stats": stats}

        rust_out, py_out = self._run_dual(scenario)
        self.assertEqual(rust_out["sig"], py_out["sig"])
        stats = rust_out["stats"]
        assert stats is not None
        self.assertGreater(stats["native_output_hits"], 0)
        self.assertEqual(stats["host_output_hits"], 0)
        chars_map = {w: dict(d) for w, _, d in rust_out["sig"][1]}
        self.assertEqual(chars_map["a"]["exact_v"], Fraction(3, 2))
        self.assertEqual(chars_map["a"]["round_even_pos"], 2)
        self.assertEqual(chars_map["a"]["round_even_neg"], -4)
        self.assertEqual(chars_map["a"]["floor_neg"], -3)
        self.assertEqual(chars_map["a"]["trunc_neg"], -2)
        self.assertEqual(chars_map["a"]["meter"], 20)
        self.assertEqual(chars_map["a"]["capped"], 10)
        self.assertEqual(chars_map["a"][pool_key], Fraction(1, 1))
        self.assertNotIn("zero_skipped", chars_map["a"])
        self.assertNotIn("exact_v", chars_map["b"])
        self.assertEqual(dict(rust_out["sig"][2])["global_done"], 3)

    def test_time_elapse_60_character_batch_parity_and_delta_zero_short_circuit(
        self,
    ) -> None:
        """60 角色多分钟 time_elapse 批量演化、delta==0 短路与零宿主输出穿越验证。"""
        engine = self._require_rust_engine()
        toy = Toy()
        clamp_stops: list[int] = []

        @toy.action("ActAlpha")
        def act_alpha(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("ActBeta")
        def act_beta(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            idx = int(who[1:])
            target = act_alpha if idx % 2 == 0 else act_beta
            return core.Intercept(core.new_action(target, who, 10))

        @toy.input_hook(core.clamp_time_elapse)
        def clamp(start: int, end: int) -> tuple[int, int]:
            if clamp_stops:
                stop = clamp_stops.pop(0)
                if start <= stop <= end:
                    return (start, stop)
            return (start, end)

        rules = (
            ChangeRule(
                key="energy",
                formula=FormulaExpr.mul(
                    FormulaExpr.attr("delta"),
                    FormulaExpr.attr("global.alpha_rate"),
                ),
                mode="add",
                round_mode="exact",
                min_value=0,
                max_value=100,
                action_ids=frozenset((act_alpha.name,)),
            ),
            ChangeRule(
                key="focus",
                formula=FormulaExpr.mul(
                    FormulaExpr.attr("delta"),
                    FormulaExpr.if_else(
                        BoolExpr.attr_eq("action_id", act_beta.name),
                        FormulaExpr.const(Fraction(1, 2)),
                        FormulaExpr.const(Fraction(-1, 4)),
                    ),
                ),
                mode="add",
                round_mode="exact",
                min_value=0,
                max_value=50,
            ),
            ChangeRule(
                key="elapsed_total",
                formula=FormulaExpr.attr("delta"),
                scope="global",
                mode="add",
                round_mode="int",
            ),
        )

        def scenario(use_rust: bool) -> dict[str, Any]:
            clamp_stops[:] = [0, 5, 10]
            hook_toy = Toy()
            with compile_time_elapse_hook(rules, name="batch60") as hook:
                hook_toy.own(hook).register_output(core.time_elapse)
                roster = {f"c{i:02d}": 0 for i in range(60)}
                char_data = {
                    f"c{i:02d}": {
                        "energy": Fraction(50 + (i % 10), 1),
                        "focus": Fraction(i % 7, 1),
                    }
                    for i in range(60)
                }
                init = _game_with_global(
                    0,
                    roster,
                    char_data,
                    {"alpha_rate": Fraction(-3, 2), "elapsed_total": 0},
                )
                core.load((toy.module, hook_toy.module))
                core.reset_state(init)
                for _ in range(60):
                    core.step()
                if use_rust:
                    engine.reset_stats()
                snaps = []
                for _ in range(3):
                    core.step()
                    snaps.append(_state_sig(core.state()))
                stats = engine.stats() if use_rust else None
                return {"snaps": snaps, "stats": stats}

        rust_out, py_out = self._run_dual(scenario)
        self.assertEqual(rust_out["snaps"], py_out["snaps"])
        stats = rust_out["stats"]
        assert stats is not None
        self.assertEqual(stats["native_output_hits"], 3)
        self.assertEqual(stats["host_output_hits"], 0)
        self.assertEqual(dict(rust_out["snaps"][0][2])["elapsed_total"], 0)
        self.assertEqual(dict(rust_out["snaps"][1][2])["elapsed_total"], 5)
        self.assertEqual(dict(rust_out["snaps"][2][2])["elapsed_total"], 10)
        chars_final = {w: dict(d) for w, _, d in rust_out["snaps"][2][1]}
        self.assertEqual(chars_final["c00"]["energy"], Fraction(35, 1))
        self.assertEqual(chars_final["c01"]["energy"], Fraction(51, 1))
        self.assertEqual(chars_final["c01"]["focus"], Fraction(6, 1))
