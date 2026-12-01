"""
Tk 叙事分页纯函数单元测试。
覆盖未分块叙事的段落切分、队尾续接、cue 绑定与语义块之间的停顿判定表。
"""

from collections import deque
from typing import get_args

from Script.Frontend.Tk.paging import (
    Blank,
    Item,
    Unit,
    admit,
    binds,
    pauses,
    units,
)
from Script.Protocol import (
    BgColorOp,
    ImageOp,
    NarrativeChunk,
    NarrativeKind,
    NarrativeOp,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import block, grow

KINDS: tuple[NarrativeKind, ...] = get_args(NarrativeKind.__value__)
"""全部五种叙事语义块种类。"""


def text(*parts: str) -> list[NarrativeOp]:
    """把多段文字构造成默认样式的 `TextOp` 列表。"""
    return [TextOp(part) for part in parts]


class UnitsTest(FastTestCase):
    """验证 `units` 按空行切分段落与空白行、处理续接与控制指令的测试类。"""

    def test_blank_lines_split_paragraphs(self) -> None:
        """断言相邻可见行合成段落，空白与只含空格的行合成空白单元，图片使所在行可见。"""
        ops = (TextOp("a\nb\n\n\nc"), ImageOp("x"), TextOp("\n  \n"))
        self.assertEqual(
            units(ops),
            [
                Unit(None, text("a\n", "b\n")),
                Blank(text("\n", "\n")),
                Unit(None, [TextOp("c"), ImageOp("x"), TextOp("\n")]),
                Blank(text("  \n")),
            ],
        )

    def test_open_line_marks_a_continuable_tail(self) -> None:
        """断言末行未换行且可见的段落标记为可续接，续接时首个换行属于上一段落而非空白行。"""
        self.assertEqual(
            units(text("a\nb")), [Unit(None, text("a\n", "b"), True)]
        )
        self.assertEqual(
            units(text("\n\nc"), open_line=True),
            [
                Unit(None, text("\n")),
                Blank(text("\n")),
                Unit(None, text("c"), True),
            ],
        )
        self.assertEqual(units(text("  ")), [Blank(text("  "), pending=True)])

    def test_control_ops_keep_their_place(self) -> None:
        """断言样式与背景指令结束当前单元并按原序成为独立队列项。"""
        style, shade = grow(12), BgColorOp("#111")
        self.assertEqual(
            units((TextOp("a\n"), style, TextOp("b\n"), shade)),
            [Unit(None, text("a\n")), style, Unit(None, text("b\n")), shade],
        )


class AdmitTest(FastTestCase):
    """验证 `admit` 续接队尾未绘制单元与合成 cue 节拍的测试类。"""

    def test_stream_extends_the_tail_paragraph_in_place(self) -> None:
        """断言未分块批次续接队尾段落与空白单元，遇到空行或语义块时另起单元。"""
        queue: deque[Item] = deque()
        admit(queue, NarrativeChunk("s", 1, (TextOp("He"),)))
        tail = queue[-1]
        admit(queue, NarrativeChunk("s", 2, (TextOp("llo\n"),)))
        admit(queue, NarrativeChunk("s", 3, (TextOp("\n"),)))
        admit(queue, NarrativeChunk("s", 4, (TextOp("\n"),)))
        admit(queue, NarrativeChunk("s", 5, (TextOp("next"),)))
        self.assertIs(queue[0], tail)
        self.assertEqual(
            list(queue),
            [
                Unit(None, text("He", "llo\n")),
                Blank(text("\n", "\n")),
                Unit(None, text("next"), True),
            ],
        )
        admit(queue, block("beat", 1))
        admit(queue, NarrativeChunk("s", 6, (TextOp("more"),)))
        self.assertEqual(
            [getattr(item, "kind", None) for item in queue][-2:], ["beat", None]
        )
        self.assertEqual(len(queue), 5)

    def test_cues_bind_forward_into_one_beat(self) -> None:
        """断言队尾 cue 吸收后续 cue 与 beat 合成一个 beat 单元，其他种类另起单元。"""
        queue: deque[Item] = deque()
        for chunk in (
            block("cue", 1),
            block("cue", 1, "again"),
            block("beat", 1),
        ):
            admit(queue, chunk)
        self.assertEqual(
            list(queue),
            [Unit("beat", text("cue 0\n", "again 0\n", "beat 0\n"))],
        )
        admit(queue, block("cue", 1))
        admit(queue, block("summary", 1))
        self.assertEqual(
            [item.kind for item in queue if isinstance(item, Unit)],
            ["beat", "cue", "summary"],
        )

    def test_whitespace_fragment_without_newline_keeps_paragraph_whole(
        self,
    ) -> None:
        """断言无换行的纯空白片段不会拆散队尾段落，且遇换行仍组成空行。"""
        joined: deque[Item] = deque()
        for seq, part in enumerate(("a\n", " ", "b\n"), 1):
            admit(joined, NarrativeChunk("s", seq, (TextOp(part),)))
        self.assertEqual(list(joined), [Unit(None, text("a\n", " ", "b\n"))])

        split: deque[Item] = deque()
        for seq, part in enumerate(("a\n", " ", "\n", "b\n"), 1):
            admit(split, NarrativeChunk("s", seq, (TextOp(part),)))
        self.assertEqual(
            list(split),
            [
                Unit(None, text("a\n")),
                Blank(text(" ", "\n")),
                Unit(None, text("b\n")),
            ],
        )


class PauseRulesTest(FastTestCase):
    """验证语义块之间停顿判定与 cue 绑定判定表的测试类。"""

    def test_every_pair_of_kinds(self) -> None:
        """断言五种语义块与未分块内容两两相邻时的停顿判定符合锁定规则。"""
        flowing = {None, "receipt"}
        for last in (None, *KINDS):
            for kind in (None, *KINDS):
                with self.subTest(last=last, kind=kind):
                    joined = (
                        last in flowing
                        or (last == "milestone" and kind == "milestone")
                        or (last == "summary" and kind == "summary")
                    )
                    self.assertEqual(pauses(last, kind, 10, 100), not joined)

    def test_summaries_pause_once_the_merged_height_reaches_the_threshold(
        self,
    ) -> None:
        """断言相邻 summary 在未读高度低于可见高度 40% 时合并，达到后停顿，门槛不小于 1 像素。"""
        self.assertFalse(pauses("summary", "summary", 39, 100))
        self.assertTrue(pauses("summary", "summary", 40, 100))
        self.assertTrue(pauses("summary", "summary", 1, 1))
        self.assertFalse(pauses("milestone", "milestone", 99, 100))

    def test_only_cues_bind_forward(self) -> None:
        """断言只有 cue 能与紧随的 cue 或 beat 绑定。"""
        bound = {
            (first, then)
            for first in (None, *KINDS)
            for then in KINDS
            if binds(first, then)
        }
        self.assertEqual(bound, {("cue", "cue"), ("cue", "beat")})
