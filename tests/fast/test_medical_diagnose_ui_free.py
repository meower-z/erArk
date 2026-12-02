"""
玩家诊疗服务无界面测试
======================
在拦截 Script.UI 与 Script.Settle 的独立子进程中验证诊疗规则、诊疗界面与治疗文本三项服务无界面运行。
"""

from typing import cast

from Script.Config import game_config
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import ChildRun, run_ui_free

UI_FREE_RUN = """
from Script.Config import game_config, normal_config
from Script.Kernel import core
from Script.Modules.domains import abilities, activity, identity, medical, medical_patient, warehouse
from Script.Modules.gameplay_resolution import medical_diagnose_service as rules
from Script.Modules.gameplay_resolution import medical_diagnose_treatment as cure
from Script.Modules.gameplay_resolution import medical_diagnose_view as view
from Script.Modules.gameplay_resolution import working
from Script.System.Medical_System import medical_player_diagnose_function as session
from Script.System.Medical_System import medical_constant, medical_service
from Script.Modules.save_load import kernel_state
core.reset_state(core.GameState(kernel_state.first_clock(), {}, {}))
normal_config.system_setting.base_setting = {12: 5}
out = []
with working.based_on(core.state()), medical.editing():
    identity.put(identity.Identity(0, name="doctor"))
    identity.put(identity.Identity(1, name="helper"))
    medical_service.init_medical_department_data()
    abilities.ability(0)[46] = 5
    abilities.ability(0)[40] = 1
    abilities.ability(1)[46] = 4
    activity.set_target(0, 1)
    trace = [{"cid": 1001001, "system_id": 10, "part_id": 1001},
        {"complication_id": 20120015, "system_id": 20, "part_id": 2001, "severity_level": 2}, {"cid": 9}]
    p = medical_patient.MedicalPatient(patient_id=1, severity_level=1, complications=[1001001, 20120015, 9],
        complication_trace=trace, need_resources={21: 2.0, 22: 0.0}, race_id=-1,
        personality_type=medical_constant.MedicalPatientPersonality.IRRATIONAL)
    empty = medical_patient.MedicalPatient(patient_id=2, severity_level=99, complications=[])
    player = identity.get(0)
    catalog = session.build_player_check_catalog(p)
    other = next(o["cid"] for pid, part in sorted(catalog[10]["parts"].items()) if pid != 1001 for o in part["options"])
    out += [rules.highlights(p, hint) for hint in range(6)]
    for limits in ((2, 2), (0, 2), (2, 0)):
        for check in ((10, 1001, 1001001), (20, 2001, 20120015), (10, 1001, 1001001), (99, 9, 1001011), (99, 9, 5)):
            rules.toggle_pending(p, catalog, check, limits)
    out += [view.menu_rows(p, catalog, (10, 1001), ([1001011], rules.highlights(p, 5))),
        view.check_status(p, catalog, (2, 2)), view.check_status(p, catalog, (0, 1)),
        view.operation_buttons(p, 2, False), view.operation_buttons(p, 2, True)]
    p.player_confirmed_complications = [other]
    out += [view.menu_rows(p, catalog, (10, None), ([], rules.highlights(p, 2))),
        view.menu_rows(p, catalog, (60, None), ([], rules.highlights(p, 2)))]
    p.player_confirmed_complications = [1001001, 9]
    rules.toggle_pending(p, catalog, (10, 1001, 1001001), (2, 2))
    out += [view.menu_rows(p, catalog, (None, None), ([], rules.highlights(p, 1))),
        rules.med_level(None), rules.med_level(player), rules.check_limit(None), rules.check_limit(player),
        rules.target_count(p, 0), rules.target_count(empty, 0), rules.undiagnosed(p, 3, [1]),
        rules.missing_count(p, 0, [1001001]), rules.missing_count(empty, 3, [1]), rules.hint_indices(4, 0),
        rules.hint_indices(7, 6), rules.hint_context(player), rules.next_hint(player), rules.next_hint(None),
        rules.session_minutes(0), rules.session_minutes(2), rules.option_info(catalog, 10, 1001, 1001001),
        rules.option_info(catalog, 1, 1, 1001011), rules.option_info(catalog, 1, 1, 5)]
    payload["hint"] = dict(normal_config.system_setting.base_setting)
    normal_config.system_setting.base_setting = {12: 5}
    out.append(rules.hint_context(None))
    options = game_config.config_system_setting_option[12]
    game_config.config_system_setting_option[12] = []
    out.append(rules.next_hint(player))
    game_config.config_system_setting_option[12] = options
    normal_config.system_setting.base_setting = None
    out += [rules.hint_context(player), rules.check_results({"results": [{"cid": 1}, 2]}),
        rules.check_results({"results": 3})]
    executed = []
    rules.mark_executed(executed, [{"cid": 0}, {"cid": 4}, {"cid": 4}])
    p.player_check_records = [{"result": "recheck", "system_id": 10, "part_id": 1001, "hint_severity": 1},
        {"result": "recheck", "system_id": 10, "part_id": 1001}, {"result": "recheck", "system_id": 7},
        {"result": "negative"}, 3]
    out += [executed, view.overview_text(p), view.overview_text(empty), view.help_text(),
        view.hint_status(2, ["a", "b", "c"]), view.hint_status(9, []), view.check_status(empty, {}, (1, 1)),
        view.report_rows([{"result": "positive", "cid": 1}, {"result": "odd", "name": "n", "message": "m"}]),
        view.operation_buttons(p, 2, False), view.operation_buttons(empty, 0, False),
        view.severity_text(5), view.outcome_text("recheck")]
    warehouse.set(21, 1)
    out += [cure.treatment_text(p, catalog), cure.shortage_lines(p), cure.quantity(0.0)]
    p.player_confirmed_complications = []
    out += [cure.treatment_text(p, catalog), cure.treatment_text(empty, {})]
    p.player_check_records = []
    p.complications = [1001001]
    p.need_resources = {"x": 1.0, 21: 0.0}
    out += [cure.treatment_text(p, catalog), cure.treatment_message({"medicine_success": True}, p),
        cure.treatment_message({}, p), cure.shortage(21, 0.0, {})]
    p.need_resources = {21: 5.0}
    out.append(cure.treatment_message({"diagnose_income": 3}, p))
    payload["levels"] = [rules.med_level(player), rules.check_limit(player)]
payload["values"] = len(out)
"""
""" 在无界面隔离子进程中遍历三项服务公开入口的测试脚本。 """


