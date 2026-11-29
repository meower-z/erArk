# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下前端事件队列与尺寸未知行为测试
============================================
载入游戏后，复用 tests.tk_inbox 与 tests.tk_unmap 在真实 Tk 窗口与 ThreadedUiPort 上驱动会话。
十五项用例覆盖附着回放、文本区不可显示（尺寸不足与真实缩窗取消映射）排队、端口退出与关窗、
清屏、浏览态不可显示、待答排队及重附着隔离。
是否有可用显示由 setUp 中的临时 Tk 窗口判断。没有可用显示时跳过测试。
"""

import signal
import tkinter

from tests import tk_inbox, tk_unmap
from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_session import Key, Results
from tests.tk_viewport import failures
from tests.world import FullWorld

NOT_READY = "notready/follow"
""" 文本区尺寸未知且处于跟随模式时的检查结果状态键前缀。 """
AWAITED = [
    "clear confirmed",
    "clear unconfirmed",
    "output",
    "overflow",
    "oversized",
    "skip on",
    "skip off",
    "request",
    "unknown",
]
""" 待答期间等待排队与尺寸未知场景预期覆盖的九项输入键名列表。 """


class TkInboxTest(SlowTestCase):
    """在真实 Tk 窗口与 ThreadedUiPort 上验证事件队列、尺寸未知状态与请求阻塞的测试类。"""

    def setUp(self) -> None:
        """
        设好时限并载入游戏，并用临时 Tk 窗口确认存在可用显示，否则跳过测试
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

    def assert_results(self, results: Results, keys: list[Key]) -> None:
        """
        断言场景返回的 (状态, 输入) 键集合与预期一致且无失败项
        Keyword arguments:
        results -- 按 (状态, 输入) 归类的检查结果字典
        keys -- 预期覆盖的 (状态, 输入) 检查键列表
        Return arguments:
        无
        """
        self.assertEqual(sorted(results), sorted(keys))
        self.assertEqual(failures(results), [])

    def assert_scenario(self, name: str, keys: list[Key]) -> None:
        """
        运行指定名称的事件队列场景，并断言返回的检查键集合完整且无失败项
        Keyword arguments:
        name -- tests.tk_inbox.SCENARIOS 中登记的场景名称
        keys -- 预期覆盖的 (状态, 输入) 检查键列表
        Return arguments:
        无
        """
        self.assert_results(tk_inbox.run(name), keys)

    def test_replay_before_geometry(self) -> None:
        """验证窗口首次显示前附着会话时，回放文本即时显示而挂起选项等待尺寸已知后再就绪并可应答。"""
        self.assert_results(tk_inbox.attach_results(), [(NOT_READY, "replay")])

    def test_unknown_geometry_holds_the_inbox(self) -> None:
        """验证文本区尺寸未知时暂存输出、清屏、跳过与请求并忽略输入，尺寸恢复后按序释放并可跳过。"""
        names = ["unknown", "output", "overflow", "oversized", "request"]
        names += ["continue", "answer", "scroll away", "scroll back", "grow"]
        names += ["clear confirmed", "skip on", "shrink", "clear unconfirmed"]
        names += ["skip off", "narrow", "player skip"]
        self.assert_scenario(
            "notready",
            [(NOT_READY, name) for name in names]
            + [("flowing/follow", "unknown"), ("awaiting/follow", "answer")],
        )

    def test_exit_while_geometry_unknown(self) -> None:
        """验证文本区尺寸未知且队列积压大量输出时，端口结束会话立即关闭窗口并进入 closed 终态。"""
        self.assert_scenario("exit", [(NOT_READY, "exit")])

    def test_window_close_while_geometry_unknown(self) -> None:
        """验证文本区尺寸未知且有挂起请求时点击窗口关闭，立即取消会话并进入 closed 终态。"""
        self.assert_scenario("close", [(NOT_READY, "exit")])

    def test_unmapped_text_holds_the_inbox(self) -> None:
        """验证缩窗使文本区取消映射而不可显示时退出浏览、暂存事件并解除输入就绪，重映射后恢复并可应答。"""
        self.assert_results(
            tk_unmap.run("unmap"),
            [
                ("flowing/browsing", "unmap"),
                (NOT_READY, "unmap"),
                (NOT_READY, "remap"),
                ("awaiting/follow", "unmap"),
                ("awaiting/follow", "remap"),
            ],
        )

    def test_exit_while_text_unmapped(self) -> None:
        """验证缩窗使文本区取消映射而不可显示且积压输出时，端口结束会话立即关窗并进入 closed 终态。"""
        self.assert_results(tk_unmap.run("unmap-exit"), [(NOT_READY, "exit")])

    def test_clear_while_following(self) -> None:
        """验证流式跟随状态下收到清屏事件时立即清空旧文本，保持投影不变并继续跟随最新输出。"""
        self.assert_scenario(
            "clear-follow", [("flowing/follow", "clear confirmed")]
        )

    def test_clear_while_browsing(self) -> None:
        """验证流式浏览状态下收到清屏事件时立即清空旧文本，保持投影不变并切回跟随模式。"""
        self.assert_scenario(
            "clear-browsing", [("flowing/browsing", "clear confirmed")]
        )

    def test_unknown_geometry_ends_browsing(self) -> None:
        """验证流式浏览状态下文本区尺寸变为未知时，立即退出浏览态、隐藏回底标签并进入 not_ready。"""
        self.assert_scenario(
            "unknown-browsing", [("flowing/browsing", "unknown")]
        )

    def test_events_wait_behind_request_following(self) -> None:
        """验证跟随待答期间后续事件排队等待应答后按序释放，且期间尺寸未知后再恢复时请求重新就绪。"""
        self.assert_scenario(
            "awaiting-follow", [("awaiting/follow", n) for n in AWAITED]
        )

    def test_events_wait_behind_request_browsing(self) -> None:
        """验证浏览待答期间后续事件排队等待应答后释放，且尺寸未知时退出浏览并在恢复后重新就绪。"""
        self.assert_scenario(
            "awaiting-browsing", [("awaiting/browsing", n) for n in AWAITED]
        )

    def test_new_attach_while_flowing(self) -> None:
        """验证流式跟随状态下其他控制器重新附着端口后，当前窗口内容、状态不变且不接收后续事件。"""
        self.assert_scenario(
            "reattach-flowing-follow", [("flowing/follow", "replay")]
        )

    def test_new_attach_while_browsing(self) -> None:
        """验证流式浏览状态下其他控制器重新附着端口后，当前窗口内容、浏览位置不变且不接收后续事件。"""
        self.assert_scenario(
            "reattach-flowing-browsing", [("flowing/browsing", "replay")]
        )

    def test_new_attach_while_awaiting(self) -> None:
        """验证跟随待答状态下其他控制器重新附着端口后，当前窗口内容与待答状态不变且不接收后续事件。"""
        self.assert_scenario(
            "reattach-awaiting-follow", [("awaiting/follow", "replay")]
        )

    def test_new_attach_while_awaiting_browsing(self) -> None:
        """验证浏览待答状态下其他控制器重新附着端口后，当前窗口内容与状态不变且不接收后续事件。"""
        self.assert_scenario(
            "reattach-awaiting-browsing", [("awaiting/browsing", "replay")]
        )
