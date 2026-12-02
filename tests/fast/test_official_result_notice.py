"""
公务事件结果提示测试
====================
本模块测试 instruct_hooks.show_official_result 把公务事件结算结果作为纯提示剧情包发出。
OfficialResultNoticeTest 验证无界面子进程中的剧情包发射与界面模块隔离，以及本进程中角色名替换后的剧情包。
"""

from unittest import mock

from Script.Config import game_config
from Script.Modules.gameplay_resolution import instruct_hooks
from Script.Protocol.narrative_payloads import StoryPayload, Text
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

UID = "测试公务丙"
""" 测试用公务事件的 uid。 """
EVENTS = {
    UID: {
        "cid": UID,
        "department": 15,
        "text": "正文",
        "option_1": "选项一",
        "option_1_tip": "{Name}向{TargetName}低头",
        "option_2": "选项二",
    }
}
""" 测试用公务事件配置表，含带结果提示的选项一与无结果提示的选项二。 """
UI_FREE_RUN = f"""
from Script.Config import game_config
from Script.Modules.gameplay_resolution import instruct_hooks, narrative_hooks
game_config.config_official_event = {EVENTS!r}
notices = []
narrative_hooks.on_story(lambda payload: notices.append(repr(payload)))
for args in (({UID!r}, 0, 0, 1), ({UID!r}, 0, 0, 2), ({UID!r}, 0, 0, 9)):
    instruct_hooks.show_official_result(*args)
instruct_hooks.show_official_result("缺失", 0, 0, 1)
payload["notices"] = notices
"""
""" 无界面子进程脚本，登记剧情包回调后按多个选项序号与缺失 uid 调用 instruct_hooks.show_official_result，
    并记录发出的剧情包。 """


def notice(text: str) -> StoryPayload:
    """
    构造按文本宽度折行、默认样式的单段纯提示剧情包。
    Keyword arguments:
    text -- str，提示文本
    Return arguments:
    StoryPayload -- 只含该段提示的剧情包
    """
    return StoryPayload(notice=(Text(text, use_text_width=True),))


class OfficialResultNoticeTest(FastTestCase):
    """公务事件结算结果作为纯提示剧情包发出的测试。"""

    def test_one_notice_without_ui(self) -> None:
        """
        在无界面子进程中登记剧情包回调，以选项一、选项二、不存在的选项序号与缺失 uid 调用 show_official_result。
        验证仅对带结果提示的选项一发出一个按文本宽度折行、默认样式的纯提示剧情包。
        验证子进程中不存在角色时文本中的口上代码原样保留。
        验证子进程未尝试导入也未载入受拦截模块。
        """
        child = run_ui_free(UI_FREE_RUN)
        self.assertEqual(
            child.payload["notices"],
            [
                repr(
                    notice(
                        "\n  你选择了「选项一」\n  结果：{Name}向{TargetName}低头\n"
                    )
                )
            ],
        )
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])

    def test_story_names_characters(self) -> None:
        """
        创建主体角色干员与互动对象博士，以选项一、选项二与不存在的选项序号调用 show_official_result。
        验证只发出选项一的一个纯提示剧情包，文本中的口上代码已替换为角色名与互动对象名。
        """
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.enterContext(
            mock.patch.object(game_config, "config_official_event", EVENTS)
        )
        for index in (1, 2, 9):
            instruct_hooks.show_official_result(UID, 1, 0, index)
        self.assertEqual(
            self.world.stories,
            [notice("\n  你选择了「选项一」\n  结果：干员向博士低头\n")],
        )
