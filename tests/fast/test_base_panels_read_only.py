# -*- coding: UTF-8 -*-
"""
基地面板只读与写端刷新测试
==========================
- PanelOpenTest：打开四张基地面板时不写状态且保留香薰疗愈次数。
- RosterRecomputeTest：外交任免、上下线、访客离舰、移除异常女儿、调试移除与幼女成长即时重算名册。
- LoadSyncTest：验证读档同步各线、香薰疗愈次数、岗位名册、产线工人与外交官数据，及升级刷新。
"""

import datetime
import sys
from types import SimpleNamespace
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import flow_handle, save_handle
from Script.Design import basement, character_behavior, game_time, map_handle
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import abilities, chara_life, country, diplomacy
from Script.Modules.domains import economy, facility, flags, maintenance
from Script.Modules.domains import medical, pregnancy, production, recruit
from Script.Modules.domains import relations, roster, tallies, visitor, work
from Script.Modules.gameplay_resolution import actions, daily_base_service
from Script.Modules.gameplay_resolution import debug_world_service
from Script.Modules.gameplay_resolution import nation_diplomacy_service as svc
from Script.Modules.gameplay_resolution import roster_lifecycle_service
from Script.Modules.gameplay_resolution import (
    resource_exchange_service as trade_svc,
)
from Script.Modules.gameplay_resolution import visitor_service, working
from Script.System.Education_System import education_constant
from Script.System.Pregnancy_System import pregnancy_constant
from Script.System.Pregnancy_System import pregnancy_handle
from Script.UI.Panel import agriculture_production_panel, building_panel
from Script.Test.Static_Check.check_registry import get_all_checks
from Script.UI.Panel import class_schedule_panel, recruit_panel
from tests import kernel_data
from tests.fast.base import FastTestCase

WIDTH = 120
""" 测试绘制面板时使用的界面宽度 """
HR = 7
""" 设施文职部的编号（7） """
ASSEMBLY = 12
""" 设施制造加工区的编号（12） """
COURTYARD = 16
""" 设施疗养庭院的编号（16） """
HERB = 41
""" 设施药田的编号（41） """
ENVOY = 1
""" 测试干员甲的角色编号（1） """
LOCAL = 2
""" 测试干员乙的角色编号（2） """
CHILD = 3
""" 测试女儿角色的角色编号（3） """
THIRD = 5
""" 测试干员丙的角色编号（5） """
COLUMBIA = 4
""" 哥伦比亚的出身地与国家编号（4） """
MAIN = 41
""" 哥伦比亚势力编号（41），用作驻外外交目标 """
HOME = 171
""" 炎国势力编号（171），用作罗德岛所在国本地外交目标 """
CLINICIAN = 61
""" 门诊医生的岗位编号（61） """
INVITER = 132
""" 邀请专员的岗位编号（132） """
PANELS = {
    "building": building_panel.Building_Panel,
    "agriculture": agriculture_production_panel.Agriculture_Production_Panel,
    "recruit": recruit_panel.Recruit_Panel,
    "education": class_schedule_panel.Education_Manage_Panel,
}
""" 参与只读验证的四张基地面板类映射（基建、农业生产、招募、教育管理） """


def _back(return_list: list[str], *args: object) -> str:
    """
    测试替身，替代 flow_handle.askfor_all 确认面板含「返回」按钮并直接返回「返回」。
    Keyword arguments:
    return_list -- list[str]，面板当前提供的可选按钮文本列表
    *args -- object，其余位置参数（忽略）
    Return arguments:
    str -- 固定返回 "返回"
    """
    if "返回" not in return_list:
        raise AssertionError(f"按钮里没有「返回」：{return_list}")
    return "返回"


