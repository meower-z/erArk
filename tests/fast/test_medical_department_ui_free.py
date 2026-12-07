"""
医疗部服务无界面测试
====================
在拦截 Script.UI 与 Script.Settle 的独立子进程中验证医疗部报表与管理两项服务可无界面运行。
"""

from typing import cast

from Script.Config import game_config
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import ChildRun, run_ui_free

UI_FREE_RUN = """
from Script.Kernel import core
from Script.Modules.domains import chara_life, facility, identity, medical, medical_patient, roster
from Script.Modules.gameplay_resolution import medical_department_service as dept
from Script.Modules.gameplay_resolution import medical_management_service as mgmt
from Script.Modules.gameplay_resolution import working
from Script.System.Medical_System import medical_constant as mc
from Script.System.Medical_System import medical_service
from Script.Modules.save_load import kernel_state
S = mc.MedicalPatientState
core.reset_state(core.GameState(kernel_state.first_clock(), {}, {}))
with working.based_on(core.state()):
    for cid, name in ((0, "doctor"), (1, "a"), (2, "b")):
        identity.put(identity.Identity(cid, name=name))
    medical_service.init_medical_department_data()
    with medical.editing() as m:
        m.today, m.hospitalized, m.opened_milli, m.surgery_records = {}, {}, {}, []
    texts = [dept.recent_reports_text(), dept.overview_cache_text(), dept.pending_text(),
        dept.surgery_text(), dept.surgery_record_text(), mgmt.doctor_text()]
    roster.set_active({1, 2})
    chara_life.work_type.set(1, 61)
    chara_life.work_type.set(2, 62)
    with medical.editing() as m:
        m.today = {1: medical_patient.MedicalPatient(patient_id=1, severity_level=1, state=S.REFRESHED,
            need_resources={7: 1.0})}
        m.hospitalized = {2: medical_patient.MedicalPatient(patient_id=2, severity_level=2, state=S.HOSPITALIZED,
            need_surgery=True, need_resources={7: 2.0})}
        m.opened_milli = {7: 500}
        m.surgery_records = [{"doctor_id": 2, "patient_id": 2, "status": "ok"}]
        m.daily_counters = mc.MedicalDailyCounters.from_mapping({"medicine_consumed": {7: 1.0, 3: 0.0}})
        m.new_price_ratio_percent = 120
    medical_service.append_medical_report({"title": "t", "income": 1})
    facility.set_level(mc.MEDICAL_FACILITY_ID, 3)
    texts += [dept.overview_text(), dept.overview_state_text(), dept.detail_state_text(),
        dept.overview_cache_text(), dept.detail_cache_text(), dept.pending_text(), dept.surgery_text(),
        dept.surgery_record_text(), dept.finance_text(), dept.medicine_need_text(), dept.recent_reports_text(),
        mgmt.doctor_text(), mgmt.priority_text(mc.MedicalPatientPriority.NORMAL), mgmt.price_text(),
        mgmt.specialty_heading(mc.SPECIALIZATION_ROLE_HOSPITAL)]
    payload["hospital"] = mgmt.shows_hospital_specialties()
    payload["rows"] = len(mgmt.specialty_rows(mc.SPECIALIZATION_ROLE_CLINIC))
    key = medical_service.get_specialization_categories()[1]["key"]
    target = mgmt.assign_target(mc.SPECIALIZATION_ROLE_CLINIC, key)
    texts += [mgmt.assign_prompt(target), mgmt.assign_doctor(target, 1), mgmt.assign_doctor(target, 5),
        mgmt.adjust_price_ratio(-200), mgmt.reset_price_ratio()]
    with medical.editing() as m:
        m.new_price_ratio_percent = 0
        m.daily_counters = mc.MedicalDailyCounters()
    texts += [mgmt.adjust_price_ratio(5), mgmt.price_text(), dept.finance_text()]
    payload["hours"] = mgmt.estimate_remaining_hours()
    payload["texts"] = len([t for t in texts if t])
"""
""" 在拦截界面与结算导入的子进程中依次调用两项服务全部公开函数的脚本。 """


TABLES = {
    game_config.load_facility,
    game_config.load_resouce,
    game_config.load_medical_body_system,
    game_config.load_medical_severity,
    game_config.load_medical_complication,
    game_config.load_medical_hospital_level,
    game_config.load_race,
    game_config.load_abiity_lv_adjust,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


class UiFreeRunTest(FastTestCase):
    """医疗部服务无界面子进程导入隔离测试集。"""

    child: ChildRun
    """ 子进程运行结果对象，记录载荷及受限模块检查信息。 """
    error: str
    """ 子进程启动或执行异常时的错误信息，正常为空字符串。 """

    @classmethod
    def setUpClass(cls) -> None:
        """在测试类初始化阶段启动拦截界面与结算导入的子进程并缓存结果。"""
        super().setUpClass()
        cls.error = ""
        try:
            cls.child = run_ui_free(UI_FREE_RUN, boot=TABLES)
        except RuntimeError as error:
            cls.error = str(error)
            cls.child = ChildRun({}, [], [])

    def test_no_ui_or_settle_loaded(self) -> None:
        """验证子进程执行无报错且未加载或尝试导入 Script.UI 与 Script.Settle。"""
        self.assertEqual(self.error, "")
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))

    def test_child_results(self) -> None:
        """验证子进程中各服务入口返回非空文本及预期状态值。"""
        out = self.child.payload
        self.assertEqual((out["hospital"], out["texts"]), (True, 29))
        self.assertGreater(cast(int, out["rows"]), 1)
        self.assertGreater(cast(float, out["hours"]), 0)
