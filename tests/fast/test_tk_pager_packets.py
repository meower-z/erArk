"""
`Pager` 叙事包节拍停顿单元测试。
覆盖纯提示合并、剧情单停、提示与剧情同包、摘要阈值合并、不同节拍互不合并、
样式不随节拍改变、末尾空白行、零高度续写、超页步进、跳过与隐藏、面板前停顿与快照回放。
"""

from itertools import permutations

from Script.Frontend.Tk.gate import HoldPage, Settling, Streaming
from Script.Protocol import (
    AttachmentSnapshot,
    SkipPauses,
    StoryPacket,
    StyleDefOp,
    SummaryPacket,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    CHOOSE,
    PAUSE,
    Rig,
    narrative,
    panel,
    story,
)

HOLD = Settling(1, HoldPage())
"""首次翻页停顿等待重绘时的门控阶段。"""


def _lines(count: int, word: str) -> tuple[TextOp, ...]:
    return tuple(TextOp(f"{word} {n}\n") for n in range(count))


def note(count: int, word: str = "note") -> StoryPacket:
    """构造只有 notice 的纯提示包。"""
    return StoryPacket("s", 1, _lines(count, word))


def tale(count: int, word: str = "tale") -> StoryPacket:
    """构造只有 story 的剧情包。"""
    return StoryPacket("s", 1, (), _lines(count, word))


def tally(count: int, word: str = "sum") -> SummaryPacket:
    """构造数值摘要包。"""
    return SummaryPacket("s", 1, _lines(count, word))


def label(packet: StoryPacket | SummaryPacket) -> str:
    """返回替身画布绘制该包后记录的行标签。"""
    return "".join(op.text for op in packet.ops if isinstance(op, TextOp))