TABLES = {
    game_config.load_facility,
    game_config.load_resouce,
    game_config.load_medical_body_system,
    game_config.load_medical_severity,
    game_config.load_medical_complication,
    game_config.load_medical_hospital_level,
    game_config.load_race,
    game_config.load_system_setting,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


class UiFreeRunTest(FastTestCase):
    """验证三项诊疗服务可在屏蔽界面与结算模块的独立子进程中运行。"""

    child: ChildRun
    """ 保存无界面隔离子进程的执行结果对象。 """
    error: str
    """ 保存无界面隔离子进程运行失败时的错误信息。 """

    @classmethod
    def setUpClass(cls) -> None:
        """启动拦截界面与结算导入的独立子进程并执行诊疗服务脚本。"""
        super().setUpClass()
        cls.error = ""
        try:
            cls.child = run_ui_free(UI_FREE_RUN, boot=TABLES)
        except RuntimeError as error:
            cls.error = str(error)
            cls.child = ChildRun({}, [], [])

    def test_no_ui_or_settle_loaded(self) -> None:
        """验证子进程执行无报错且未加载或尝试导入受限模块。"""
        self.assertEqual(self.error, "")
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))

    def test_child_results(self) -> None:
        """验证子进程返回的能力等级、提示设置与执行结果数量符合预期。"""
        out = self.child.payload
        self.assertEqual((out["levels"], out["hint"]), ([7, 2], {"12": 0}))
        self.assertGreater(cast(int, out["values"]), 50)
