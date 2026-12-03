# -*- coding: UTF-8 -*-
"""
回标题再开新游戏时，上一局排着的行动与玩家的路线不带进新的一局
================================================================
开局后给一名角色排一个行动、给玩家留一条路线，再从标题画面开一局新游戏：计划队列为空，玩家没有路线。
"""

import importlib

from tests import kernel_data
from tests.slow.base import SlowTestCase


class NewGameClearsPlansTest(SlowTestCase):
    """新游戏清掉上一局的计划队列与玩家路线"""

    def test_new_game_clears_plans(self) -> None:
        """上一局的玩家待续行动与路线在新游戏里都不在"""
        plan = importlib.import_module("Script.Modules.domains.plan")
        player_pending = importlib.import_module(
            "Script.Modules.domains.player_pending"
        )
        player_reactions = importlib.import_module(
            "Script.Modules.gameplay_resolution.player_reactions"
        )
        kernel_data.set_world(player_pending.request_wait_hold, 10)
        kernel_data.set_world(plan.set_route, (["中枢", "会议室"], []))
        self.world.new_game()
        self.assertEqual(player_reactions.planned_behaviors(), [], "玩家待续")
        self.assertIsNone(plan.route(), "玩家路线")
