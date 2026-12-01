"""
`Pager` 语义节拍停顿单元测试。
覆盖五类语义块的停顿与合并、cue 前导绑定、超高节拍步进、零高续行、末尾空白行与流式续接。
"""

from Script.Frontend.Tk.gate import HoldPage, Settling, Streaming
from Script.Protocol import (
    AttachmentSnapshot,
    NarrativeChunk,
    SkipPauses,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    CHOOSE,
    PAUSE,
    Rig,
    blank,
    block,
    held,
    narrative,
    panel,
    story,
)


def lines(kind: str, count: int, word: str = "") -> list[str]:
    """返回 `block` 样本绘制出的逐行标签列表。"""
    return [f"{word or kind} {n}\n" for n in range(count)]


def turn(rig: Rig) -> Rig:
    """让当前翻页停顿完成重绘并继续一次，返回夹具自身。"""
    rig.settle()
    rig.pager.proceed()
    return rig


class SemanticPauseTest(FastTestCase):
    """验证 `Pager` 按语义块种类决定停顿位置与合并范围的测试类。"""

    def test_beat_pauses_once_after_itself(self) -> None:
        """断言 beat 整块绘制且只在其后停顿一次，不在块内逐行停顿。"""
        rig = Rig().send(block("beat", 3), block("beat", 2, "next"))
        self.assertEqual(rig.surface.unread(), lines("beat", 3))
        self.assertEqual(rig.gate.phase, Settling(1, HoldPage()))
        self.assertEqual((rig.queued(), rig.surface.top), (1, None))
        turn(rig)
        self.assertEqual(rig.surface.unread(), lines("beat", 2, "next"))
        self.assertIsInstance(rig.gate.phase, Streaming)
        whole = Rig().send(block("beat", 9), PAUSE)
        self.assertEqual(len(whole.surface.unread()), 9)
        self.assertEqual(whole.gate.phase, Settling(1, PAUSE))

    def test_beat_never_merges_with_a_following_summary(self) -> None:
        """断言 beat 之后的 summary 即使放得下也先停顿一次。"""
        rig = Rig().send(block("beat", 2), block("summary", 2))
        self.assertEqual(rig.surface.unread(), lines("beat", 2))
        self.assertTrue(rig.gate.holding)
        turn(rig)
        self.assertEqual(rig.surface.unread(), lines("summary", 2))

    def test_leading_cues_bind_to_the_next_beat(self) -> None:
        """断言连续 cue 与其后 beat 合成一个节拍，放不下时整体移到下一页。"""
        rig = Rig().send(
            story(5),
            block("cue", 1),
            block("cue", 1, "again"),
            block("beat", 3),
        )
        self.assertEqual(len(rig.surface.unread()), 5)
        self.assertEqual((rig.gate.holding, rig.queued()), (True, 1))
        turn(rig)
        self.assertEqual(
            rig.surface.unread(),
            ["cue 0\n", "again 0\n", *lines("beat", 3)],
        )
        waiting = Rig().send(block("cue", 1))
        self.assertEqual((waiting.surface.shown(), waiting.queued()), ([], 1))
        self.assertIsInstance(waiting.gate.phase, Streaming)
        waiting.send(block("beat", 2))
        self.assertEqual(
            waiting.surface.unread(), ["cue 0\n", *lines("beat", 2)]
        )
        self.assertIsInstance(waiting.gate.phase, Streaming)

    def test_trailing_cue_stands_alone(self) -> None:
        """断言其后没有 beat 的 cue 单独作为一个节拍显示并在其后停顿。"""
        rig = Rig().send(block("cue", 1), block("summary", 1))
        self.assertEqual(rig.surface.unread(), ["cue 0\n"])
        self.assertTrue(rig.gate.holding)
        request = Rig().send(block("cue", 1), PAUSE)
        self.assertEqual(request.surface.unread(), ["cue 0\n"])
        self.assertEqual(request.gate.phase, Settling(1, PAUSE))

    def test_milestones_are_marked_and_merge_up_to_the_budget(self) -> None:
        """断言 milestone 带视觉区分，相邻 milestone 合并至页面填充预算，其后的 beat 先停顿。"""
        rig = Rig().send(
            block("milestone", 2),
            block("milestone", 2, "also"),
            block("milestone", 5, "more"),
            block("beat", 1),
        )
        self.assertEqual(
            rig.surface.unread(),
            [*lines("milestone", 2), *lines("milestone", 2, "also")],
        )
        self.assertEqual(rig.surface.marked("milestone"), rig.surface.unread())
        self.assertTrue(rig.gate.holding)
        turn(rig)
        self.assertEqual(rig.surface.unread(), lines("milestone", 5, "more"))
        self.assertTrue(rig.gate.holding)
        turn(rig)
        self.assertEqual(rig.surface.unread(), lines("beat", 1))
        after = Rig().send(block("beat", 1), block("milestone", 1))
        self.assertEqual(after.surface.unread(), lines("beat", 1))

    def test_summaries_merge_until_the_threshold(self) -> None:
        """断言相邻 summary 合并到未读高度达到门槛为止，遇到 beat 或 milestone 时断开。"""
        rig = Rig().send(
            block("summary", 2),
            *(block("summary", 1, word) for word in "bcde"),
        )
        self.assertEqual(
            rig.surface.unread(),
            [*lines("summary", 2), "b 0\n", "c 0\n"],
        )
        self.assertEqual((rig.gate.holding, rig.queued()), (True, 2))
        turn(rig)
        self.assertEqual(rig.surface.unread(), ["d 0\n", "e 0\n"])
        for kind in ("beat", "milestone"):
            broken = Rig().send(block("summary", 1), block(kind, 1))
            self.assertEqual(broken.surface.unread(), lines("summary", 1))
            self.assertTrue(broken.gate.holding)

    def test_receipts_flow_and_hold_once_before_the_panel(self) -> None:
        """断言 receipt 之后不单独停顿，回到面板前停顿一次后整块绘制面板。"""
        rig = Rig().send(
            block("receipt", 1),
            block("receipt", 1, "more"),
            block("beat", 1),
            panel(2),
        )
        self.assertEqual(
            rig.surface.unread(), ["receipt 0\n", "more 0\n", "beat 0\n"]
        )
        self.assertEqual((rig.gate.holding, rig.queued()), (True, 1))
        turn(rig)
        self.assertIn("header\n", rig.surface.shown())
        self.assertIsInstance(rig.gate.phase, Streaming)

    def test_beat_before_a_request_arms_without_an_extra_hold(self) -> None:
        """断言 beat 后紧接暂停或选择请求时直接等待重绘，不额外停顿。"""
        for request in (PAUSE, CHOOSE):
            rig = Rig().send(block("beat", 3), request)
            self.assertEqual(rig.gate.phase, Settling(1, request))

    def test_skip_and_hidden_window_skip_semantic_pauses(self) -> None:
        """断言开启跳过或窗口不可见时所有语义停顿都被略过。"""
        kinds = ("beat", "cue", "beat", "milestone", "summary", "beat")
        blocks = [block(kind, 1, f"{kind}{n}") for n, kind in enumerate(kinds)]
        skipped = Rig().send(SkipPauses("s", 1, True), *blocks)
        self.assertEqual(
            (len(skipped.surface.shown()), skipped.surface.unread()), (6, [])
        )
        self.assertIsInstance(skipped.gate.phase, Streaming)
        hidden = Rig(h=None).send(*blocks)
        self.assertEqual(len(hidden.surface.unread()), 6)
        self.assertIsInstance(hidden.gate.phase, Streaming)

    def test_oversized_beat_steps_then_pauses_before_the_next(self) -> None:
        """断言超整页的 beat 整块绘制并按预算步进，读完最后一屏后在下一节拍前停顿。"""
        rig = Rig().send(block("beat", 25), block("beat", 1, "next"))
        self.assertEqual((len(rig.surface.unread()), rig.surface.top), (25, 0))
        turn(rig)
        self.assertEqual((rig.surface.top, rig.gate.holding), (85, True))
        turn(rig)
        self.assertEqual(rig.gate.phase, Settling(3, HoldPage()))
        self.assertEqual(rig.surface.top, None)
        self.assertNotIn("next 0\n", rig.surface.shown())
        turn(rig)
        self.assertEqual(rig.surface.unread(), ["next 0\n"])

    def test_replay_keeps_the_milestone_mark(self) -> None:
        """断言附着回放历史投影时 milestone 语义块仍带视觉区分。"""
        rig = Rig()
        mark = NarrativeChunk("s", 2, (TextOp("medal\n"),), "milestone")
        rig.pager.attach(AttachmentSnapshot("s", 1, 2, (story(1), mark), None))
        self.assertEqual(rig.surface.marked("milestone"), ["medal\n"])


