"""
TargetLeft 触发器时钟订阅隔离与语义回归测试
==========================================
验证 TargetLeft 触发器不会让未受影响的在编干员订阅全局时钟槽，
同时保持目标离场打断、同房间不打断、自然到期不打断与等待时钟结算的精确语义。
"""

import datetime
from unittest import mock

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import core, read_track
from Script.Modules import load_order
from Script.Modules.domains import activity, flags, scene_state
from Script.Modules.gameplay_resolution import actions, time_hooks
from tests.fast.base import FastTestCase

ROOM_A = ("0", "0")
ROOM_B = ("1", "0")
START_DT = datetime.datetime(2026, 5, 4, 10, 0)
START_CLOCK = game_time.minutes(START_DT)


def _npc_char(
    who: str,
    start: int,
    duration: int,
    pos: tuple[str, ...],
    target: int,
    *,
    bagging: int = 0,
    status: core.ActionStatus = core.ActionStatus.IN_PROGRESS,
    interrupted_at: int | None = None,
    end_settled: bool = False,
) -> core.Character:
    act = core.Action(
        who,
        actions.behave.name,
        {"behavior_id": constant.Behavior.WAIT, "minutes": duration},
        start,
        duration,
        status=status,
        interrupted_at=interrupted_at,
        end_settled=end_settled,
    )
    flag_map: dict[str, core.JSON] = (
        {"bagging_chara_id": bagging} if bagging else {}
    )
    return core.Character(
        act,
        core.frozen_data(
            {
                activity.POSITION: pos,
                activity.TARGET: target,
                flags.KEY: flag_map,
            }
        ),
    )


def _build_state(
    clock: int,
    chars: dict[str, core.Character],
    *,
    ticked: int | None = None,
    settled_day: int | None = None,
) -> core.GameState:
    data = core.frozen_data(
        {
            time_hooks.TICKED: clock if ticked is None else ticked,
            time_hooks.SETTLED_DAY: (
                game_time.day(clock) if settled_day is None else settled_day
            ),
        }
    )
    chars_mut = core.EMPTY_CHARACTERS.mutate()
    for who, char in chars.items():
        chars_mut[who] = char
    return scene_state.rebuild_state(
        core.GameState(clock, chars_mut.finish(), data)
    )


def _player_char(
    start: int, duration: int, pos: tuple[str, ...] = ROOM_A
) -> core.Character:
    return core.Character(
        core.Action("0", core.idle.name, None, start, duration),
        core.frozen_data({activity.POSITION: pos, activity.TARGET: 0}),
    )


