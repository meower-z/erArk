"""
文本生成AI界面面板测试
======================
验证直接对话面板收集输入并以携带效果列表的方式选中 AI_CHAT_INSTRUCT，且不修改配置表。
验证 DrawOutput 实例按预期调用 NormalDraw 绘制文本且不触发等待。
"""

import copy
from types import SimpleNamespace
from unittest import mock

import openai

from Script.Config import game_config, normal_config
from Script.Core import constant, flow_handle, io_init
from Script.Modules.gameplay_resolution import behavior_effects
from Script.Modules.tk_ui import player_pick
from Script.System.Instruct_System import handle_instruct
from Script.UI.Moudle import draw, panel
from Script.UI.Panel import chat_ai_panel
from tests.chara_activity import aim
from tests.fast.base import FastTestCase

OPENAI_KEY = "OPENAI_API_KEY"
""" 测试使用的 OPENAI_API_KEY 密钥名 """


class Picked(Exception):
    """用于拦截 player_pick.choose 并中止面板循环的替身异常。"""


class DirectChatPanelTest(FastTestCase):
    """直接对话面板与 Tk 输出实现单元测试。"""

    def test_direct_chat_picks_ai_chat_instruct(self) -> None:
        """验证直接对话将等待标记与效果列表写入行动参数并选中 AI_CHAT_INSTRUCT，且不修改配置表。"""
        self.world.chara(0, "c0")
        self.world.chara(1, "c1")
        aim(0, 1)
        behavior = constant.Behavior.AI_CHAT_INSTRUCT
        table = copy.deepcopy(game_config.config_behavior_effect_data)
        ai = normal_config.ai_setting
        settings = dict.fromkeys(range(1, 15), 0) | {1: 1, 5: "m-test", 8: 1}
        self.enterContext(mock.patch.object(ai, "ai_chat_setting", settings))
        self.enterContext(
            mock.patch.object(ai, "ai_chat_api_key", {OPENAI_KEY: "k"})
        )
        text = "time:7\ntired:3\nrelationship:4\ncharacter_state:9,20,21\n"
        message = SimpleNamespace(content=text + "experience:81,82\ntext:好")
        client = mock.Mock()
        client.chat.completions.create.return_value.choices = [
            SimpleNamespace(message=message)
        ]
        self.enterContext(
            mock.patch.object(openai, "OpenAI", return_value=client)
        )
        self.enterContext(
            mock.patch.object(
                panel.AskForOneMessage, "draw", return_value="摸头"
            )
        )
        with mock.patch.object(
            player_pick, "choose", side_effect=Picked
        ) as choose, self.assertRaises(Picked):
            chat_ai_panel.direct_chat_with_ai()
        sent = client.chat.completions.create.call_args.kwargs["messages"]
        self.assertIn("摸头", sent[1]["content"])
        self.assertEqual(game_config.config_behavior_effect_data, table)
        self.assertEqual(choose.call_args.args, (behavior, 7))
        effects = [13, 14, 21, 22, 51, 62, "CVE_A2_E|81_G_1", "CVE_A2_E|82_G_1"]
        self.assertEqual(
            choose.call_args.kwargs["args"],
            {
                handle_instruct.TARGET_WAIT: True,
                behavior_effects.EFFECTS: effects,
            },
        )

    def test_output_draws(self) -> None:
        """验证 DrawOutput.show 与 finish 按预期通过 era_print 与 NormalDraw 输出且不调用 askfor_wait。"""
        drawn: list[tuple[str, str, object]] = []

        def record_draw(drawer: draw.NormalDraw) -> None:
            drawn.append((type(drawer).__name__, drawer.text, drawer.width))

        def record_print(
            text: str,
            style: str | tuple[str, ...] = "standard",
            tooltip: str = "",
        ) -> None:
            drawn.append(("era_print", text, style))

        self.enterContext(
            mock.patch.object(draw.NormalDraw, "draw", record_draw)
        )
        self.enterContext(mock.patch.object(io_init, "era_print", record_print))
        waits = self.enterContext(mock.patch.object(flow_handle, "askfor_wait"))
        output = chat_ai_panel.DrawOutput()
        output.show("a")
        output.show("b", full_width=True)
        self.assertTrue(output.finish())
        self.assertEqual(
            drawn,
            [
                ("era_print", "a", "standard"),
                ("NormalDraw", "b", chat_ai_panel.window_width),
                ("era_print", " \n", "standard"),
            ],
        )
        waits.assert_not_called()
