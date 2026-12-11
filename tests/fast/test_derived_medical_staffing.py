# -*- coding: UTF-8 -*-
"""
医疗配员、能力总和与床位容量实时派生测试
==========================================
- 门诊医生外勤离舰立即退出统计与分科展示，刷新及调整他人分科后归队仍恢复已选分科。
- 已选分科的门诊医生改任其他岗位再调回，或任本土外交官免职后再调回，均回全科。
- 医生改任本土或驻外外交官后立即退出在岗医生、能力总和、床位与分科统计。
- 访客医生离开与角色退出名册并从身份表删去后立即退出配员、床位与分科统计。
- 满员病房因住院医生离舰超编时显示 M/M，住院人数低于配员容量前拒收新病人。
- 打开经营概览、医生管理与分科页时不写入医疗状态，且过滤无效医生编号。
- 读入带过期配员与床位字段的版本 28 存档时按在岗医生统计，外勤医生归队恢复分科。
- 版本 28 存档中 data 字段损坏时读档抛 SaveRefused 且内核状态不变。
"""

import json
import tempfile
from typing import Any
from unittest import mock

from Script.Core import save_handle
from Script.Design import basement, game_time
from Script.Kernel import core
from Script.Modules.domains import chara_life, country, facility, flags
from Script.Modules.domains import identity, medical, medical_patient, roster
from Script.Modules.domains import visitor
from Script.Modules.gameplay_resolution import (
    medical_department_service as dept,
)
from Script.Modules.gameplay_resolution import (
    medical_management_service as mgmt,
)
from Script.Modules.gameplay_resolution import nation_diplomacy_service
from Script.Modules.gameplay_resolution import roster_lifecycle_service
from Script.Modules.gameplay_resolution import visitor_service
from Script.Modules.domains import _store
from Script.Modules.gameplay_resolution import work_assignment_service as jobs
from Script.Modules.save_load import index
from Script.System.Medical_System import medical_constant as mc
from Script.System.Medical_System import medical_service
from tests import chara_abilities as ca
from tests import kernel_data, npc_templates
from tests.fast.base import FastTestCase

CLINIC = mc.SPECIALIZATION_ROLE_CLINIC
""" 门诊医生岗位键的简写常量 """
HOSPITAL = mc.SPECIALIZATION_ROLE_HOSPITAL
""" 住院医生岗位键的简写常量 """
GENERAL = mc.SPECIALIZATION_GENERAL_KEY
""" 全科分科键的简写常量 """
STAFF = {1: (61, 3), 2: (61, 2), 3: (62, 4), 4: (62, 1)}
""" 测试用四名医生配置，映射角色编号到 (岗位编号, 医疗能力等级) """
HOME = 171
""" 用于本土外交官测试的国家编号 """
ABROAD = 41
""" 用于驻外外交官测试的国家编号 """
SLOT = "derived_medical"
""" 版本 28 读档测试使用的存档槽位名称 """
FULL_STAFF = [
    "门诊医生：2 人（医疗能力总和 5） | 住院医生：2 人（医疗能力总和 5）",
    "门诊排队 0 人 | 等待用药 0 人 | 住院 0/14 张床位 | 今日收入 0 龙门币",
]
""" 四名测试医生全员在岗且无住院病人时的概览后两行预期文本 """


def patient(
    pid: int, state: mc.MedicalPatientState
) -> medical_patient.MedicalPatient:
    """
    构造病情等级为 2 的测试病人对象
    Keyword arguments:
    pid -- 病人编号
    state -- 病人状态枚举
    Return arguments:
    MedicalPatient -- 构造好的测试病人对象
    """
    return medical_patient.MedicalPatient(
        patient_id=pid, severity_level=2, state=state
    )


class StaffCase(FastTestCase):
    """医疗配员与床位派生测试基类，准备四名医生及共用断言辅助方法"""

    def setUp(self) -> None:
        """创建博士与四名测试医生角色并初始化分科键占位属性"""
        super().setUp()
        self.world.chara(0, "博士")
        for cid in STAFF:
            self.world.chara(cid, f"医生{cid}", adv=cid)
        self.key = ""

    def staff_up(self) -> None:
        """为四名医生设好岗位与医疗能力，将医疗部升至 3 级并清空病人表后记录测试分科键"""
        for cid, (job, level) in STAFF.items():
            kernel_data.put(chara_life.work_type.set, cid, job)
            ca.ability(cid)[mc.MEDICAL_ABILITY_ID] = level
        facility.set_level(mc.MEDICAL_FACILITY_ID, 3)
        medical_service.init_medical_department_data()
        basement.update_work_people()
        medical_service.init_medical_department_data(reset_runtime=False)
        with medical.editing() as m:
            m.today, m.hospitalized = {}, {}
        self.key = medical_service.get_specialization_categories()[1]["key"]

    def staff(self) -> list[str]:
        """
        返回经营概览文本中展示医生配员与队列床位的后两行
        Return arguments:
        list[str] -- 概览文本的第 2、3 行列表
        """
        return dept.overview_text().splitlines()[1:]

    def specialties(self, role: str) -> dict[str, list[int]]:
        """
        返回指定岗位下非空分科到在岗医生编号列表的映射
        Keyword arguments:
        role -- 门诊或住院岗位键
        Return arguments:
        dict[str, list[int]] -- 分科键到医生编号列表
        """
        return {
            row["category_key"]: row["doctor_ids"]
            for row in medical_service.get_doctor_specialization_overview(role)
            if row["doctor_ids"]
        }

    def leave(self, cid: int) -> None:
        """
        为指定角色设置外勤委托标记并使其退出在编名册
        Keyword arguments:
        cid -- 离舰角色编号
        """
        flags.set(cid, field_commission=1)
        roster_lifecycle_service.chara_off_line(cid)


