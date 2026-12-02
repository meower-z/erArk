"""
体检判定条件与距起床分钟数测试
==============================
验证 physical_exam_service.check_judge 的标签判定规则、
assistant_service.minutes_to_wake 的跨日与边界分钟计算，
以及两项规则在无界面子进程中的独立运行。
"""

import datetime

from Script.Config import game_config
from Script.Core import get_text
from Script.Design import game_time
from Script.Modules.gameplay_resolution import assistant_service
from Script.Modules.gameplay_resolution import physical_exam_service
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

_ = get_text._

UI_FREE_RUN = """
import datetime
from Script.Modules.gameplay_resolution import assistant_service
from Script.Modules.gameplay_resolution import physical_exam_service
payload["judge"] = [
    physical_exam_service.check_judge(behavior_id)
    for behavior_id in ("examine_hair", "examine_hair_smoothness")
]
start = datetime.datetime(2024, 3, 10, 23, 30)
payload["wake"] = assistant_service.minutes_to_wake(start, (6, 0))
"""
"""在无界面子进程中调用 check_judge 与 minutes_to_wake 的测试脚本。"""
CHILD_TABLES = {game_config.load_behavior}
""" 子进程载入的配置表：check_judge 读的行为表 """


def at(month: int, day: int, hour: int, minute: int) -> datetime.datetime:
    """
    构造 2024 年指定月、日、时、分对应的游戏日历时刻。
    Keyword arguments:
    month -- int，月份
    day -- int，日期
    hour -- int，小时
    minute -- int，分钟
    Return arguments:
    datetime.datetime -- 转换后的游戏日历时刻对象
    """
    return game_time.to_game_time(
        datetime.datetime(2024, month, day, hour, minute)
    )


class CheckJudgeTest(FastTestCase):
    """体检行为判定条件 check_judge 的规则测试。"""

    def test_test_tag_gets_low_harassment_judge(self) -> None:
        """验证含「测试」标签的检查行为返回初级骚扰，其余检查返回空字符串。"""
        cases = (
            ("examine_hair_smoothness", _("初级骚扰")),
            ("examine_vagina_firmness", _("初级骚扰")),
            ("examine_hair", ""),
            ("examine_hymen", ""),
        )
        for behavior_id, judge in cases:
            with self.subTest(behavior_id):
                self.assertEqual(
                    physical_exam_service.check_judge(behavior_id), judge
                )

    def test_name_alone_does_not_pick_the_judge(self) -> None:
        """验证仅名称含「测试」而标签不含的检查行为返回空字符串。"""
        self.assertEqual(
            physical_exam_service.check_judge("examine_urination_status"), ""
        )


class MinutesToWakeTest(FastTestCase):
    """距预定起床时分分钟数 minutes_to_wake 的边界测试。"""

    def test_edges(self) -> None:
        """验证同分归零、跨午夜回绕、正午前后及月末年末等边界分钟数。"""
        cases = (
            (at(3, 10, 23, 30), (6, 0), 390),
            (at(3, 10, 0, 0), (6, 0), 360),
            (at(3, 10, 5, 59), (6, 0), 1),
            (at(3, 10, 6, 0), (6, 0), 0),
            (at(3, 10, 6, 1), (6, 0), 1439),
            (at(3, 10, 12, 0), (6, 0), 1080),
            (at(3, 10, 13, 0), (6, 0), 1020),
            (at(3, 30, 23, 0), (6, 0), 420),
            (at(12, 30, 22, 15), (9, 59), 704),
        )
        for start, wake, minutes in cases:
            with self.subTest(start=str(start), wake=wake):
                self.assertEqual(
                    assistant_service.minutes_to_wake(start, wake), minutes
                )


class UiFreeTest(FastTestCase):
    """体检判定与距起床分钟数规则的无界面子进程隔离测试。"""

    def test_rules_run_without_ui(self) -> None:
        """验证两项规则在阻断界面导入的子进程中无受限导入且返回正确结果。"""
        child = run_ui_free(UI_FREE_RUN, boot=CHILD_TABLES)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(child.payload["judge"], ["", _("初级骚扰")])
        self.assertEqual(child.payload["wake"], 390)