class PacketPacingTest(FastTestCase):
    """验证 `Pager` 按叙事包节拍决定停顿，并保持无类型叙事流的逐行分页不变。"""

    def test_adjacent_notices_coalesce_into_one_pause(self) -> None:
        """断言三个相邻纯提示包合计未超预算时连续绘制，随后的暂停请求即是唯一一次停顿。"""
        first, second, third = note(2, "a"), note(2, "b"), note(2, "c")
        rig = Rig().send(first, second, third, PAUSE)
        self.assertEqual(
            rig.surface.unread(), [label(first), label(second), label(third)]
        )
        self.assertEqual((rig.gate.request, rig.gate.holding), (PAUSE, False))
        self.assertEqual(rig.surface.gens, [1])

    def test_notices_past_the_budget_hold_before_the_next(self) -> None:
        """断言相邻纯提示包合计超过页面填充预算时，在后一个包前停顿，继续后再绘制。"""
        first, second = note(5, "a"), note(5, "b")
        rig = Rig().send(first, second)
        self.assertEqual(
            (rig.surface.unread(), rig.queued()), ([label(first)], 1)
        )
        self.assertEqual(rig.gate.phase, HOLD)
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), [label(second)])

    def test_each_story_pauses_once_after_it(self) -> None:
        """断言相邻剧情包之间停顿一次，最后一个剧情包后的暂停请求不再多加停顿。"""
        first, second = tale(2, "a"), tale(2, "b")
        rig = Rig().send(first, second, PAUSE)
        self.assertEqual(
            (rig.surface.unread(), rig.queued()), ([label(first)], 2)
        )
        self.assertEqual(rig.gate.phase, HOLD)
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), [label(second)])
        self.assertEqual((rig.gate.request, rig.gate.holding), (PAUSE, False))

    def test_notice_and_story_of_one_event_draw_as_one_unit(self) -> None:
        """断言同包的提示与剧情一次整体绘制，包后只停顿一次，接暂停请求时不额外停顿。"""
        packet = StoryPacket(
            "s", 1, (TextOp("climax\n"),), (TextOp("she gasps\n"),)
        )
        rig = Rig().send(packet, note(1), PAUSE)
        self.assertEqual(rig.surface.drawn, [packet.ops])
        self.assertEqual((rig.gate.phase, rig.queued()), (HOLD, 2))
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), ["note 0\n"])
        self.assertEqual((rig.gate.request, rig.gate.holding), (PAUSE, False))
        alone = Rig().send(packet, PAUSE)
        self.assertEqual(alone.gate.request, PAUSE)
        self.assertEqual(alone.surface.gens, [1])

    def test_summaries_merge_below_the_threshold(self) -> None:
        """断言已有未读低于 40% 页高且合计不超预算时摘要包合并，达到阈值或超预算时停顿。"""
        first, second = tally(3, "a"), tally(2, "b")
        rig = Rig().send(first, second, tally(2, "c"))
        self.assertEqual(rig.surface.unread(), [label(first), label(second)])
        self.assertEqual((rig.gate.phase, rig.queued()), (HOLD, 1))
        wide = Rig().send(tally(3, "a"), tally(6, "b"))
        self.assertEqual((wide.gate.phase, wide.queued()), (HOLD, 1))

    def test_story_notice_and_summary_never_merge(self) -> None:
        """断言提示、剧情、摘要与无类型叙事两两相接时都在后者前停顿一次。"""
        kinds = {
            "notice": note(1),
            "story": tale(1),
            "summary": tally(1),
            "untyped": story(1),
        }
        for (a, first), (b, second) in permutations(kinds.items(), 2):
            with self.subTest(f"{a} then {b}"):
                rig = Rig().send(first, second)
                self.assertEqual(rig.gate.phase, HOLD)
                self.assertEqual(rig.queued(), 1)
                self.assertEqual(len(rig.surface.unread()), 1)

    def test_packet_ops_reach_the_surface_unchanged(self) -> None:
        """断言节拍块只把包内原样操作交给画布绘制，不按节拍追加任何样式或指令。"""
        notice = (TextOp("tip\n", ("small",)),)
        styled = (TextOp("plain\n"), TextOp("warm\n", ("warm",)))
        packets = (
            StoryPacket("s", 1, notice),
            StoryPacket("s", 1, (), styled),
            StoryPacket("s", 1, notice, styled),
            SummaryPacket("s", 1, styled),
        )
        for packet in packets:
            with self.subTest(packet):
                rig = Rig().send(packet)
                self.assertEqual(rig.surface.drawn, [packet.ops])

    def test_trailing_blank_lines_are_not_unread_height(self) -> None:
        """断言末尾空白行不触发超页停顿但仍固定视口顶部以防剧情被顶出，包间空白仍计入合并测量。"""
        tall = StoryPacket("s", 1, (), (TextOp("x\n" * 9 + "\n" * 4),))
        rig = Rig().send(tall, PAUSE)
        self.assertEqual(
            (rig.gate.request, rig.gate.holding, rig.surface.top),
            (PAUSE, False, 0),
        )
        self.assertEqual(rig.surface.gens, [1])
        gap = StoryPacket("s", 1, (TextOp("a\n\n\n"),))
        spaced = Rig().send(gap, note(6))
        self.assertEqual((spaced.gate.phase, spaced.queued()), (HOLD, 1))
        tight = Rig().send(StoryPacket("s", 1, (TextOp("a\n"),)), note(6))
        self.assertIsInstance(tight.gate.phase, Streaming)

    def test_zero_height_continuations_do_not_hold(self) -> None:
        """断言超预算未超页的剧情后接空白包、空图片批、空白行与样式定义时都不停顿，暂停请求直接就绪。"""
        from Script.Protocol import ImageBatchOp

        blank = StoryPacket("s", 1, (), (TextOp("\n\n"), ImageBatchOp(())))
        style = StyleDefOp(
            "dim", "#888", "#000", "font", 10, False, False, False
        )
        rig = Rig().send(tale(9), blank, narrative(TextOp("\n"), style), PAUSE)
        self.assertEqual((rig.gate.request, rig.gate.holding), (PAUSE, False))
        self.assertEqual(rig.surface.gens, [1])

    def test_oversized_packet_steps_by_the_budget(self) -> None:
        """断言超页剧情包整体绘制后按页面填充预算逐次步进，看完后对下一个包再停顿一次。"""
        rig = Rig().send(tale(25), note(1))
        self.assertEqual(len(rig.surface.drawn), 1)
        tops = []
        while rig.gate.holding:
            tops.append(rig.surface.top)
            rig.settle()
            self.assertTrue(rig.pager.proceed())
            if rig.surface.top is None:
                break
        self.assertEqual(tops, [0, 85])
        self.assertEqual((rig.gate.holding, rig.queued()), (True, 1))
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), ["note 0\n"])

    def test_skip_and_hidden_windows_never_hold_packets(self) -> None:
        """断言开启跳过时全部包直接绘制并确认已读，窗口不可见时全部包直接绘制。"""
        packets = (tale(2), tale(2), tally(9), tally(9), note(9), note(9))
        skip = Rig().send(SkipPauses("s", 1, True), *packets)
        self.assertEqual(
            (len(skip.surface.drawn), skip.surface.unread()), (6, [])
        )
        self.assertEqual(skip.surface.gens, [])
        hidden = Rig(h=None).send(*packets)
        self.assertIsInstance(hidden.gate.phase, Streaming)
        self.assertEqual(len(hidden.surface.unread()), 6)
        mixed = Rig(h=None).send(note(1), story(1))
        mixed.surface.h = 100
        mixed.send(story(1))
        self.assertIsInstance(mixed.gate.phase, Streaming)
        mixed.send(note(1))
        self.assertEqual((mixed.gate.phase, mixed.queued()), (HOLD, 1))

    def test_story_then_panel_holds_once(self) -> None:
        """断言剧情包后接面板时只在面板前停顿一次，继续后绘制面板并接入选择请求。"""
        rig = Rig().send(tale(2), panel(2), CHOOSE)
        self.assertEqual((rig.gate.phase, rig.queued()), (HOLD, 2))
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.shown()[-1], "header\n[0]\n[1]\n")
        self.assertEqual(rig.gate.request, CHOOSE)

    def test_untyped_line_after_a_packet_holds_unless_blank(self) -> None:
        """断言剧情包后的空白无类型行直接绘制，可见无类型行先停顿。"""
        rig = Rig().send(tale(2), narrative(TextOp("\n")), story(1))
        self.assertEqual(rig.surface.unread(), [label(tale(2)), "\n"])
        self.assertEqual((rig.gate.phase, rig.queued()), (HOLD, 1))

    def test_attach_replays_packets_as_read(self) -> None:
        """断言附着快照中的剧情包与摘要包按原样操作绘制并确认已读。"""
        packet = StoryPacket("s", 1, (TextOp("tip\n"),), (TextOp("tale\n"),))
        numbers = SummaryPacket("s", 2, (TextOp("+1\n"),))
        rig = Rig()
        rig.pager.attach(AttachmentSnapshot("s", 1, 2, (packet, numbers), None))
        self.assertEqual(rig.surface.drawn, [packet.ops, numbers.ops])
        self.assertEqual(rig.surface.unread(), [])
        rig.send(tale(1))
        self.assertIsInstance(rig.gate.phase, Streaming)

    def test_untyped_lines_stream_again_after_the_pause(self) -> None:
        """断言剧情包停顿继续后，后续无类型叙事恢复逐行流式绘制，直到填满页面填充预算才停顿。"""
        rig = Rig().send(tale(2), story(12))
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread()[-1], "line 7\n")
        self.assertEqual((rig.surface.span(), rig.queued()), (80, 4))