class DerivedMedicalStaffingTest(StaffCase):
    """医疗配员、能力总和、分科保留、超编床位与只读界面测试"""

    def setUp(self) -> None:
        """建立当前状态缓冲区并完成四名医生的基础配员初始化"""
        super().setUp()
        self.enterContext(kernel_data.scratch())
        self.staff_up()

    def test_field_commission_keeps_specialty(self) -> None:
        """门诊医生外勤离舰后立即退出配员统计与分科展示，经刷新与他人分科调整后归队仍恢复已选分科"""
        mgmt.assign_doctor(mgmt.assign_target(CLINIC, self.key), 1)
        self.assertEqual(self.staff(), FULL_STAFF)
        self.leave(1)
        self.assertEqual(
            self.staff()[0],
            "门诊医生：1 人（医疗能力总和 2） | 住院医生：2 人（医疗能力总和 5）",
        )
        self.assertEqual(medical_service.list_role_doctors(CLINIC), [2])
        self.assertEqual(self.specialties(CLINIC), {GENERAL: [2]})
        self.assertNotIn(
            "医生1", "".join(r.doctors for r in mgmt.specialty_rows(CLINIC))
        )
        basement.update_work_people()
        mgmt.assign_doctor(mgmt.assign_target(CLINIC, self.key), 2)
        roster_lifecycle_service.chara_on_line(1, game_time.now())
        self.assertEqual(self.staff(), FULL_STAFF)
        self.assertEqual(self.specialties(CLINIC), {self.key: [1, 2]})
        self.assertEqual(medical_service.list_role_doctors(CLINIC), [1, 2])

    def test_reassigned_specialist_returns_to_general(self) -> None:
        """已选分科的门诊医生改任其他岗位再调回，或任本土外交官免职后再调回，均回全科"""
        country.fill()
        for cid in (1, 2):
            mgmt.assign_doctor(mgmt.assign_target(CLINIC, self.key), cid)
        jobs.assign_work(1, 21)
        jobs.assign_work(1, 61)
        nation_diplomacy_service.assign_diplomat(2, HOME)
        nation_diplomacy_service.assign_diplomat(0, HOME)
        jobs.assign_work(2, 61)
        self.assertEqual(self.staff(), FULL_STAFF)
        self.assertEqual(self.specialties(CLINIC), {GENERAL: [1, 2]})

    def test_diplomats_leave_duty_at_once(self) -> None:
        """医生改任本土或驻外外交官后立即退出在岗医生、能力总和、床位与分科统计"""
        country.fill()
        nation_diplomacy_service.assign_diplomat(2, HOME)
        self.assertTrue(roster.has(2))
        self.assertEqual(
            mgmt.doctor_text().splitlines()[0],
            "门诊医生：1 人 | 医疗能力总和 3",
        )
        nation_diplomacy_service.assign_diplomat(4, ABROAD)
        self.assertEqual(
            self.staff(),
            [
                "门诊医生：1 人（医疗能力总和 3） | 住院医生：1 人（医疗能力总和 4）",
                "门诊排队 0 人 | 等待用药 0 人 | 住院 0/12 张床位 | 今日收入 0 龙门币",
            ],
        )
        self.assertEqual(self.specialties(CLINIC), {GENERAL: [1]})
        self.assertEqual(self.specialties(HOSPITAL), {GENERAL: [3]})

    def test_departed_and_deleted_doctors_drop_out(self) -> None:
        """访客医生离开与角色退出名册并从身份表删去后立即退出配员、床位与分科统计"""
        visitor.arrive(1, game_time.now())
        flags.set(1, vistor=1)
        visitor_service.visitor_leave(1)
        roster.discard(3)
        identity.discard(3)
        self.assertEqual(
            mgmt.doctor_text().splitlines()[:3],
            [
                "门诊医生：1 人 | 医疗能力总和 2",
                "住院医生：1 人 | 医疗能力总和 1",
                "床位上限 12 张，当前占用 0 张",
            ],
        )
        self.assertEqual(self.specialties(CLINIC), {GENERAL: [2]})
        self.assertEqual(self.specialties(HOSPITAL), {GENERAL: [4]})

    def test_overcrowded_ward_admits_only_below_staffed_beds(self) -> None:
        """住院医生离舰导致满员病房超编时界面显示 M/M，住院人数降至配员容量以下前拒收新病人"""
        ward = {
            pid: patient(pid, mc.MedicalPatientState.HOSPITALIZED)
            for pid in range(1, 15)
        }
        with medical.editing() as m:
            m.hospitalized = ward
            m.today = {
                pid: patient(pid, mc.MedicalPatientState.IN_TREATMENT)
                for pid in (20, 21)
            }
        self.leave(4)
        self.assertIn("住院 14/14 张床位", self.staff()[1])
        with medical.editing():
            medical_service.discharge_patient(ward[1], bonus_income=0)
            self.assertFalse(medical_service.try_hospitalize(20))
        self.assertIn("住院 13/13 张床位", self.staff()[1])
        self.assertIn("床位上限 13 张，当前占用 13 张", mgmt.doctor_text())
        with medical.editing():
            for pid in (2, 3):
                medical_service.discharge_patient(ward[pid], bonus_income=0)
            self.assertTrue(medical_service.try_hospitalize(20))
            self.assertFalse(medical_service.try_hospitalize(21))
        self.assertIn("住院 12/12 张床位", self.staff()[1])

    def test_doctor_pages_open_without_writes(self) -> None:
        """打开经营概览、医生管理与分科分配页时不写入医疗部状态，且过滤无效医生编号"""
        with medical.editing() as m:
            m.doctor_specializations = {CLINIC: {self.key: [1, 9]}}
        before = _store.get(None, medical.KEY)
        rev_before = core.world().table_rev(medical.KEY)
        dept.overview_text()
        mgmt.doctor_text()
        for role in (CLINIC, HOSPITAL):
            mgmt.specialty_rows(role)
            mgmt.assign_target(role, self.key)
        self.assertEqual(core.world().table_rev(medical.KEY), rev_before)
        self.assertEqual(_store.get(None, medical.KEY), before)
        self.assertEqual(
            self.specialties(CLINIC), {self.key: [1], GENERAL: [2]}
        )


