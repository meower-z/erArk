"""
连续时间结算审查后续回归测试
==============================
验证零耗时 tick_one 在常规与时停分支下均跳过数值结算但仍执行持久状态过期清理（BEHAV-16）与
被吵醒队列排空，以及实时结算的每分钟速率常量作为单一数据源控制结算增量。
"""

import datetime
from fractions import Fraction
from unittest import mock

from immutables import Map

from Script.Core import constant
from Script.Design import game_time, handle_npc_ai_in_h
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    activity,
    flags,
    h_state,
    identity,
    modes,
    needs,
    playthrough,
)
from Script.Modules.gameplay_resolution import time_hooks, working
from Script.Settle import realtime_settle
from Script.Test.Static_Check.checks import check_behavior
from tests.fast.base import FastTestCase


class TickSettleFollowupsTest(FastTestCase):
    """零耗时持久状态清理与命名速率常量回归"""

    def test_tick_one_zero_elapsed_expires_body_items_and_drains_woken(
        self,
    ) -> None:
        """零耗时常规与时停分支跳过数值结算，但仍清理过期身体道具并排空被吵醒队列"""
        self.world.chara(0, "博士")
        npc = self.world.chara(1, "干员").cid
        clock = game_time.minutes(datetime.datetime(2019, 3, 1, 12, 0))
        expired = game_time.at(clock - 10)
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, clock, 60)
                )
                for who in ("0", str(npc))
            }
        )
        core.load((time_hooks,))
        core.reset_state(
            core.GameState(
                clock,
                characters,
                Map(
                    {
                        identity.KEY: core.value(
                            core.state(), None, identity.KEY
                        ),
                        time_hooks.TICKED: clock,
                        time_hooks.SETTLED_DAY: game_time.day(clock),
                    }
                ),
            )
        )
        for time_stop, target in ((False, npc), (True, 0)):
            with (
                self.subTest(time_stop=time_stop),
                working.based_on(core.state()),
            ):
                if time_stop:
                    modes.set_time_stop(True)
                    activity.update_behavior(
                        0,
                        behavior_id=constant.Behavior.WAIT,
                        start_time=game_time.at(clock),
                        duration=0,
                    )
                flags.set(target, is_h=True)
                h_state.set_body_item(target, 11, True, expired)
                needs.note_woken(npc, 0)
                with (
                    mock.patch.object(
                        realtime_settle,
                        "character_aotu_change_value",
                        side_effect=AssertionError("zero-elapsed settled"),
                    ),
                    mock.patch.object(
                        handle_npc_ai_in_h, "wake_by_noise"
                    ) as wake,
                ):
                    time_hooks.tick_one(target)
                self.assertFalse(h_state.body_item_on(target, 11))
                self.assertEqual(
                    check_behavior.check_active_body_item_not_expired(), []
                )
                wake.assert_called_once_with(0, npc)
                self.assertEqual(needs.noise_woken(), {})

    def test_named_rate_constants_control_realtime_settlement(self) -> None:
        """修改每分钟速率常量直接控制疲劳、尿意、饥饿与产奶的实时结算增量"""
        self.world.chara(0, "博士")
        npc = self.world.chara(1, "干员")
        start = game_time.now()
        end = start + datetime.timedelta(minutes=5)
        with (
            mock.patch("random.randint", return_value=100),
            mock.patch.object(
                realtime_settle, "TIRED_PER_MINUTE_PLAYER", Fraction(3, 10)
            ),
            mock.patch.object(
                realtime_settle, "TIRED_PER_MINUTE_NPC", Fraction(5, 12)
            ),
            mock.patch.object(
                realtime_settle, "URINE_PER_MINUTE", Fraction(7, 5)
            ),
            mock.patch.object(
                realtime_settle, "HUNGER_PER_MINUTE", Fraction(11, 4)
            ),
            mock.patch.object(
                realtime_settle, "MILK_PER_MINUTE", Fraction(13, 8)
            ),
            working.based_on(core.state()),
        ):
            playthrough.set_setting(playthrough.DIFFICULTY, 11, 2)
            playthrough.set_setting(playthrough.DIFFICULTY, 12, 1)
            for cid in (0, npc.cid):
                needs.set(
                    cid,
                    tired=0,
                    urine=0,
                    hunger=0,
                    milk=0,
                    hit=100,
                    hit_max=100,
                    mana=100,
                    mana_max=100,
                )
                activity.update_behavior(
                    cid,
                    behavior_id=constant.Behavior.WAIT,
                    start_time=start,
                    duration=10,
                )
            abilities.talent(npc.cid)[27] = 1
            realtime_settle.character_aotu_change_value(0, end, start)
            realtime_settle.character_aotu_change_value(npc.cid, end, start)
            pl = needs.of(0)
            ch = needs.of(npc.cid)
            self.assertEqual(pl["tired"], Fraction(3, 2))
            self.assertEqual(pl["urine"], 7)
            self.assertEqual(pl["hunger"], Fraction(55, 4))
            self.assertEqual(ch["tired"], Fraction(25, 12))
            self.assertEqual(ch["urine"], 7)
            self.assertEqual(ch["hunger"], Fraction(55, 4))
            self.assertEqual(ch["milk"], Fraction(65, 8))
            realtime_settle.settle_tired(0, 5)
            realtime_settle.settle_tired(npc.cid, 5)
            self.assertEqual(needs.of(0)["tired"], 3)
            self.assertEqual(needs.of(npc.cid)["tired"], Fraction(25, 6))
