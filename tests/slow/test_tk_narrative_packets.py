# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下叙事包节拍停顿测试
================================
载入游戏后，复用 `tests.tk_session._Session` 在真实 Tk 窗口与 `ThreadedUiPort` 上发布剧情包与摘要包。
用例覆盖纯提示合并、同包提示与剧情、摘要阈值、末尾空白行、包内样式的隔离测量、超页步进与其后的无类型逐行分页。
是否有可用显示由 `setUp` 中的临时 Tk 窗口判断，没有可用显示时跳过测试。
"""

import signal
import tkinter
from typing import TYPE_CHECKING

from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_paging import (
    budget,
    end,
    line_height,
    lines,
    narrate,
    page,
    page_lines,
    publish,
    shows,
    step_through,
    turn,
    unread_top,
    wait_for,
)
from tests.tk_session import _Session
from tests.world import FullWorld

if TYPE_CHECKING:
    from Script.Protocol import StoryPacket, SummaryPacket


def note(count: int, word: str) -> "StoryPacket":
    """构造只有 notice 的纯提示包。"""
    from Script.Protocol import StoryPacket

    return StoryPacket("s", 0, lines(count, word))


def tale(count: int, word: str) -> "StoryPacket":
    """构造只有 story 的剧情包。"""
    from Script.Protocol import StoryPacket

    return StoryPacket("s", 0, (), lines(count, word))


def tally(count: int, word: str) -> "SummaryPacket":
    """构造数值摘要包。"""
    from Script.Protocol import SummaryPacket

    return SummaryPacket("s", 0, lines(count, word))


class TkNarrativePacketsTest(SlowTestCase):
    """在真实 Tk 窗口与 `ThreadedUiPort` 上验证叙事包的节拍停顿、测量与超页步进。"""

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

    def test_notices_coalesce_then_a_story_pauses_once(self) -> None:
        """验证三个相邻纯提示包一起显示，在剧情包前停顿一次，剧情包后的暂停不再多停。"""
        from Script.Protocol import Continue

        with _Session() as s:
            notes = (note(2, "a"), note(2, "b"), note(2, "c"))
            publish(s, *notes, tale(2, "t"), then="pause")
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "c 1\n"))
            self.assertFalse(shows(s, "t 0\n"))
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, "t 1\n"))
            self.assertEqual(s.front.attention.seq, 1)
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())

    def test_one_event_notice_and_story_draw_together(self) -> None:
        """验证同包的提示与剧情一起显示且只带包内样式标签，在其后的摘要包前停顿一次。"""
        from Script.Protocol import StoryPacket, TextOp

        with _Session() as s:
            packet = StoryPacket(
                "s", 0, (TextOp("climax\n"),), (TextOp("she gasps\n"),)
            )
            publish(s, packet, tally(2, "sum"), then="pause")
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "climax\nshe gasps\n"))
            self.assertFalse(shows(s, "sum 0\n"))
            for word in ("climax", "she gasps"):
                index = s.text.search(word, "1.0")
                self.assertEqual(s.text.tag_names(index), ("standard",))
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, "sum 1\n"))
            self.assertEqual(s.front.attention.seq, 1)
        self.assertTrue(s.closed())

    def test_summaries_merge_below_the_threshold(self) -> None:
        """验证已有未读低于 40% 页高时相邻摘要包合并，达到阈值后在下一个摘要包前停顿。"""
        with _Session() as s:
            rows = page_lines(s)
            first, second = rows * 3 // 10, rows // 4 + 2
            publish(
                s,
                tally(first, "a"),
                tally(second, "b"),
                tally(2, "c"),
                then="pause",
            )
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, f"b {second - 1}\n"))
            self.assertFalse(shows(s, "c 0\n"))
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, "c 1\n"))
        self.assertTrue(s.closed())

    def test_trailing_blank_lines_do_not_hold_before_a_pause(self) -> None:
        """验证可见部分未超页而末尾空白行超页的剧情包直接进入暂停就绪，不出现翻页停顿。"""
        from Script.Protocol import AttentionProjection, StoryPacket, TextOp

        with _Session() as s:
            rows = page_lines(s)
            text = "x\n" * (rows - 1) + "\n" * rows
            publish(s, StoryPacket("s", 0, (), (TextOp(text),)), then="pause")
            wait = AttentionProjection(
                1, "awaiting_backend", "wait", 0, ("continue",)
            )
            s.settle(lambda: s.front.attention == wait, "pause armed")
            self.assertGreater(end(s) - unread_top(s), page(s))
            self.assertIsNotNone(s.text.dlineinfo(s.text.search("x", "1.0")))
        self.assertTrue(s.closed())

    def test_inline_style_is_measured_without_touching_styles(self) -> None:
        """验证包内样式定义按临时标签参与合并测量从而先停顿，测量不留下全局样式或临时标签。"""
        from tkinter import font

        from Script.Frontend.Tk.render import SKETCH_TAG
        from Script.Protocol import StoryPacket, StyleDefOp, TextOp

        with _Session() as s:
            size = next(
                n
                for n in range(page(s), 0, -1)
                if font.Font(root=s.root, family="Sans", size=-n).metrics(
                    "linespace"
                )
                <= page(s) * 9 // 10
            )
            big = StyleDefOp(
                "packet big", "#fff", "#000", "Sans", -size, False, False, False
            )
            loud = StoryPacket("s", 0, (big, TextOp("big\n", ("packet big",))))
            publish(s, note(2, "a"), loud, then="pause")
            wait_for(s, "hold_page")
            self.assertFalse(shows(s, "big\n"))
            names = s.text.tag_names()
            self.assertNotIn("packetbig", names)
            self.assertFalse([n for n in names if n.startswith(SKETCH_TAG)])
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, "big\n"))
            self.assertGreater(end(s) - unread_top(s), budget(s) // 2)
        self.assertTrue(s.closed())

    def test_oversized_story_steps_then_untyped_lines_page_per_line(
        self,
    ) -> None:
        """验证超页剧情包按页面填充预算步进，读完后无类型叙事先停顿一次，再按原有逐行规则分页。"""
        with _Session() as s:
            rows, row, fill = page_lines(s), line_height(s), budget(s)
            publish(s, tale(3 * rows, "tale"))
            wait_for(s, "hold_page")
            tops = step_through(s)
            gaps = {b - a for a, b in zip(tops, tops[1:], strict=False)}
            self.assertEqual((len(tops) >= 2, gaps), (True, {fill}))
            narrate(s, *lines(2 * rows, "free"), then="pause")
            wait_for(s, "hold_page")
            self.assertFalse(shows(s, "free 0\n"))
            turn(s)
            spans = []
            while wait_for(s, "hold_page", "awaiting_backend") == "hold_page":
                spans.append(end(s) - unread_top(s))
                turn(s)
            self.assertTrue(spans)
            self.assertTrue(all(fill - row < n <= fill for n in spans))
            self.assertEqual(s.front.attention.request_kind, "wait")
        self.assertTrue(s.closed())