class LegacyMedicalSaveTest(StaffCase):
    """版本 28 存档升级与损坏存档拒绝测试"""

    def setUp(self) -> None:
        """将存档目录切至临时目录并准备好四名在岗医生与国家数据，模板表只留一个合成模板"""
        super().setUp()
        self.enterContext(npc_templates.only(npc_templates.template()))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))
        self.enterContext(mock.patch.object(core, "_events", []))
        with kernel_data.writing():
            self.staff_up()
            country.fill()

    def write_v28(self, change: Any) -> None:
        """
        写出当前存档后改写为版本 28 并套用自定义修改
        Keyword arguments:
        change -- 原地修改存档 JSON 对象的回调函数
        """
        save_handle.establish_save(SLOT)
        path = index.file(SLOT, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["version"] = 28
        change(data)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_v28_save_with_away_doctor_loads_on_duty_staff(self) -> None:
        """读入带过期配员与床位字段的版本 28 存档后立即按在岗医生统计，外勤医生归队恢复已选分科"""
        with kernel_data.writing():
            mgmt.assign_doctor(mgmt.assign_target(CLINIC, self.key), 1)
            self.leave(1)
        stale = {
            "clinic_doctor_ids": [1, 2],
            "clinic_doctor_power": 5.0,
            "hospital_doctor_ids": [3, 4, 9],
            "hospital_doctor_power": 5.0,
            "bed_limit": 99,
        }
        self.write_v28(lambda d: d["data"][medical.KEY].update(stale))
        save_handle.input_load_save(SLOT)
        self.enterContext(kernel_data.scratch())
        doctors, queue = self.staff()
        self.assertEqual(
            doctors,
            "门诊医生：1 人（医疗能力总和 2） | 住院医生：2 人（医疗能力总和 5）",
        )
        self.assertIn("住院 0/14 张床位", queue)
        self.assertEqual(self.specialties(CLINIC), {GENERAL: [2]})
        roster_lifecycle_service.chara_on_line(1, game_time.now())
        self.assertEqual(
            self.specialties(CLINIC), {self.key: [1], GENERAL: [2]}
        )

    def test_malformed_v28_save_is_refused(self) -> None:
        """版本 28 存档中 data 字段类型损坏时读档抛 SaveRefused 且内核状态保持不变"""
        self.write_v28(lambda d: d.update(data=[]))
        before = core.world().snapshot_with_index()
        with self.assertRaisesRegex(index.SaveRefused, SLOT):
            save_handle.input_load_save(SLOT)
        self.assertEqual(core.world().snapshot_with_index(), before)
