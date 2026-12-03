"""
工作集打断缓冲（working._Buffer）测试
=====================================
验证打断暂存、O(1) 去重保序与突发规模缩放、各类抑制规则（acting、本步离场、缺席与 given 去重）、
StepFailed / Reset 清理以及玩家选择草稿隔离、携带与重放。
"""

import time
from collections.abc import Mapping
from typing import Any, cast

from immutables import Map

from Script.Kernel import core
from Script.Modules.gameplay_resolution import edits, plan_queue, working
from Script.Modules.tk_ui import player_pick
from tests.fast import kernel_toys
from tests.fast.kernel_toys import KernelTestCase, Toy


def _make_state(clock: int, ends: Mapping[str, int]) -> core.GameState:
    """构造仅含各角色 Idle 行动的极简 GameState"""
    characters = Map(
        {
            who: core.Character(
                core.Action(who, core.idle.name, None, clock, duration)
            )
            for who, duration in ends.items()
        }
    )
    return core.GameState(clock, characters, core.EMPTY_DATA)


class WorkingInterruptBufferTest(KernelTestCase):
    """working.interrupt 暂存、过滤、去重、清理与选择草稿隔离测试"""

    def setUp(self) -> None:
        """初始化记录 apply_effects 的 spy 插件与测试玩具插件"""
        super().setUp()
        self.toy = Toy()
        self.spy = Toy()
        self.applied: list[core.Effects] = []

        @self.spy.input_hook(core.apply_effects)
        def seen(effects: core.Effects) -> tuple[core.Effects]:
            self.applied.append(effects)
            return (effects,)

    def load_world(self, state: core.GameState) -> None:
        """按 spy、working、toy 顺序载入插件并重置到 state"""
        core.load((self.spy.module, working, self.toy.module))
        core.reset_state(state)

    def test_requires_active_buffer_and_plan_queue_has_no_interrupt_api(
        self,
    ) -> None:
        """在步骤/选择/缓冲区之外调用 working.interrupt 报 RuntimeError，plan_queue 无旧打断接口"""
        self.load_world(_make_state(0, {"0": 10, "1": 10}))
        with self.assertRaisesRegex(RuntimeError, "outside a step"):
            working.interrupt(1)
        for removed in (
            "_pending",
            "acting",
            "forget",
            "mark",
            "take_since",
            "forget_on_reset",
            "forget_on_failure",
            "note_actor",
            "drain",
            "interrupt",
        ):
            self.assertFalse(hasattr(plan_queue, removed), removed)
        self.assertFalse(hasattr(working, "leaving"))

    def test_dedup_order_and_suppression_rules(self) -> None:
        """
        验证排入保序去重，并丢弃缺席角色、given 的 RemoveCharacter、暂存离开、
        acting 角色以及 given 中已含有的 Interrupt
        """
        base = _make_state(0, {"0": 10, "1": 10, "2": 10, "3": 10, "4": 10})
        self.load_world(base)
        with working.based_on(base) as buf:
            buf.acting = "1"
            working.remove_character("2")
            working.interrupt(4)
            working.interrupt("3")
            working.interrupt(4)
            working.interrupt(1)
            working.interrupt(2)
            working.interrupt(0)
            working.interrupt(99)
            working.interrupt("3")
            self.assertEqual(
                working.pending_interrupts(),
                ("4", "3", "1", "2", "0", "99"),
            )
            given: core.Effects = (
                core.RemoveCharacter("3"),
                core.Interrupt("4"),
            )
            effects = buf.effects(given)
        self.assertEqual(
            [e for e in effects if isinstance(e, core.Interrupt)],
            [core.Interrupt("4"), core.Interrupt("0")],
        )
        self.assertEqual(working.pending_interrupts(), ())

    def test_acting_suppresses_self_interrupt_in_start_action_step(
        self,
    ) -> None:
        """开始新行动的角色在同一步排给自己的打断被抑制，且不影响同一步其他角色的打断"""

        @self.toy.action("StartSelf")
        def start_self(act: core.Action) -> core.Effects:
            working.interrupt(act.who)
            working.interrupt("1")
            return ()

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(start_self, who, 5))

        self.load_world(_make_state(0, {"0": 0, "1": 50}))
        core.step()
        self.assertEqual(
            [e.who for e in self.applied[-1] if isinstance(e, core.Interrupt)],
            ["1"],
        )
        self.assertIs(
            core.state().characters["0"].action.status,
            core.ActionStatus.IN_PROGRESS,
        )
        self.assertIs(
            core.state().characters["1"].action.status,
            core.ActionStatus.INTERRUPTED,
        )

    def test_step_failed_and_reset_clear_interrupts_and_acting(self) -> None:
        """StepFailed 清空打断与 acting 后，后续正常步骤可正常打断前一步失败的角色；Reset 同步清空"""
        fail_first = [True]

        @self.toy.action("Actor")
        def actor(act: core.Action) -> core.Effects:
            if fail_first[0]:
                working.interrupt("1")
                raise ValueError("boom")
            working.interrupt("0")
            return ()

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(actor, who, 10))

        self.load_world(_make_state(0, {"0": 0, "1": 100}))
        with self.assertRaises(ValueError):
            core.step()
        self.assertEqual(working.pending_interrupts(), ())
        self.assertIsNone(working._step.acting)

        fail_first[0] = False
        self.applied.clear()
        core.reset_state(_make_state(0, {"0": 100, "1": 0}))
        core.step()
        self.assertEqual(
            [e.who for e in self.applied[-1] if isinstance(e, core.Interrupt)],
            ["0"],
        )

        with working.based_on(core.state()):
            working.interrupt("0")
            self.assertEqual(working.pending_interrupts(), ("0",))
        working._step.interrupt("1")
        working._step.acting = "0"
        core.reset_state(_make_state(0, {"0": 10, "1": 10}))
        self.assertEqual(working.pending_interrupts(), ())
        self.assertIsNone(working._step.acting)

    def test_pick_buffer_isolation_carry_and_replay(self) -> None:
        """玩家选择缓冲区与步骤缓冲区完全隔离，重复打断去重携带并在行动开始时重放生效"""
        self.load_world(_make_state(0, {"0": 0, "1": 50, "2": 50}))
        working._step.interrupt("2")
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("pick_test"),
        ):
            self.assertEqual(working.pending_interrupts(), ())
            working.interrupt(1)
            working.interrupt("1")
            working.interrupt(2)
            self.assertEqual(working.pending_interrupts(), ("1", "2"))
        self.assertEqual(working.pending_interrupts(), ("2",))
        act = chosen.exception.action
        self.assertEqual(act.action_id, edits.EDIT)
        data = cast(Mapping[str, Any], act.action_data)
        self.assertEqual(data["interrupts"], ("1", "2"))

        core.reset_state(_make_state(0, {"0": 0, "1": 50, "2": 50}))
        with working.based_on(core.state()) as buf:
            working.replay(data["effects"], data["interrupts"])
            effects = buf.effects()
        self.assertEqual(
            effects,
            (core.Interrupt("1"), core.Interrupt("2")),
        )

    def test_burst_interrupt_dedup_scales_linearly(self) -> None:
        """单步突发大批量打断与既有 Interrupt 去重呈线性阶，避免 O(N^2) 退化"""
        small = _make_state(0, {str(i): 100 for i in range(60)})
        large = _make_state(0, {str(i): 100 for i in range(600)})

        def measure(state: core.GameState, n_chars: int, rounds: int) -> float:
            given = tuple(core.Interrupt(str(i)) for i in range(0, n_chars, 2))
            t0 = time.process_time()
            for _ in range(rounds):
                with working.based_on(state) as buf:
                    for cid in range(n_chars):
                        working.interrupt(cid)
                        working.interrupt(cid)
                    out = buf.effects(given)
                self.assertEqual(len(out), n_chars)
            return time.process_time() - t0

        t_small = measure(small, 60, 20)
        t_large = measure(large, 600, 20)
        self.assertLess(
            t_large / max(t_small, 1e-6),
            35.0,
            f"interrupt burst scaled superlinearly: t_60={t_small:.6f}s, t_600={t_large:.6f}s",
        )


class WorkingPickAbortTest(KernelTestCase):
    """选择缓冲区被 Reset 丢弃后 finish_pick 安全返回空"""

    def test_reset_drops_pick_interrupts_without_leaking(self) -> None:
        """Reset 清理打开的 pick 缓冲区后，finish_pick 返回空元组且步骤缓冲区保持干净"""
        core.load((working,))
        core.reset_state(kernel_toys.game(0, {"0": 10, "1": 10}))
        buf = working.open_pick()
        working.interrupt(1)
        self.assertEqual(working.pending_interrupts(), ("1",))
        core.reset_state(kernel_toys.game(0, {"0": 10, "1": 10}))
        self.assertEqual(working.finish_pick(buf), ((), ()))
        self.assertEqual(working.pending_interrupts(), ())
