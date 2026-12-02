# -*- coding: UTF-8 -*-
"""
指令提示钩子测试
================
HandleInstructHooksTest 验证 handle_instruct 把提示作为单段纯提示剧情包发出。
"""

from unittest import mock

from Script.Core import constant, get_text
from Script.Kernel import core
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import intent
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.System.Instruct_System import handle_instruct
from Script.UI.Moudle import view
from tests import kernel_data
from tests.fast.base import FastTestCase

_ = get_text._

type Notice = tuple[str, str | None, bool]
""" 一条提示的参数元组类型，依次为文本、样式名与是否按文本宽度排版。 """


def story(notice: Notice) -> StoryPayload:
    """
    把一条提示的参数元组装成单段纯提示剧情包。
    Keyword arguments:
    notice -- Notice，依次为文本、样式名与是否按文本宽度排版
    Return arguments:
    StoryPayload -- 只含该段提示的剧情包
    """
    text, style, use_text_width = notice
    return StoryPayload(notice=(Text(text, style, use_text_width),))


class HandleInstructHooksTest(FastTestCase):
    """handle_instruct 把提示作为单段纯提示剧情包发出的测试。"""

    def setUp(self) -> None:
        """
        调用父类准备，创建角色 0 与 1，临时替换 view.now_panel_id 与 view.show_non_h_in_hidden_sex。
        """
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        for name, value in (
            ("now_panel_id", constant.Panel.IN_SCENE),
            ("show_non_h_in_hidden_sex", False),
        ):
            self.enterContext(mock.patch.object(view, name, value))

    def test_class_without_student_notices(self) -> None:
        """验证无学生时执行 START_SEX_CLASS 指令会发出一个按文本宽度折行的提示剧情包，且不切换面板。"""
        handle_instruct.handle_instruct(constant.Instruct.START_SEX_CLASS)
        text = _("\n这里没有可以上课的学生。\n")
        self.assertEqual(self.world.stories, [story((text, None, True))])
        self.assertEqual(view.now_panel_id, constant.Panel.IN_SCENE)

    def test_start_parts_notice(self) -> None:
        """
        验证 DO_H_FAIL、ASK_HIDDEN_SEX_FAIL、ASK_EXHIBITIONISM_SEX_FAIL、
        token、unconscious_h 与 follow 六段开始代码各发出一条提示。
        同时断言每条提示的文本、样式名与文本宽度选项均符合预期。
        """
        name = identity.of(1).name
        cases: tuple[tuple[dict[str, core.JSON], int | None, Notice], ...] = (
            (
                {handle_instruct.START: constant.Behavior.DO_H_FAIL},
                None,
                (_("\n进入H模式失败\n\n"), "warning", True),
            ),
            (
                {handle_instruct.START: constant.Behavior.ASK_HIDDEN_SEX_FAIL},
                None,
                (_("\n邀请隐奸失败\n"), None, False),
            ),
            (
                {
                    handle_instruct.START: constant.Behavior.ASK_EXHIBITIONISM_SEX_FAIL
                },
                None,
                (_("\n邀请露出失败\n"), None, False),
            ),
            (
                {handle_instruct.START: "token"},
                1,
                (
                    _("\n戴上项圈失败，需要[驯服]、信赖≥200%、且满足实行值\n"),
                    None,
                    True,
                ),
            ),
            (
                {handle_instruct.START: "unconscious_h", "type": "time_stop"},
                1,
                (_("\n进入时停奸模式\n"), None, True),
            ),
            (
                {handle_instruct.START: "follow"},
                1,
                (
                    _("\n{0}进入智能跟随模式\n").format(name),
                    None,
                    False,
                ),
            ),
        )
        for args, target, notice in cases:
            with self.subTest(part=args[handle_instruct.START]):
                self.world.stories.clear()
                chosen = intent.Intent(
                    behavior_id=constant.Behavior.SHARE_BLANKLY,
                    minutes=1,
                    args=args,
                )
                if target is not None:
                    chosen["target"] = target
                with kernel_data.writing():
                    handle_instruct.start_instruct(0, chosen)
                self.assertEqual(self.world.stories, [story(notice)])
