# -*- coding: UTF-8 -*-
"""
按需派生的岗位名册与读档兼容
============================
- 岗位名册、产线工人与在岗人数随岗位和在编状态即时变化，覆盖改岗、离归队、访客离舰与清除。
- 岗位名册的岗位id与角色id均按升序排列，与刷新无关。
- 开局编队指派岗位并反复取消、重新勾选干员时，岗位名册与在岗人数即时跟随在编状态。
- 打开七个人员管理界面均不写入状态，存在缺失主负责人时按空缺显示而不报错。
- 主交易员移除或改岗后，报价、交易员管理与自动交易设置均视其为空缺，每日自动交易停止。
- 医生外勤离归队或访客离舰时，名单、医疗能力、床位上限、住院收治与分科同步更新，
  暂离医生保留分科记录而永久离舰者清除。
- 读入版本 28 旧存档时升级丢弃 base.work 与产线 workers 项，解码后名册由角色状态派生。
- 读入含离舰医生的版本 28 旧存档时，读档步骤同步刷新医生名单、能力与床位并拒绝超限住院。
- 读档修复一次处理丢失驻外标记的 131 外交官，在册补回驻在国、其余设为 132，
  再次读档无额外写入。
"""

import json
import sys
from types import SimpleNamespace
from unittest import mock

from Script.Core import flow_handle, save_handle
from Script.Config import game_config, normal_config
from Script.Design import basement, character_behavior, game_time
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import chara_life, diplomacy, economy, flags
from Script.Modules.domains import identity, production, recruit, roster
from Script.Modules.domains import medical, medical_patient, visitor, warehouse
from Script.Modules.domains import work
from Script.Modules.gameplay_resolution import actions, roster_lifecycle_service
from Script.Modules.gameplay_resolution import medical_department_service
from Script.Modules.gameplay_resolution import medical_management_service
from Script.Modules.gameplay_resolution import resource_exchange_service
from Script.Modules.gameplay_resolution import trade_service, visitor_service
from Script.Modules.gameplay_resolution import work_assignment_service, working
from Script.Modules.save_load import kernel_state, upgrade
from Script.System.Medical_System import medical_constant, medical_service
from Script.UI.Panel import agriculture_production_panel
from Script.UI.Panel import manage_assembly_line_panel, manage_dormitory_panel
from Script.UI.Panel import recruit_panel, trade_setting_panel
from tests import chara_abilities as ca
from tests import kernel_data
from tests.fast.base import FastTestCase

WIDTH = 120
""" 测试打开各基建面板时使用的窗口宽度 """
STAFF = {1025: 71, 3: 71, 70: 121, 9: 161, 12: 31, 5: 0}
""" 测试用干员角色id到岗位id的初始映射，覆盖招募、产线、舍管与无岗位 """
GONE = 999
""" 用于制造悬空主负责人场景的不存在角色id """
BASEMENT_PANEL = "Script.UI.Panel.manage_basement_panel"
""" 测试桩替换的基建管理面板模块路径 """
PLAIN = 11
""" 用于验证交易报价与自动交易设置空缺主交易员的资源id """
CLINICIAN = medical_constant.MedicalDoctorProfession.CLINICIAN.value
""" 门诊医生岗位编号（61） """
HOSPITALIST = medical_constant.MedicalDoctorProfession.HOSPITALIST.value
""" 住院医生岗位编号（62） """
CLINIC = medical_constant.SPECIALIZATION_ROLE_CLINIC
""" 门诊医生分科角色键 """
HOSPITAL = medical_constant.SPECIALIZATION_ROLE_HOSPITAL
""" 住院医生分科角色键 """


def hospital_severity() -> int:
    """
    查找首个需要住院治疗的病情等级编号
    Return arguments:
    int -- 配置中 require_hospitalization 为 1 的首个病情等级编号
    """
    table = game_config.config_medical_severity
    return next(k for k, v in table.items() if v.require_hospitalization == 1)


def fill_ward(count: int, severity: int) -> None:
    """
    向住院部写入指定数量住院病人（编号自 100 起），并在今日门诊放置 1 号待收治病人
    Keyword arguments:
    count -- 写入的住院病人数
    severity -- 病人病情等级编号
    """
    state = medical_constant.MedicalPatientState
    with medical.editing() as m:
        m.hospitalized = {
            pid: medical_patient.MedicalPatient(
                patient_id=pid,
                severity_level=severity,
                state=state.HOSPITALIZED,
            )
            for pid in range(100, 100 + count)
        }
        m.today = {
            1: medical_patient.MedicalPatient(
                patient_id=1, severity_level=severity, state=state.REFRESHED
            )
        }


