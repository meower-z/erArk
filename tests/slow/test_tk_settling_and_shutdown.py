# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下前端重绘门控、统一关闭与草稿保留测试
==================================================
载入游戏后，复用 `tests.tk_session._Session` 在真实 Tk 窗口与 `ThreadedUiPort` 上驱动会话。
八项用例覆盖重绘等待、等待期右键跳过、被接管关闭、窗口关闭与退出断连及输入框文本保留。
是否有可用显示由 `setUp` 中的临时 Tk 窗口判断，没有可用显示时跳过测试。
"""

import signal
import time
import tkinter
from _tkinter import DONT_WAIT, TIMER_EVENTS, WINDOW_EVENTS

from tests import tk_session
from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_session import _Session
from tests.world import FullWorld


def _idle_pending(root: tkinter.Tk) -> bool:
    tk = root.tk
    return any(
        tk.splitlist(tk.call("after", "info", job))[1] == "idle"
        for job in tk.splitlist(tk.call("after", "info"))
    )


class TkSettlingAndShutdownTest(SlowTestCase):
    """在真实 Tk 窗口与 `ThreadedUiPort` 上验证前端重绘门控、统一关闭与草稿保留的测试类。"""

    def setUp(self) -> None:
        """
        设好时限并载入游戏，用临时 Tk 窗口确认存在可用显示，否则跳过测试。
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

    def fenced(self, s: _Session) -> None:
        """
        仅处理 Tk 定时与窗口事件直到出现待执行的空闲回调，使请求停在重绘前阶段。
        Keyword arguments:
        s -- 当前测试使用的真实 Tk 会话封装实例
        Return arguments:
        无
        """
        deadline = time.monotonic() + 5
        while not _idle_pending(s.root):
            if time.monotonic() > deadline:
                self.fail("request not dispatched in 5 s")
            s.root.tk.dooneevent(TIMER_EVENTS | WINDOW_EVENTS | DONT_WAIT)
            time.sleep(0.005)

    def test_input_waits_for_the_repaint(self) -> None:
        """
        验证暂停请求完成重绘前的点击与回车均不改变投影。
        完成一次 Tk 更新进入 `awaiting_backend` 后，点击文本框才会发送 `Continue` 应答。
        """
        from Script.Protocol import Continue

        with _Session() as s:
            s.write(5, "fence")
            s.backend(lambda port: port.pause())
            self.fenced(s)
            before = s.front.attention
            s.text.event_generate("<ButtonPress-1>", x=2, y=2)
            s.window.inputbox.focus_force()
            s.window.inputbox.event_generate("<Return>")
            self.assertIs(s.front.attention, before)
            s.root.update()
            self.assertEqual(s.front.attention.attention, "awaiting_backend")
            s.click(s.text)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())

    def test_player_skip_while_settling_answers_once(self) -> None:
        """
        验证可跳过暂停在等待重绘期间收到右键后立即发送带跳过标记的 `Continue` 并递增 `seq`。
        该请求只应答一次，迟到的重绘信号不改变当前投影对象。
        """
        from Script.Protocol import Continue

        with _Session() as s:
            s.backend(lambda port: port.pause())
            self.fenced(s)
            before = s.front.attention
            s.text.event_generate("<ButtonPress-3>", x=2, y=2)
            skipped = s.front.attention
            self.assertEqual(skipped.seq, before.seq + 1)
            self.assertEqual(s.answer(), Continue(1, 1, skip_pauses=True))
            self.assertTrue(s.unanswered())
            self.assertIs(s.front.attention, skipped)
        self.assertTrue(s.closed())

    def test_takeover_closes_window_in_pump(self) -> None:
        """
        验证会话被新控制器接管后，事件泵会立即销毁旧窗口并将投影版本加一后置为 `closed`。
        新控制器保持控制权，且其提交的 `SubmitChoice` 能正常送达仍在等待的后端调用。
        """
        from Script.Protocol import SubmitChoice

        with _Session() as s:
            s.ask(lambda port: port.choose(("1", "2")))
            before = s.front.attention
            taken = s.port.attach(tk_session._TOKEN)
            s.settle(s.closed, "window destroyed")
            now = s.front.attention
            self.assertEqual(
                (now.attention, now.version), ("closed", before.version + 1)
            )
            epoch = taken.controller_epoch
            self.assertTrue(s.port.controls(epoch))
            answer = SubmitChoice(epoch, 1, "2")
            self.assertTrue(s.port.submit(answer))
            self.assertEqual(s.answer(), answer)

    def test_takeover_closes_window_on_click(self) -> None:
        """
        验证会话被新控制器接管后，在旧窗口文本框上左键点击会立即销毁窗口并进入 `closed`。
        新控制器随后提交的 `Continue` 仍能正常送达后端。
        """
        from Script.Protocol import Continue

        with _Session() as s:
            s.ask(lambda port: port.pause())
            taken = s.port.attach(tk_session._TOKEN)
            s.text.event_generate("<ButtonPress-1>", x=2, y=2)
            self.assertTrue(s.closed())
            self.assertEqual(s.front.attention.attention, "closed")
            answer = Continue(taken.controller_epoch, 1)
            self.assertTrue(s.port.submit(answer))
            self.assertEqual(s.answer(), answer)

    def test_takeover_closes_window_on_enter(self) -> None:
        """
        验证会话被新控制器接管后，在旧窗口输入框中按回车会立即销毁窗口并进入 `closed`。
        新控制器随后提交的 `SubmitText` 仍能正常送达后端。
        """
        from Script.Protocol import SubmitText

        with _Session() as s:
            s.ask(lambda port: port.input_text(8))
            taken = s.port.attach(tk_session._TOKEN)
            s.window.order.set("abc")
            s.window.inputbox.focus_force()
            s.window.inputbox.event_generate("<Return>")
            self.assertTrue(s.closed())
            self.assertEqual(s.front.attention.attention, "closed")
            answer = SubmitText(taken.controller_epoch, 1, "new")
            self.assertTrue(s.port.submit(answer))
            self.assertEqual(s.answer(), answer)

    def test_window_close_while_awaiting_detaches(self) -> None:
        """
        验证等待选项期间触发窗口关闭后，窗口立即销毁且后端调用收到 `SessionCancelled`。
        同时旧控制器代次从端口断开，`port.controls(1)` 返回 `False`。
        """
        from Script.Protocol import SessionCancelled

        with _Session() as s:
            s.ask(lambda port: port.choose(("1",)))
            s.root.tk.eval(s.root.protocol("WM_DELETE_WINDOW"))
            self.assertTrue(s.closed())
            self.assertIsInstance(s.answer(), SessionCancelled)
            self.assertFalse(s.port.controls(1))

    def test_exit_while_flowing_detaches(self) -> None:
        """
        验证流式输出期间后端正常结束后，窗口自动销毁且投影进入 `closed`。
        同时该控制器代次从端口断开，`port.controls(1)` 返回 `False`。
        """
        with _Session() as s:
            s.write(5, "exit")
            s.backend(lambda port: port.finish("normal"))
            s.settle(s.closed, "window destroyed")
            self.assertIsNone(s.answer())
            self.assertEqual(s.front.attention.attention, "closed")
            self.assertFalse(s.port.controls(1))

    def test_reading_click_and_enter_keep_the_draft(self) -> None:
        """
        验证暂停期间点击阅读区发送 `Continue` 并保留草稿，带文本回车不作答，空回车继续暂停。
        验证选项期间左右键点击阅读区均保留草稿并聚焦输入框，回车提交 `SubmitChoice` 后清空。
        验证文本期间超长回车保留草稿，合法文本回车提交 `SubmitText` 后清空输入框。
        """
        from Script.Protocol import Continue, SubmitChoice, SubmitText

        with _Session() as s:
            s.write(5, "draft")
            s.ask(lambda port: port.pause())
            s.window.order.set("draft")
            s.click(s.text)
            self.assertEqual(s.answer(), Continue(1, 1))
            self.assertEqual(s.window.order.get(), "draft")
            s.ask(lambda port: port.pause())
            s.key("Return", "abc")
            self.assertTrue(s.unanswered())
            self.assertEqual(s.window.order.get(), "abc")
            s.key("Return")
            self.assertEqual(s.answer(), Continue(1, 2))
            s.ask(lambda port: port.choose(("1", "2")))
            s.window.order.set("1")
            for button in (1, 3):
                s.click(s.text, button)
                self.assertTrue(s.unanswered())
                self.assertEqual(s.window.order.get(), "1")
            self.assertIs(s.root.focus_get(), s.window.inputbox)
            s.key("Return", "1")
            self.assertEqual(s.answer(), SubmitChoice(1, 3, "1"))
            self.assertEqual(s.window.order.get(), "")
            s.ask(lambda port: port.input_text(8))
            s.key("Return", "123456789")
            self.assertTrue(s.unanswered())
            self.assertEqual(s.window.order.get(), "123456789")
            s.key("Return", "abc")
            self.assertEqual(s.answer(), SubmitText(1, 4, "abc"))
            self.assertEqual(s.window.order.get(), "")
