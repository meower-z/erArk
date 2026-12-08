"""
后端成就调用方通知测试
======================
- 验证医疗部结算、干员催眠素质检查与人力发电三处经 achievement_service.settle_and_notify 结算并发出成就纯提示故事载荷。
- 在子进程中运行模式 A 单元测试模板，验证 settle_and_notify 触发的成就提示记入小世界的故事载荷且不进入 wait_texts。
"""

from typing import cast
from unittest import mock

from Script.Config import game_config
from Script.Core import get_text
from Script.Design import handle_talent
from Script.Kernel import core
from Script.Modules.domains import achievement, hypnosis, power_supply
from Script.Modules.domains import warehouse
from Script.Modules.gameplay_resolution import achievement_service
from plugins import working_buffer as working
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.Settle import power_settle
from Script.System.Medical_System import medical_service
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

MONEY_ID = 201
""" 测试用龙门币成就编号（Achievement.csv 编号 201） """
HYPNOSIS_ID = 621
""" 测试用催眠成就编号（Achievement.csv 编号 621） """
HUMAN_POWER_ID = 827
""" 测试用能源类人力发电成就编号（Achievement.csv 编号 827） """
OPERATOR = 1
""" 测试用干员角色编号 """
TEMPLATE_ID = 821
""" 测试模式 A 模板所用的能源类成就编号（Achievement.csv 编号 821） """
STORY_TEXTS = "[p.text for s in stories for p in s.notice]"
""" 模板中经顶层 stories 变量取出故事载荷提示段全部文本的表达式 """
TEMPLATES = (
    ("tools/verify/headless_unit_template.py", "# ==== 1. ", STORY_TEXTS),
)
""" 待测模式 A 模板清单，每项为 (模板路径, 截断标记, 提示文本记录表达式) """
TEMPLATE_PROBE = """
from Script.Config import map_config
from tests import kernel_data, muted_ui, world as fixture

map_config.init_map_data(edges=False)
loaded = fixture.MinimalWorld.__new__(fixture.MinimalWorld)
loaded._muted = muted_ui.mute()
loaded.wait_texts, loaded.stories, loaded.summaries = loaded._muted
kernel_data.reset_clock(fixture.start_time(), {})
fixture.MinimalWorld._loaded = loaded
with open(path, encoding="utf-8") as file:
    source = file.read()
probe = (
    "from Script.Modules.domains import warehouse as _warehouse\\n"
    "from Script.Modules.gameplay_resolution import achievement_service as _service\\n"
    "assert summaries is world.summaries\\n"
    "kernel_data.written(_warehouse.ensure, 1)\\n"
    f"_data = game_config.config_achievement[{achievement_id}]\\n"
    "with kernel_data.writing():\\n"
    f"    _new = _service.settle_and_notify(_data.type, {achievement_id})\\n"
    f"_drawn = [text for text in {recorder} if _data.name in text]\\n"
    "_paused = [text for text in wait_texts if _data.name in text]\\n"
    "_found.update(new=_new, drawn=len(_drawn), paused=len(_paused))\\n"
)
prefix = source[: source.index(marker)]
exec(compile(prefix + probe, path, "exec"), {"__name__": "__main__", "_found": payload})
"""
""" 子进程探针脚本：放好只有地图、开局时钟与提示记录的小世界供模板取用，再截取模板初始化段并运行 settle_and_notify，把新达成编号、提示条数与暂停条数记进 payload """
TEMPLATE_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_achievement,
    game_config.load_assistant_services,
    game_config.load_bar_data,
    game_config.load_body_manage_requirement,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_experience,
    game_config.load_instruct_config,
    game_config.load_juel,
    game_config.load_talent_type_data,
}
""" 探针子进程载入的配置表：模板初始化段与探针读到的表；不载入口上与角色模板 """


