# -*- coding: UTF-8 -*-
"""
Tk 前端以单个开关同步玩家与后端跳过状态
=======================================
载入游戏后，在真实 Tk 窗口上将 TkFrontend 连接到 ThreadedUiPort。
测试屏蔽 root.mainloop，以 root.update 驱动事件泵，并在工作线程中调用后端端口。
鼠标操作通过文本框上的 ButtonPress 事件触发，验证右键、流事件、面板同步与附着恢复对跳过开关的作用。
是否有可用的显示由 setUp 里的临时 Tk 窗口判断。没有可用显示时跳过测试。
"""

import queue
import signal
import threading
import time
import tkinter
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest import mock

from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.world import FullWorld

if TYPE_CHECKING:
    from Script.Protocol import ThreadedUiPort

TOKEN = "skip-owner"
""" 测试连接 ThreadedUiPort 与 TkFrontend 所用的鉴权令牌 """
SETTLE_SECONDS = 5
""" 等待前端窗口状态或后端调用结果收敛的最长秒数 """


class TkSkipOwnerTest(SlowTestCase):
    """在真实 Tk 窗口与 ThreadedUiPort 上验证前端单一跳过开关的测试类"""

    def setUp(self) -> None:
        """
        设好时限，载入游戏，用一个临时 Tk 窗口确认有可用的显示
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

    def start(
        self, before_attach: "Callable[[ThreadedUiPort], None] | None" = None
    ) -> None:
        """
        创建会话端口与 TkFrontend，启动后端工作线程并等待主窗口显示
        Keyword arguments:
        before_attach -- 附着前端前在端口上执行的回调，默认为 None
        Return arguments:
        无
        """
        from Script.Core.frontend_bootstrap import build_frontend_bootstrap
        from Script.Frontend.Tk.app import TkFrontend
        from Script.Protocol import ThreadedUiPort

        self.port = ThreadedUiPort(TOKEN)
        if before_attach is not None:
            before_attach(self.port)
        self.frontend = TkFrontend(self.port, TOKEN, build_frontend_bootstrap())
        self.root = self.frontend.window.root
        mainloop = mock.patch.object(self.root, "mainloop")
        mainloop.start()
        self.addCleanup(mainloop.stop)
        self.calls: queue.Queue[Callable[[ThreadedUiPort], object] | None]
        self.calls = queue.Queue()
        self.results: queue.Queue[object] = queue.Queue()
        worker = threading.Thread(target=self._serve, daemon=True)
        worker.start()
        self.addCleanup(worker.join, SETTLE_SECONDS)
        self.addCleanup(self.calls.put, None)
        self.addCleanup(self.frontend.close)
        self.frontend.run()
        self.settle(self.root.winfo_ismapped, "主窗口已显示")

    def _serve(self) -> None:
        """
        在后台工作线程中顺序取出端口调用并执行，将返回值或异常放入结果队列
        Keyword arguments:
        无
        Return arguments:
        无
        """
        while (call := self.calls.get()) is not None:
            try:
                self.results.put(call(self.port))
            except BaseException as error:
                self.results.put(error)

    def settle(self, done: Callable[[], bool], what: str) -> None:
        """
        在时限内循环调用 root.update 直到条件成立，超时则使测试失败
        Keyword arguments:
        done -- 每次轮询检查的结束条件回调
        what -- 超时失败信息中说明的目标状态
        Return arguments:
        无
        """
        deadline = time.monotonic() + SETTLE_SECONDS
        while not done():
            if time.monotonic() > deadline:
                self.fail(f"{SETTLE_SECONDS} 秒内未达成：{what}")
            self.root.update()
            time.sleep(0.01)
        self.root.update()

    def backend(self, call: "Callable[[ThreadedUiPort], object]") -> None:
        """
        将一条后端端口调用加入工作线程执行队列
        Keyword arguments:
        call -- 接收 ThreadedUiPort 的后端调用函数
        Return arguments:
        无
        """
        self.calls.put(call)

    def answer(self) -> object:
        """
        等待后端工作线程产出结果并返回队列中的下一项
        Keyword arguments:
        无
        Return arguments:
        object -- 后端端口调用的返回值或捕获的异常对象
        """
        self.settle(lambda: not self.results.empty(), "后端调用返回")
        return self.results.get()

    def click(self, button: int) -> None:
        """
        在主窗口文本框左上角发送指定鼠标按键按下事件并刷新一次事件循环
        Keyword arguments:
        button -- Tk 鼠标按键编号，左键为 1，右键为 3
        Return arguments:
        无
        """
        self.frontend.window.textbox.event_generate(
            f"<ButtonPress-{button}>", x=4, y=4
        )
        self.root.update()

    def test_player_skip_while_flowing_carries_on(self) -> None:
        """验证无挂起请求时右键开启跳过开关，前后端先后跳过两次暂停且开关保持开启"""
        from Script.Protocol import Continue

        self.start()
        self.click(3)
        self.assertTrue(self.frontend.gate.skip_requested)
        self.backend(lambda port: port.pause())
        self.assertEqual(self.answer(), Continue(1, 1, skip_pauses=True))
        self.backend(lambda port: port.pause())
        self.assertEqual(self.answer(), Continue(1, 0, skip_pauses=True))
        self.assertTrue(self.frontend.gate.skip_requested)

    def test_stream_skip_on_turns_skip_on(self) -> None:
        """验证后端调用 set_skip_pauses(True) 后前端跳过开关随之开启"""
        self.start()
        self.assertFalse(self.frontend.gate.skip_requested)
        self.backend(lambda port: port.set_skip_pauses(True))
        self.assertIsNone(self.answer())
        self.settle(lambda: self.frontend.gate.skip_requested, "跳过开关已开启")

    def test_stream_skip_off_cancels_player_skip(self) -> None:
        """验证右键后后端关闭跳过时前端同步关闭开关，随后的暂停等待左键确认"""
        from Script.Protocol import Continue

        self.start()
        self.click(3)
        self.assertTrue(self.frontend.gate.skip_requested)
        self.backend(
            lambda port: (port.set_skip_pauses(False), port.pause())[1]
        )
        self.settle(lambda: self.frontend.gate.armed, "暂停请求已就绪")
        self.assertTrue(self.results.empty())
        self.assertFalse(self.frontend.gate.skip_requested)
        self.click(1)
        self.assertEqual(self.answer(), Continue(1, 1))

    def test_player_skip_while_awaiting_wait(self) -> None:
        """验证等待暂停期间右键会发送跳过应答并使前端跳过开关保持开启"""
        from Script.Protocol import Continue

        self.start()
        self.backend(lambda port: port.pause())
        self.settle(lambda: self.frontend.gate.armed, "暂停请求已就绪")
        self.click(3)
        self.assertEqual(self.answer(), Continue(1, 1, skip_pauses=True))
        self.assertTrue(self.frontend.gate.skip_requested)

    def test_choice_and_text_keep_skip_off(self) -> None:
        """验证选项请求到来会清除右键跳过，文本输入期间右键不开启跳过也不触发应答"""
        from Script.Protocol import SubmitChoice, SubmitText

        self.start()
        self.click(3)
        self.backend(lambda port: port.choose(("1",)))
        self.settle(lambda: self.frontend.gate.armed, "选项请求已就绪")
        self.assertFalse(self.frontend.gate.skip_requested)
        self.frontend.window.order.set("1")
        self.frontend.window.inputbox.event_generate("<Return>")
        self.assertEqual(self.answer(), SubmitChoice(1, 1, "1"))
        self.backend(lambda port: port.input_text(8))
        self.settle(lambda: self.frontend.gate.armed, "文本请求已就绪")
        self.click(3)
        self.assertFalse(self.frontend.gate.skip_requested)
        self.assertTrue(self.results.empty())
        self.frontend.window.order.set("abc")
        self.frontend.window.inputbox.event_generate("<Return>")
        self.assertEqual(self.answer(), SubmitText(1, 2, "abc"))
        self.assertFalse(self.frontend.gate.skip_requested)

    def test_attach_restores_skip_and_sync_panel_clears_it(self) -> None:
        """验证附着回放含面板同步的投影后仍按快照恢复跳过开关，实时面板同步再将其关闭"""
        from Script.Protocol import TextOp

        def before_attach(port: "ThreadedUiPort") -> None:
            port.emit_op(TextOp("skip owner\n"))
            port.sync_panel(1, "pick")
            port.set_skip_pauses(True)

        self.start(before_attach)
        self.assertTrue(self.frontend.gate.skip_requested)
        self.backend(lambda port: port.sync_panel(1, "pick"))
        self.assertIsNone(self.answer())
        self.settle(
            lambda: not self.frontend.gate.skip_requested, "跳过开关已关闭"
        )
