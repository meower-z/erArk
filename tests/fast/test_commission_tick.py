# -*- coding: UTF-8 -*-
"""
外勤委托在 time_elapse 到期边界准时结算
======================================
玩家睡着、没有任何选择时，clamp_time_elapse 将推进终点夹紧到最早到期的进行中外勤委托，
委托在到期那一刻的 time_elapse 里准时完成，玩家的睡觉行动不受影响。
"""

import datetime
from unittest import mock

from immutables import Map

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import commission
from Script.Modules.gameplay_resolution import time_hooks
from Script.Settle import realtime_settle
from plugins import working_buffer as working
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase

COMMISSION = 2
""" 采集周围的药草：1 人，奖励资源 """


class CommissionTickTest(FastTestCase):
    """委托完成的时刻"""

    def setUp(self) -> None:
        """玩家从开局时刻起睡 10 小时；只扫描 NewDay，逐角色的数值结算换成空操作"""
        super().setUp()
        self.enterContext(
            mock.patch.object(
                core,
                "_events",
                ["gameplay_resolution.time_hooks.NewDay"],
            )
        )
        self.enterContext(
            mock.patch.object(realtime_settle, "character_aotu_change_value")
        )
        self.enterContext(
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            )
        )
        player = self.world.chara(0, "博士")
        behave(player.cid, constant.Behavior.SLEEP, duration=600)
        self.base = core.state().clock
        action = core.Action("0", core.idle.name, None, self.base, 600)
        core.load((time_hooks, working))
        core.reset_state(
            core.with_data(
                core.GameState(
                    self.base,
                    Map({"0": core.Character(action)}),
                    core.state().data,
                ),
                {
                    time_hooks.TICKED: self.base,
                    time_hooks.SETTLED_DAY: game_time.day(self.base),
                },
            )
        )
        self.action = action

    def test_due_commission_finishes_at_exact_expiry(self) -> None:
        """8 分钟后到期：第 1 步先在 +5 分钟止钟且未到期，第 2 步夹紧到 base + 8 准时完成，玩家睡觉不受影响"""
        end = game_time.at(self.base) + datetime.timedelta(minutes=8)
        kernel_data.written(commission.start, COMMISSION, [], end, [])
        core.step()
        self.assertEqual(core.state().clock, self.base + 5)
        self.assertIn(COMMISSION, commission.ongoing())
        self.assertNotIn(COMMISSION, commission.finished())
        core.step()
        self.assertEqual(core.state().clock, self.base + 8)
        self.assertNotIn(COMMISSION, commission.ongoing())
        self.assertIn(COMMISSION, commission.finished())
        self.assertEqual(core.state().characters["0"].action, self.action)
        core.step()
        expected_next = min(
            self.base + 8 + time_hooks.PERIODIC_STOP_MINUTES,
            self.base + 600,
            game_time.next_midnight(self.base + 8),
        )
        self.assertEqual(core.state().clock, expected_next)