class TargetLeftTriggerTest(FastTestCase):
    """验证 TargetLeft 仅在目标离开时读取时钟，并保持全部边界语义"""

    def setUp(self) -> None:
        super().setUp()
        core.load(load_order.LOAD_ORDER)

    def test_clock_advance_does_not_wake_unaffected_active_npcs(self) -> None:
        """在编干员目标未离开时，不订阅全局 CLOCK，多次推进时钟零重评"""
        chars: dict[str, core.Character] = {"0": _player_char(START_CLOCK, 120)}
        for cid in range(1, 31):
            who = str(cid)
            target = cid if cid % 2 == 0 else 0
            chars[who] = _npc_char(
                who, START_CLOCK, 100 + cid, ROOM_A, target=target
            )
        state = _build_state(START_CLOCK, chars)
        core.reset_state(state)

        evals: list[str] = []
        trig_key = f"{actions.target_left.name}.trigger"
        orig = core._bodies[trig_key]

        def counted(game: core.GameState, who: str) -> str | None:
            evals.append(who)
            return orig(game, who)

        spec = core._event_specs[actions.target_left.name]
        events = [actions.target_left.name]
        specs = {actions.target_left.name: spec}
        tracker = core._context.triggers

        with mock.patch.dict(core._bodies, {trig_key: counted}):
            self.assertIsNone(
                tracker.next_firing(
                    state, events, specs, core._eval_trigger_check
                )
            )
            self.assertEqual(tracker._subs.get(read_track.CLOCK, set()), set())
            evals.clear()

            cur = state
            for _ in range(15):
                nxt = core.GameState(cur.clock + 1, cur.characters, cur.data)
                tracker.on_clock_change(cur, nxt)
                cur = nxt
                self.assertIsNone(
                    tracker.next_firing(
                        cur, events, specs, core._eval_trigger_check
                    )
                )
            self.assertEqual(evals, [])

    def test_target_left_interrupts_only_affected_npc_and_drops_clock(
        self,
    ) -> None:
        """目标离开房间时仅打断对应干员，无关干员零重评且打断后不订阅 CLOCK"""
        chars = {
            "0": _player_char(START_CLOCK, 60, ROOM_A),
            "1": _npc_char("1", START_CLOCK, 60, ROOM_A, target=2),
            "2": _npc_char("2", START_CLOCK, 60, ROOM_A, target=2),
            "3": _npc_char("3", START_CLOCK, 60, ROOM_A, target=0),
        }
        state = _build_state(START_CLOCK, chars)
        core.reset_state(state)

        evals: list[str] = []
        trig_key = f"{actions.target_left.name}.trigger"
        orig = core._bodies[trig_key]

        def counted(game: core.GameState, who: str) -> str | None:
            evals.append(who)
            return orig(game, who)

        with mock.patch.dict(core._bodies, {trig_key: counted}):
            spec = core._event_specs[actions.target_left.name]
            self.assertIsNone(
                core._context.triggers.next_firing(
                    core.state(),
                    [actions.target_left.name],
                    {actions.target_left.name: spec},
                    core._eval_trigger_check,
                )
            )
            evals.clear()

            moved_events = [actions.target_left.name]
            with mock.patch.object(core, "_events", moved_events):
                core._loop_calls(
                    core.apply_effects,
                    (core.StateChange("2", activity.POSITION, ROOM_A, ROOM_B),),
                )
                core.step()

            self.assertNotIn("3", evals)
            act1 = core.state().characters["1"].action
            self.assertIs(act1.status, core.ActionStatus.INTERRUPTED)
            self.assertEqual(act1.interrupted_at, START_CLOCK)
            self.assertFalse(act1.end_settled)
            self.assertIs(
                core.state().characters["3"].action.status,
                core.ActionStatus.IN_PROGRESS,
            )
            post_val, post_reads = core._eval_trigger_check(
                spec, "1", core.state()
            )
            self.assertIsNone(post_val)
            self.assertNotIn(read_track.CLOCK, post_reads)

    def test_edge_cases_completion_clock_settled_bagging_and_player(
        self,
    ) -> None:
        """保留自然到期、时钟未结算、搬运对象与玩家免触发等全部边界语义"""
        spec = core._event_specs[actions.target_left.name]
        chars = {
            "0": _player_char(START_CLOCK, 60, ROOM_A),
            "1": _npc_char("1", START_CLOCK - 10, 10, ROOM_A, target=2),
            "2": _npc_char("2", START_CLOCK, 60, ROOM_B, target=2),
            "3": _npc_char("3", START_CLOCK, 60, ROOM_A, target=2),
            "4": _npc_char("4", START_CLOCK, 60, ROOM_A, target=2, bagging=2),
            "5": _npc_char("5", START_CLOCK, 60, ROOM_A, target=5),
        }
        settled = _build_state(START_CLOCK, chars)
        unsettled_tick = _build_state(
            START_CLOCK, chars, ticked=START_CLOCK - time_hooks.TICK_MINUTES
        )
        unsettled_day = _build_state(
            START_CLOCK,
            chars,
            settled_day=game_time.day(START_CLOCK) - 1,
        )

        self.assertIsNone(actions._target_left_for(settled, "0"))
        self.assertIsNone(actions._target_left_for(settled, "1"))
        self.assertEqual(actions._target_left_for(settled, "3"), "3")
        self.assertIsNone(actions._target_left_for(unsettled_tick, "3"))
        self.assertIsNone(actions._target_left_for(unsettled_day, "3"))

        for who in ("4", "5"):
            val, reads = core._eval_trigger_check(spec, who, settled)
            self.assertIsNone(val)
            self.assertNotIn(read_track.CLOCK, reads)

    def test_step_time_elapse_skips_target_left_and_natural_end_finishes(
        self,
    ) -> None:
        """真实 core.step 推进时钟时不重评无关干员；自然到期即使目标不在也不抛 EventStillTrue"""
        chars: dict[str, core.Character] = {
            "0": _player_char(START_CLOCK, 60, ROOM_A),
            "1": _npc_char("1", START_CLOCK, 3, ROOM_A, target=2),
            "2": _npc_char("2", START_CLOCK, 60, ROOM_A, target=2),
        }
        for cid in range(3, 23):
            who = str(cid)
            chars[who] = _npc_char(
                who, START_CLOCK, 60 + cid, ROOM_A, target=0 if cid % 2 else cid
            )
        state = _build_state(START_CLOCK, chars)
        core.reset_state(state)

        evals: list[str] = []
        trig_key = f"{actions.target_left.name}.trigger"
        orig = core._bodies[trig_key]

        def counted(game: core.GameState, who: str) -> str | None:
            evals.append(who)
            return orig(game, who)

        end_key = f"{actions.behave.name}.end"
        active_events = [time_hooks.tick.name, actions.target_left.name]
        with (
            mock.patch.dict(
                core._bodies, {trig_key: counted, end_key: lambda act: ()}
            ),
            mock.patch.object(core, "_events", active_events),
        ):
            core.step()
            self.assertEqual(core.state().clock, START_CLOCK + 3)
            self.assertEqual(
                core._context.triggers._subs.get(read_track.CLOCK, set()),
                {(0, None)},
            )
            self.assertEqual(core._context.triggers._candidates, {(0, None)})

            evals.clear()
            core._loop_calls(
                core.apply_effects,
                (core.StateChange("2", activity.POSITION, ROOM_A, ROOM_B),),
            )
            core.step()
            self.assertEqual(evals, ["1"])
            act1 = core.state().characters["1"].action
            self.assertIs(act1.status, core.ActionStatus.FINISHED)
            self.assertTrue(act1.end_settled)

            evals.clear()
            self.assertIsNone(
                core._context.triggers.next_firing(
                    core.state(),
                    active_events,
                    core._event_specs,
                    core._eval_trigger_check,
                )
            )
            self.assertEqual(evals, ["1"])
            self.assertEqual(
                core._context.triggers._subs.get(read_track.CLOCK, set()),
                {(0, None)},
            )
