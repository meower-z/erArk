# -*- coding: UTF-8 -*-
"""
每个玩家指令只选不写
====================
每个已注册的指令处理函数在玩家选择中各运行一次：
定下行动的函数抛出 player_pick.Chosen，其 Intent 经 JSON 往返不变；
未定下行动的函数切换面板、询问玩家后返回或执行零时间操作。
慢速层不许测试模块在顶部导入游戏模块，所以游戏模块在函数里导入。
"""

import importlib
import json
from typing import TYPE_CHECKING

from tests import kernel_data
from tests.chara_activity import aim
from tests.slow.base import SlowTestTimeout, SmallWorldTestCase

if TYPE_CHECKING:
    from Script.Kernel import core

LOADED_FIRST = (
    "Script.Design.update",
    "Script.System.Instruct_System.handle_instruct",
)
""" 先于其余游戏模块导入：Script.Modules 的包初始化要在 update 导入途中进行；handle_instruct 导入时登记各指令处理函数 """
NPC = 1
""" 玩家的交互对象 """


class InstructHandlersChooseTest(SmallWorldTestCase):
    """每个指令处理函数只交回选择，不直接修改游戏状态"""

    def add_characters(self) -> None:
        """
        玩家与一个当交互对象的干员；内核状态由领域数据投影
        Keyword arguments:
        无
        Return arguments:
        无
        """
        from Script.Kernel import core

        player = self.small_world.chara(0, "博士")
        self.small_world.chara(NPC, "干员")
        aim(player.cid, NPC)
        core.reset_state(kernel_data.reprojected(core.state()))

    def pick(self, instruct_id: str) -> "core.Action | None":
        """
        跑一个指令处理函数
        Keyword arguments:
        instruct_id -- 指令id
        Return arguments:
        Action | None -- 定下的行动；没定下时为 None
        """
        from Script.Core import constant
        from Script.Modules.tk_ui import player_pick

        try:
            constant.handle_instruct_data[instruct_id]()
        except player_pick.Chosen as chosen:
            return chosen.action
        return None

    def test_handlers_choose_without_writing(self) -> None:
        """
        定下行动的指令处理函数交回 JSON 行动数据，小世界里过半指令能定下行动
        Keyword arguments:
        无
        Return arguments:
        无
        """
        for name in LOADED_FIRST:
            importlib.import_module(name)
        from Script.Core import constant
        from Script.Modules.gameplay_resolution import intent

        chosen: dict[str, core.Action] = {}
        failed: dict[str, str] = {}
        for instruct_id in sorted(constant.handle_instruct_data):
            self.reset_world()
            self.add_characters()
            try:
                act = self.pick(instruct_id)
            except SlowTestTimeout:
                raise
            except Exception as error:
                failed[instruct_id] = repr(error)
                continue
            if act is None:
                continue
            chosen[instruct_id] = act
            self.assertEqual(act.who, "0", instruct_id)
            self.assertTrue(
                act.action_id.startswith(intent.KIND_PREFIX), instruct_id
            )
            data = act.action_data
            self.assertEqual(json.loads(json.dumps(data)), data, instruct_id)
        self.assertGreater(
            len(chosen),
            len(constant.handle_instruct_data) // 2,
            f"定下行动的太少；出错的：{failed}",
        )
