# -*- coding: UTF-8 -*-
"""
真实 Tk 主循环下前端注意力投影行为测试
======================================
载入游戏后（不开新游戏），经 ThreadedUiPort 与真实 TkFrontend 驱动单进程会话，
验证各类请求、应答、右键预排跳过、端口或窗口关闭，以及关闭后提交应答与再次退出下的
注意力投影转换。没有可用的显示时跳过测试。
"""

import signal
import tkinter

from tests import tk_attention
from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.world import FullWorld

CLOSED_INPUTS = ("answer", "exit")
"""会话关闭后尝试的仍能触达前端的两项输入（提交应答与再次退出）名称元组。"""


class TkAttentionProjectionTest(SlowTestCase):
    """验证真实 Tk 前端在不同请求、关闭时机与关闭后输入下发布的注意力投影符合预期。"""

    def setUp(self) -> None:
        """
        设好时限，载入游戏（不开新游戏），并用临时 Tk 窗口确认存在可用显示，否则跳过测试
        Keyword arguments:
        无
        Return arguments:
        无
        """
        signal.signal(signal.SIGALRM, self._time_up)
        signal.alarm(self.time_limit)
        remove_parent_guard()
        self.world = FullWorld.load()
        try:
            tkinter.Tk().destroy()
        except tkinter.TclError as error:
            self.skipTest(f"没有可用的显示，无法创建 Tk 窗口：{error}")

    def assert_results(
        self, results: tk_attention.Results, keys: list[tk_attention.Key]
    ) -> None:
        """
        校验检查结果的 (状态, 输入) 键集合与预期完全一致且不存在失败项
        Keyword arguments:
        results -- tk_attention.Results，驱动会话返回的检查结果字典
        keys -- list[tk_attention.Key]，预期覆盖的 (状态, 输入) 键列表
        Return arguments:
        无
        """
        self.assertEqual(sorted(results), sorted(keys))
        self.assertEqual(tk_attention.failures(results), [])

    def test_requests_answers_and_closed_inputs(self) -> None:
        """验证真实 Tk 会话中各类请求、无效输入、应答、右键预排跳过、正常结束，
        以及关闭后提交应答与再次退出下的投影转换。"""
        self.assert_results(
            tk_attention.request_results(),
            [
                ("flowing", "request"),
                ("flowing", "answer"),
                ("flowing", "exit"),
                ("awaiting", "continue"),
                ("awaiting", "answer"),
            ]
            + [("closed", name) for name in CLOSED_INPUTS],
        )

    def test_port_close_while_awaiting(self) -> None:
        """验证选项请求就绪期间由端口关闭会话时，注意力投影转为 closed 且版本号加一。"""
        self.assert_results(
            tk_attention.exit_results("port", awaiting=True),
            [("awaiting", "exit")],
        )

    def test_window_close_while_awaiting(self) -> None:
        """验证选项请求就绪期间点击窗口关闭时，注意力投影转为 closed 且版本号加一。"""
        self.assert_results(
            tk_attention.exit_results("window", awaiting=True),
            [("awaiting", "exit")],
        )

    def test_window_close_while_flowing(self) -> None:
        """验证无就绪请求的 flowing 状态下点击窗口关闭时，注意力投影转为 closed 且版本号加一。"""
        self.assert_results(
            tk_attention.exit_results("window", awaiting=False),
            [("flowing", "exit")],
        )
