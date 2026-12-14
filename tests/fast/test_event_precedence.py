# -*- coding: UTF-8 -*-
"""
事件之间的先后写在触发函数里：前提不成立时，触发函数交回 None
================================================================
内核不保证同时成立的事件谁先结算，所以要等另一个事件的事件在自己的触发函数里写明前提。
每个用例造一个让事件成立的现场，先让它要等的事件成立（触发交回 None），再让那个事件已结算（触发交回数据）。
- 别的事件等这一分钟的跨日结算（NewDay，time_hooks.clock_settled）。
- PlayerSpent、HEnd、GroupExit 等 ArtsBreak（time_hooks.arts_settled）。
- HEnd、GroupExit、HLeftBehind 等玩家力竭（PlayerSpent）。
- StopFollowing 等同一干员的 BecomeTired。
- HLeftBehind 等同一干员力竭的收场（events.tired_case）。
另有一例：BecomeTired 与 PlayerSpent 的触发函数从交给它们的 GameState 读体力，不读同一步里还没套用的写入。
"""

import datetime
from collections.abc import Callable
from typing import Any
from unittest import mock

from immutables import Map

from Script.Core import num
from Script.Design import attr_calculation, character_behavior, game_time
from Script.Design import handle_premise
from Script.Kernel import core
from Script.Modules.domains import activity, flags, modes, needs
from Script.Modules.gameplay_resolution import actions, events, time_hooks
from Script.Modules.domains import _store
from Script.Settle import realtime_settle
from tests.fast.base import FastTestCase
from tests import kernel_data
from tests.chara_activity import aim

type Trigger = Callable[[core.GameState], object]

MIDNIGHT = (
    game_time.day(game_time.minutes(datetime.datetime(2019, 3, 1))) + 1
) * game_time.MINUTES_PER_DAY
""" 一个 0 点的时钟 """
NOON = MIDNIGHT + 12 * 60
""" 同一天中午的时钟 """


def state(clock: int, ticked: int, settled_day: int) -> core.GameState:
    """
    玩家与干员1各做一个 10 小时的 Behavior 的 GameState。两人的 body.needs 与 activity 的十个键取调用时内核状态里的值
    Keyword arguments:
    clock -- 时钟
    ticked -- 上一次 Tick 结算到的时钟
    settled_day -- 已跑过新一天结算的游戏日
    Return arguments:
    GameState -- 新的 GameState
    """
    characters = Map(
        {
            who: core.Character(
                core.Action(who, actions.behave.name, None, clock - 1, 600),
                core.frozen_data(
                    {
                        **{
                            key: _store.get(who, key, core.world())
                            for key in activity.KEYS
                        },
                        **{
                            key: _store.get(who, key, core.world(), default=0)
                            for key in needs.ALL_KEYS
                        },
                        flags.KEY: _store.get(who, flags.KEY, core.world()),
                    }
                ),
            )
            for who in ("0", "1")
        }
    )
    return core.with_data(
        core.GameState(clock, characters, core.world().global_data()),
        {
            time_hooks.TICKED: ticked,
            time_hooks.SETTLED_DAY: settled_day,
        },
    )


def settled() -> core.GameState:
    """中午、跨日已结算的 GameState，body.needs 取调用时内核状态里的值"""
    return state(NOON, NOON, game_time.day(NOON))


def new_day_due() -> core.GameState:
    """0 点、NewDay 还没结算的 GameState，body.needs 取调用时内核状态里的值"""
    return state(MIDNIGHT, MIDNIGHT, game_time.day(MIDNIGHT) - 1)


def settled_midnight() -> core.GameState:
    """0 点、NewDay 已结算的 GameState，body.needs 取调用时内核状态里的值"""
    return state(MIDNIGHT, MIDNIGHT, game_time.day(MIDNIGHT))


def _eval_event(ev: core.Event[Any]) -> Trigger:
    return lambda game: core._trigger(ev.name, game)


