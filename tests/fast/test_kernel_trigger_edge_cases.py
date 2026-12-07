# -*- coding: UTF-8 -*-
"""
内核事件触发器读追踪边界与回归测试
==================================
覆盖边界视图覆写同步、混合 core.state() 未追踪兜底、纯触发器状态派生解包与角色值相等、
core.event 纯度契约文档、已载入插件动态钩子缓存失效，以及链式规则写入 O(N) 线性复杂度。
"""

import gc
import inspect
import tracemalloc
from collections.abc import Callable, Mapping
from unittest import mock

from immutables import Map

from Script.Kernel import core, read_track, state as kernel_state, triggers
from Script.Modules.gameplay_resolution import working
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class TriggerTrackerFollowupsTest(KernelTestCase):
    """事件触发器读追踪边界行为与回归测试"""

    def test_read_state_follows_direct_boundary_updates_outside_trigger_eval(
        self,
    ) -> None:
        """非触发求值期直接更新 boundary 时 read_state 与 working 均同步读到最新状态"""
        self.enterContext(mock.patch.dict(working._keys))
        toy = Toy()
        key = toy.name("val")
        working.register(key, 0)
        core.load((working, toy.module))

        @toy.event(
            "Replay",
            lambda state: True if working.get("a", key) == 1 else None,
        )
        def on_replay(_d: bool) -> core.Effects:
            cur = working.get("a", key)
            assert isinstance(cur, int)
            working.put("a", key, cur + 1)
            return ()

        g0 = game(0, {"a": 10}, {"a": {key: 1}})
        core.reset_state(g0)
        self.assertIsNone(core._context.read_view)
        self.assertIs(core.read_state(), core.state())

        orig_fire = core._fire_event

        def fire_and_replay() -> bool:
            fired = orig_fire()
            self.assertTrue(fired)
            self.assertEqual(core.value(core._context.state, "a", key), 2)
            core._context.boundary = core._context.state
            self.assertIs(core.read_state(), core._context.state)
            self.assertEqual(working.get("a", key), 2)
            core._loop_calls(core.apply_effects, core._resolve(on_replay, True))
            return fired

        with mock.patch.object(core, "_fire_event", fire_and_replay):
            core.step()
        self.assertEqual(core.value(core.state(), "a", key), 3)

        def failing_trigger(state: core.GameState) -> None:
            raise RuntimeError("boom")

        @toy.event("Fail", failing_trigger)
        def on_fail(_d: object) -> core.Effects:
            return ()

        core.reset_state(game(0, {"a": 10}, {"a": {key: 0}}))
        with self.assertRaisesRegex(RuntimeError, "boom"):
            core.step()
        self.assertIsNone(core._context.read_view)
        self.assertIs(core.read_state(), core._context.boundary)

    def test_trigger_mixing_arg_and_core_state_re_evaluates_and_recovers(
        self,
    ) -> None:
        """触发器混用参数状态与 core.state() 时自动降级重评，退回纯追踪分支后恢复订阅"""
        toy = Toy()
        fired: list[str] = []
        evals: list[str] = []
        seen_boundaries: list[core.GameState] = []

        def global_mixed(g: core.GameState) -> bool | None:
            evals.append("g")
            if core.value(g, "a", "armed"):
                seen_boundaries.append(core.state())
                return True if core.value(core.state(), None, "go") else None
            return None

        def protag_mixed(g: core.GameState, who: str) -> str | None:
            evals.append(f"p:{who}")
            if core.value(g, who, "armed_p"):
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

    def test_pure_trigger_can_call_state_derivation_helpers_and_stays_sound(
        self,
    ) -> None:
        """纯触发器调用 with_value/with_data/with_action/StateBatch/preview 均解包且不漏检"""
        toy = Toy()
        fired: list[int] = []

        def check_derived(g: core.GameState) -> int | None:
            if not core.value(g, None, "enabled"):
                return None
            g1 = core.with_value(g, "a", "bonus", 2)
            g2 = core.with_data(g1, {"tmp": 1})
            g3 = core.with_action(
                g2, "a", core.Action("a", core.idle.name, None, 0, 1)
            )
            batch = core.StateBatch(g3)
            batch.set_value("a", "bonus", 3)
            g4 = batch.finish()
            hp = core.value(g4, "a", "hp")
            if not isinstance(hp, int) or hp > 5:
                return None
            g5 = core.preview(g4, (core.StateChange("a", "hp", hp, hp - 1),))
            after_hp = core.value(g5, "a", "hp")
            assert isinstance(after_hp, int)
            return after_hp

        @toy.event("Derived", check_derived)
        def on_derived(val: int) -> core.Effects:
            fired.append(val)
            return (core.StateChange(None, "enabled", True, False),)

        @toy.action("Hurt")
        def hurt(act: core.Action) -> core.Effects:
            return (core.StateChange("a", "hp", 10, 4),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(hurt, who, 10))

        init = core.with_data(
            game(0, {"a": 0}, {"a": {"hp": 10, "bonus": 0}}), {"enabled": True}
        )
        self.start(init, toy)
        core.step()
        core.step()
        self.assertEqual(fired, [3])

    def test_tracked_character_unwraps_compares_by_value_and_enforces_still_true(
        self,
    ) -> None:
        """返回角色或含追踪代理的各类容器时递归解包为真实内核对象，未变更时触发 EventStillTrue"""
        toy = Toy()
        seen_types: list[type] = []
        eq_checks: list[bool] = []
        proxies = (
            read_track._TrackedCharacter,
            read_track.TrackedGameState,
            read_track._TrackedGlobalMap,
            read_track._TrackedCharMap,
            read_track._TrackedCharacters,
        )

        expected = core.Character(
            core.Action("a", core.idle.name, None, 0, 10),
            Map({"stuck": True}),
        )

        def check_direct(g: core.GameState, who: str) -> core.Character | None:
            c = g.characters[who]
            eq_checks.extend(
                (c == expected, expected == c, c == g.characters[who])
            )
            eq_checks.append(hash(c) == hash(expected))
            return c if c.data.get("stuck") else None

        @core.event(toy.name("Direct"), check_direct, scope="per-protagonist")
        @toy.own
        def on_direct(c: core.Character) -> core.Effects:
            seen_types.append(type(c))
            return ()

        init = core.GameState(0, Map({"a": expected}))
        self.start(init, toy)
        with self.assertRaises(core.EventStillTrue):
            core.step()
        self.assertEqual(seen_types, [core.Character])
        self.assertTrue(all(eq_checks) and len(eq_checks) >= 4)

        def check_no_proxy(val: object) -> None:
            self.assertNotIsInstance(val, proxies)
            if isinstance(val, tuple | list | frozenset):
                for part in val:
                    check_no_proxy(part)
            elif isinstance(val, (dict, *kernel_state.PERSISTENT_MAP_TYPES)):
                for k, v in val.items():
                    check_no_proxy(k)
                    check_no_proxy(v)

        cases = (
            (
                "Tuple",
                lambda g, w: (w, g.characters[w], g.characters[w].data, g.data),
                ("a", expected, expected.data, init.data),
            ),
            (
                "List",
                lambda g, w: [g.characters[w], {"state": g}],
                [expected, {"state": init}],
            ),
            (
                "Dict",
                lambda g, w: {g.characters[w]: [g.characters[w].data]},
                {expected: [expected.data]},
            ),
            (
                "FrozenSet",
                lambda g, w: frozenset((g.characters[w], (w, g.characters[w]))),
                frozenset((expected, ("a", expected))),
            ),
            (
                "Map",
                lambda g, w: Map({g.characters[w]: g.characters, "g": g}),
                Map({expected: init.characters, "g": init}),
            ),
        )

        def run_case(
            label: str,
            build: Callable[[core.GameState, str], object],
            want: object,
        ) -> None:
            case_toy = Toy()
            received: list[object] = []

            @core.event(
                case_toy.name(label),
                lambda g, w: (
                    build(g, w) if g.characters[w].data.get("stuck") else None
                ),
                scope="per-protagonist",
            )
            @case_toy.own
            def on_payload(payload: object) -> core.Effects:
                received.append(payload)
                return ()

            with mock.patch.object(core, "_events", [on_payload.name]):
                self.start(init, case_toy)
                with self.assertRaises(core.EventStillTrue):
                    core.step()
            self.assertEqual(len(received), 1)
            self.assertIs(type(received[0]), type(want))
            check_no_proxy(received[0])
            self.assertEqual(received[0], want)

        for label, build, want in cases:
            with self.subTest(container=label):
                run_case(label, build, want)

        for plain in (
            (1, "x", expected),
            [1, expected, {"k": (2, 3)}],
            {"a": [1, 2], "b": expected},
            frozenset((1, expected)),
            Map({"a": (1, 2), "c": expected}),
        ):
            self.assertIs(read_track.unwrap_value(plain), plain)

    def test_tracked_character_repr_subscribes_to_action_and_data(self) -> None:
        """触发器经 repr/str 检查角色时订阅行动与角色数据槽，变更后重新求值触发"""
        toy = Toy()
        fired: list[str] = []

        @toy.action("Work")
        def work(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(work, who, 5))

        def seen_act(g: core.GameState, w: str) -> str | None:
            hit = work.name in repr(g.characters[w])
            return w if hit and not g.data.get("ack_act") else None

        def seen_data(g: core.GameState, w: str) -> str | None:
            hit = "'ready': True" in str(g.characters[w])
            return w if hit and not g.data.get("ack_data") else None

        @core.event(toy.name("ReprAction"), seen_act, scope="per-protagonist")
        @toy.own
        def on_repr_action(who: str) -> core.Effects:
            fired.append("action")
            return (
                core.StateChange(None, "ack_act", None, True),
                core.StateChange(who, "ready", False, True),
            )

        @core.event(toy.name("StrData"), seen_data, scope="per-protagonist")
        @toy.own
        def on_str_data(_who: str) -> core.Effects:
            fired.append("data")
            return (core.StateChange(None, "ack_data", None, True),)

        self.start(game(0, {"a": 0}, {"a": {"ready": False}}), toy)
        core.step()
        core.step()
        self.assertEqual(fired, ["action"])
        core.step()
        self.assertEqual(fired, ["action", "data"])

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
        def pred_body(g: core.GameState) -> bool:
            evals.append(1)
            return bool(core.value(g, None, "flag"))

        pred = core.export(toy.name("Pred"))(pred_body)

        @toy.event("OnPred", lambda g: True if pred(g) else None)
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
            return not bool(core.value(core.read_state(), None, "done"))

        core.step()
        self.assertEqual(fired, [1])
        self.assertTrue(core.value(core.state(), None, "done"))

    def test_chained_rule_writes_collect_all_slots_and_scale_linearly(
        self,
    ) -> None:
        """规则内链式 N 次写入保持零重建、全槽命中且内存开销呈 O(N) 线性"""
        toy = Toy()
        fired: list[int] = []

        @toy.rule("chain")
        def chain_rule(g: core.GameState, ch: core.Change) -> core.GameState:
            assert isinstance(ch.operand, int)
            cur = g
            for i in range(ch.operand):
                cur = core.with_value(cur, None, f"k{i}", i)
            return cur

        chain_key = toy.name("chain")

        @toy.event(
            "TailReady",
            lambda g: (
                g.data["k19"]
                if g.data.get("k19") == 19 and not g.data.get("ack")
                else None
            ),
        )
        def on_tail(v: int) -> core.Effects:
            fired.append(v)
            return (core.StateChange(None, "ack", None, True),)

        @toy.action("RunChain")
        def run_chain(act: core.Action) -> core.Effects:
            return (core.Change(None, chain_key, "fill", 20),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(run_chain, who, 10))

        self.start(game(0, {"a": 0}), toy)
        rebuilds = 0
        orig = triggers.TriggerTracker.rebuild

        def count_rebuild(
            inst: triggers.TriggerTracker,
            g: core.GameState,
            evs: list[str],
            specs: Mapping[str, triggers.EventSpec],
        ) -> None:
            nonlocal rebuilds
            rebuilds += 1
            orig(inst, g, evs, specs)

        with mock.patch.object(
            triggers.TriggerTracker, "rebuild", count_rebuild
        ):
            core.step()
            core.step()
        self.assertEqual(rebuilds, 1)
        self.assertEqual(fired, [19])

        def measure_peak(n: int) -> int:
            gc.collect()
            g0 = core.GameState(0)
            tracemalloc.start()
            frame = read_track.begin_rule_writes(g0)
            try:
                cur = g0
                for i in range(n):
                    cur = core.with_value(cur, None, f"k{i}", i)
                slots = read_track._collect_writes(frame[id(cur)][1])
                self.assertEqual(len(slots), n)
            finally:
                read_track.end_rule_writes(frame)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            return peak

        peak_small = measure_peak(400)
        peak_large = measure_peak(1600)
        self.assertLess(
            peak_large / max(peak_small, 1),
            5.5,
            f"peak_small={peak_small} peak_large={peak_large}",
        )
