# -*- coding: UTF-8 -*-
"""
在编名册移除干员直接同步到内核 GameState.characters
===================================================
GameState 由缓存投影出来（actions.state_from_cache，同读档、开新游戏）时有玩家、干员1、干员2；
之后通过 roster.set_active({1}) 移出干员2，working 缓冲区直接产出 RemoveCharacter("2")，
套用之后 GameState 只剩玩家与干员1，不再依赖每步全量名册对账。
"""

from Script.Kernel import core
from Script.Modules.domains import roster
from Script.Modules.gameplay_resolution import actions
from plugins import working_buffer as working
from tests import kernel_data
from tests.fast.base import FastTestCase


class RosterDropsRemovedTest(FastTestCase):
    """移出在编名册直接从 GameState.characters 移除干员"""

    def test_removed_character_leaves_game_state(self) -> None:
        """
        GameState 里有玩家、干员1、干员2，在编改为只剩干员1：
        缓冲区直接交回移除干员2的 RemoveCharacter，套用后只剩 0 与 1
        """
        self.assertFalse(core.in_settlement(), "内核不在结算里")
        for cid, name in ((0, "博士"), (1, "阿米娅"), (2, "凯尔希")):
            self.world.chara(cid, name)
        kernel_data.put(roster.set_active, {1, 2})
        game = actions.state_from_cache(base=core.state())
        self.assertEqual(sorted(game.characters), ["0", "1", "2"])
        core.reset_state(game)
        with working.based_on(game) as buffer:
            roster.set_active({1})
            effects = buffer.effects()
        self.assertIn(core.RemoveCharacter("2"), effects)
        after = core.preview(game, effects)
        self.assertEqual(sorted(after.characters), ["0", "1"])
        self.assertEqual(roster.active_sorted(after), (1,))