class CallerNotifiesTest(FastTestCase):
    """验证三处后端调用经 achievement_service.settle_and_notify 结算并发出成就纯提示故事载荷"""

    def setUp(self) -> None:
        """创建玩家角色并包装 achievement_service.settle_and_notify 以记录调用参数"""
        super().setUp()
        self.world.chara(0, "博士")
        self.settle = self.enterContext(
            mock.patch.object(
                achievement_service,
                "settle_and_notify",
                wraps=achievement_service.settle_and_notify,
            )
        )

    def notices(self) -> list[StoryPayload]:
        """返回 self.world.stories 中提示段含成就解锁文本的故事载荷列表"""
        unlocked = {
            Text(achievement_service.unlocked_text(cid), style="gold_enrod")
            for cid in game_config.config_achievement
        }
        return [
            story
            for story in self.world.stories
            if unlocked.intersection(story.notice)
        ]

    def assert_notice(self, achievement_id: int) -> None:
        """断言指定成就已达成，notices() 仅含该成就的一个纯提示故事载荷，且解锁文本不在 wait_texts 中"""
        self.assertTrue(achievement.done(achievement_id))
        text = achievement_service.unlocked_text(achievement_id)
        self.assertEqual(
            self.notices(),
            [StoryPayload(notice=(Text(text, style="gold_enrod"),))],
        )
        self.assertNotIn(text, self.world.wait_texts)

    def test_medical_day_settles_money_type(self) -> None:
        """验证医疗部结算按龙门币类型调用 settle_and_notify，达成成就 201 并发出成就提示"""
        need = game_config.config_achievement[MONEY_ID].value
        with kernel_data.writing():
            medical_service.init_medical_department_data()
            warehouse.set(1, need)
            medical_service.settle_medical_department(draw_flag=False)
        self.assertEqual(
            self.settle.call_args_list, [mock.call(get_text._("龙门币"))]
        )
        self.assert_notice(MONEY_ID)

    def test_hypnosis_talent_check_settles_hypnosis_type(self) -> None:
        """验证干员催眠素质检查按催眠类型调用 settle_and_notify，达成成就 621 并发出成就提示"""
        self.world.chara(OPERATOR)
        with kernel_data.writing():
            hypnosis.set(OPERATOR, hypnosis_degree=1)
            handle_talent.npc_gain_hypnosis_talent(OPERATOR)
        self.assertEqual(
            self.settle.call_args_list, [mock.call(get_text._("催眠"))]
        )
        self.assert_notice(HYPNOSIS_ID)

    def test_human_power_forces_its_achievement_at_threshold(self) -> None:
        """验证人力发电在阈值减 1 时不调用 settle_and_notify，达到阈值时强制结算成就 827 并发出成就提示"""
        data = game_config.config_achievement[HUMAN_POWER_ID]
        self.enterContext(working.based_on(core.state()))
        with mock.patch.object(
            power_supply, "human_power", return_value=data.value - 1
        ):
            power_settle.store_power_by_human_power(1, 0, draw_flag=False)
        self.settle.assert_not_called()
        self.assertEqual(self.notices(), [])
        with mock.patch.object(
            power_supply, "human_power", return_value=data.value
        ):
            power_settle.store_power_by_human_power(1, 0, draw_flag=False)
        self.assertEqual(
            self.settle.call_args_list,
            [mock.call(data.type, HUMAN_POWER_ID)],
        )
        self.assert_notice(HUMAN_POWER_ID)


def template_notice(
    path: str, marker: str, recorder: str
) -> dict[str, int | list[int]]:
    """
    在只载入 TEMPLATE_TABLES 的子进程中运行模板初始化段与探针，返回成就结算与提示绘制统计。
    Keyword arguments:
    path -- str，模式 A 模板文件的仓库相对路径
    marker -- str，截取模板源码时用于定位截断点的标记文本
    recorder -- str，模板中取出提示文本列表的表达式
    Return arguments:
    dict[str, int | list[int]] -- 含新达成编号列表 new、命中提示条数 drawn 与暂停条数 paused 的字典
    """
    args = (path, marker, recorder, TEMPLATE_ID)
    run = run_ui_free(
        f"path, marker, recorder, achievement_id = {args!r}\n" + TEMPLATE_PROBE,
        boot=TEMPLATE_TABLES,
        blocked=frozenset(),
    )
    return cast(dict[str, int | list[int]], run.payload)


class UnitTemplateNoticeTest(FastTestCase):
    """验证模式 A 单元测试模板会记录 settle_and_notify 触发的成就提示"""

    def test_unit_templates_record_achievement_notice(self) -> None:
        """断言 TEMPLATES 中的模板执行 settle_and_notify 后达成成就 821，记录一条提示且暂停条数为 0"""
        for path, marker, recorder in TEMPLATES:
            with self.subTest(path=path):
                self.assertEqual(
                    template_notice(path, marker, recorder),
                    {"new": [TEMPLATE_ID], "drawn": 1, "paused": 0},
                )
