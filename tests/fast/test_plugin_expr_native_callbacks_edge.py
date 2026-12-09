"""
plugins.expr 按需原生回调封装层的边界语义差分测试（I03/I08/I10/I11）
====================================================================
验证以下边界语义在 Rust 原生派发（ERARK_REQUIRE_RUST=1）与纯 Python 回退之间逐位一致：
- ChangeRule.reason 冻结隔离调用方可变容器与枚举归一化（I10）；
- condition 先于 add 模式读取/转换非数值 rule.key（I03）；
- value 模式 op=None 下 skip_unchanged 的严格类型等价语义与 op!=None 不误跳（I11）。
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from fractions import Fraction
from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from plugins.expr import (
    BoolExpr,
    ChangeRule,
    FormulaExpr,
    _native_callbacks,
    compile_action_end_hook,
    compile_time_elapse_hook,
)
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class _ReasonTag(StrEnum):
    """测试 ChangeRule.reason 枚举冻结与双后端一致性用的字符串枚举。"""

    BONUS = "bonus_tag"


def _effect_sig(eff: core.Effect) -> tuple[Any, ...]:
    """将 StateChange/Change 规范化为保留精确类型的可比元组。"""
    if isinstance(eff, core.StateChange):
        return (
            "StateChange",
            eff.who,
            eff.key,
            type(eff.old).__name__,
            eff.old,
            type(eff.new).__name__,
            eff.new,
        )
    if isinstance(eff, core.Change):
        return (
            "Change",
            eff.who,
            eff.key,
            eff.op,
            type(eff.operand).__name__,
            eff.operand,
            eff.reason,
        )
    return (type(eff).__name__, eff)


class ExprNativeCallbacksEdgeTest(KernelTestCase):
    """覆盖 I03、I10、I11 边界语义在 Rust 原生与纯 Python 回退之间的严格等价性。"""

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

    def test_change_rule_reason_freezing_and_dual_parity(self) -> None:
        """验证 I10：ChangeRule.reason 冻结可变容器与枚举，且双后端产出完全一致。"""
        raw_tags = ["t1", "t2"]
        raw_reason: dict[str, Any] = {
            "source": _ReasonTag.BONUS,
            "tags": raw_tags,
        }
        rule_dict = ChangeRule(
            key="k1",
            formula=FormulaExpr.const(2),
            op="add",
            reason=raw_reason,
        )
        rule_enum = ChangeRule(
            key="k2",
            formula=FormulaExpr.const(3),
            op="set",
            reason=_ReasonTag.BONUS,
        )
        raw_tags.append("mutated")
        raw_reason["extra"] = 99
        self.assertEqual(rule_dict.reason["source"], "bonus_tag")
        self.assertEqual(rule_dict.reason["tags"], ("t1", "t2"))
        self.assertNotIn("extra", rule_dict.reason)
        self.assertEqual(rule_enum.reason, "bonus_tag")
        self.assertIs(type(rule_enum.reason), str)

        def scenario(_use_rust: bool) -> tuple[Any, ...]:
            toy = Toy()
            k1, k2 = toy.name("k1"), toy.name("k2")
            seen_reasons: list[tuple[str, Any]] = []

            @toy.rule("k1")
            def r1(st: core.GameState, chg: core.Change) -> core.GameState:
                seen_reasons.append(("k1", chg.reason))
                return st

            @toy.rule("k2")
            def r2(st: core.GameState, chg: core.Change) -> core.GameState:
                seen_reasons.append(("k2", chg.reason))
                return st

            @toy.action("Work")
            def work(_act: core.Action) -> core.Effects:
                return ()

            @core.action_end(work)
            @toy.own
            def work_end(_act: core.Action) -> core.Effects:
                return ()

            @toy.input_hook(core.pick_next_action)
            def pick(who: str) -> core.Intercept[core.Action]:
                return core.Intercept(core.new_action(work, who, 1))

            rules = (
                ChangeRule(
                    k1,
                    FormulaExpr.const(2),
                    round_mode="int",
                    op="add",
                    reason={"source": _ReasonTag.BONUS, "tags": ["a", "b"]},
                ),
                ChangeRule(
                    k2,
                    FormulaExpr.const(3),
                    round_mode="int",
                    op="set",
                    reason=_ReasonTag.BONUS,
                ),
            )
            with compile_action_end_hook(rules, name="reason_parity") as hook:
                toy.own(hook).register_output(core.end_action)
                core.load((toy.module,))
                core.reset_state(game(0, {"a": 0}, {"a": {}}))
                for _ in range(3):
                    core.step()
            return tuple(
                (
                    k,
                    (
                        dict(v.items())
                        if hasattr(v, "items")
                        else (type(v).__name__, v)
                    ),
                )
                for k, v in seen_reasons
            )

        rust_out, py_out = self._run_dual(scenario)
        self.assertEqual(rust_out, py_out)
        self.assertEqual(
            rust_out,
            (
                ("k1", {"source": "bonus_tag", "tags": ("a", "b")}),
                ("k2", ("str", "bonus_tag")),
            ),
        )

    def test_condition_evaluated_before_reading_key_in_add_mode(self) -> None:
        """验证 I03：add 模式先求值 condition，为 False 时不读/转换非数值 rule.key。"""
        rules = (
            ChangeRule(
                key="locked_meter",
                formula=FormulaExpr.const(5),
                condition=BoolExpr.attr_eq("unlocked", True),
                mode="add",
                round_mode="int",
            ),
            ChangeRule(
                key="ok_meter",
                formula=FormulaExpr.const(1),
                mode="add",
                round_mode="int",
            ),
        )

        def scenario(_use_rust: bool) -> dict[str, Any]:
            toy = Toy()
            with compile_time_elapse_hook(rules, name="cond_first") as hook:
                toy.own(hook).register_output(core.time_elapse)
                core.load((toy.module,))
                core.reset_state(
                    game(
                        0,
                        {"a": 2},
                        {
                            "a": {
                                "locked_meter": "locked",
                                "unlocked": False,
                                "ok_meter": 10,
                            }
                        },
                    )
                )
                core.step()
                st = core.state()
                return {
                    "locked_meter": core.value(st, "a", "locked_meter"),
                    "ok_meter": core.value(st, "a", "ok_meter"),
                }

        rust_out, py_out = self._run_dual(scenario)
        self.assertEqual(rust_out, py_out)
        self.assertEqual(rust_out, {"locked_meter": "locked", "ok_meter": 11})

    def test_value_mode_skip_unchanged_strict_type_and_op_parity(self) -> None:
        """验证 I11：value 模式 skip_unchanged 严格按类型+值去重且 op!=None 不误跳。"""

        op_toy = Toy()
        op_key = op_toy.name("op_same")

        @op_toy.rule("op_same")
        def handle_op(st: core.GameState, _chg: core.Change) -> core.GameState:
            return st

        def scenario(_use_rust: bool) -> tuple[tuple[Any, ...], ...]:
            toy = Toy()
            captured: list[core.Effect] = []

            rules = (
                ChangeRule(
                    "same_int",
                    FormulaExpr.const(1),
                    mode="value",
                    round_mode="int",
                    skip_unchanged=True,
                ),
                ChangeRule(
                    "same_frac",
                    FormulaExpr.const(1),
                    mode="value",
                    round_mode="exact",
                    skip_unchanged=True,
                ),
                ChangeRule(
                    "none_to_zero",
                    FormulaExpr.const(0),
                    mode="value",
                    round_mode="int",
                    skip_unchanged=True,
                ),
                ChangeRule(
                    "int_to_frac",
                    FormulaExpr.const(1),
                    mode="value",
                    round_mode="exact",
                    skip_unchanged=True,
                ),
                ChangeRule(
                    "bool_to_int",
                    FormulaExpr.const(1),
                    mode="value",
                    round_mode="int",
                    skip_unchanged=True,
                ),
                ChangeRule(
                    "force_emit",
                    FormulaExpr.const(1),
                    mode="value",
                    round_mode="int",
                    skip_unchanged=False,
                ),
                ChangeRule(
                    op_key,
                    FormulaExpr.const(1),
                    mode="value",
                    round_mode="int",
                    skip_unchanged=True,
                    op="set",
                    reason="explicit_op",
                ),
            )
            with compile_time_elapse_hook(rules, name="val_skip") as hook:
                toy.own(hook).register_output(core.time_elapse)

                @toy.output_hook(core.time_elapse)
                def spy(effects: core.Effects) -> core.Effects:
                    captured.extend(effects)
                    return effects

                core.load((op_toy.module, toy.module))
                core.reset_state(
                    game(
                        0,
                        {"a": 2},
                        {
                            "a": {
                                "same_int": 1,
                                "same_frac": Fraction(1, 1),
                                "int_to_frac": 1,
                                "bool_to_int": True,
                                "force_emit": 1,
                                op_key: 1,
                            }
                        },
                    )
                )
                core.step()
            return tuple(_effect_sig(e) for e in captured)

        rust_out, py_out = self._run_dual(scenario)
        self.assertEqual(rust_out, py_out)
        emitted_keys = [sig[2] for sig in rust_out]
        self.assertNotIn("same_int", emitted_keys)
        self.assertNotIn("same_frac", emitted_keys)
        self.assertEqual(len(rust_out), 5)
        self.assertEqual(
            rust_out[0],
            ("StateChange", "a", "none_to_zero", "NoneType", None, "int", 0),
        )
        self.assertEqual(
            rust_out[1],
            (
                "StateChange",
                "a",
                "int_to_frac",
                "int",
                1,
                "Fraction",
                Fraction(1, 1),
            ),
        )
        self.assertEqual(
            rust_out[2],
            ("StateChange", "a", "bool_to_int", "bool", True, "int", 1),
        )
        self.assertEqual(
            rust_out[3],
            ("StateChange", "a", "force_emit", "int", 1, "int", 1),
        )
        self.assertEqual(rust_out[4][0], "Change")
        self.assertEqual(rust_out[4][3], "set")
        self.assertEqual(rust_out[4][6], "explicit_op")
