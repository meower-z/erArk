# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下叙事分页、大面板与未读保护测试
============================================
载入游戏后，复用 `tests.tk_session._Session` 在真实 Tk 窗口与 `ThreadedUiPort` 上驱动会话。
八项用例覆盖多段剧情接大面板、连续面板、超高行与大图步进、隐藏恢复分页、超预算未超页单元、高空白行、清屏与裁剪保护。
是否有可用显示由 `setUp` 中的临时 Tk 窗口判断，没有可用显示时跳过测试。
"""

import signal
import tkinter
from typing import TYPE_CHECKING

from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_paging import (
    attention,
    budget,
    pixels,
    end,
    line_height,
    lines,
    menu,
    narrate,
    page,
    page_lines,
    paragraphs,
    shows,
    step_through,
    top,
    turn,
    unread_top,
    wait_for,
)
from tests.tk_session import _Session
from tests.world import FullWorld

if TYPE_CHECKING:
    from Script.Protocol import ThreadedUiPort


class TkNarrativePagingTest(SlowTestCase):
    """在真实 Tk 窗口与 `ThreadedUiPort` 上验证叙事分页、翻页提示与未读裁剪保护的测试类。"""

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

    def test_story_then_large_panel_holds_once_before_the_panel(self) -> None:
        """验证多段剧情按段落填至页面填充预算分页并在 600 按钮菜单前停顿一次，随后整块绘制菜单并可点选。"""
        from Script.Protocol import SubmitChoice

        with _Session() as s:
            row, fill = line_height(s), budget(s)
            fit = (fill // row + 1) // 4
            count = 2 * fit + 1
            menu(s, 600, *paragraphs(count, 3, "line"))
            holds, spans = [], []
            while wait_for(s, "hold_page", "awaiting_backend") == "hold_page":
                last = shows(s, f"line {count - 1}.2\n")
                holds.append((len(s.front.renderer.cmd_tag_map), last))
                spans.append(end(s) - unread_top(s))
                turn(s)
            self.assertEqual(holds, [(0, False), (0, False), (0, True)])
            self.assertTrue(all(fill - 4 * row < n <= fill for n in spans[:2]))
            self.assertLessEqual(spans[2], fill)
            self.assertEqual(len(s.front.renderer.cmd_tag_map), 600)
            self.assertEqual(s.front.attention.seq, 3)
            s.click_button("599")
            self.assertEqual(s.answer(), SubmitChoice(1, 1, "599", "button"))
        self.assertTrue(s.closed())

    def test_panel_after_panel_draws_without_a_hold(self) -> None:
        """验证连续两个面板之间不触发翻页停顿，400 个按钮一次性绘制并直接进入选择就绪。"""
        from Script.Protocol import AttentionProjection, SubmitChoice

        with _Session() as s:
            menu(s, 5)
            wait_for(s, "awaiting_backend")
            s.click_button("4")
            self.assertEqual(s.answer(), SubmitChoice(1, 1, "4", "button"))
            menu(s, 400)
            wait_for(s, "awaiting_backend")
            ids = tuple(str(n) for n in range(400))
            now = AttentionProjection(3, "awaiting_backend", "choose", 1, ids)
            self.assertEqual(s.front.attention, now)
            self.assertEqual(len(s.front.renderer.cmd_tag_map), 400)
        self.assertTrue(s.closed())

    def test_oversized_line_and_tall_image_step_by_the_budget(self) -> None:
        """验证单条超高文本行与超高图片按页面填充预算逐次步进，且固定页滚底后保持在浏览态。"""
        from Script.Frontend.Tk import image_cache
        from Script.Protocol import ImageOp, TextOp

        with _Session() as s:
            narrate(s, TextOp("word " * 10000))
            wait_for(s, "hold_page")
            pinned, seq = top(s), s.front.attention.seq
            self.assertEqual(pinned, unread_top(s))
            for _ in range(200):
                if s.text.yview()[1] >= 1.0:
                    break
                s.key("Next")
            self.assertEqual((s.window.view, s.badge()), ("browsing", True))
            self.assertEqual(attention(s), "hold_page")
            s.click(s.window.badge)
            self.assertEqual((top(s), s.front.attention.seq), (pinned, seq))
            self.assertEqual(s.window.view, "follow")
            tops = step_through(s)
            gaps = {b - a for a, b in zip(tops, tops[1:], strict=False)}
            self.assertEqual((len(tops) >= 2, gaps), (True, {budget(s)}))
            self.assertEqual(top(s) + page(s), end(s))
            height = 2 * page(s) + 30
            image = tkinter.PhotoImage(master=s.root, width=40, height=height)
            image_cache.image_data["paging-tall"] = image
            tall = (TextOp("\n"), ImageOp("paging-tall"), TextOp("beside\n"))
            narrate(s, *tall, then="pause")
            wait_for(s, "hold_page")
            start = pixels(s, "1.0", "2.0")
            tail = end(s) - page(s)
            tops = step_through(s)
            self.assertEqual(tops, [tail, start, start + budget(s)])
            self.assertEqual(s.front.attention.request_kind, "wait")
        self.assertTrue(s.closed())

    def test_pause_after_hidden_story_recovers_into_a_page(self) -> None:
        """验证窗口隐藏期间到达的长剧情与暂停在窗口重新显示后恢复为逐页阅读，再进入暂停应答。"""
        from Script.Protocol import Continue

        with _Session() as s:
            count = 3 * page_lines(s)
            s.root.withdraw()
            s.settle(lambda: not s.text.winfo_ismapped(), "window hidden")
            narrate(s, *lines(count, "hidden"), then="pause")
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, f"hidden {count - 1}\n"))
            s.root.deiconify()
            wait_for(s, "hold_page")
            self.assertEqual(top(s), unread_top(s))
            self.assertEqual(s.text.get("@0,0", "@0,0 lineend"), "hidden 0")
            self.assertTrue(s.unanswered())
            self.assertEqual(len(step_through(s)), 3)
            self.assertEqual(s.front.attention.request_kind, "wait")
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())

    def test_unit_past_the_budget_within_the_page_holds_once(self) -> None:
        """验证超预算但未超页的图片接暂停时直接就绪，接后续剧情时先翻页停顿一次再显示余下文本。"""
        from Script.Frontend.Tk import image_cache
        from Script.Protocol import (
            AttentionProjection,
            Continue,
            ImageOp,
            TextOp,
        )

        with _Session() as s:
            height = (budget(s) + page(s)) // 2
            image = tkinter.PhotoImage(master=s.root, width=40, height=height)
            image_cache.image_data["paging-wide"] = image
            wide = (ImageOp("paging-wide"), TextOp("\n"))
            narrate(s, *wide, then="pause")
            wait = AttentionProjection(
                1, "awaiting_backend", "wait", 0, ("continue",)
            )
            s.settle(lambda: s.front.attention == wait, "pause armed")
            span = end(s) - unread_top(s)
            self.assertTrue(budget(s) < span <= page(s))
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
            narrate(s, *wide, TextOp("\n"), *lines(2, "after"))
            wait_for(s, "hold_page")
            self.assertFalse(shows(s, "after 0\n"))
            turn(s)
            s.settle(lambda: shows(s, "after 1\n"), "next page")
            self.assertEqual(attention(s), "flowing")
        self.assertTrue(s.closed())

    def test_tall_blank_lines_never_hold(self) -> None:
        """验证即使超大字号空白行高度超过一页，也不会触发翻页停顿而直接进入暂停就绪。"""
        from Script.Protocol import AttentionProjection, StyleDefOp, TextOp

        with _Session() as s:
            huge = StyleDefOp(
                "huge", "#fff", "#000", "Sans", 900, False, False, False
            )
            blank = TextOp("\n\n", ("huge",))
            narrate(s, huge, blank, TextOp("after\n"), then="pause")
            wait = AttentionProjection(
                1, "awaiting_backend", "wait", 0, ("continue",)
            )
            s.settle(lambda: s.front.attention == wait, "pause armed")
            self.assertGreater(pixels_of_blank(s), page(s))
        self.assertTrue(s.closed())

    def test_clear_after_a_confirmed_pause_does_not_hold_again(self) -> None:
        """验证已确认暂停后的清屏直接执行，而未读剧情后的清屏先停顿一次再清屏。"""
        from Script.Protocol import Continue

        with _Session() as s:
            narrate(s, *lines(5, "story"), then="pause")
            wait_for(s, "awaiting_backend")
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
            s.call(lambda port: port.clear("screen"))
            s.settle(lambda: not shows(s, "story 4"), "cleared")
            self.assertEqual(s.front.attention.version, 2)
            narrate(s, *lines(5, "unread"))
            s.settle(lambda: shows(s, "unread 4"), "unread story")
            s.call(lambda port: port.clear("screen"))
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "unread 4"))
            turn(s)
            s.settle(lambda: not shows(s, "unread 4"), "cleared after continue")
            self.assertEqual(attention(s), "flowing")
        self.assertTrue(s.closed())

    def test_browsing_stream_keeps_the_hard_cap_and_the_unread_mark(
        self,
    ) -> None:
        """验证浏览态持续输出仍受硬上限裁剪，且裁剪始终保留未读标记行而不破坏当前翻页停顿。"""
        from Script.Config import normal_config

        cap = 80 * normal_config.config_normal.text_hight
        with _Session() as s:
            s.write(3 * page_lines(s), "seen")
            s.click(s.text, 3)
            s.wheel(-5)
            self.assertEqual(s.window.view, "browsing")
            for batch in range(12):
                s.call(
                    lambda port, b=batch: stream(port, cap // 10, f"skip{b}")
                )
            s.root.update()
            self.assertLessEqual(s.lines(), cap + cap // 10)
            s.call(lambda port: port.set_skip_pauses(False))
            s.settle(lambda: not s.front.gate.skip_requested, "skip off")
            narrate(s, *paragraphs(page_lines(s), 2, "held"))
            wait_for(s, "hold_page")
            s.wheel(-5)
            first = s.text.get("unread", "unread lineend")
            s.front.renderer.trim()
            self.assertEqual(s.text.get("unread", "unread lineend"), first)
            self.assertEqual(attention(s), "hold_page")
            s.click(s.window.badge)
            self.assertEqual(top(s) + page(s), end(s))
            drawn = s.text.get("1.0", "end").count("held ")
            turn(s)
            self.assertGreater(s.text.get("1.0", "end").count("held "), drawn)
        self.assertTrue(s.closed())


def stream(port: "ThreadedUiPort", count: int, word: str) -> None:
    """向会话端口连续写入指定行数的编号叙事文本并刷出缓冲。"""
    from Script.Protocol import TextOp

    for n in range(count):
        port.emit_narrative(TextOp(f"{word} {n}\n"))
    port.flush()


def pixels_of_blank(s: _Session) -> int:
    """测量文本框第 1 行与第 2 行（索引 "1.0" 至 "3.0"）空白行的垂直像素高度。"""
    return pixels(s, "1.0", "3.0")
