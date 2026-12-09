"""
互动占位子模块（plugins.interaction_target）快速测试
==================================================
覆盖两步式占位不变量（engage_hold 仅记录占位并发出 Interrupt）、hold_action_for 与
BuildHoldAction 洋葱定制钩子、发起者正常结束或提前打断即时释放、多发起者（1 对多与多对 1）
占位守卫、发起者移除与无收尾行动清理，以及 Rust 与纯 Python 双后端等价性。
"""

from __future__ import annotations

from contextlib import nullcontext
from unittest import mock

from Script.Kernel import core
from plugins import character_location, interaction_target
from plugins.interaction_target import _ops as ops_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.fast.test_plugin_interaction_target import (
    assert_indices_match_truth,
)

LOC_KEY = character_location.LOCATION_KEY


class InteractionTargetHoldsTest(KernelTestCase):
    """验证内聚于 interaction_target 的多发起者互动占位与即时释放契约。"""

    def test_partner_hold_two_step_early_interrupt_and_custom_build_hook(
        self,
    ) -> None:
        """验证两步式互动占位、提前打断发起者即时释放与 BuildHoldAction 扩展。"""
        toy = Toy()
        b_picks: list[tuple[int, str]] = []
        interrupt_a_fired = [False]

        @toy.action("InteractWithB")
        def interact(act: core.Action) -> core.Effects:
            return (
                interaction_target.set_target(act.who, "b"),
                *interaction_target.engage_hold(act.who, "b"),
            )

        @core.action_end(interact)
        def interact_end(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("CustomWait")
        def custom_wait(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("NormalB")
        def normal_b(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("FreeA")
        def free_a(_act: core.Action) -> core.Effects:
            return ()

        @toy.event(
            "InterruptA",
            lambda st: (
                "a" if st.clock >= 3 and not interrupt_a_fired[0] else None
            ),
        )
        def interrupt_a(who: str) -> core.Effects:
            interrupt_a_fired[0] = True
            return (core.Interrupt(who),)

        @toy.input_hook(core.pick_next_action)
        def gatekeeper(who: str) -> core.Intercept[core.Action]:
            st = core.state()
            held = interaction_target.hold_action_for(st, who)
            if held is not None:
                if who == "b":
                    b_picks.append((st.clock, held.action_id))
                return core.Intercept(held)
            if who == "a":
                if st.clock == 0:
                    return core.Intercept(core.new_action(interact, who, 10))
                return core.Intercept(core.new_action(free_a, who, 10))
            if who == "b":
                b_picks.append((st.clock, normal_b.name))
                return core.Intercept(core.new_action(normal_b, who, 10))
            return core.Intercept(core.new_action(core.idle, who, 10))

        init = game(
            0,
            {"a": 0, "b": 20, "clk": 3},
            {
                "a": {LOC_KEY: "room"},
                "b": {LOC_KEY: "room"},
                "clk": {LOC_KEY: "room"},
            },
        )
        core.load((character_location, interaction_target, toy.module))
        core.reset_state(init)

        core.step()
        s_after_engage = core.state()
        assert_indices_match_truth(self, s_after_engage)
        self.assertTrue(interaction_target.is_held(s_after_engage, "b"))
        self.assertEqual(
            interaction_target.holders_of(s_after_engage, "b"), ("a",)
        )
        self.assertIs(
            s_after_engage.characters["b"].action.status,
            core.ActionStatus.INTERRUPTED,
        )
        self.assertEqual(
            s_after_engage.characters["b"].action.action_id, "kernel.Idle"
        )

        core.step()
        s_holding = core.state()
        self.assertEqual(
            s_holding.characters["b"].action.action_id,
            interaction_target.HOLD_ACTION_ID,
        )
        self.assertEqual(s_holding.characters["b"].action.duration, 10)
        self.assertEqual(b_picks, [(0, interaction_target.HOLD_ACTION_ID)])

        for _ in range(8):
            core.step()
            if core.state().characters["b"].action.action_id == normal_b.name:
                break
        s_released = core.state()
        self.assertEqual(s_released.clock, 3)
        self.assertFalse(interaction_target.is_held(s_released, "b"))
        self.assertEqual(
            s_released.characters["b"].action.action_id, normal_b.name
        )
        self.assertEqual(
            b_picks,
            [(0, interaction_target.HOLD_ACTION_ID), (3, normal_b.name)],
        )

        override = Toy()

        @override.input_hook(interaction_target.build_hold_action)
        def swap_hold(
            st: core.GameState, who: str, holders: tuple[str, ...]
        ) -> core.Intercept[core.Action]:
            return core.Intercept(
                core.Action(who, custom_wait.name, holders, st.clock, 7)
            )

        core.load(
            (
                character_location,
                interaction_target,
                toy.module,
                override.module,
            )
        )
        core.reset_state(s_after_engage)
        custom_act = interaction_target.hold_action_for(core.state(), "b")
        self.assertIsNotNone(custom_act)
        assert custom_act is not None
        self.assertEqual(custom_act.action_id, custom_wait.name)
        self.assertEqual(custom_act.action_data, ("a",))
        self.assertEqual(custom_act.duration, 7)

    def _run_multi_holder_scenario(self) -> None:
        toy = Toy()
        started: set[str] = set()

        @toy.action("HoldShort")
        def hold_short(act: core.Action) -> core.Effects:
            return interaction_target.engage_hold(act.who, "b")

        @core.action_end(hold_short)
        def hold_short_end(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("HoldLong")
        def hold_long(act: core.Action) -> core.Effects:
            return (
                *interaction_target.engage_hold(act.who, "b"),
                *interaction_target.engage_hold(act.who, "c"),
            )

        @core.action_end(hold_long)
        def hold_long_end(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("Free")
        def free(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            st = core.state()
            held = interaction_target.hold_action_for(st, who)
            if held is not None:
                return core.Intercept(held)
            if who == "a1" and "a1" not in started:
                started.add("a1")
                return core.Intercept(core.new_action(hold_short, who, 5))
            if who == "a2" and "a2" not in started:
                started.add("a2")
                return core.Intercept(core.new_action(hold_long, who, 12))
            return core.Intercept(core.new_action(free, who, 20))

        init = game(
            0,
            {"a1": 0, "a2": 0, "b": 30, "c": 30},
            {
                "a1": {LOC_KEY: "room"},
                "a2": {LOC_KEY: "room"},
                "b": {LOC_KEY: "room"},
                "c": {LOC_KEY: "room"},
            },
        )
        core.load((character_location, interaction_target, toy.module))
        core.reset_state(init)

        for _ in range(4):
            core.step()
        s_both = core.state()
        assert_indices_match_truth(self, s_both)
        self.assertEqual(
            interaction_target.holders_of(s_both, "b"), ("a1", "a2")
        )
        self.assertEqual(
            interaction_target.holding_of(s_both, "a2"), ("b", "c")
        )
        self.assertEqual(
            s_both.characters["b"].action.action_id,
            interaction_target.HOLD_ACTION_ID,
        )

        while core.state().clock < 5:
            core.step()
        core.step()
        s_after_a1 = core.state()
        assert_indices_match_truth(self, s_after_a1)
        self.assertEqual(
            interaction_target.holders_of(s_after_a1, "b"), ("a2",)
        )
        self.assertTrue(interaction_target.is_held(s_after_a1, "b"))
        self.assertIs(
            s_after_a1.characters["b"].action.status,
            core.ActionStatus.IN_PROGRESS,
        )

        core.step()
        while core.state().clock < 12:
            core.step()
        core.step()
        s_after_a2 = core.state()
        assert_indices_match_truth(self, s_after_a2)
        self.assertFalse(interaction_target.is_held(s_after_a2, "b"))
        self.assertFalse(interaction_target.is_held(s_after_a2, "c"))
        self.assertIsNone(interaction_target.hold_action_for(s_after_a2, "b"))
        self.assertIsNone(interaction_target.hold_action_for(s_after_a2, "c"))
        for _ in range(3):
            core.step()
        s_freed = core.state()
        self.assertEqual(s_freed.characters["b"].action.action_id, free.name)
        self.assertEqual(s_freed.characters["c"].action.action_id, free.name)

    def test_multi_holder_dual_backend_parity(self) -> None:
        """验证多发起者占位：A1 结束时 B 保持受占且不打断，A2 结束时 B 与 C 立即释放。"""
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(ops_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                self._run_multi_holder_scenario()

    def test_initiator_removal_explicit_release_and_end_removing_target(
        self,
    ) -> None:
        """验证发起者移除自动释放、显式 release_hold 与收尾移除目标时不报错。"""
        rem_toy = Toy()
        removed_once = [False]

        @rem_toy.action("HoldNoEnd")
        def hold_no_end(act: core.Action) -> core.Effects:
            return interaction_target.engage_hold(act.who, "b")

        @rem_toy.event(
            "RemoveInitiator",
            lambda st: ("a" if st.clock >= 2 and not removed_once[0] else None),
        )
        def do_remove(who: str) -> core.Effects:
            removed_once[0] = True
            return (core.RemoveCharacter(who),)

        @rem_toy.input_hook(core.pick_next_action)
        def pick_rem(who: str) -> core.Intercept[core.Action]:
            st = core.state()
            held = interaction_target.hold_action_for(st, who)
            if held is not None:
                return core.Intercept(held)
            if who == "a":
                return core.Intercept(core.new_action(hold_no_end, who, 10))
            return core.Intercept(core.new_action(core.idle, who, 10))

        rem_init = game(
            0,
            {"a": 0, "b": 20, "tick": 2},
            {
                "a": {LOC_KEY: "room"},
                "b": {LOC_KEY: "room"},
                "tick": {LOC_KEY: "room"},
            },
        )
        core.load((character_location, interaction_target, rem_toy.module))
        core.reset_state(rem_init)
        core.step()
        core.step()
        self.assertTrue(interaction_target.is_held(core.state(), "b"))
        core.step()
        core.step()
        core.step()
        s_rem = core.state()
        self.assertNotIn("a", s_rem.characters)
        self.assertFalse(interaction_target.is_held(s_rem, "b"))
        self.assertIs(
            s_rem.characters["b"].action.status, core.ActionStatus.INTERRUPTED
        )
        self.assertEqual(core._context.triggers._always, set())

        end_toy = Toy()

        @end_toy.action("VanishTarget")
        def vanish(act: core.Action) -> core.Effects:
            return interaction_target.engage_hold(act.who, "b")

        @core.action_end(vanish)
        def vanish_end(_act: core.Action) -> core.Effects:
            return (core.RemoveCharacter("b"),)

        @end_toy.input_hook(core.pick_next_action)
        def pick_end(who: str) -> core.Intercept[core.Action]:
            st = core.state()
            held = interaction_target.hold_action_for(st, who)
            if held is not None:
                return core.Intercept(held)
            if who == "a":
                return core.Intercept(core.new_action(vanish, who, 2))
            return core.Intercept(core.new_action(core.idle, who, 10))

        core.load((character_location, interaction_target, end_toy.module))
        core.reset_state(
            game(
                0,
                {"a": 0, "b": 10},
                {"a": {LOC_KEY: "room"}, "b": {LOC_KEY: "room"}},
            )
        )
        core.step()
        s_engaged = core.state()
        rel_eff = interaction_target.release_hold(s_engaged, "a", "b")
        s_rel = core.preview(s_engaged, rel_eff)
        self.assertFalse(interaction_target.is_held(s_rel, "b"))
        self.assertEqual(interaction_target.release_hold(s_rel, "a", "b"), ())

        core.step()
        core.step()
        core.step()
        self.assertNotIn("b", core.state().characters)
        self.assertEqual(interaction_target.holding_of(core.state(), "a"), ())
