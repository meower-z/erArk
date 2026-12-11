# -*- coding: UTF-8 -*-
"""
状态值的取整：一次性的行动效果截断为整数，时间结算保留精确值
==========================================================
- 行动效果（交互对象增加少量S快）写进状态值与结算记录的量是整数。
- 时间结算（有意识下持续结算的灌肠苦痛）不取整：结算 5 次 1 分钟与结算 1 次 5 分钟加的苦痛相同。
"""

import datetime

from Script.Core import game_type, num
from Script.Modules.domains import dirty, status
from Script.Settle import default, realtime_settle
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests import chara_abilities as ca
from tests.chara_activity import aim


class StatusAmountsTest(FastTestCase):
    """一次性的行动效果与时间结算写进状态值的量"""

    def setUp(self) -> None:
        """玩家与一名干员在同一场景，玩家的交互对象是干员"""
        super().setUp()
        self.player = self.world.chara(0, "博士")
        self.npc = self.world.chara(1, "干员")
        aim(self.player.cid, 1)

    def test_action_effect_writes_whole_amounts(self) -> None:
        """少量S快结算 7 分钟：状态值与记录的量是整数"""
        change = game_type.CharacterStatusChange()
        kernel_data.written(
            default.handle_target_add_small_s_feel,
            0,
            7,
            change,
            datetime.datetime(2025, 1, 1),
        )
        written = status.of(self.npc.cid)[0]
        recorded = change.target_change[1].status_data[0]
        self.assertGreater(written, 0)
        self.assertIs(type(written), int)
        self.assertIs(type(recorded), int)
        self.assertEqual(written % num.SCALE, 0)
        self.assertEqual(recorded % num.SCALE, 0)

    def test_time_settlement_stays_exact(self) -> None:
        """灌肠中、苦痛刻印 1 的干员：5 次 1 分钟的苦痛等于 1 次 5 分钟的苦痛，且带小数零头"""
        with kernel_data.writing():
            dirty.set(1, a_clean=1, enema_capacity=1)
        ca.ability(self.npc)[15] = 1
        for _ in range(5):
            kernel_data.written(
                realtime_settle.settle_conscious_continuous, 1, 1
            )
        pieces = status.of(self.npc.cid)[17]
        kernel_data.put(status.set, self.npc.cid, 17, num.Num(0))
        kernel_data.written(realtime_settle.settle_conscious_continuous, 1, 5)
        self.assertEqual(pieces, status.of(self.npc.cid)[17])
        self.assertNotEqual(pieces % num.SCALE, 0)
