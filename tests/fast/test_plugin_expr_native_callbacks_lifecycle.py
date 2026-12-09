"""
plugins.expr 按需原生回调封装层的谓词、生命周期与纯 Python 回退测试
==================================================================
验证以下契约在 Rust 原生派发（ERARK_REQUIRE_RUST=1）与纯 Python 回退之间逐位一致：
- 角色谓词单点/批量 evaluate_all、非 PersistentMap 映射回退、事件触发与无冲突属性代理；
- unregister()、with 上下文与 core.unload() 生命周期清理无注册表残留；
- 无 Rust 扩展环境下的纯 Python 端到端回退。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, cast
from unittest import mock

from Script.Kernel import _native, core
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


class ExprNativeCallbacksLifecycleTest(KernelTestCase):
    """覆盖角色谓词、生命周期清理与无 Rust 扩展时的纯 Python 回退契约。"""

    def _require_rust_engine(self) -> Any:
        """获取激活的 Rust KernelEngine，未编译原生扩展时跳过。"""
        mod = _native.load_native()
        if mod is None or core._engine is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return core._engine

    def test_character_predicate_single_batch_dict_fallback_and_trigger(
        self,
    ) -> None:
        """角色谓词覆盖单查、批量 evaluate_all、纯 dict 回退、无冲突键与事件触发。"""
        self._require_rust_engine()
        cond = BoolExpr.and_(
            BoolExpr.cmp(
                "ge",
                FormulaExpr.attr("load"),
                FormulaExpr.attr("global.threshold"),
            ),
            BoolExpr.attr_in("action_id", ("kernel.Idle", "act.run")),
            BoolExpr.attr_contains("tags", "active"),
            BoolExpr.attr_eq("missing_key", None),
            BoolExpr.attr_eq("_resolve", "ok"),
            BoolExpr.attr_eq("eval_bool", "ok"),
        )
        init = _game_with_global(
            12,
            {"c1": 12, "c2": 12, "c3": 12},
            {
                "c1": {
                    "load": Fraction(11, 2),
                    "tags": ("active", "p1"),
                    "_resolve": "ok",
                    "eval_bool": "ok",
                },
                "c2": {"load": 3, "tags": ("active",), "_resolve": "ok"},
                "c3": {"load": 9, "tags": ("paused",), "_resolve": "ok"},
            },
            {"threshold": 5},
        )
        with compile_character_predicate(cond, name="overloaded") as pred:
            self.assertTrue(pred.active)
            rust_single = tuple(pred(init, w) for w in ("c1", "c2", "c3", "no"))
            rust_all = pred.evaluate_all(init)
            plain_ch = type(
                "PlainChar",
                (),
                {
                    "action": init.characters["c1"].action,
                    "data": {
                        "load": 6,
                        "tags": ["active"],
                        "_resolve": "ok",
                        "eval_bool": "ok",
                    },
                },
            )()
            plain_game = type(
                "PlainGame",
                (),
                {
                    "clock": 12,
                    "characters": {"c1": plain_ch},
                    "data": {"threshold": 5},
                },
            )()
            self.assertTrue(pred(cast(Any, plain_game), "c1"))
            self.assertEqual(pred.evaluate_all(cast(Any, plain_game)), ("c1",))
            self.assertTrue(pred.unregister())
            self.assertFalse(pred.active)
            self.assertFalse(pred.unregister())
            py_single = tuple(pred(init, w) for w in ("c1", "c2", "c3", "no"))
            py_all = pred.evaluate_all(init)
            self.assertEqual(rust_single, (True, False, False, False))
            self.assertEqual(rust_single, py_single)
            self.assertEqual(rust_all, ("c1",))
            self.assertEqual(rust_all, py_all)

        toy = Toy()
        fired: list[str] = []
        with compile_character_predicate(
            BoolExpr.cmp(
                "ge", FormulaExpr.attr("fatigue"), FormulaExpr.const(10)
            )
        ) as trig_pred:

            def trigger(g: core.GameState, who: str) -> str | None:
                return who if trig_pred(g, who) else None

            @toy.own
            def on_tired(who: str) -> core.Effects:
                fired.append(who)
                old = core.value(core.state(), who, "fatigue")
                return (core.StateChange(who, "fatigue", old, 0),)

            core.event(
                toy.name("HighFatigue"), trigger, scope="per-protagonist"
            )(on_tired)
            core.load((toy.module,))
            core.reset_state(
                game(0, {"a": 0, "b": 0}, {"a": {"fatigue": 12}, "b": {}})
            )
            core.step()
            self.assertEqual(fired, ["a"])
            self.assertEqual(core.value(core.state(), "a", "fatigue"), 0)

    def test_lifecycle_unregister_context_manager_and_plugin_unload(
        self,
    ) -> None:
        """验证 unregister、with 上下文、注销后回退以及 on_unload 无注册表残留。"""
        engine = self._require_rust_engine()
        rule = ChangeRule(key="mark", formula=FormulaExpr.const(1), mode="add")

        with compile_action_end_hook((rule,), name="ctx_hook") as ctx_hook:
            nid = ctx_hook.native_id
            self.assertIsNotNone(nid)
            self.assertIn(nid, engine.supported_native_ids()["output_hooks"])
        self.assertIsNone(ctx_hook.native_id)
        self.assertNotIn(nid, engine.supported_native_ids()["output_hooks"])

        toy = Toy()

        @toy.action("Ping")
        def ping(_act: core.Action) -> core.Effects:
            return ()

        @core.action_end(ping)
        @toy.own
        def ping_end(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(ping, who, 1))

        hook = compile_action_end_hook((rule,), name="unload_hook")
        hook_nid = hook.native_id
        self.assertIsNotNone(hook_nid)
        toy.own(hook).register_output(core.end_action)

        unload_hook2 = compile_time_elapse_hook((rule,), name="unload_te")
        unload_nid2 = unload_hook2.native_id
        self.assertIsNotNone(unload_nid2)
        self.assertIn(
            unload_nid2, engine.supported_native_ids()["output_hooks"]
        )

        @toy.own
        def cleanup() -> None:
            hook.unregister()
            unload_hook2.unregister()

        core.on_unload(cleanup)
        core.load((toy.module,))
        core.reset_state(game(0, {"a": 0}, {"a": {"mark": 0}}))
        self.assertTrue(hook.unregister())
        self.assertFalse(hook.unregister())
        self.assertNotIn(
            hook_nid, engine.supported_native_ids()["output_hooks"]
        )
        engine.reset_stats()
        for _ in range(3):
            core.step()
        self.assertEqual(core.value(core.state(), "a", "mark"), 1)
        self.assertGreater(engine.stats()["host_output_hits"], 0)
        self.assertTrue(unload_hook2.active)
        core.unload()
        self.assertFalse(unload_hook2.active)
        self.assertIsNone(unload_hook2.native_id)
        self.assertNotIn(
            unload_nid2, engine.supported_native_ids()["output_hooks"]
        )

    def test_pure_python_fallback_without_rust_extension(self) -> None:
        """无 Rust 扩展环境下三类工厂端到端完整可用。"""
        with (
            mock.patch.object(core, "_engine", None),
            mock.patch.object(_native_callbacks, "_rust", None),
        ):
            toy = Toy()

            @toy.action("StepAct")
            def step_act(_act: core.Action) -> core.Effects:
                return ()

            @core.action_end(step_act)
            @toy.own
            def step_act_end(_act: core.Action) -> core.Effects:
                return ()

            @toy.input_hook(core.pick_next_action)
            def pick(who: str) -> core.Intercept[core.Action]:
                return core.Intercept(core.new_action(step_act, who, 4))

            end_hook = compile_action_end_hook(
                (
                    ChangeRule(
                        "done_cnt",
                        FormulaExpr.const(1),
                        mode="add",
                        round_mode="int",
                    ),
                )
            )
            te_hook = compile_time_elapse_hook(
                (
                    ChangeRule(
                        "spent",
                        FormulaExpr.attr("delta"),
                        mode="add",
                        round_mode="int",
                    ),
                )
            )
            pred = compile_character_predicate(
                BoolExpr.cmp(
                    "ge", FormulaExpr.attr("spent"), FormulaExpr.const(4)
                )
            )
            self.assertIsNone(end_hook.native_id)
            self.assertIsNone(te_hook.native_id)
            self.assertFalse(pred.active)
            toy.own(end_hook).register_output(core.end_action)
            toy.own(te_hook).register_output(core.time_elapse)
            core.load((toy.module,))
            core.reset_state(game(0, {"a": 0}, {"a": {}}))
            for _ in range(3):
                core.step()
            st = core.state()
            self.assertEqual(core.value(st, "a", "spent"), 4)
            self.assertEqual(core.value(st, "a", "done_cnt"), 1)
            self.assertTrue(pred(st, "a"))
            self.assertEqual(pred.evaluate_all(st), ("a",))