class PanelOpenTest(FastTestCase):
    """验证打开四张基地面板不修改香薰疗愈次数且不写入游戏状态"""

    def setUp(self) -> None:
        """建好博士与干员，将疗养庭院升至 5 级并消耗 1 次香薰疗愈，拦截输入为返回"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(ENVOY, "干员")
        kernel_data.set_facility_level(COURTYARD, 5)
        kernel_data.written(basement.get_base_updata)
        kernel_data.written(basement.update_work_people)
        kernel_data.written(daily_base_service.settle_aromatherapy_sessions)
        kernel_data.put(tallies.add, tallies.AROMATHERAPY, -1)
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))

    def test_open_keeps_aromatherapy_and_writes_nothing(self) -> None:
        """疗养庭院 5 级用过 1 次香薰疗愈后，逐一打开四张面板均保持 2 次且无写入"""
        for name, panel in PANELS.items():
            with self.subTest(name):
                with working.based_on(core.state()) as buffer:
                    panel(WIDTH).draw()
                    self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)
                    self.assertEqual(buffer.effects(), ())


class RosterRecomputeTest(FastTestCase):
    """验证外交任免、上下线、访客离舰、移除异常女儿、调试移除与幼女成长均即时重算岗位名册"""

    def setUp(self) -> None:
        """建好博士、两名干员与女儿，填充国家数据，设置干员甲出身哥伦比亚并同步初始名册"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(ENVOY, "干员甲")
        self.world.chara(LOCAL, "干员乙")
        self.world.chara(CHILD, "女儿")
        self.enterContext(working.based_on(core.state()))
        country.fill()
        relations.birthplace.set(ENVOY, COLUMBIA)
        basement.update_work_people()

    def test_diplomat_rosters_without_panel(self) -> None:
        """本地任命外交官入外交名册，再次选择解除后回无工作名册，驻外任命后离开无工作名册"""
        svc.assign_diplomat(LOCAL, HOME)
        self.assertEqual(work.roster(svc.DIPLOMAT_WORK), (LOCAL,))
        svc.assign_diplomat(LOCAL, HOME)
        self.assertEqual(work.roster(svc.DIPLOMAT_WORK), ())
        self.assertIn(LOCAL, work.roster(0))
        svc.assign_diplomat(ENVOY, MAIN)
        self.assertNotIn(ENVOY, work.roster(0))

    def test_offline_operator_leaves_rosters(self) -> None:
        """招聘专员离线后离开招聘名册，重新上线后回到招聘名册"""
        chara_life.work_type.set(ENVOY, work.HR_WORK)
        basement.update_work_people()
        roster_lifecycle_service.chara_off_line(ENVOY)
        self.assertNotIn(ENVOY, work.roster(work.HR_WORK))
        roster_lifecycle_service.chara_on_line(ENVOY, game_time.now())
        self.assertIn(ENVOY, work.roster(work.HR_WORK))

    def test_grown_student_rosters_without_panel(self) -> None:
        """满成长天数的幼女触发成长为学员后，工作类型转为学生且进入学生岗位名册"""
        abilities.talent(CHILD)[102] = 1
        relations.father_id.set(CHILD, 0)
        relations.mother_id.set(CHILD, LOCAL)
        days = pregnancy_constant.GROW_TO_LOLI_DAY + 1
        born = game_time.now() - datetime.timedelta(days=days)
        pregnancy.update(CHILD, born_time=born)
        roster.discard(CHILD)
        pregnancy_handle.check_grow_to_loli(CHILD)
        student = education_constant.STUDENT_WORK_TYPE
        self.assertEqual(chara_life.work_type(CHILD), student)
        self.assertIn(CHILD, work.roster(student))

    def test_departed_visitor_leaves_trader_roster(self) -> None:
        """交易员访客离开罗德岛后，交易员名册与主交易员候选列表中都没有她"""
        chara_life.work_type.set(ENVOY, economy.TRADER_WORK)
        basement.update_work_people()
        visitor.arrive(ENVOY, game_time.now())
        visitor_service.visitor_leave(ENVOY)
        self.assertNotIn(ENVOY, work.roster(economy.TRADER_WORK))
        self.assertNotIn(ENVOY, trade_svc.candidates())

    def test_removed_daughter_leaves_trader_roster(self) -> None:
        """误入本存档的交易员女儿被移除后，交易员名册中没有她"""
        chara_life.work_type.set(CHILD, economy.TRADER_WORK)
        relations.father_id.set(CHILD, 0)
        basement.update_work_people()
        self.assertTrue(pregnancy_handle.remove_abnormal_daughter(CHILD))
        self.assertNotIn(CHILD, work.roster(economy.TRADER_WORK))

    def test_debug_removal_leaves_trader_roster(self) -> None:
        """调试接口将交易员从在编名册移除后，交易员名册中没有她"""
        chara_life.work_type.set(ENVOY, economy.TRADER_WORK)
        basement.update_work_people()
        debug_world_service.edit_global(1, [ENVOY, 0], 0, print)
        self.assertNotIn(ENVOY, work.roster(economy.TRADER_WORK))

    def test_each_posting_refreshes_once(self) -> None:
        """驻外任命在编干员、本地任命与召回驻外外交官各只重算一次岗位名册，且最终名册正确"""
        real = basement.update_work_people
        for cid, nation in ((ENVOY, MAIN), (LOCAL, HOME), (0, MAIN)):
            if not cid:
                flags.set(ENVOY, field_commission=1)
            with self.subTest(cid=cid, nation=nation):
                with mock.patch.object(
                    basement, "update_work_people", wraps=real
                ) as refresh:
                    svc.assign_diplomat(cid, nation)
                self.assertEqual(refresh.call_count, 1)
        self.assertEqual(work.roster(svc.DIPLOMAT_WORK), (LOCAL,))
        self.assertIn(ENVOY, work.roster(0))


