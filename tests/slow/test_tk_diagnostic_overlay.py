# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下带外诊断浮层测试
==============================
载入游戏后，复用 `tests.tk_session._Session` 在真实 Tk 窗口与 `ThreadedUiPort` 上驱动会话。
验证后台线程发出 `DiagnosticNotice` 时浮层在文本框右下角展示、就地更新、点击关闭不推进门控、
不离开浏览态且不夺取输入框焦点，并在窗口缩放与再次收到通知后保持正常布局。
"""

import signal
import threading
import tkinter

from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_paging import page_lines
from tests.tk_session import _Session
from tests.world import FullWorld


class TkDiagnosticOverlayRealTest(SlowTestCase):
    """在真实 Tk 窗口与 `ThreadedUiPort` 上验证带外诊断浮层布局与交互隔离的测试类。"""

    def setUp(self) -> None:
        """设好时限并载入游戏，用临时 Tk 窗口确认存在可用显示，否则跳过测试。"""
        signal.signal(signal.SIGALRM, self._time_up)
        signal.alarm(self.time_limit)
        remove_parent_guard()
        self.world = FullWorld.load()
        try:
            tkinter.Tk().destroy()
        except tkinter.TclError as error:
            self.skipTest(f"没有可用的显示，无法创建 Tk 窗口：{error}")

    def test_overlay_geometry_update_dismiss_and_isolation(self) -> None:
        """验证后台诊断浮层位于文本框右下角、可就地更新与点击关闭，且不扰动门控、浏览态与焦点。"""
        from Script.Protocol import Continue, DiagnosticLevel

        with _Session() as s:
            s.write(max(60, 3 * page_lines(s)), "line")
            s.ask(lambda port: port.pause())
            s.wheel(-5)
            s.settle(lambda: s.window.view == "browsing", "browsing mode")
            s.window.inputbox.focus_force()
            s.root.update()
            before_attention = s.front.attention
            before_top = s.top()

            def emit_bg(
                level: DiagnosticLevel,
                summary: str,
                detail: str = "",
                source: str = "",
                count: int = 1,
            ) -> None:
                def worker() -> None:
                    s.port.emit_diagnostic(
                        level,
                        summary,
                        detail=detail,
                        source=source,
                        count=count,
                    )

                t = threading.Thread(target=worker, daemon=True)
                t.start()
                t.join(timeout=2.0)

            overlay = s.front._overlay
            assert overlay is not None
            emit_bg(
                "warning",
                "background warning",
                detail="detail text",
                source="bg",
                count=2,
            )
            s.settle(lambda: overlay.visible, "overlay visible")
            ui = overlay._ui
            assert ui is not None
            s.root.update_idletasks()
            self.assertTrue(ui.frame.winfo_ismapped())
            self.assertIn("警告 · bg ×2", str(ui.heading.cget("text")))
            self.assertEqual(str(ui.summary.cget("text")), "background warning")
            self.assertEqual(str(ui.detail.cget("text")), "detail text")

            text_left = s.text.winfo_rootx()
            text_top = s.text.winfo_rooty()
            text_right = text_left + s.text.winfo_width()
            text_bottom = text_top + s.text.winfo_height()
            frame_left = ui.frame.winfo_rootx()
            frame_top = ui.frame.winfo_rooty()
            frame_right = frame_left + ui.frame.winfo_width()
            frame_bottom = frame_top + ui.frame.winfo_height()
            self.assertGreaterEqual(frame_left, text_left)
            self.assertLessEqual(frame_right, text_right)
            self.assertGreaterEqual(frame_top, text_top)
            self.assertLessEqual(frame_bottom, text_bottom)
            self.assertLessEqual(
                frame_right, s.window.scrollbar.winfo_rootx() + 2
            )
            self.assertLessEqual(
                frame_bottom, s.window.inputbox.winfo_rooty() + 2
            )

            emit_bg("error", "updated failure", source="worker")
            s.settle(
                lambda: overlay.current is not None
                and overlay.current.summary == "updated failure",
                "overlay updated",
            )
            self.assertEqual(str(ui.summary.cget("text")), "updated failure")
            self.assertFalse(ui.detail.winfo_ismapped())

            s.click(ui.summary, button=1)
            s.click(ui.summary, button=3)
            self.assertTrue(overlay.visible)
            self.assertIs(s.front.attention, before_attention)
            self.assertTrue(s.browsing(before_top))

            s.click(ui.close, button=1)
            s.settle(lambda: not overlay.visible, "overlay dismissed")
            self.assertFalse(ui.frame.winfo_ismapped())
            self.assertIs(s.front.attention, before_attention)
            self.assertTrue(s.browsing(before_top))
            self.assertIs(s.root.focus_get(), s.window.inputbox)
            self.assertTrue(s.unanswered())

            s.root.geometry("900x600")
            s.root.update()
            emit_bg("info", "after resize", source="ui")
            s.settle(lambda: overlay.visible, "overlay re-shown")
            self.assertTrue(ui.frame.winfo_ismapped())
            self.assertEqual(str(ui.summary.cget("text")), "after resize")

            s.click(s.text, button=1)
            s.settle(lambda: s.window.view == "follow", "returned to follow")
            s.click(s.text, button=1)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())
