# -*- coding: UTF-8 -*-
"""
内核事件触发器读追踪边界与回归测试
==================================
覆盖混合 core.state() 未追踪兜底、core.event 纯度契约文档与已载入插件动态钩子缓存失效。
"""

import inspect

from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class TriggerTrackerFollowupsTest(KernelTestCase):
    """事件触发器读追踪边界行为与回归测试"""

    def test_trigger_mixing_arg_and_core_state_re_evaluates_and_recovers(
        self,
    ) -> None:
        """触发器混用参数视图与 core.state() 时自动降级重评，退回纯追踪分支后恢复订阅"""
        toy = Toy()
        fired: list[str] = []
        evals: list[str] = []
        seen_boundaries: list[core.GameState] = []

        def global_mixed(v: core.ReadOnlyWorldView) -> bool | None:
            evals.append("g")
            if v.get_table("a", "armed"):
                seen_boundaries.append(core.state())
                return True if core.value(core.state(), None, "go") else None
            return None

        def protag_mixed(v: core.ReadOnlyWorldView, who: str) -> str | None:
            evals.append(f"p:{who}")
            if v.get_table(who, "armed_p"):
                return who if core.value(core.state(), None, "go") else None
            return None

        @toy.event("GlobalMixed", global_mixed)
        def on_global(_due: bool) -> core.Effects:
            fired.append("global")
            return (core.StateChange("a", "armed", True, False),)

        @core.event(
            toy.name("ProtagMixed"), protag_mixed, scope="per-protagonist"
        )
        @toy.own
        def on_protag(who: str) -> core.Effects:
            fired.append(f"p:{who}")
            return (core.StateChange(who, "armed_p", True, False),)

        step_no = [0]

        @toy.action("Driver")
        def driver(act: core.Action) -> core.Effects:
            step_no[0] += 1
            if step_no[0] == 1:
                return (core.StateChange(None, "go", False, True),)
            return (core.StateChange(act.who, "noise", 0, step_no[0]),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        init = core.with_data(
            game(
                0, {"a": 0}, {"a": {"armed": True, "armed_p": True, "noise": 0}}
            ),
            {"go": False},
        )
        self.start(init, toy)
        boundary0 = core.state()
        core.step()
        self.assertTrue(all(s is boundary0 for s in seen_boundaries))
        core.step()
        core.step()
        self.assertEqual(fired, ["global", "p:a"])
        self.assertEqual(core.state().clock, 0)

        evals.clear()
        core.step()
        core.step()
        self.assertEqual(evals, [])

    def test_event_docstring_documents_purity_contract_and_event_still_true(
        self,
    ) -> None:
        """core.event 文档字符串保留事件纯度契约、EventStillTrue 与同时成立顺序说明且不超长"""
        doc = inspect.cleandoc(core.event.__doc__ or "")
        self.assertLessEqual(len(doc), 500)
        tokens = "(a) (b) (c) (d) EventStillTrue scope order_key 无保证"
        for token in tokens.split():
            self.assertIn(token, doc)

    def test_dynamic_hook_on_exported_predicate_invalidates_trigger_cache(
        self,
    ) -> None:
        """已载入插件动态给导出谓词挂钩子立刻失效触发缓存，未载入插件挂钩子不误失效"""
        toy = Toy()
        unloaded = Toy()
        fired: list[int] = []
        evals: list[int] = []

        @toy.own
        def pred_body(v: core.ReadOnlyWorldView) -> bool:
            evals.append(1)
            return bool(v.get_table(None, "flag"))

        pred = core.export(toy.name("Pred"))(pred_body)

        @toy.event("OnPred", lambda v: True if pred(v) else None)
        def on_pred(_due: bool) -> core.Effects:
            fired.append(1)
            return (core.StateChange(None, "done", None, True),)

        init = core.with_data(game(0, {"a": 5}), {"flag": False})
        self.start(init, toy)
        core.step()
        self.assertEqual(fired, [])
        evals.clear()

        @unloaded.output_hook(pred)
        def ignored_hook(res: bool) -> bool:
            return True

        core.step()
        self.assertEqual(evals, [])
        self.assertEqual(fired, [])

        @toy.output_hook(pred)
        def active_hook(_res: bool) -> bool:
            rv = core.world_read_view()
            assert rv is not None
            return not bool(rv.get_table(None, "done"))

        core.step()
        self.assertEqual(fired, [1])
        self.assertTrue(core.value(core.state(), None, "done"))