class LoadSyncTest(FastTestCase):
    """验证读档同步各线、香薰次数、名册、产线工人与外交官，已同步存档不变，升级开线并重填"""

    def setUp(self) -> None:
        """建好博士，替身化装档、精确值、投影与交互对象步骤，关闭状态自检并载入游戏模块"""
        super().setUp()
        self.world.chara(0, "博士")
        for module, name in (
            (save_handle, "install_save"),
            (save_handle, "exact_stats"),
            (character_behavior, "settle_player_target"),
        ):
            self.enterContext(mock.patch.object(module, name))
        self.enterContext(
            mock.patch.object(actions, "project", lambda game: game)
        )
        panel = SimpleNamespace(setup=mock.MagicMock())
        self.enterContext(
            mock.patch.dict(sys.modules, {"Script.UI.Panel.new_round": panel})
        )
        settings = normal_config.system_setting.base_setting
        self.enterContext(mock.patch.dict(settings, {14: 0}))
        core.load(load_order.LOAD_ORDER)

    def load(self) -> None:
        """以读档原因触发一次内核 Reset"""
        core.reset_state(core.state(), {"cause": "load", "save": "1"})

    def test_load_opens_lines_by_level_keeps_aromatherapy(self) -> None:
        """四座设施升至 5 级且香薰疗愈剩 1 次时读档，各线按 5 级开齐且次数仍为 1"""
        for cid in (HR, ASSEMBLY, COURTYARD, HERB):
            kernel_data.set_facility_level(cid, 5)
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 1)
        self.load()
        self.assertEqual(sorted(recruit.lines()), [0, 1, 2, 3])
        self.assertEqual(sorted(production.lines("assembly")), [0, 1, 2, 3, 4])
        self.assertEqual(sorted(production.lines("herb_garden")), [0, 1, 2, 3])
        self.assertEqual(sorted(production.lines("green_house")), [0])
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 1)

    def test_load_fills_missing_aromatherapy(self) -> None:
        """疗养庭院 4 级且计数表未记录香薰疗愈次数时读档，读档后补为 2 次"""
        kernel_data.set_facility_level(COURTYARD, 4)
        game = core.state()
        names = [n for n in tallies.NAMES if n != tallies.AROMATHERAPY]
        kept = {n: tallies.get(n) for n in names}
        core.reset_state(core.with_value(game, None, tallies.KEY, kept))
        self.load()
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_load_keeps_spent_aromatherapy(self) -> None:
        """疗养庭院 5 级且香薰疗愈次数已用至 0 时读档并打开四张面板，次数始终为 0"""
        kernel_data.set_facility_level(COURTYARD, 5)
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 1)
        kernel_data.put(tallies.add, tallies.AROMATHERAPY, -1)
        self.load()
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 0)
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))
        for panel in PANELS.values():
            kernel_data.written(panel(WIDTH).draw)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 0)

    def test_load_rebuilds_stale_trader_roster(self) -> None:
        """两交易员（含主交易员）转驻外与本地外交官且未重算名册，读档后名册、候选与主交易员清空"""
        self.world.chara(ENVOY, "干员甲")
        self.world.chara(LOCAL, "干员乙")
        res_type = next(iter(game_config.config_resouce.values())).type
        with kernel_data.writing():
            country.fill()
            relations.birthplace.set(ENVOY, COLUMBIA)
            for cid in (ENVOY, LOCAL):
                chara_life.work_type.set(cid, economy.TRADER_WORK)
            basement.update_work_people()
            economy.set_main_trader(res_type, LOCAL)
        with mock.patch.object(basement, "update_work_people"):
            with kernel_data.writing():
                svc.assign_diplomat(ENVOY, MAIN)
                svc.assign_diplomat(LOCAL, HOME)
        traders = work.roster(economy.TRADER_WORK)
        self.assertEqual(sorted(traders), [ENVOY, LOCAL])
        self.load()
        self.assertEqual(work.roster(economy.TRADER_WORK), ())
        self.assertEqual(trade_svc.candidates(), [])
        self.assertEqual(economy.main_trader(res_type), 0)

    def test_load_syncs_production_workers(self) -> None:
        """生产工人驻外、药田转温室与离线工人回舰未重算时读档，三类工人名单同步且通过 ISLAND-11"""
        self.world.chara(ENVOY, "干员甲")
        self.world.chara(LOCAL, "干员乙")
        self.world.chara(THIRD, "干员丙")
        with kernel_data.writing():
            country.fill()
            relations.birthplace.set(ENVOY, COLUMBIA)
            for cid, kind in ((ENVOY, "assembly"), (THIRD, "assembly")):
                chara_life.work_type.set(cid, production.KINDS[kind])
            chara_life.work_type.set(LOCAL, production.KINDS["herb_garden"])
            roster.discard(THIRD)
            basement.update_work_people()
        with mock.patch.object(basement, "update_work_people"):
            with kernel_data.writing():
                svc.assign_diplomat(ENVOY, MAIN)
                chara_life.work_type.set(LOCAL, production.KINDS["green_house"])
                roster.add(THIRD)
        self.assertEqual(production.workers("assembly"), [ENVOY])
        self.load()
        self.assertEqual(production.workers("assembly"), [THIRD])
        self.assertEqual(production.workers("herb_garden"), [])
        self.assertEqual(production.workers("green_house"), [LOCAL])
        self.assertEqual(get_all_checks()["ISLAND-11"][1](), [])

    def test_load_repairs_legacy_diplomats(self) -> None:
        """两在编外交官均无驻在国标记时读档，在外交表内者补回标记，表外者转邀请专员并更新名册"""
        self.world.chara(ENVOY, "干员甲")
        self.world.chara(LOCAL, "干员乙")
        with kernel_data.writing():
            country.fill()
            for cid in (ENVOY, LOCAL):
                chara_life.work_type.set(cid, svc.DIPLOMAT_WORK)
            diplomacy.set_post(COLUMBIA, diplomat=ENVOY)
        self.load()
        self.assertEqual(flags.get(ENVOY, "in_diplomatic_visit"), COLUMBIA)
        self.assertEqual(chara_life.work_type(LOCAL), INVITER)
        self.assertEqual(work.roster(svc.DIPLOMAT_WORK), (ENVOY,))
        self.assertEqual(work.roster(INVITER), (LOCAL,))

    def test_clean_load_changes_nothing(self) -> None:
        """各线、计数、名册、产线工人与外交官已同步，玩家在编、交易员带检修且门诊空时读档不变"""
        self.world.chara(ENVOY, "干员甲")
        self.world.chara(LOCAL, "干员乙")
        self.world.chara(CHILD, "干员丁")
        self.world.chara(THIRD, "干员丙")
        office = map_handle.get_map_system_path_str_for_list(
            ["中枢", "博士办公室"]
        )
        with kernel_data.writing():
            country.fill()
            chara_life.work_type.set(ENVOY, economy.TRADER_WORK)
            chara_life.work_type.set(LOCAL, CLINICIAN)
            chara_life.work_type.set(THIRD, production.KINDS["assembly"])
            basement.get_base_updata()
            svc.assign_diplomat(CHILD, HOME)
            basement.update_work_people()
            roster.add(0)
            maintenance.set_place(ENVOY, office)
            with medical.editing() as m:
                m.clinic_doctor_ids = []
                m.clinic_doctor_power = 0.0
        before = core.state()
        self.assertEqual(work.roster(economy.TRADER_WORK), (ENVOY,))
        self.assertEqual(production.workers("assembly"), [THIRD])
        self.assertEqual(work.roster(svc.DIPLOMAT_WORK), (CHILD,))
        self.assertIn(0, roster.active())
        self.load()
        self.assertEqual(core.state(), before)

    def test_level_up_opens_lines_and_refills(self) -> None:
        """四座设施 3 级时调用 get_base_updata，按 3 级开齐各线并设香薰疗愈为 1 次"""
        with working.based_on(core.state()):
            for cid in (HR, ASSEMBLY, COURTYARD, HERB):
                facility.set_level(cid, 3)
            basement.get_base_updata()
            self.assertEqual(sorted(recruit.lines()), [0, 1])
            self.assertEqual(sorted(production.lines("assembly")), [0, 1, 2])
            self.assertEqual(sorted(production.lines("herb_garden")), [0, 1])
            self.assertEqual(sorted(production.lines("green_house")), [0])
            self.assertEqual(tallies.get(tallies.AROMATHERAPY), 1)
