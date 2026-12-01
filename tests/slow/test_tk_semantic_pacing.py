"""
真实 Tk 窗口下语义节拍停顿测试
==============================
载入游戏后，复用 `tests.tk_session._Session` 在真实 Tk 窗口与 `ThreadedUiPort` 上发送带语义种类的叙事块。
用例覆盖 beat、cue、milestone、summary、receipt 五类语义块的停顿与合并、超高节拍步进、末尾空白行、零高续行与流式片段续接。
是否有可用显示由 `setUp` 中的临时 Tk 窗口判断，没有可用显示时跳过测试。
"""

import signal
import tkinter
from typing import TYPE_CHECKING

from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_paging import (
    attention,
    blocks,
    budget,
    end,
    line_height,
    lines,
    narrate,
    page,
    page_lines,
    shows,
    top,
    turn,
    unread_top,
    wait_for,
)
from tests.tk_session import _Session
from tests.world import FullWorld

if TYPE_CHECKING:
    from Script.Protocol import NarrativeKind, NarrativeOp, ThreadedUiPort


def armed(s: _Session) -> None:
    """等待会话前端在没有任何翻页停顿的情况下直接进入暂停应答就绪。"""
    from Script.Protocol import AttentionProjection

    wait = AttentionProjection(1, "awaiting_backend", "wait", 0, ("continue",))
    s.settle(lambda: s.front.attention == wait, "pause armed at once")


def picture(s: _Session, name: str, height: int) -> None:
    """登记一张指定像素高度的纯色图片资源供 `ImageOp` 使用。"""
    from Script.Frontend.Tk import image_cache

    image = tkinter.PhotoImage(master=s.root, width=40, height=height)
    image_cache.image_data[name] = image