class PrecedenceTest(FastTestCase):
    """前提不成立时事件不触发，前提成立时触发"""

    def setUp(self) -> None:
        """玩家与 H 中的干员1在一起；源石技艺不中断"""
        super().setUp()
        self.player = self.world.chara(0, "博士")
        self.npc = self.world.chara(1, "干员")
        aim(self.player.cid, 1)
        kernel_data.set_needs(self.player.cid, hit=num.from_int(100))
        kernel_data.set_needs(self.npc.cid, hit=num.from_int(100))
        kernel_data.put(flags.set, self.npc.cid, is_h=True)
        self.arts_due = False
        self.enterContext(
            mock.patch.object(
                realtime_settle,
                "arts_break_due",
                lambda game=None: self.arts_due,
            )
        )

    def assert_waits(
        self,
        trigger: Trigger,
        data: object,
        before: Callable[[], core.GameState],
        after: Callable[[], core.GameState],
    ) -> None:
        """
        before() 造的现场里前提不成立，触发交回 None；after() 造的现场里前提成立，触发交回 data
        Keyword arguments:
        trigger -- 触发函数
        data -- 前提成立时应交回的数据
        before -- 造出前提不成立的现场，交回 GameState
        after -- 造出前提成立的现场，交回 GameState
        """
        self.assertIsNone(trigger(before()), "前提不成立时不触发")
        self.assertEqual(trigger(after()), data, "前提成立时触发")

    def test_new_day_fires_until_settled_day_updates(self) -> None:
        """0 点 settled_day 还是昨天：NewDay 交回今天；settled_day 记成今天后不再触发"""
        self.assertEqual(
            time_hooks._new_day_due(new_day_due()), game_time.day(MIDNIGHT)
        )
        self.assertIsNone(time_hooks._new_day_due(settled_midnight()))

    def test_world_and_character_events_wait_for_the_clock(self) -> None:
        """NewDay 没结算时，OrphanClass、ArtsBreak、BecomeTired、TargetLeft、PlayerSpent 都不触发"""
        kernel_data.set_world(modes.set_sex_class, True)
        kernel_data.set_needs(self.npc.cid, hit=num.from_int(1))
        self.arts_due = True
        self.enterContext(
            mock.patch.object(
                character_behavior, "target_left", lambda cid, game: True
            )
        )
        cases: tuple[tuple[str, Trigger, object], ...] = (
            ("OrphanClass", _eval_event(time_hooks.orphan_class), True),
            ("ArtsBreak", _eval_event(time_hooks.arts_break), True),
            ("BecomeTired", _eval_event(events.become_tired), "1"),
            ("TargetLeft", _eval_event(actions.target_left), "1"),
        )
        for label, trigger, data in cases:
            with self.subTest(label):
                self.assert_waits(trigger, data, new_day_due, settled_midnight)
        self.arts_due = False
        kernel_data.set_needs(self.player.cid, hit=num.from_int(1))
        self.assert_waits(
            _eval_event(events.player_spent),
            "0",
            new_day_due,
            settled_midnight,
        )

    def test_player_ends_wait_for_arts_break(self) -> None:
        """ArtsBreak 成立时，PlayerSpent、HEnd、GroupExit 都不触发"""

        def arts(due: bool) -> core.GameState:
            self.arts_due = due
            return settled()

        kernel_data.put(flags.set, self.npc.cid, tired=True)
        cases: tuple[tuple[str, Trigger, object, Callable[[], None]], ...] = (
            (
                "PlayerSpent",
                _eval_event(events.player_spent),
                "0",
                self.spend_player,
            ),
            ("HEnd", _eval_event(events.h_end), "1", lambda: None),
            (
                "GroupExit",
                _eval_event(events.group_exit),
                "1",
                self.group_sex,
            ),
        )
        for label, trigger, data, scene in cases:
            with self.subTest(label):
                self.setUp_scene(scene)
                self.assert_waits(
                    trigger, data, lambda: arts(True), lambda: arts(False)
                )

    def test_npc_h_ends_wait_for_player_spent(self) -> None:
        """玩家力竭时，HEnd、GroupExit、HLeftBehind 都不触发"""

        def spent(hit_point: int) -> core.GameState:
            kernel_data.set_needs(self.player.cid, hit=num.from_int(hit_point))
            return settled()

        self.enterContext(
            mock.patch.object(
                handle_premise, "handle_not_in_player_scene", lambda cid: 1
            )
        )
        cases: tuple[tuple[str, Trigger, object, Callable[[], None]], ...] = (
            ("HEnd", _eval_event(events.h_end), "1", self.tire_npc),
            (
                "GroupExit",
                _eval_event(events.group_exit),
                "1",
                self.group_sex,
            ),
            (
                "HLeftBehind",
                _eval_event(events.h_left_behind),
                "1",
                self.rest_npc,
            ),
        )
        for label, trigger, data, scene in cases:
            with self.subTest(label):
                self.setUp_scene(scene)
                self.assert_waits(
                    trigger, data, lambda: spent(1), lambda: spent(100)
                )

    def test_stop_following_waits_for_become_tired(self) -> None:
        """跟随中的干员体力到 1 而疲劳标记还没设：StopFollowing 不触发；设上之后交回他"""
        kernel_data.put(flags.set, self.npc.cid, is_h=False)
        kernel_data.put(flags.set, self.npc.cid, is_follow=1)
        kernel_data.set_needs(self.npc.cid, hit=num.from_int(1))
        self.enterContext(
            mock.patch.object(attr_calculation, "get_tired_level", lambda v: 2)
        )

        def tired(flag: bool) -> core.GameState:
            kernel_data.put(flags.set, self.npc.cid, tired=flag)
            return settled()

        self.assertEqual(
            core._trigger(events.become_tired.name, tired(False)), "1"
        )
        self.assert_waits(
            _eval_event(events.stop_following),
            "1",
            lambda: tired(False),
            lambda: tired(True),
        )

    def test_triggers_read_hit_from_their_state(self) -> None:
        """
        BecomeTired 与 PlayerSpent 从交给触发函数的 GameState 读体力：状态里体力为 1 时触发，
        同一步里还没套用的写入把体力改成 100 也一样触发。状态里干员体力为 100 时 BecomeTired 不触发
        """
        kernel_data.put(flags.set, self.npc.cid, is_h=False)
        kernel_data.set_needs(self.npc.cid, hit=num.from_int(1))
        kernel_data.set_needs(self.player.cid, hit=num.from_int(1))
        spent = settled()
        kernel_data.put(flags.set, self.npc.cid, is_h=True)
        spent_h = settled()
        kernel_data.put(flags.set, self.npc.cid, is_h=False)
        with kernel_data.scratch():
            needs.set(1, hit=num.from_int(100))
            needs.set(0, hit=num.from_int(100))
            self.assertEqual(
                core._trigger(events.become_tired.name, spent), "1"
            )
            self.assertEqual(
                core._trigger(events.player_spent.name, spent_h), "0"
            )
        kernel_data.set_needs(self.npc.cid, hit=num.from_int(100))
        self.assertIsNone(core._trigger(events.become_tired.name, settled()))

    def test_h_left_behind_waits_for_the_tired_end(self) -> None:
        """被留在 H 里的干员疲劳（tired_case 为 h）：HLeftBehind 不触发；不疲劳时交回他"""
        self.enterContext(
            mock.patch.object(
                handle_premise, "handle_not_in_player_scene", lambda cid: 1
            )
        )

        def tired(flag: bool) -> core.GameState:
            kernel_data.put(flags.set, self.npc.cid, tired=flag)
            return settled()

        self.assertEqual(core._trigger(events.h_end.name, tired(True)), "1")
        self.assert_waits(
            _eval_event(events.h_left_behind),
            "1",
            lambda: tired(True),
            lambda: tired(False),
        )

    def setUp_scene(self, scene: Callable[[], None]) -> None:
        """
        每个子用例从同一现场开始：玩家体力满、干员在 H 中且疲劳、不在群交，再跑 scene
        Keyword arguments:
        scene -- 改现场的函数
        """
        kernel_data.set_needs(self.player.cid, hit=num.from_int(100))
        kernel_data.put(flags.set, self.npc.cid, is_h=True)
        kernel_data.put(flags.set, self.npc.cid, tired=True)
        kernel_data.set_world(modes.set_group_sex, False)
        self.arts_due = False
        scene()

    def spend_player(self) -> None:
        """玩家体力到 1，交互对象还在 H 中"""
        kernel_data.set_needs(self.player.cid, hit=num.from_int(1))

    def tire_npc(self) -> None:
        """干员疲劳"""
        kernel_data.put(flags.set, self.npc.cid, tired=True)

    def rest_npc(self) -> None:
        """干员不疲劳"""
        kernel_data.put(flags.set, self.npc.cid, tired=False)

    def group_sex(self) -> None:
        """群交中"""
        kernel_data.set_world(modes.set_group_sex, True)

    def test_multi_digit_npc_order_is_numeric(self) -> None:
        """干员 2 与干员 10 同时满足条件时，事件与目标离开触发均按整型 ID 优先选中 2"""
        for cid in (2, 10):
            self.world.chara(cid, f"干员{cid}")
            kernel_data.set_needs(cid, hit=num.from_int(1))
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, actions.behave.name, None, NOON - 1, 600),
                    core.frozen_data(
                        {
                            **{
                                key: _store.get(who, key, core.world())
                                for key in activity.KEYS
                            },
                            **{
                                key: _store.get(
                                    who, key, core.world(), default=0
                                )
                                for key in needs.ALL_KEYS
                            },
                            flags.KEY: _store.get(who, flags.KEY, core.world()),
                        }
                    ),
                )
                for who in ("0", "10", "2")
            }
        )
        game = core.with_data(
            core.GameState(NOON, characters, core.world().global_data()),
            {
                time_hooks.TICKED: NOON,
                time_hooks.SETTLED_DAY: game_time.day(NOON),
            },
        )
        self.assertEqual(core._trigger(events.become_tired.name, game), "2")
        self.enterContext(
            mock.patch.object(
                character_behavior,
                "target_left",
                lambda cid, g: cid in (2, 10),
            )
        )
        self.assertEqual(core._trigger(actions.target_left.name, game), "2")