def admit() -> bool:
    """
    在 medical.editing() 内尝试将 1 号门诊病人收入住院部
    Return arguments:
    bool -- 收治成功返回 True，受床位上限等条件拒绝时返回 False
    """
    with medical.editing():
        return medical_service.try_hospitalize(1)


def doctor_view(hospital: int) -> tuple[list[int], list[int], float, int]:
    """
    断言医疗概览与医生管理文本的住院医生人数及床位上限与医疗域一致，并返回当前医生状态
    Keyword arguments:
    hospital -- 预期的在编住院医生人数
    Return arguments:
    tuple -- (门诊医生id列表, 住院医生id列表, 住院医疗能力, 床位上限)
    """
    state = medical.state()
    limit = state.bed_limit
    overview = medical_department_service.overview_text()
    doctors = medical_management_service.doctor_text()
    for text in (overview, doctors):
        if f"住院医生：{hospital} 人" not in text:
            raise AssertionError(f"住院医生不是 {hospital} 人：{text}")
    if (
        f"/{limit} 张床位" not in overview
        or f"床位上限 {limit} 张" not in doctors
    ):
        raise AssertionError(f"床位上限不是 {limit}：{overview}{doctors}")
    return (
        state.clinic_doctor_ids,
        state.hospital_doctor_ids,
        state.hospital_doctor_power,
        limit,
    )


def _back(return_list: list[str], *args: object) -> str:
    """
    模拟界面选项输入，断言按钮列表包含「返回」并直接返回该选项
    Keyword arguments:
    return_list -- 面板呈现的按钮文案列表
    args -- 忽略的额外位置参数
    Return arguments:
    str -- 固定返回「返回」
    """
    if "返回" not in return_list:
        raise AssertionError(f"按钮里没有「返回」：{return_list}")
    return "返回"


