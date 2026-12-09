"""
纯内核 ActionStatus、幂等 Interrupt、调度分类与已收尾行动保留测试
=================================================================
验证 K2 行动生命周期模型：
- ActionStatus 与 Action 不变量校验拒绝全部非法组合，end_time/elapsed 派生正确；
- Interrupt(who) 非破坏且严格幂等，保留原 duration；
- _end_one 向 end_action 与后续 PickNextAction 暴露 FINISHED 或 INTERRUPTED(at=t) 记录；
- AddCharacter 产出已收尾 0 分钟 Idle；TargetLeft 与 drifted 遵循 status 与 end_time。
"""

import datetime
from typing import Any
from unittest import mock

from immutables import Map

from Script.Core import constant
from Script.Design import character_behavior, game_time
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import actions, edits, time_hooks
from plugins import working_buffer as working
from tests import kernel_data, world
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, flag, game

ST = core.ActionStatus


def _noop(act: core.Action) -> core.Effects:
    return ()


def _summary(act: core.Action) -> tuple[Any, ...]:
    return (
        act.who,
        act.action_id,
        act.duration,
        act.status,
        act.interrupted_at,
        act.end_settled,
    )


class ActionValidationTest(KernelTestCase):
    """ActionStatus 枚举值、派生属性与非法状态拒绝"""

    def test_status_values_and_derived_properties(self) -> None:
        """三种状态的枚举值与 end_time、elapsed 派生属性准确"""
        self.assertEqual(
            (ST.IN_PROGRESS.value, ST.FINISHED.value, ST.INTERRUPTED.value),
            ("in_progress", "finished", "interrupted"),
        )
        running = core.Action("a", core.idle.name, None, 10, 15)
        finished = core.Action(
            "a", core.idle.name, None, 10, 15, ST.FINISHED, None, True
        )
        interrupted = core.Action(
            "a", core.idle.name, None, 10, 15, ST.INTERRUPTED, 14, False
        )
        at_start = core.Action(
            "a", core.idle.name, None, 10, 5, ST.INTERRUPTED, 10
        )
        self.assertEqual(
            (
                (running.end_time, running.elapsed),
                (finished.end_time, finished.elapsed),
                (
                    interrupted.end_time,
                    interrupted.elapsed,
                    interrupted.duration,
                ),
                (at_start.end_time, at_start.elapsed),
            ),
            ((25, 15), (25, 15), (14, 4, 15), (10, 0)),
        )

    def test_illegal_action_states_are_rejected(self) -> None:
        """非法类型、负时长与状态/打断时刻/收尾标记矛盾在构造时立即拒绝"""
        bad_types: list[tuple[str, dict[str, Any]]] = [
            ("bool start", {"start": True, "duration": 5}),
            ("float duration", {"start": 0, "duration": 1.5}),
            ("bool duration", {"start": 0, "duration": False}),
            ("str status", {"start": 0, "duration": 5, "status": "finished"}),
            (
                "int end_settled",
                {
                    "start": 0,
                    "duration": 5,
                    "status": ST.FINISHED,
                    "end_settled": 1,
                },
            ),
            (
                "interrupted None at",
                {"start": 10, "duration": 5, "status": ST.INTERRUPTED},
            ),
            (
                "interrupted bool at",
                {
                    "start": 0,
                    "duration": 5,
                    "status": ST.INTERRUPTED,
                    "interrupted_at": True,
                },
            ),
        ]
        for label, kwargs in bad_types:
            with self.subTest(label), self.assertRaises(TypeError):
                core.Action("a", core.idle.name, None, **kwargs)

        bad_values: list[tuple[str, dict[str, Any]]] = [
            ("negative duration", {"start": 0, "duration": -1}),
            (
                "in_progress with interrupted_at",
                {
                    "start": 10,
                    "duration": 5,
                    "status": ST.IN_PROGRESS,
                    "interrupted_at": 12,
                },
            ),
            (
                "in_progress with end_settled",
                {
                    "start": 10,
                    "duration": 5,
                    "status": ST.IN_PROGRESS,
                    "end_settled": True,
                },
            ),
            (
                "finished with interrupted_at",
                {
                    "start": 10,
                    "duration": 5,
                    "status": ST.FINISHED,
                    "interrupted_at": 12,
                },
            ),
            (
                "interrupted before start",
                {
                    "start": 10,
                    "duration": 5,
                    "status": ST.INTERRUPTED,
                    "interrupted_at": 9,
                },
            ),
            (
                "interrupted at natural end",
                {
                    "start": 10,
                    "duration": 5,
                    "status": ST.INTERRUPTED,
                    "interrupted_at": 15,
                },
            ),
            (
                "interrupted past natural end",
                {
                    "start": 10,
                    "duration": 5,
                    "status": ST.INTERRUPTED,
                    "interrupted_at": 16,
                },
            ),
            (
                "zero duration interrupted",
                {
                    "start": 10,
                    "duration": 0,
                    "status": ST.INTERRUPTED,
                    "interrupted_at": 10,
                },
            ),
        ]
        for label, kwargs in bad_values:
            with self.subTest(label), self.assertRaises(ValueError):
                core.Action("a", core.idle.name, None, **kwargs)

    def test_reset_and_start_action_reject_corrupted_or_non_running(
        self,
    ) -> None:
        """reset_state 拒绝损坏 Action，start_action 拒绝非 IN_PROGRESS 行动"""
        corrupted = core.Action("a", core.idle.name, None, 10, 5)
        try:
            object.__setattr__(corrupted, "end_settled", True)
        except AttributeError:
            self.start(game(10, {"a": 15}), Toy())
        else:
            bad_state = core.GameState(
                10, Map({"a": core.Character(corrupted)})
            )
            self.start(game(10, {"a": 15}), Toy())
            with self.assertRaisesRegex(RuntimeError, "invalid"):
                core.reset_state(bad_state)

        toy = Toy()
        work = toy.action("Work")(_noop)

        @toy.input_hook(core.pick_next_action)
        def pick_finished(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(
                core.Action(who, work.name, None, 10, 5, ST.FINISHED)
            )

        self.start(game(10, {"a": 10}), toy)
        with self.assertRaisesRegex(RuntimeError, "cannot start"):
            core.step()


class IdempotentInterruptAndEndLifecycleTest(KernelTestCase):
    """幂等 Interrupt、_end_one 持久记录、PickNextAction 观察与调度器分类"""

    def test_interrupt_is_strictly_idempotent_and_preserves_duration(
        self,
    ) -> None:
        """同轮与跨时刻重复打断，以及对已结束/零时长/未开始行动打断均幂等无副作用"""
        toy = Toy()
        work = toy.action("Work")(_noop)
        running = core.Action("a", work.name, {"k": 1}, 10, 20)
        base = core.GameState(14, Map({"a": core.Character(running)}))

        once = core.preview(base, (core.Interrupt("a"),))
        twice = core.preview(base, (core.Interrupt("a"), core.Interrupt("a")))
        self.assertEqual(once, twice)
        act = once.characters["a"].action
        self.assertEqual(
            (_summary(act), act.end_time, act.elapsed),
            (("a", work.name, 20, ST.INTERRUPTED, 14, False), 14, 4),
        )

        later = core.GameState(18, once.characters)
        self.assertIs(core.preview(later, (core.Interrupt("a"),)), later)

        noop_cases = [
            ("at natural end", 30, core.Action("a", work.name, None, 10, 20)),
            ("past natural end", 35, core.Action("a", work.name, None, 10, 20)),
            ("zero duration", 10, core.Action("a", work.name, None, 10, 0)),
            ("before start", 9, core.Action("a", work.name, None, 10, 20)),
            (
                "already finished",
                12,
                core.Action(
                    "a", work.name, None, 10, 20, ST.FINISHED, None, True
                ),
            ),
        ]
        for label, clock, initial in noop_cases:
            with self.subTest(label):
                st = core.GameState(clock, Map({"a": core.Character(initial)}))
                self.assertIs(core.preview(st, (core.Interrupt("a"),)), st)

    def test_end_action_and_pick_observe_finished_vs_interrupted(self) -> None:
        """正常结束与打断结束时，end_action 与 PickNextAction 观察到保留原 duration 的记录"""
        toy = Toy()
        seen_end: list[core.Action] = []
        seen_pick: list[core.Action] = []
        work = toy.action("Work")(_noop)
        rest = toy.action("Rest")(_noop)

        def on_end(act: core.Action) -> core.Effects:
            seen_end.append(act)
            return ()

        core.action_end(work)(toy.own(on_end))

        @toy.event("Cut", flag("cut"))
        def cut(who: str) -> core.Effects:
            return (
                core.StateChange(who, "cut", True, False),
                core.Interrupt(who),
                core.Interrupt(who),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            seen_pick.append(core.state().characters[who].action)
            return core.Intercept(core.new_action(rest, who, 50))

        chars = Map(
            {
                "a": core.Character(
                    core.Action("a", work.name, {"tag": "norm"}, 10, 5)
                ),
                "b": core.Character(
                    core.Action("b", work.name, {"tag": "cut"}, 10, 20),
                    core.frozen_data({"cut": True}),
                ),
            }
        )
        self.start(core.GameState(12, chars), toy)
        for _ in range(6):
            core.step()

        self.assertEqual(
            [_summary(a) for a in seen_end],
            [
                ("b", work.name, 20, ST.INTERRUPTED, 12, False),
                ("a", work.name, 5, ST.FINISHED, None, False),
            ],
        )
        self.assertEqual(
            [_summary(a) for a in seen_pick],
            [
                ("b", work.name, 20, ST.INTERRUPTED, 12, True),
                ("a", work.name, 5, ST.FINISHED, None, True),
            ],
        )

    def test_add_character_and_no_end_interrupt_scheduler_transitions(
        self,
    ) -> None:
        """AddCharacter 创建已收尾 0 分钟 Idle 并立即就绪，无结束函数行动被打断后直达选行动"""
        toy = Toy()
        picked: list[tuple[str, core.Action]] = []
        hold = toy.action("Hold")(_noop)

        @toy.event("Spawn", flag("spawn"))
        def spawn(who: str) -> core.Effects:
            return (
                core.StateChange(who, "spawn", True, False),
                core.AddCharacter("new"),
                core.Interrupt(who),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.state().characters[who].action))
            return core.Intercept(core.new_action(hold, who, 40))

        self.start(game(10, {"a": 25}, {"a": {"spawn": True}}), toy)
        core.step()
        added = core.state().characters["new"].action
        self.assertEqual(
            (_summary(added), added.start),
            (("new", core.idle.name, 0, ST.FINISHED, None, True), 10),
        )
        core.step()
        core.step()
        self.assertEqual([w for w, _ in picked], ["a", "new"])
        self.assertEqual(
            _summary(picked[0][1]),
            ("a", core.idle.name, 15, ST.INTERRUPTED, 10, False),
        )
        self.assertEqual(picked[1][1], added)

    def test_no_end_natural_expiry_vs_interrupted(self) -> None:
        """无结束函数行动自然到期（含 0 分钟）在事件与 PickNextAction 均见 FINISHED，被打断仍保持 INTERRUPTED"""
        toy = Toy()
        seen_pick: list[core.Action] = []
        seen_event: list[core.Action] = []
        work = toy.action("Work")(_noop)
        rest = toy.action("Rest")(_noop)

        @toy.action("Quick")
        def quick(act: core.Action) -> core.Effects:
            return (core.StateChange(act.who, "ping", None, True),)

        @toy.event("Cut", flag("cut"))
        def cut(who: str) -> core.Effects:
            return (
                core.StateChange(who, "cut", True, False),
                core.Interrupt(who),
            )

        @toy.event("Ping", flag("ping"))
        def ping(who: str) -> core.Effects:
            seen_event.append(core.state().characters[who].action)
            return (core.StateChange(who, "ping", True, None),)

        picks_a = iter((quick, rest))

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            seen_pick.append(core.state().characters[who].action)
            kind = next(picks_a, rest) if who == "a" else rest
            dur = 0 if kind is quick else 50
            return core.Intercept(core.new_action(kind, who, dur))

        chars = Map(
            {
                "a": core.Character(core.Action("a", work.name, None, 10, 5)),
                "b": core.Character(
                    core.Action("b", work.name, None, 10, 20),
                    core.frozen_data({"cut": True}),
                ),
            }
        )
        self.start(core.GameState(12, chars), toy)
        for _ in range(6):
            core.step()
        self.assertEqual(
            [_summary(a) for a in seen_pick],
            [
                ("b", work.name, 20, ST.INTERRUPTED, 12, False),
                ("a", work.name, 5, ST.FINISHED, None, True),
                ("a", quick.name, 0, ST.FINISHED, None, True),
            ],
        )
        self.assertEqual(
            [_summary(a) for a in seen_event],
            [("a", quick.name, 0, ST.FINISHED, None, True)],
        )

    def test_edit_no_end_reports_finished_in_next_pick(self) -> None:
        """0 分钟无结束函数的 gameplay_resolution.Edit 完成后，下一次 PickNextAction 见 FINISHED 与 end_settled=True"""
        toy = Toy()
        seen_pick: list[core.Action] = []
        sent = [False]

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            seen_pick.append(core.state().characters[who].action)
            if not sent[0]:
                sent[0] = True
                return core.Intercept(edits.edit_action("panel_probe"))
            return core.Intercept(core.new_action(core.idle, who, 10))

        core.load((working, edits, toy.module))
        core.reset_state(game(10, {"0": 10}))
        core.step()
        core.step()
        self.assertEqual(core.state().clock, 10)
        self.assertEqual(
            _summary(seen_pick[1]),
            ("0", edits.EDIT, 0, ST.FINISHED, None, True),
        )


class GameplayResolutionCallerTest(FastTestCase):
    """验证 gameplay_resolution 的 TargetLeft 与 drifted 与 K2 状态语义一致"""

    def test_target_left_and_drifted_respect_interrupted_and_settled(
        self,
    ) -> None:
        """TargetLeft 触发打断后不再重触发（无 EventStillTrue），drifted 跳过被打断行动"""
        start = datetime.datetime(2026, 5, 4, 10, 0)
        world.set_clock(start)
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        core.load(load_order.LOAD_ORDER)
        core.reset_state(kernel_data.reprojected(core.state()))
        clock = game_time.minutes(start)
        act_npc = core.Action(
            "1",
            actions.behave.name,
            {"behavior_id": constant.Behavior.WAIT, "minutes": 30},
            clock,
            30,
        )
        act_player = core.Action("0", core.idle.name, None, clock, 30)
        base = core.state()
        chars = Map(
            {
                "0": core.Character(act_player, base.characters["0"].data),
                "1": core.Character(act_npc, base.characters["1"].data),
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(clock, chars, base.data),
                {
                    time_hooks.TICKED: clock,
                    time_hooks.SETTLED_DAY: game_time.day(clock),
                },
            )
        )
        start_at = game_time.at(clock)
        kernel_data.put(
            activity.set_behavior,
            1,
            behavior_id=constant.Behavior.WAIT,
            duration=30,
            start_time=start_at,
        )
        self.assertEqual(actions.drifted(), [])

        with mock.patch.object(
            character_behavior, "target_left", lambda cid, g: cid == 1
        ):
            core.step()
            interrupted = core.state().characters["1"].action
            self.assertEqual(
                _summary(interrupted),
                ("1", actions.behave.name, 30, ST.INTERRUPTED, clock, False),
            )
            self.assertIsNone(actions._target_left_for(core.state(), "1"))
            kernel_data.put(
                activity.set_behavior,
                1,
                behavior_id=constant.Behavior.SHARE_BLANKLY,
                duration=1,
                start_time=start_at,
            )
            self.assertEqual(actions.drifted(), [])
