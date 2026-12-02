"""
养成总览服务无界面子进程测试
============================
在独立无界面子进程中调用养成总览服务各公开函数，确认不加载界面与结算模块。
"""

from Script.Config import game_config
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import ChildRun, run_ui_free

UI_FREE_RUN = """
import datetime
from Script.Config import game_config
from Script.Design import attr_calculation, game_time
from Script.Kernel import core
from Script.Modules.domains import abilities, growth, identity, official, pregnancy, relations, roster
from Script.Modules.gameplay_resolution import growth_overview_service as svc
from Script.Modules.gameplay_resolution import working
from Script.Modules.save_load import kernel_state
from Script.System.Education_System import education_constant as ec
core.reset_state(core.GameState(kernel_state.first_clock(), {}, {}))
texts, uids, subject = [], sorted(game_config.config_official_event), ec.SUBJECT_ABILITY_LIST[0]
with working.based_on(core.state()):
    for cid in (0, 1, 10, 11, 12, 13):
        identity.put(identity.Identity(cid, name=f"c{cid}", sex=1))
        abilities.ability(cid).replace(attr_calculation.get_ability_zero({}))
        abilities.talent(cid).replace(attr_calculation.get_talent_zero({}))
    for cid, stage in ((10, 103), (11, 104), (12, 103), (13, 0)):
        if stage:
            abilities.talent(cid)[stage] = 1
            roster.add(cid)
        relations.father_id.set(cid, 0)
        relations.mother_id.set(cid, 1 if cid != 12 else 99)
        pregnancy.update(cid, born_time=game_time.now() - datetime.timedelta(days=100))
    abilities.talent(12)[ec.GROWTH_STOP_TALENT_ID] = 1
    abilities.ability(10)[subject] = 3
    with growth.editing(10) as g:
        g.attend_class_count, g.absent_count, g.prenatal_point = 29, 21, 7.5
        g.personality_point = {0: 2.0, 1: -3.0}
        g.event_history = {"missing": {"choice": 1, "time": game_time.now()}}
        for n, uid in enumerate(uids[:10]):
            g.event_history[uid] = {"time": game_time.now() - datetime.timedelta(days=n), "choice": n % 3}
        g.report_card_history = [{"year": 2020, "month": 9, "reason": "r"}, {"level_change": {subject: [0, 1]}}]
        g.report_card_flag, g.show_off_ability, g.skip_class_flag = True, {subject: 1}, True
        g.skip_class_day = game_time.now().toordinal()
    with growth.editing(11) as g:
        g.report_card_flag, g.report_card_history = True, [{"year": 2020, "month": 9}]
    official.set_queue([{"uid": u, "chara_id": 10, "partner_id": 0} for u in ("missing", uids[0])])
    for cid in (10, 11, 12, 13):
        texts += [svc.stage_text(cid), svc.prenatal_text(cid), *svc.pending_texts(cid)]
        texts += [text for text, _ in svc.subject_cells(cid) + (svc.personality_cells(cid) or [])]
        texts += list(svc.attendance_texts(cid) or ())
        omit, rows = svc.event_history(cid) or ("", [])
        texts += [omit, *rows]
        for page in filter(None, (svc.report_card_page(cid, index) for index in (-1, 0, 5))):
            texts += [page.summary, page.reason, page.progress, svc.report_card_index_text(page)]
payload["texts"] = len([text for text in texts if text])
"""
""" 在拦截界面与结算导入的子进程中调用服务各公开函数的脚本。 """


CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_juel,
    game_config.load_talent_type_data,
    game_config.load_official_event,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class UiFreeRunTest(FastTestCase):
    """无界面独立子进程导入隔离测试集。"""

    child: ChildRun
    """ 子进程执行结果对象，保存负载与受限模块检测记录。 """
    error: str
    """ 子进程运行抛出异常时的错误信息字符串。 """

    @classmethod
    def setUpClass(cls) -> None:
        """启动拦截界面与结算导入的子进程并缓存执行结果。"""
        super().setUpClass()
        cls.error = ""
        try:
            cls.child = run_ui_free(UI_FREE_RUN, boot=CHILD_TABLES)
        except RuntimeError as error:
            cls.error = str(error)
            cls.child = ChildRun({}, [], [])

    def test_no_ui_or_settle_loaded(self) -> None:
        """验证子进程无报错、未加载或尝试导入受限模块且返回预期数量的非空文本。"""
        self.assertEqual(self.error, "")
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))
        self.assertEqual(self.child.payload["texts"], 121)