class DerivedRosterTest(FastTestCase):
    """验证岗位名册即时派生、编号升序、开局选人跟随以及七个管理界面零写入"""

    def setUp(self) -> None:
        """初始化博士与 STAFF 中的六名在编干员，并写入各自初始岗位"""
        super().setUp()
        self.world.chara(0, "博士")
        for cid, job in STAFF.items():
            self.world.chara(cid, f"干员{cid}")
            kernel_data.put(chara_life.work_type.set, cid, job)

    def test_rosters_follow_roster_and_jobs(self) -> None:
        """验证改岗、外勤离舰与归队、访客离舰及角色清除后，岗位名册、产线工人与在岗人数即时更新"""
        self.enterContext(working.based_on(core.state()))
        self.assertEqual(work.roster(71), (3, 1025))
        self.assertEqual(production.workers("assembly"), [70])
        self.assertEqual(work.people_now(), 5)
        chara_life.work_type.set(5, 121)
        flags.set(70, field_commission=1)
        roster_lifecycle_service.chara_off_line(70)
        self.assertEqual(production.workers("assembly"), [5])
        roster_lifecycle_service.chara_on_line(70, game_time.now())
        self.assertEqual(production.workers("assembly"), [5, 70])
        visitor.arrive(1025, game_time.now())
        flags.set(1025, vistor=1)
        visitor_service.visitor_leave(1025)
        roster.discard(9)
        identity.discard(9)
        self.assertEqual(work.roster(71), (3,))
        self.assertEqual(production.workers("herb_garden"), [])
        self.assertEqual(work.people_now(), 4)

    def test_order_is_by_id(self) -> None:
        """验证刷新后岗位名册的岗位id键与角色id元组均按升序排列"""
        kernel_data.written(basement.update_work_people)
        self.assertEqual(work.roster(71), (3, 1025))
        self.assertEqual(list(work.rosters()), [0, 31, 71, 121, 161])

    def test_creator_assign_then_deselect(self) -> None:
        """验证开局编队指派岗位后，取消勾选与重新勾选干员时岗位名册与在岗人数即时同步"""
        self.enterContext(working.based_on(core.state()))
        roster.remove(5)
        roster.add(5)
        work_assignment_service.assign_work(5, 71)
        self.assertEqual(work.roster(71), (3, 5, 1025))
        roster.remove(5)
        self.assertEqual(work.roster(71), (3, 1025))
        self.assertEqual(work.people_now(), 5)
        roster.add(5)
        self.assertEqual(work.roster(71), (3, 5, 1025))

    def test_staff_panels_write_nothing(self) -> None:
        """验证存在缺失主负责人时，打开七个人员管理界面均不产生状态写入且交易员名册可读"""
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))
        stub = SimpleNamespace(change_npc_work_out=mock.MagicMock())
        self.enterContext(mock.patch.dict(sys.modules, {BASEMENT_PANEL: stub}))
        res_type = trade_service.get_trade_resource_types()[-1]
        with kernel_data.writing():
            recruit.open_lines([0])
            production.set_line("assembly", 0, main=GONE)
            production.set_line("herb_garden", 0, main=GONE)
            recruit.set_line(0, main=GONE)
            economy.set_main_trader(res_type, GONE)
            chara_life.work_type.set(5, 111)
        panels = {
            "traders": lambda: trade_setting_panel.manage_traders(WIDTH),
            "main_trader": lambda: trade_setting_panel.assign_main_trader(
                res_type
            ),
            "recruit": recruit_panel.Recruit_Panel(WIDTH).select_npc_position,
            "assembly": manage_assembly_line_panel.Manage_Assembly_Line_Panel(
                WIDTH
            ).select_npc_position,
            "agriculture": agriculture_production_panel.Agriculture_Production_Panel(
                WIDTH
            ).select_agri_position,
            "work": work_assignment_service.refresh_groups,
            "dormitory": lambda: manage_dormitory_panel.Manage_Dormitory_Panel(
                WIDTH
            )._appoint_manager_for_layer(1),
        }
        for name, open_panel in panels.items():
            with self.subTest(name):
                with working.based_on(core.state()) as buffer:
                    open_panel()
                    self.assertEqual(buffer.effects(), ())
        self.assertEqual(work.roster(111), (5,))

    def test_trade_screens_agree_on_vacant_leads(self) -> None:
        """
        验证主交易员移除或改岗后，报价、交易员管理与自动交易设置均视其为空缺且不报错，
        每日自动交易亦随之停止
        """
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))
        texts: list[str] = []
        draw_text = mock.patch.object(
            trade_setting_panel,
            "draw_text",
            lambda text, *a: texts.append(text),
        )
        self.enterContext(draw_text)
        res_type = game_config.config_resouce[PLAIN].type
        leave = {
            "deleted": lambda: (roster.discard(1025), identity.discard(1025)),
            "reassigned": lambda: chara_life.work_type.set(1025, 131),
        }
        for name, step in leave.items():
            with self.subTest(name), working.based_on(core.state()):
                for cid in (3, 1025):
                    chara_life.work_type.set(cid, economy.TRADER_WORK)
                economy.set_main_trader(res_type, 1025)
                sell = {
                    "sell_on": True,
                    "sell_stock": 0,
                    "sell_price_percent": 1,
                }
                economy.set_auto_trade(
                    PLAIN, {**economy.auto_trade(PLAIN), **sell}
                )
                warehouse.set(PLAIN, 10)
                self.assertTrue(trade_service.auto_trade_resources())
                warehouse.set(PLAIN, 10)
                step()
                texts.clear()
                quote = resource_exchange_service.quote(PLAIN, 0)
                rows = dict(resource_exchange_service.roster().rows)
                trade_setting_panel.auto_trade_setting(WIDTH, PLAIN)
                self.assertEqual((quote.main_id, quote.main_name), (0, None))
                self.assertEqual(quote.sub_names, ("干员3",))
                self.assertEqual(rows[res_type], "空缺")
                self.assertIn("尚未任命主交易员", texts[0])
                self.assertEqual(trade_service.auto_trade_resources(), [])
                self.assertEqual(warehouse.amount(PLAIN), 10)

    def test_doctors_follow_departure_and_return(self) -> None:
        """
        验证医生外勤离归队与访客离舰后，名单、医疗能力、床位上限、住院收治与分科展示同步更新，
        暂离医生保留分科记录而永久离舰者清除
        """
        severe = hospital_severity()
        general = medical_constant.SPECIALIZATION_GENERAL_KEY
        category = next(
            c["key"]
            for c in medical_service.get_specialization_categories()
            if c["key"] != general
        )
        with kernel_data.writing():
            chara_life.work_type.set(5, CLINICIAN)
            chara_life.work_type.set(12, HOSPITALIST)
            ca.ability(12)[medical_constant.MEDICAL_ABILITY_ID] = 4
            with medical.editing() as m:
                m.bed_modules = 1
            basement.update_work_people()
            with medical.editing():
                for role, cid in ((HOSPITAL, 12), (CLINIC, 5)):
                    medical_service.assign_doctor_specialization(
                        role, cid, category
                    )
        self.enterContext(working.based_on(core.state()))
        limit = medical.state().bed_limit
        fewer = limit - medical_constant.HOSPITAL_DOCTOR_BED_BONUS
        self.assertEqual(doctor_view(1), ([5], [12], 4.0, limit))
        fill_ward(fewer, severe)
        flags.set(12, field_commission=1)
        roster_lifecycle_service.chara_off_line(12)
        self.assertEqual(doctor_view(0), ([5], [], 0.0, fewer))
        self.assertFalse(admit())
        rows = medical_management_service.specialty_rows(HOSPITAL)
        self.assertNotIn("干员12", "".join(r.doctors for r in rows))
        specs = medical.state().doctor_specializations
        self.assertIn(12, specs[HOSPITAL][category])
        roster_lifecycle_service.chara_on_line(12, game_time.now())
        self.assertEqual(doctor_view(1), ([5], [12], 4.0, limit))
        specs = medical.state().doctor_specializations
        self.assertIn(12, specs[HOSPITAL][category])
        self.assertTrue(admit())
        visitor.arrive(5, game_time.now())
        flags.set(5, vistor=1)
        visitor_service.visitor_leave(5)
        self.assertEqual(doctor_view(1)[:2], ([], [12]))
        specs = medical.state().doctor_specializations
        self.assertNotIn(5, specs[CLINIC][category])