class StreamingParagraphTest(FastTestCase):
    """验证未分块流式叙事按段落续接、零高续行与末尾空白行的测试类。"""

    def test_zero_height_continuation_never_holds(self) -> None:
        """断言未读高度在预算与整页之间时，同一行续接的文字不触发停顿，新增一行才停顿。"""
        rig = Rig().send(narrative(*story(8).ops, TextOp("partial")))
        self.assertEqual(rig.surface.span(), 90)
        rig.send(narrative(TextOp(" more")))
        self.assertIsInstance(rig.gate.phase, Streaming)
        self.assertEqual(rig.surface.shown()[-1], "partial more")
        rig.send(narrative(TextOp("\nnext\n")))
        self.assertTrue(rig.gate.holding)
        self.assertNotIn("next\n", rig.surface.shown())

    def test_trailing_blank_lines_are_not_unread_height(self) -> None:
        """断言末尾空白行不计入未读高度，但夹在两段之间的空白行计入下一段的测量。"""
        rig = Rig().send(story(9), blank(3), PAUSE)
        self.assertEqual(rig.surface.span(), 90)
        self.assertEqual(
            (rig.gate.phase, rig.surface.top), (Settling(1, PAUSE), None)
        )
        menu = Rig().send(story(8), blank(3), panel(2))
        self.assertTrue(menu.gate.holding)
        apart = Rig().send(story(5)).send(blank(2), story(3, "next"))
        self.assertTrue(apart.gate.holding)
        self.assertEqual(apart.surface.unread()[-2:], ["\n", "\n"])

    def test_live_tokens_draw_while_they_fit(self) -> None:
        """断言未停顿时到达的流式片段立即绘制并续接在同一行，不等待后续片段。"""
        rig = Rig().send(narrative(TextOp("He")))
        self.assertEqual(rig.surface.shown(), ["He"])
        rig.send(narrative(TextOp("llo")))
        self.assertEqual(rig.surface.shown(), ["Hello"])
        self.assertIsInstance(rig.gate.phase, Streaming)

    def test_tokens_behind_a_hold_coalesce_by_paragraph(self) -> None:
        """断言停顿期间到达的流式片段在队尾按空行续接成段落，不做测量，继续后整段绘制。"""
        rig = held()
        measures = rig.surface.measures
        for n in range(500):
            rig.send(narrative(TextOp(f"t{n} ")))
        rig.send(narrative(TextOp("\n")), narrative(TextOp("\n")))
        for n in range(100):
            rig.send(narrative(TextOp(f"u{n} ")))
        self.assertEqual(rig.queued(), 3)
        self.assertEqual(rig.surface.measures, measures)
        turn(rig)
        unread = rig.surface.unread()
        self.assertEqual(unread[:7], [f"more {n}\n" for n in range(7)])
        self.assertTrue(
            unread[7].startswith("t0 ") and unread[7].endswith("t499 \n")
        )
        self.assertEqual((unread[8:], rig.queued()), (["\n"], 1))
        self.assertTrue(rig.gate.holding)

    def test_coalesced_ops_backpressure_reaches_zero_room(self) -> None:
        """断言停顿期间原地续接的大量操作会触发操作数背压上限，使 room 降为 0。"""
        from Script.Frontend.Tk.paging import QUEUE_OPS_LIMIT

        rig = held()
        for n in range(QUEUE_OPS_LIMIT + 10):
            rig.send(narrative(TextOp(f"line {n}\n")))
        self.assertEqual(rig.pager.room(), 0)
        rig.pager.close()
        self.assertGreater(rig.pager.room(), 0)

    def test_semantic_block_style_def_is_measured_without_global_mutation(
        self,
    ) -> None:
        """断言语义块内定义的放大样式参与翻页前高度测量，且停顿前不改写全局样式表。"""
        from Script.Protocol import NarrativeChunk, StyleDefOp

        rig = Rig().send(block("milestone", 7, "m1"))
        big = StyleDefOp(
            "big_heading", "#fff", "#000", "font", 25, True, False, False
        )
        second = NarrativeChunk(
            "s",
            2,
            (big, TextOp("big\n", ("big_heading",))),
            "milestone",
        )
        rig.send(second)
        self.assertTrue(rig.gate.holding)
        self.assertNotIn("big_heading", rig.surface.styles)
        turn(rig)
        self.assertEqual(rig.surface.unread(), ["big\n"])
        self.assertEqual(rig.surface.styles["big_heading"], 25)
