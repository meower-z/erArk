# -*- coding: UTF-8 -*-
"""
携带模式的隐奸：邀请之后接着插入
================================
本测试调用 sex_mode_service.start_hidden（模式 5、插入部位为阴道），在判定通过时验证两条路径。
选指令路径下，行动开始后计划队列排入对面抱位阴道插入。
被发现路径下，计划队列依次排入转为隐奸与对面抱位阴道插入，并写入携带模式与体位状态。
"""

import json
from collections.abc import Mapping
from typing import cast
from unittest import mock

from Script.Config import game_config
from Script.Core import constant
from Script.Design import instuct_judege, update
from Script.Kernel import core
from Script.Modules.domains import flags, h_state
from Script.Modules.gameplay_resolution import intent, plan_queue
from Script.Modules.gameplay_resolution import sex_mode_service
from Script.Modules.tk_ui import player_pick
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase

LOADED_FIRST = update
""" 先于 Script.Modules 导入的 update：Script.Modules 的包初始化要在 update 导入途中进行 """
NPC = 1
""" 玩家的交互对象 """
CARRY = 5
""" 携带模式 """
VAGINA = 1
""" 插入部位：阴道 """
FACING_CARRY_POSITION = 9
""" 对面抱位 """


class HiddenSexCarryInsertsAfterAskTest(FastTestCase):
    """携带模式邀请隐奸之后的插入"""

    def setUp(self) -> None:
        """玩家与当交互对象的干员"""
        super().setUp()
        self.player = self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        aim(self.player.cid, NPC)
        core.reset_state(kernel_data.reprojected(core.state()))

    def test_carry_insert_queued_when_ask_starts(self) -> None:
        """验证选指令路径调用携带模式启动后，行动开始时排入对面抱位阴道插入。"""
        with (
            mock.patch.object(
                instuct_judege,
                "calculation_instuct_judege",
                return_value=[1, 1, 1.0],
            ),
            kernel_data.writing(),
            self.assertRaises(player_pick.Chosen) as chosen,
        ):
            sex_mode_service.start_hidden(CARRY, False, carry_part=VAGINA)
        data = chosen.exception.action.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.ASK_HIDDEN_SEX)
        insert = game_config.config_sex_position_data[
            FACING_CARRY_POSITION
        ].vaginal_sex_behavior_id
        kernel_data.written(
            handle_instruct.start_instruct,
            0,
            cast(intent.Intent, json.loads(json.dumps(data))),
        )
        self.assertTrue(plan_queue.plan_has(0, insert))

    def test_discovered_carry_plans_insert_after_switch(self) -> None:
        """验证被发现路径调用携带模式启动后，依次排入转为隐奸与对面抱位插入并写状态。"""
        self.addCleanup(plan_queue.forget)
        with (
            mock.patch.object(
                instuct_judege,
                "calculation_instuct_judege",
                return_value=[1, 1, 1.0],
            ),
            mock.patch.object(update, "in_resolution", return_value=True),
        ):
            failed = kernel_data.written(
                sex_mode_service.start_hidden, CARRY, True, carry_part=VAGINA
            )
        insert = game_config.config_sex_position_data[
            FACING_CARRY_POSITION
        ].vaginal_sex_behavior_id
        self.assertFalse(failed)
        self.assertEqual(
            [item["behavior_id"] for item in plan_queue.planned(0)],
            [constant.Behavior.OTHER_SEX_BE_FOUND_TO_HIDDEN_SEX, insert],
        )
        self.assertEqual(
            (
                flags.get(0, "hidden_sex_mode"),
                flags.get(0, "is_h"),
                h_state.get(0, "current_sex_position"),
            ),
            (CARRY, True, -1),
        )