class TkSemanticPacingTest(SlowTestCase):
    """在真实 Tk 窗口与 `ThreadedUiPort` 上验证语义节拍停顿、合并与溢出约束的测试类。"""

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

    def test_beats_and_cues_pause_by_meaning(self) -> None:
        """验证 beat 后停顿一次、cue 与其后 beat 同屏出现、beat 与其后 summary 分开停顿。"""
        from Script.Protocol import Continue

        with _Session() as s:
            blocks(
                s,
                ("beat", lines(3, "talk")),
                ("cue", lines(1, "climax")),
                ("beat", lines(2, "moan")),
                ("summary", lines(2, "stat")),
                then="pause",
            )
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "talk 2\n"))
            self.assertFalse(shows(s, "climax 0\n"))
            turn(s)
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "climax 0\n") and shows(s, "moan 1\n"))
            self.assertFalse(shows(s, "stat 0\n"))
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, "stat 1\n"))
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())

    def test_milestones_are_highlighted_and_merge(self) -> None:
        """验证相邻 milestone 带醒目背景并合并为一次停顿，milestone 后的 beat 先停顿一次。"""
        from Script.Frontend.Tk.surface import MILESTONE, MILESTONE_BACKGROUND
        from Script.Protocol import Continue

        with _Session() as s:
            blocks(
                s,
                ("milestone", lines(1, "medal")),
                ("milestone", lines(1, "mark")),
                then="pause",
            )
            armed(s)
            first, last = s.text.tag_ranges(MILESTONE)
            self.assertEqual(s.text.get(first, last), "medal 0\nmark 0\n")
            self.assertEqual(
                s.text.tag_cget(MILESTONE, "background"), MILESTONE_BACKGROUND
            )
            self.assertEqual(s.text.tag_names()[-1], MILESTONE)
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
            blocks(
                s, ("milestone", lines(1, "born")), ("beat", lines(1, "cry"))
            )
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "born 0\n"))
            self.assertFalse(shows(s, "cry 0\n"))
            turn(s)
            s.settle(lambda: shows(s, "cry 0\n"), "beat after the milestone")
        self.assertTrue(s.closed())

    def test_summaries_merge_until_the_threshold(self) -> None:
        """验证连续单行 summary 合并到未读高度达到可见高度 40% 后才停顿一次。"""
        with _Session() as s:
            row, quota = line_height(s), page(s) * 40 // 100
            count = 2 * page_lines(s)
            summary: "NarrativeKind" = "summary"
            parts: list[tuple["NarrativeKind", tuple["NarrativeOp", ...]]] = [
                (summary, lines(1, f"s{n}")) for n in range(count)
            ]
            blocks(s, *parts, then="pause")
            spans = []
            while wait_for(s, "hold_page", "awaiting_backend") == "hold_page":
                spans.append(end(s) - unread_top(s))
                turn(s)
            self.assertGreaterEqual(len(spans), 2)
            self.assertTrue(all(quota <= n < quota + row for n in spans))
            self.assertTrue(shows(s, f"s{count - 1} 0\n"))
        self.assertTrue(s.closed())

    def test_receipt_holds_once_before_the_panel(self) -> None:
        """验证菜单回执之后回到面板前停顿一次，继续后整块绘制面板并可点选。"""
        from Script.Protocol import ButtonOp, SubmitChoice, TextOp

        def run(port: "ThreadedUiPort") -> object:
            port.emit_block("receipt", (TextOp("bought\n"),))
            for n in range(5):
                port.emit_panel(ButtonOp(f"[{n}] item {n}\n", str(n)))
            return port.choose(tuple(str(n) for n in range(5)))

        with _Session() as s:
            s.backend(run)
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, "bought\n"))
            self.assertEqual(len(s.front.renderer.cmd_tag_map), 0)
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertEqual(len(s.front.renderer.cmd_tag_map), 5)
            s.click_button("4")
            self.assertEqual(s.answer(), SubmitChoice(1, 1, "4", "button"))
        self.assertTrue(s.closed())

    def test_oversized_beat_steps_by_the_budget_then_pauses(self) -> None:
        """验证超过一整屏的 beat 整块绘制并按页面填充预算步进，读完最后一屏后在下一 beat 前停顿。"""
        with _Session() as s:
            count = 3 * page_lines(s)
            blocks(
                s, ("beat", lines(count, "long")), ("beat", lines(1, "next"))
            )
            wait_for(s, "hold_page")
            self.assertTrue(shows(s, f"long {count - 1}\n"))
            holds = []
            while True:
                s.settle(lambda: s.front.gate.fence is None, "settled")
                if attention(s) != "hold_page":
                    break
                follow = end(s) - page(s)
                holds.append(
                    (top(s), follow, unread_top(s), shows(s, "next 0\n"))
                )
                turn(s)
            pinned = [hold[0] for hold in holds[:-1]]
            gaps = {b - a for a, b in zip(pinned, pinned[1:], strict=False)}
            self.assertEqual((len(pinned) >= 3, gaps), (True, {budget(s)}))
            self.assertEqual(pinned[0], holds[0][2])
            self.assertEqual(holds[-1][0], holds[-1][1])
            self.assertFalse(any(hold[3] for hold in holds))
            self.assertTrue(shows(s, "next 0\n"))
        self.assertTrue(s.closed())

    def test_trailing_blank_lines_keep_the_story_in_view(self) -> None:
        """验证末尾空白行不计入未读高度，暂停直接就绪且视口顶端仍显示未读内容起点。"""
        from Script.Protocol import ImageOp, TextOp

        with _Session() as s:
            picture(s, "pacing-mid", (budget(s) + page(s)) // 2)
            narrate(s, ImageOp("pacing-mid"), TextOp("\n\n\n\n"), then="pause")
            armed(s)
            self.assertLessEqual(top(s), unread_top(s))
            self.assertTrue(budget(s) < end(s) - unread_top(s) <= page(s))
        self.assertTrue(s.closed())

    def test_zero_height_continuation_does_not_hold(self) -> None:
        """验证未读高度介于预算与整页之间时，在同一行续接的文字不触发翻页停顿。"""
        from Script.Protocol import ImageOp, TextOp

        with _Session() as s:
            picture(s, "pacing-wide", (budget(s) + page(s)) // 2)
            narrate(s, ImageOp("pacing-wide"), TextOp("tail"))
            s.settle(lambda: shows(s, "tail"), "wide line drawn")
            self.assertGreater(end(s) - unread_top(s), budget(s))
            narrate(s, TextOp(" more"), then="pause")
            armed(s)
            self.assertTrue(shows(s, "tail more"))
        self.assertTrue(s.closed())

    def test_streamed_tokens_page_by_paragraph(self) -> None:
        """验证逐片段刷出的流式叙事在停顿期间按空行续接成段落排队，每页不超过页面填充预算。"""
        from Script.Frontend.Tk.paging import QUEUE_LIMIT
        from Script.Protocol import Continue, TextOp

        def run(port: "ThreadedUiPort", paras: int) -> object:
            for p in range(paras):
                for n in range(3):
                    for token in (f"p{p} ", f"l{n}", "\n"):
                        port.emit_narrative(TextOp(token))
                        port.flush()
                port.emit_narrative(TextOp("\n"))
                port.flush()
            return port.pause()

        with _Session() as s:
            paras = page_lines(s)
            s.backend(lambda port: run(port, paras))
            wait_for(s, "hold_page")
            self.assertTrue(s.unanswered())
            queued = QUEUE_LIMIT - s.front.pager.room()
            self.assertLessEqual(queued, 2 * paras + 1)
            spans = []
            while wait_for(s, "hold_page", "awaiting_backend") == "hold_page":
                spans.append(end(s) - unread_top(s))
                turn(s)
            self.assertGreaterEqual(len(spans), 2)
            self.assertTrue(all(n <= budget(s) for n in spans))
            self.assertTrue(shows(s, f"p{paras - 1} l2\n"))
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())

    def test_inline_style_def_inside_block_triggers_budget_hold(self) -> None:
        """验证语义块内自定大字号样式在真实 Tk 测量中生效，不越过 0.85 填充预算且不污染协议标签。"""
        from Script.Frontend.Tk.surface import MILESTONE
        from Script.Protocol import Continue, ImageOp, StyleDefOp, TextOp

        with _Session() as s:
            picture(s, "pacing-style-base", max(1, budget(s) - 60))
            blocks(
                s,
                (
                    "milestone",
                    (
                        StyleDefOp(
                            "milestone",
                            "#0f0",
                            "#111",
                            "Sans",
                            12,
                            False,
                            False,
                            False,
                        ),
                        ImageOp("pacing-style-base"),
                        TextOp("m1\n", ("milestone",)),
                    ),
                ),
                (
                    "milestone",
                    (
                        StyleDefOp(
                            "giant",
                            "#fff",
                            "#000",
                            "Sans",
                            400,
                            True,
                            False,
                            False,
                        ),
                        TextOp("GIANT\n", ("giant",)),
                    ),
                ),
                then="pause",
            )
            wait_for(s, "hold_page")
            self.assertFalse(shows(s, "GIANT"))
            self.assertNotEqual(MILESTONE, "milestone")
            self.assertEqual(s.text.tag_cget("milestone", "background"), "#111")
            turn(s)
            wait_for(s, "awaiting_backend")
            self.assertTrue(shows(s, "GIANT"))
            s.click(s.window.inputbox)
            self.assertEqual(s.answer(), Continue(1, 1))
        self.assertTrue(s.closed())
