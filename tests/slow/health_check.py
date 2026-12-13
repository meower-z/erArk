# -*- coding: UTF-8 -*-
"""
体检测试的共用场景
==================
开新游戏后，博士走进体检科，打开「身体检查与管理」面板，在「调整体检日程」里开启每天的定期体检，体检对象只有手动名单上的一名干员；
博士晚上回博士房间睡觉，午夜抽签必然抽中她，排在上午（9:00~12:00）或下午（14:00~18:00）时段。
体检科要医疗部升到 2 级才开放，这里按已开放处理。
"""

import importlib
from unittest import mock

from tests import kernel_data
from tests.slow.base import SlowTestCase
from tests.kernel_project import activity
from tests.kernel_project import identity

EXAM_ROOM = ["医疗", "体检科"]
DR_OFFICE = ["中枢", "博士办公室"]
DR_ROOM = ["中枢", "博士房间"]
SLOT_START = {1: 9, 2: 14}
""" 今日体检时间（1 上午，2 下午）: 时段开始的整点 """
MOVE_TO_EXAM = 662
""" 状态机「移动至体检科」（constant.StateMachine.MOVE_TO_PHYSICAL_EXAMINATION） """


class HealthCheckTestCase(SlowTestCase):
    """体检测试的基类：排体检、博士睡过午夜、记录干员选出的行动、招募干员坐满体检科"""

    def book_daily_exam(self, name: str) -> int:
        """
        经「身体检查与管理」面板给一名干员排每天的体检，然后博士回到博士办公室
        Keyword arguments:
        name -- 干员名字
        Return arguments:
        int -- 她的角色id
        功能描述:
            「调整体检日程」里依次点：定期体检「否」改「是」；周期「每年」点到「每天」；对象「源石病患者干员」点到「手动选择干员名单」；
            「调整干员名单」里选中她。设置都在面板的选项里。
        """
        from Script.Config import game_config
        from Script.Core import constant

        cid = self.npc(name)
        scene_name = self.world.scene(EXAM_ROOM).scene_name
        kernel_data.set_room_open(
            game_config.config_facility_open_name_to_cid[scene_name], True
        )
        self.walk(EXAM_ROOM)
        self.world.player.press(
            "调整体检日程",
            "否",
            "每年体检一次",
            "每月体检一次",
            "每周体检一次",
            "源石病患者干员",
            "全部干员",
            "调整干员名单",
            name,
            "返回",
            "返回",
            "返回",
        )
        self.instruct(constant.Instruct.PHYSICAL_CHECK_AND_MANAGE)
        self.show_panel()
        self.world.player.check_done()
        exam = importlib.import_module("Script.Modules.domains.physical_exam")
        setting = exam.settings()
        self.assertEqual(
            (setting[2], setting[3], setting[4]),
            (1, 3, 2),
            "定期体检、每天、手动名单",
        )
        self.assertEqual(exam.ids(exam.CHOSEN), {cid})
        self.walk(DR_OFFICE)
        return cid

    def waiting(self) -> set[int]:
        """
        正在等待体检的干员
        Return arguments:
        set -- 角色id
        """
        exam = importlib.import_module("Script.Modules.domains.physical_exam")
        return exam.ids(exam.WAITING)

    def sleep_through_midnight(self) -> None:
        """
        博士 23:00 回博士房间睡 8 小时，午夜结算（含体检抽签）在睡眠中进行；醒来后回博士办公室
        Keyword arguments:
        无
        Return arguments:
        无
        """
        from Script.Design import game_time

        from Script.Core import constant

        today = game_time.now().day
        self.wait_until_hour(23)
        self.walk(DR_ROOM)
        self.world.player.press("8小时", "确定")
        self.instruct(constant.Instruct.SLEEP)
        self.show_panel()
        self.world.player.check_done()
        self.assertNotEqual(game_time.now().day, today, "博士睡过了午夜")
        self.walk(DR_OFFICE)

    def wait_until_hour(self, hour: int) -> None:
        """
        用「等待五分钟」推进到当天的某个整点之后
        Keyword arguments:
        hour -- 整点
        Return arguments:
        无
        """
        from Script.Design import game_time

        self.assertTrue(
            self.wait_until(lambda: game_time.now().hour >= hour, 24 * 60)
        )

    def record_picks(self, cid: int) -> list:
        """
        之后该角色每次经 handle_npc_ai.choose_state_machine 选出状态机时，记下 (此刻该角色的行为开始时间, 状态机id)。
        选择与开始在同一步里，此刻的行为开始时间是上一个行动的。不选新行动（None）时不记。这个替换在测试结束时撤销
        Keyword arguments:
        cid -- 角色id
        Return arguments:
        list -- 记录列表，按选择的顺序追加
        """
        from Script.Design import handle_npc_ai
        from Script.Kernel import contract

        picks = []
        choose_decision = handle_npc_ai.choose_decision

        def recorder(
            character_id: int, view: contract.ReadView
        ) -> int | str | None:
            """
            记录型包装：照常选出决策，记下该角色选出的决策标识
            Keyword arguments:
            character_id -- 角色id
            Return arguments:
            int | str | None -- 选出的决策标识
            """
            decision_id = choose_decision(character_id, view)
            if character_id == cid and decision_id is not None:
                picks.append((activity.behavior(cid).start_time, decision_id))
            return decision_id

        self.enterContext(
            mock.patch.object(handle_npc_ai, "choose_decision", recorder)
        )
        return picks

    def fill_exam_room(self) -> list:
        """
        招募 10 名新干员并把她们带进体检科：新干员原地等待 30 分钟，这段时间里体检科（Room_Area 0，上限 10 人）满员
        Keyword arguments:
        无
        Return arguments:
        list -- 新干员的角色id
        """
        from Script.Design import character_handle, map_handle

        recruits = sorted(
            cid
            for cid in identity.table()
            if cid and cid not in kernel_data.domain("roster").active()
        )[:10]
        for cid in recruits:
            with kernel_data.writing():
                character_handle.get_new_character(cid)
            self.world.move(cid, EXAM_ROOM)
        self.assertTrue(
            map_handle.judge_scene_is_full(
                map_handle.get_map_system_path_str_for_list(EXAM_ROOM)
            )
        )
        return recruits
