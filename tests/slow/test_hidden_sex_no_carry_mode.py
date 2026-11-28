# -*- coding: UTF-8 -*-
"""
隐奸模式选择菜单不列出携带模式
==============================
开新游戏后打开 debug 模式，使列出的模式均可选，再分别按邀请隐奸与被发现两种路径调用
sex_mode_service.ask_hidden 并按「返回」退出。
两种路径下界面均列出 [1] 至 [4] 四个模式按钮，按钮与界面文字均不含携带模式。
"""

from typing import TYPE_CHECKING
from unittest import mock

from tests import kernel_data
from tests.slow.base import SlowTestCase

if TYPE_CHECKING:
    from typing import Any

MODE_BUTTON_LIST = ("[1]不隐藏", "[2]干员隐藏", "[3]博士隐藏", "[4]双方隐藏")
""" 面板列出的四个模式按钮的开头 """
CARRY_MODE_TEXT = "携带"
""" 携带模式按钮与说明里的字样 """


class HiddenSexNoCarryModeTest(SlowTestCase):
    """选择隐奸模式的面板只列出四个模式，不列出携带模式"""

    def mode_panel_buttons(self, sex_be_discovered_flag: bool) -> tuple:
        """
        调用 sex_mode_service.ask_hidden 展示隐奸模式菜单，记录按钮与界面文字并按「返回」退出。
        Keyword arguments:
        sex_be_discovered_flag -- bool，是否按被发现路径发起隐奸模式选择
        Return arguments:
        tuple -- 按钮文字列表与界面输出全文组成的二元组
        """
        from Script.Core import io_init
        from Script.Modules.gameplay_resolution import sex_mode_service

        player_input = self.world.player
        player_input.screen.clear()
        button_text_list = []
        real_print_cmd = io_init.io_print_cmd

        def record_print_cmd(
            cmd_str: str, *args: "Any", **kwargs: "Any"
        ) -> None:
            """
            记下按钮文字后照常交给 PlayerInput
            Keyword arguments:
            cmd_str -- 按钮文字
            Return arguments:
            无
            """
            button_text_list.append(str(cmd_str))
            return real_print_cmd(cmd_str, *args, **kwargs)

        player_input.press("返回")
        with mock.patch.object(
            io_init, "io_print_cmd", side_effect=record_print_cmd
        ):
            sex_mode_service.ask_hidden(sex_be_discovered_flag)
        player_input.check_done()
        return button_text_list, "".join(player_input.screen)

    def test_no_carry_mode(self) -> None:
        """两种打开方式下都只列出四个模式按钮，没有携带模式"""
        kernel_data.put(kernel_data.domain("modes").set_debug, True)
        for sex_be_discovered_flag in (False, True):
            label = (
                "从被发现面板打开"
                if sex_be_discovered_flag
                else "从邀请隐奸打开"
            )
            button_text_list, screen_text = self.mode_panel_buttons(
                sex_be_discovered_flag
            )
            for mode_button in MODE_BUTTON_LIST:
                self.assertTrue(
                    any(
                        text.startswith(mode_button)
                        for text in button_text_list
                    ),
                    f"{label}：列出了 {mode_button}",
                )
            self.assertFalse(
                [text for text in button_text_list if CARRY_MODE_TEXT in text],
                f"{label}：没有携带模式的按钮",
            )
            self.assertNotIn(
                CARRY_MODE_TEXT, screen_text, f"{label}：面板文字里没有携带模式"
            )
