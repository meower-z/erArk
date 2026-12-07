"""
医疗部收费、调剂柜、住院生命周期与存档迁移测试
================================================
覆盖收费系数等级边界与指数刷新/线性收入曲线、锁定合同价、毫单位调剂柜原子配药、
住院缺药转院与日间查房隔离、冻结日报渲染、手术候选医生编号匹配以及 v34->v35 幂等迁移。
"""

import copy
import math
from unittest import mock

from Script.Config import game_config
from Script.Design import handle_ability
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    chara_life,
    facility,
    medical,
    medical_patient,
    warehouse,
)
from Script.Modules.gameplay_resolution import achievement_service
from Script.Modules.gameplay_resolution import (
    medical_diagnose_treatment as diagnose_tx,
    medical_management_service as mgmt,
)
from Script.Modules.gameplay_resolution import working
from Script.Modules.save_load import migrate_medical, upgrade
from Script.System.Medical_System import (
    log_system,
    medical_constant as mc,
    medical_dispenser,
    medical_player_diagnose_function,
    medical_pricing,
    medical_service,
)
from tests.fast.base import FastTestCase

S = mc.MedicalPatientState
"""病人状态枚举简写。"""


class MedicalRedesignTest(FastTestCase):
    """医疗部重设计核心行为与迁移回归测试集。"""

    def setUp(self) -> None:
        """初始化工作区、角色与干净的医疗部状态。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.doc_a = self.world.chara(1, "甲医生")
        self.doc_b = self.world.chara(2, "乙医生")
        self.enterContext(working.based_on(core.state()))
        facility.set_level(mc.MEDICAL_FACILITY_ID, 5)
        medical_service.init_medical_department_data()
        with medical.editing() as state:
            state.today = {}
            state.hospitalized = {}
            state.opened_milli = {
                rid: 0 for rid in mc.ALL_MEDICINE_RESOURCE_IDS
            }
            state.income_today = 0
            state.income_total = 0
            state.weekly_weighted_treatment = 0
            state.daily_counters = mc.MedicalDailyCounters()
            state.recent_reports = []
            state.surgery_records = []
            state.price_ratio_percent = 100
            state.new_price_ratio_percent = 0
        for rid in mc.ALL_MEDICINE_RESOURCE_IDS:
            warehouse.set(rid, 0)
        warehouse.set(1, 0)

    def test_pricing_bounds_precision_curve_and_contract_lock(self) -> None:
        """验证 Lv1..Lv5 收费边界、整数百分点防漂移、指数刷新/线性收入及合同价锁定。"""
        expected_bounds = {
            1: (60, 140),
            2: (55, 150),
            3: (50, 200),
            4: (40, 250),
            5: (20, 300),
        }
        for lv, bounds in expected_bounds.items():
            cfg = game_config.config_medical_hospital_level[lv]
            self.assertEqual(medical_pricing.price_bounds_percent(cfg), bounds)

        for _ in range(30):
            mgmt.adjust_price_ratio(10)
        self.assertEqual(medical.state().new_price_ratio_percent, 300)
        self.assertEqual(medical_service.get_new_medical_price_ratio(), 3.0)
        for _ in range(40):
            mgmt.adjust_price_ratio(-10)
        self.assertEqual(medical.state().new_price_ratio_percent, 20)
        self.assertEqual(medical_service.get_new_medical_price_ratio(), 0.2)

        self.assertAlmostEqual(
            medical_pricing.refresh_multiplier(2.0),
            math.exp(-medical_pricing.DEMAND_DECAY_K * 1.0),
        )
        self.assertAlmostEqual(medical_pricing.income_multiplier(2.5), 2.5)
        self.assertAlmostEqual(medical_pricing.income_multiplier(9.9), 3.0)

        preview = medical_service.predict_medical_patient_refresh(
            price_ratio=2.0, level=5
        )
        self.assertEqual(preview["income_multiplier"], 2.0)
        self.assertEqual(
            preview["predicted_count"],
            float(
                int(
                    math.floor(
                        200 * math.exp(-medical_pricing.DEMAND_DECAY_K * 1.0)
                    )
                )
            ),
        )

        with medical.editing() as state:
            state.price_ratio_percent = 120
        sev = game_config.config_medical_severity[1]
        patient = medical_patient.MedicalPatient(
            patient_id=10,
            severity_level=1,
            state=S.REFRESHED,
            contract_price_percent=120,
            need_resources={21: 0.5},
        )
        with medical.editing() as state:
            state.price_ratio_percent = 300
        self.assertEqual(
            medical_service.estimate_patient_diagnose_income(patient),
            int(round(float(sev.diagnose_income) * 1.2)),
        )
        summary = (
            medical_player_diagnose_function.estimate_patient_treatment_summary(
                patient
            )
        )
        self.assertEqual(summary["price_ratio"], 1.2)
        self.assertEqual(summary["income_multiplier"], 1.2)

    def test_atomic_dispenser_billing_and_no_timeout_leak(self) -> None:
        """验证毫单位调剂柜原子配药、精确剂量计费、多瓶开封及超时离院零泄漏。"""
        warehouse.set(21, 1)
        warehouse.set(22, 0)
        patient = medical_patient.MedicalPatient(
            patient_id=20,
            severity_level=1,
            state=S.WAITING_MEDICATION,
            contract_price_percent=150,
            need_resources={21: 0.4, 22: 0.25},
        )
        with medical.editing():
            ok = medical_service.try_consume_medicine(patient)
        self.assertFalse(ok)
        self.assertEqual(warehouse.stock().get(21), 1)
        self.assertEqual(medical.state().opened_milli[21], 0)
        self.assertEqual(medical.state().income_today, 0)
        self.assertEqual(patient.need_resources[21], 0.4)
        self.assertEqual(patient.last_consumed_units, {})

        warehouse.set(21, 3)
        warehouse.set(22, 1)
        patient.need_resources = {21: 2.35, 22: 0.25}
        with medical.editing():
            ok = medical_service.try_consume_medicine(patient)
        self.assertTrue(ok)
        self.assertEqual(warehouse.stock().get(21), 0)
        self.assertEqual(warehouse.stock().get(22), 0)
        self.assertEqual(medical.state().opened_milli[21], 650)
        self.assertEqual(medical.state().opened_milli[22], 750)
        self.assertEqual(patient.last_consumed_units, {21: 2.35, 22: 0.25})
        self.assertEqual(patient.medicine_consumed_units, {21: 2.35, 22: 0.25})

        sev = game_config.config_medical_severity[1]
        p21 = float(game_config.config_resouce[21].price)
        p22 = float(game_config.config_resouce[22].price)
        expected_income = int(
            round(
                (p21 * 2.35 + p22 * 0.25)
                * float(sev.medicine_income_ratio)
                * 1.5
            )
        )
        self.assertEqual(medical.state().income_today, expected_income)
        counters = medical.state().daily_counters
        assert counters is not None
        self.assertAlmostEqual(counters.medicine_consumed[21], 2.35)
        self.assertAlmostEqual(counters.medicine_consumed[22], 0.25)

        leaver = medical_patient.MedicalPatient(
            patient_id=21,
            severity_level=0,
            state=S.WAITING_MEDICATION,
            clinic_waiting_days=5,
            need_resources={21: 0.9},
        )
        with medical.editing() as state:
            state.today = {21: leaver}
        with mock.patch.object(achievement_service, "settle_and_notify"):
            medical_service.settle_medical_department(draw_flag=False)
        self.assertNotIn(21, medical.state().today)
        self.assertEqual(medical.state().opened_milli[21], 650)

    def test_hospital_lifecycle_transfer_and_daytime_ward_round(self) -> None:
        """验证住院正常扣药、缺药底薪、连续缺药超限转院及日间查房不推进天数/底薪。"""
        doctor = self.doc_a
        chara_life.work_type.set(doctor.cid, 62)
        abilities.ability(doctor.cid)[mc.MEDICAL_ABILITY_ID] = 6
        sev1 = game_config.config_medical_severity[1]

        ward_patient = medical_patient.MedicalPatient(
            patient_id=30,
            severity_level=1,
            state=S.HOSPITALIZED,
            contract_price_percent=150,
            assigned_hospital_doctor_id=doctor.cid,
            need_resources={21: 0.5},
        )
        chara_life.medical_patient_id.set(doctor.cid, 30)
        with medical.editing() as state:
            state.hospitalized = {30: ward_patient}
            state.price_ratio_percent = 300

        outcome = medical_service.conduct_ward_round(doctor)
        self.assertFalse(outcome["success"])
        self.assertEqual(outcome["result"], "pending")
        self.assertEqual(medical.state().hospitalized[30].stay_days, 0)
        self.assertEqual(
            medical.state().hospitalized[30].missed_medicine_days, 0
        )
        self.assertEqual(medical.state().income_today, 0)

        expected_base = int(round(float(sev1.hospital_base_income) * 1.5))
        for day in range(1, 5):
            with medical.editing():
                res = medical_service.process_single_hospitalized_patient(
                    medical.state().hospitalized[30],
                    lambda p: medical_service.try_consume_medicine(
                        p, is_hospitalized=True
                    ),
                    is_daily_settlement=True,
                )
            self.assertEqual(res["result"], "pending")
            self.assertEqual(res["income_delta"], expected_base)
            self.assertEqual(medical.state().hospitalized[30].stay_days, day)
            self.assertEqual(
                medical.state().hospitalized[30].missed_medicine_days, day
            )

        with medical.editing():
            transfer = medical_service.process_single_hospitalized_patient(
                medical.state().hospitalized[30],
                lambda p: medical_service.try_consume_medicine(
                    p, is_hospitalized=True
                ),
                is_daily_settlement=True,
            )
        self.assertTrue(transfer["discharged"])
        self.assertEqual(transfer["result"], "transferred_shortage")
        self.assertEqual(transfer["income_delta"], 0)
        self.assertNotIn(30, medical.state().hospitalized)
        self.assertEqual(medical.state().weekly_weighted_treatment, 0)
        self.assertEqual(chara_life.medical_patient_id(doctor.cid), 0)

        sev0 = game_config.config_medical_severity[0]
        cured_patient = medical_patient.MedicalPatient(
            patient_id=31,
            severity_level=0,
            state=S.HOSPITALIZED,
            contract_price_percent=200,
            missed_medicine_days=2,
            need_resources={21: 0.2},
        )
        warehouse.set(21, 1)
        with medical.editing() as state:
            state.hospitalized = {31: cured_patient}
            state.income_today = 0
        with medical.editing():
            done = medical_service.process_single_hospitalized_patient(
                medical.state().hospitalized[31],
                lambda p: medical_service.try_consume_medicine(
                    p, is_hospitalized=True
                ),
                is_daily_settlement=True,
            )
        self.assertTrue(done["discharged"])
        self.assertEqual(done["result"], "discharged")
        self.assertNotIn(31, medical.state().hospitalized)
        p21 = float(game_config.config_resouce[21].price)
        med_ratio = float(
            sev0.hospital_success_income_ratio or sev0.medicine_income_ratio
        )
        expected_med = int(round(p21 * 0.2 * med_ratio * 2.0))
        expected_bonus = int(round(float(sev0.discharge_bonus) * 2.0))
        self.assertEqual(done["income_delta"], expected_med + expected_bonus)

    def test_frozen_daily_report_and_zero_consumption(self) -> None:
        """验证历史日报不受事后库存/调剂柜变更影响，缺口仅统计实时待药病人且零消耗输出 0.00。"""
        warehouse.set(21, 5)
        waiting = medical_patient.MedicalPatient(
            patient_id=40,
            severity_level=1,
            state=S.WAITING_MEDICATION,
            need_resources={22: 1.5},
        )
        with medical.editing() as state:
            state.today = {40: waiting}
            state.opened_milli = {21: 200, 22: 300, 23: 0, 24: 0}
        with mock.patch.object(achievement_service, "settle_and_notify"):
            settled = medical_service.settle_medical_department(draw_flag=False)
        report_entry = settled["report"]
        self.assertEqual(report_entry["inventory_detail"][21]["consumed"], 0.0)
        self.assertEqual(report_entry["inventory_detail"][21]["remain"], 5.2)
        self.assertEqual(report_entry["inventory_detail"][22]["shortage"], 1.2)
        before_text = log_system.render_medical_reports(
            [report_entry], draw_flag=False
        )
        self.assertIn("今日总消耗 0.00 单位", before_text)
        self.assertIn("缺口 1.20 单位", before_text)

        warehouse.set(21, 999)
        with medical.editing() as state:
            state.opened_milli = {21: 999, 22: 999, 23: 999, 24: 999}
        after_text = log_system.render_medical_reports(
            [report_entry], draw_flag=False
        )
        self.assertEqual(after_text, before_text)

    def test_surgery_candidates_match_doctor_cid_and_linear_income(
        self,
    ) -> None:
        """验证手术候选病人按 doctor.cid 精确匹配且手术与出院收益按单一线性合同价结算。"""
        doc_a = self.doc_a
        doc_b = self.doc_b
        abilities.ability(doc_a.cid)[mc.MEDICAL_ABILITY_ID] = 6
        abilities.ability(doc_b.cid)[mc.MEDICAL_ABILITY_ID] = 6
        for rid in mc.ALL_MEDICINE_RESOURCE_IDS:
            warehouse.set(rid, 20)

        p_mine = medical_patient.MedicalPatient(
            patient_id=50,
            severity_level=2,
            state=S.HOSPITALIZED,
            need_surgery=True,
            assigned_hospital_doctor_id=doc_a.cid,
            contract_price_percent=150,
        )
        p_other = medical_patient.MedicalPatient(
            patient_id=51,
            severity_level=2,
            state=S.HOSPITALIZED,
            need_surgery=True,
            assigned_hospital_doctor_id=doc_b.cid,
            contract_price_percent=150,
        )
        with medical.editing() as state:
            state.hospitalized = {50: p_mine, 51: p_other}
            state.price_ratio_percent = 300

        candidates = medical_service.get_surgery_candidate_patient_ids(doc_a)
        self.assertEqual([p.patient_id for p in candidates], [50])

        sev2 = game_config.config_medical_severity[2]
        adjust = float(handle_ability.get_ability_adjust(6))
        expected_surgery = int(
            round(
                float(sev2.diagnose_income)
                * float(sev2.hospital_success_income_ratio or 1.0)
                * adjust
                * 1.5
            )
        )
        self.assertTrue(medical_service.attempt_surgery(50, doc_a))
        self.assertEqual(medical.state().income_today, expected_surgery)

    def test_v34_to_v35_migration_is_exact_and_idempotent(self) -> None:
        """验证 v34->v35 存档迁移对异常高倍率、膨胀累加器与住院病人字段迁移精确且幂等。"""
        self.assertEqual(upgrade.CURRENT, 35)
        self.assertIs(
            upgrade.STEPS[34],
            migrate_medical.migrate_v34_medical_pricing_and_dispenser,
        )
        v34_doc = {
            "version": 34,
            "data": {
                "base.medical": {
                    "price_ratio": 9.999999999999982,
                    "new_price_ratio": 0.0,
                    "accumulator": {"21": 0.1836, "22": 109.7873},
                    "income_total": 12345,
                },
                "base.medical_clinic": {
                    "1": {
                        "patient_id": 1,
                        "price_ratio": 0.0,
                        "medicine_recorded": {"21": 0.5},
                        "medicine_progress": {"21": 0.5},
                    }
                },
                "base.medical_ward": {
                    "924": {
                        "patient_id": 924,
                        "price_ratio": 1.2000000000000002,
                        "stay_days": 66,
                        "medicine_recorded": {"22": 0.02},
                        "medicine_progress": {"21": 0.075},
                    }
                },
            },
        }
        migrated_once = (
            migrate_medical.migrate_v34_medical_pricing_and_dispenser(
                copy.deepcopy(v34_doc)
            )
        )
        med = migrated_once["data"]["base.medical"]
        self.assertEqual(med["price_ratio_percent"], 300)
        self.assertEqual(med["new_price_ratio_percent"], 0)
        self.assertEqual(med["opened_milli"], {})
        self.assertNotIn("price_ratio", med)
        self.assertNotIn("new_price_ratio", med)
        self.assertNotIn("accumulator", med)

        ward_p = migrated_once["data"]["base.medical_ward"]["924"]
        self.assertEqual(ward_p["contract_price_percent"], 120)
        self.assertEqual(ward_p["missed_medicine_days"], 0)
        self.assertNotIn("price_ratio", ward_p)
        self.assertNotIn("medicine_recorded", ward_p)
        self.assertNotIn("medicine_progress", ward_p)

        clinic_p = migrated_once["data"]["base.medical_clinic"]["1"]
        self.assertEqual(clinic_p["contract_price_percent"], 300)
        self.assertEqual(clinic_p["missed_medicine_days"], 0)

        migrated_twice = (
            migrate_medical.migrate_v34_medical_pricing_and_dispenser(
                copy.deepcopy(migrated_once)
            )
        )
        self.assertEqual(migrated_twice, migrated_once)

        plan = medical_dispenser.plan_atomic_dispense(
            {21: 0.25}, {21: 0}, {21: 300}, (21,)
        )
        self.assertTrue(plan.can_dispense)
        self.assertEqual(plan.bottles_to_open, {})
        self.assertEqual(plan.next_opened_milli[21], 50)

    def test_diagnose_inventory_includes_opened_milli_and_discharge_clears_surgery(
        self,
    ) -> None:
        """验证诊疗库存纳入调剂柜余量、读价格无副作用且出院清空手术医生绑定。"""
        with medical.editing() as state:
            state.price_ratio_percent = 0
            state.opened_milli = {21: 700}
        warehouse.set(21, 0)
        self.assertEqual(medical_service.get_medical_price_ratio_percent(), 100)
        self.assertEqual(medical.state().price_ratio_percent, 0)

        inv = diagnose_tx.inventory()
        self.assertAlmostEqual(inv[21], 0.7, places=3)
        covered = medical_patient.MedicalPatient(
            patient_id=301, severity_level=0, need_resources={21: 0.5}
        )
        self.assertEqual(diagnose_tx.shortage_lines(covered), [])
        short = medical_patient.MedicalPatient(
            patient_id=302, severity_level=0, need_resources={21: 1.0}
        )
        lines = diagnose_tx.shortage_lines(short)
        self.assertEqual(len(lines), 1)
        self.assertIn("0.30", lines[0])
        self.assertIn("0.70", lines[0])

        doctor = self.doc_a
        ward_p = medical_patient.MedicalPatient(
            patient_id=303,
            severity_level=2,
            state=S.HOSPITALIZED,
            assigned_hospital_doctor_id=doctor.cid,
        )
        with medical.editing() as state:
            state.hospitalized = {303: ward_p}
        chara_life.medical_patient_id.set(doctor.cid, 303)
        chara_life.surgery_patient_id.set(doctor.cid, 303)
        with medical.editing():
            medical_service.discharge_patient(
                ward_p, bonus_income=0, cured=False
            )
        self.assertEqual(chara_life.medical_patient_id(doctor.cid), 0)
        self.assertEqual(chara_life.surgery_patient_id(doctor.cid), 0)
        self.assertEqual(ward_p.assigned_hospital_doctor_id, 0)
