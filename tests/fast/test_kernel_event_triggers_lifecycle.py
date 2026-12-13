# -*- coding: UTF-8 -*-
"""
内核事件触发器生命周期、规则联动与完备性测试
============================================
验证角色增删（含事件自删主角）、纯规则零重建与绕过规则自动回退、StateBatch/preview 规则、
换态与异常回滚、触发输入钩子抑制恢复、全局多命中以及零状态读取闭包兜底。
"""

import dataclasses
from collections.abc import Mapping
from unittest import mock

from immutables import Map

from Script.Kernel import core, triggers
from tests.fast.kernel_toys import KernelTestCase, Toy, flag, game


class TriggerLifecycleAndSoundnessTest(KernelTestCase):
    """角色增删、增量更新、换态回滚、全局多命中与纯闭包兜底"""

    def test_add_and_remove_character_lifecycle_and_self_removal(self) -> None:
        """入岛立即创建并触发主角检查，离岛清理全部订阅且允许事件移除自身主角"""
        toy = Toy()
        fired: list[tuple[str, str]] = []
        roster_hits: list[int] = []

        def on_ready(view: core.ReadOnlyWorldView, who: str) -> str | None:
            return who if view.get_table(who, "boom") else None

        def on_count(view: core.ReadOnlyWorldView) -> int | None:
            n = len(view.character_keys())
            return n if n >= 2 and not view.get_table(None, "saw") else None

        @core.event(toy.name("Boom"), on_ready, scope="per-protagonist")
        @toy.own
        def boom(who: str) -> core.Effects:
            fired.append(("boom", who))
            return (core.RemoveCharacter(who),)

        @toy.event("Count", on_count)
        def count(n: int) -> core.Effects:
            roster_hits.append(n)
            return (core.StateChange(None, "saw", None, True),)

        @toy.action("Spawn")
        def spawn(act: core.Action) -> core.Effects:
            return (core.AddCharacter("guest", Map({"boom": True})),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(spawn, who, 20))

        self.start(game(0, {"a": 0}), toy)
        core.step()
        core.step()
        self.assertEqual(fired, [("boom", "guest")])
        self.assertNotIn("guest", core.state().characters)
        tracker = core._context.triggers
        self.assertFalse(
            any(cid[1] == "guest" for cid in tracker._deps),
            tracker._deps,
        )
        self.assertFalse(
            any(
                cid[1] == "guest"
                for bucket in tracker._subs.values()
                for cid in bucket
            ),
            tracker._subs,
        )
        self.assertEqual(roster_hits, [])

    def test_incremental_writes_reset_rollback_and_global_multi_hit(
        self,
    ) -> None:
        """增量直写零重建、换态回滚与全局事件连续多命中均保持完备"""
        toy = Toy()
        fired: list[str] = []
        score_key = toy.name("score")

        @core.event(
            toy.name("High"),
            lambda v, who: who if v.get_table(who, score_key) == 5 else None,
            scope="per-protagonist",
        )
        @toy.own
        def on_high(who: str) -> core.Effects:
            fired.append(f"high:{who}")
            core.world().set_table(who, score_key, 0)
            return ()

        @toy.event("Multi", flag("m"))
        def on_multi(who: str) -> core.Effects:
            fired.append(f"m:{who}")
            return (core.StateChange(who, "m", True, False),)

        @toy.action("Bump")
        def bump(act: core.Action) -> core.Effects:
            core.world().set_table(act.who, score_key, 5)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(bump, who, 50))

        self.start(
            game(0, {"a": 0, "b": 2}, {"a": {"m": True}, "b": {"m": True}}),
            toy,
        )
        core.step()
        core.step()
        self.assertEqual(fired, ["m:a", "m:b"])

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
            self.assertEqual(rebuilds, 0)
            self.assertEqual(fired[-1], "high:a")
            core.step()
            core.step()
            core.step()
            self.assertEqual(rebuilds, 0)
            self.assertEqual(fired[-1], "high:b")

        core.reset_state(game(0, {"a": 10}, {"a": {"m": True}}))
        fired.clear()
        core.step()
        self.assertEqual(fired, ["m:a"])

    def test_step_rollback_and_trigger_hook(self) -> None:
        """异常回滚与触发输入钩子抑制恢复均零漏检且零多余重建"""
        toy = Toy()
        blocker = Toy()
        fired: list[str] = []
        fail_once = [True]
        combo_key = toy.name("combo")

        @core.event(
            toy.name("Combo"),
            lambda v, who: (
                who
                if v.get_table(who, combo_key) == 1
                and v.get_table(None, "gflag")
                else None
            ),
            scope="per-protagonist",
        )
        @toy.own
        def on_combo(who: str) -> core.Effects:
            if fail_once[0]:
                fail_once[0] = False
                raise RuntimeError("boom")
            fired.append(who)
            core.world().set_table(who, combo_key, 0)
            return (core.StateChange(None, "gflag", True, False),)

        @blocker.input_hook(core.trigger(on_combo))
        def mute(*_args: object) -> core.Intercept[None]:
            return core.Intercept(None)

        @toy.action("Trigger")
        def trigger_act(act: core.Action) -> core.Effects:
            core.world().set_table(None, "gflag", True)
            core.world().set_table(act.who, combo_key, 1)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(trigger_act, who, 20))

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
            self.assertEqual(rebuilds, 1)
            with self.assertRaisesRegex(RuntimeError, "boom"):
                core.step()
        core.load((toy.module, blocker.module))
        core.step()
        self.assertEqual(fired, [])
        core.load((toy.module,))
        core.step()
        self.assertEqual(fired, ["a"])

    def test_untracked_closure_global_event_still_cycles_and_gamestate_pure(
        self,
    ) -> None:
        """零状态读取的纯闭包全局事件保持完备并可触发 EventCycle，且 GameState 不含追踪字段"""
        self.assertEqual(
            tuple(f.name for f in dataclasses.fields(core.GameState)),
            ("clock", "characters", "data", "index"),
        )
        toy = Toy()
        flip = {"a": True}

        @toy.event("CycleA", lambda g: True if flip["a"] else None)
        def cycle_a(_due: bool) -> core.Effects:
            flip["a"] = False
            return ()

        @toy.event("CycleB", lambda g: None if flip["a"] else True)
        def cycle_b(_due: bool) -> core.Effects:
            flip["a"] = True
            return ()

        self.start(game(0, {"a": 10}), toy)
        with self.assertRaises(core.EventCycle):
            for _ in range(core.CYCLE_LIMIT + 5):
                core.step()