class RosterLoadTest(FastTestCase):
    """验证旧存档升级丢弃已存名册以及读档修复旧外交官数据的幂等性"""

    def setUp(self) -> None:
        """初始化测试干员、屏蔽读档副作用钩子并载入内核插件顺序"""
        super().setUp()
        self.world.chara(0, "博士")
        for cid, job in STAFF.items():
            self.world.chara(cid, f"干员{cid}")
            kernel_data.put(chara_life.work_type.set, cid, job)
        for module, name in (
            (save_handle, "install_save"),
            (save_handle, "exact_stats"),
            (character_behavior, "settle_player_target"),
        ):
            self.enterContext(mock.patch.object(module, name))
        self.enterContext(
            mock.patch.object(actions, "project", lambda game: game)
        )
        settings = normal_config.system_setting.base_setting
        self.enterContext(mock.patch.dict(settings, {14: 0}))
        core.load(load_order.LOAD_ORDER)

    def load(self) -> None:
        """以读档原因触发一次内核状态重置，运行已注册的读档修复"""
        core.reset_state(core.state(), {"cause": "load", "save": "1"})

    def test_old_save_drops_stored_rosters(self) -> None:
        """验证版本 28 存档升至当前版本时删去 base.work 与产线 workers 项，解码后名册由角色状态派生"""
        before = core.state()
        data = json.loads(json.dumps(kernel_state.encode(before)))
        data["version"] = 28
        data["data"]["base.work"] = {"71": [1025, 3], "121": [70, 4]}
        data["data"]["base.production"] = {
            "assembly": {"lines": {"0": production.IDLE}, "workers": [4]},
        }
        while data["version"] < upgrade.CURRENT:
            data = upgrade.STEPS[data["version"]](data)
            data["version"] += 1
        self.assertNotIn("base.work", data["data"])
        self.assertNotIn("workers", data["data"]["base.production"]["assembly"])
        game = kernel_state.decode(data, tagged=True)
        self.assertEqual(work.rosters(game), work.rosters(before))
        self.assertEqual(production.workers("assembly", game), [70])

    def test_v28_load_drops_away_doctor(self) -> None:
        """
        验证读入含外勤离舰医生的版本 28 旧存档时，读档步骤同步刷新医生名单、医疗能力与床位上限，
        超限住院请求被拒绝
        """
        with kernel_data.writing():
            chara_life.work_type.set(12, HOSPITALIST)
            with medical.editing() as m:
                m.bed_modules = 1
            basement.update_work_people()
        limit = medical.state().bed_limit
        fewer = limit - medical_constant.HOSPITAL_DOCTOR_BED_BONUS
        with kernel_data.writing():
            fill_ward(fewer, hospital_severity())
            flags.set(12, field_commission=1)
            roster.remove(12)
        self.assertEqual(medical.state().hospital_doctor_ids, [12])
        data = json.loads(json.dumps(kernel_state.encode(core.state())))
        data["version"] = 28
        while data["version"] < upgrade.CURRENT:
            data = upgrade.STEPS[data["version"]](data)
            data["version"] += 1
        game = kernel_state.decode(data, tagged=True)
        core.reset_state(game, {"cause": "load", "save": "1"})
        self.assertEqual(doctor_view(0)[1:], ([], 0.0, fewer))
        with working.based_on(core.state()):
            self.assertFalse(admit())

    def test_load_repairs_legacy_diplomats_once(self) -> None:
        """验证首次读档修复丢失驻外标记的外交官（在册补回驻在国，其余设为 132），再次读档状态不变"""
        posted, stale = 3, 1025
        country = max(game_config.config_birthplace)
        with kernel_data.writing():
            for cid in (posted, stale):
                chara_life.work_type.set(cid, 131)
            diplomacy.set_post(country, diplomat=posted)
        self.load()
        self.assertEqual(flags.get(posted, "in_diplomatic_visit"), country)
        self.assertEqual(chara_life.work_type(stale), 132)
        repaired = core.state()
        self.load()
        self.assertEqual(core.state(), repaired)
