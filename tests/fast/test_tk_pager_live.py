"""
`Pager` 实时剧情预览（StoryPreview + previewed StoryPacket）单元测试。
覆盖实时首行停顿、按 85% 页面填充预算逐行分页、超页行步进、闭合包不重绘并维持 story 节拍、
跳过与隐藏窗口不阻塞、中断暂停衔接以及带未闭合预览的快照附着。
"""

from Script.Frontend.Tk.gate import HoldPage, Settling, Streaming
from Script.Protocol import (
    AttachmentSnapshot,
    ImageOp,
    SkipPauses,
    StoryPacket,
    StoryPreview,
    StorySegment,
    StyleDefOp,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    PAUSE,
    Rig,
    panel,
    story,
)
from tests.fast.test_tk_pager_packets import note, tale, tally

HOLD = Settling(1, HoldPage())
"""首次翻页停顿等待重绘时的门控阶段。"""


def preview(*lines: str, kind: str = "story", seq: int = 1) -> StoryPreview:
    """构造仅含若干文本行的 StoryPreview 样本。"""
    seg_kind = "notice" if kind == "notice" else "story"
    ops = tuple(TextOp(text) for text in lines)
    return StoryPreview("s", seq, (StorySegment(seg_kind, ops),))


def closing(*lines: str, kind: str = "story", seq: int = 2) -> StoryPacket:
    """构造对应的 previewed=True 闭合 StoryPacket 样本。"""
    seg_kind = "notice" if kind == "notice" else "story"
    ops = tuple(TextOp(text) for text in lines)
    return StoryPacket(
        "s", seq, segments=(StorySegment(seg_kind, ops),), previewed=True
    )


class LivePagerTest(FastTestCase):
    """验证 `Pager` 对实时剧情预览流与闭合剧情包的分页行为。"""

    def test_live_start_holds_over_any_unread_content(self) -> None:
        """验证实时预览首行作为 story 节拍起点，在纯提示、剧情、摘要与无类型未读内容后均先停顿一次。"""
        cases = (
            ("notice", note(1)),
            ("story", tale(1)),
            ("summary", tally(1)),
            ("untyped", story(1)),
        )
        for name, first in cases:
            with self.subTest(name):
                rig = Rig().send(
                    first, preview("live 0\n"), closing("live 0\n")
                )
                self.assertEqual(rig.gate.phase, HOLD)
                self.assertEqual(len(rig.surface.unread()), 1)
                rig.settle()
                self.assertTrue(rig.pager.proceed())
                self.assertEqual(rig.surface.unread(), ["live 0\n"])
                self.assertIsInstance(rig.gate.phase, Streaming)

    def test_preview_lines_obey_budget_and_closing_is_not_redrawn(
        self,
    ) -> None:
        """验证预览行按 85% 页面填充预算分页，闭合包不重复绘制且让后续剧情包再停顿一次。"""
        lines = tuple(f"live {n}\n" for n in range(12))
        rig = Rig().send(
            preview(*lines[:5], seq=1),
            preview(*lines[5:], seq=2),
            closing(*lines, seq=3),
            note(1),
        )
        self.assertEqual(rig.surface.unread(), list(lines[:8]))
        self.assertEqual(rig.gate.phase, HOLD)
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), list(lines[8:]))
        self.assertEqual(rig.gate.phase, Settling(2, HoldPage()))
        self.assertEqual(rig.queued(), 1)
        self.assertEqual(len(rig.surface.drawn), 12)
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), ["note 0\n"])
        self.assertEqual(len(rig.surface.drawn), 13)

    def test_closing_packet_then_pause_and_panel(self) -> None:
        """验证闭合包后接 Pause 不额外停顿，接面板时先停顿一次再绘制面板。"""
        rig = Rig().send(preview("a\n"), closing("a\n"), PAUSE)
        self.assertEqual((rig.gate.request, rig.gate.holding), (PAUSE, False))
        self.assertEqual(rig.surface.unread(), ["a\n"])
        self.assertEqual(len(rig.surface.drawn), 1)

        with_panel = Rig().send(preview("a\n"), closing("a\n"), panel(1))
        self.assertEqual(
            (with_panel.gate.phase, with_panel.queued()), (HOLD, 1)
        )
        with_panel.settle()
        self.assertTrue(with_panel.pager.proceed())
        self.assertEqual(with_panel.surface.shown()[-1], "header\n[0]\n")

    def test_oversized_preview_line_steps_by_page_budget(self) -> None:
        """验证超页预览图片立即触发溢出停顿并按页面填充预算步进，随后正常闭合。"""
        tall = StoryPreview(
            "s", 1, (StorySegment("story", (ImageOp("tall"),)),)
        )
        end = StoryPacket(
            "s",
            2,
            segments=(StorySegment("story", (ImageOp("tall"),)),),
            previewed=True,
        )
        rig = Rig().send(tall, end, note(1))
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

    def test_skip_and_hidden_windows_never_hold_live_story(self) -> None:
        """验证开启跳过或窗口不可见时，实时预览与闭合包均不停顿也不重复绘制。"""
        lines = tuple(f"live {n}\n" for n in range(12))
        skip = Rig().send(
            SkipPauses("s", 1, True),
            preview(*lines, seq=2),
            closing(*lines, seq=3),
            note(1),
        )
        self.assertEqual(
            (len(skip.surface.drawn), skip.surface.unread()), (13, [])
        )
        self.assertEqual(skip.surface.gens, [])

        hidden = Rig(h=None).send(
            preview(*lines, seq=1), closing(*lines, seq=2), note(1)
        )
        self.assertIsInstance(hidden.gate.phase, Streaming)
        self.assertEqual(len(hidden.surface.drawn), 13)

    def test_attach_with_open_preview_does_not_double_draw(self) -> None:
        """验证附着含未闭合 StoryPreview 的快照后，后续预览续绘且闭合包不重复绘制。"""
        first = preview("part 1\n", seq=1)
        second = preview("part 2\n", seq=2)
        end = closing("part 1\n", "part 2\n", seq=3)
        rig = Rig()
        rig.pager.attach(AttachmentSnapshot("s", 1, 1, (first,), None))
        self.assertEqual(rig.surface.drawn, [first.ops])
        self.assertEqual(rig.surface.unread(), [])

        rig.send(second, end, note(1))
        self.assertEqual(rig.surface.drawn, [first.ops, second.ops])
        self.assertEqual(rig.surface.unread(), ["part 2\n"])
        self.assertEqual((rig.gate.phase, rig.queued()), (HOLD, 1))
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), ["note 0\n"])

        closed_rig = Rig()
        closed_rig.pager.attach(AttachmentSnapshot("s", 1, 3, (end,), None))
        self.assertEqual(closed_rig.surface.drawn, [end.ops])
        closed_rig.send(tale(1))
        self.assertIsInstance(closed_rig.gate.phase, Streaming)

    def test_mid_preview_pause_continues_and_closes_cleanly(self) -> None:
        """验证实时预览中间穿插暂停请求时，应答后继续接收后续预览并在闭合时不重复绘制。"""
        rig = Rig().send(
            preview("before pause\n", seq=1),
            PAUSE,
            preview("after pause\n", seq=3),
            closing("before pause\n", "after pause\n", seq=4),
        )
        self.assertEqual(rig.gate.request, PAUSE)
        self.assertEqual(rig.surface.unread(), ["before pause\n"])
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.surface.unread(), ["after pause\n"])
        self.assertEqual(len(rig.surface.drawn), 2)

    def test_interleaved_non_live_content_resets_live_and_preserves_beat(
        self,
    ) -> None:
        """验证开放预览间穿插普通叙事或摘要后，后续预览重新停顿且闭合包不覆盖非 story 节拍。"""
        for name, mid, follow in (
            ("untyped", story(1), story(1)),
            ("summary", tally(1), tally(1)),
        ):
            with self.subTest(f"{name}-next-preview"):
                rig = Rig().send(
                    preview("a\n", seq=1),
                    mid,
                    preview("b\n", seq=3),
                    closing("a\n", "b\n", seq=4),
                )
                self.assertEqual(rig.gate.phase, HOLD)
                rig.settle()
                self.assertTrue(rig.pager.proceed())
                self.assertEqual(rig.gate.phase, Settling(2, HoldPage()))
                self.assertNotIn("b\n", rig.surface.unread())
                rig.settle()
                self.assertTrue(rig.pager.proceed())
                self.assertEqual(rig.surface.unread(), ["b\n"])
                self.assertIsInstance(rig.gate.phase, Streaming)

            with self.subTest(f"{name}-closing-keeps-beat"):
                rig = Rig().send(
                    preview("a\n", seq=1),
                    mid,
                    closing("a\n", seq=3),
                    follow,
                )
                self.assertEqual(rig.gate.phase, HOLD)
                rig.settle()
                self.assertTrue(rig.pager.proceed())
                self.assertIsInstance(rig.gate.phase, Streaming)
                self.assertEqual(len(rig.surface.unread()), 2)

    def test_style_only_preview_close_does_not_overwrite_notice_beat(
        self,
    ) -> None:
        """验证未读提示后仅收到样式预览及其闭合包时，不改写 notice 节拍，后续提示照常并页。"""
        style = StyleDefOp("hl", "#f00", "#000", "mono", 12, True, False, False)
        rig = Rig().send(
            note(1),
            StoryPreview("s", 2, (StorySegment("story", (style,)),)),
            StoryPacket(
                "s",
                3,
                segments=(StorySegment("story", (style,)),),
                previewed=True,
            ),
            note(1),
        )
        self.assertIsInstance(rig.gate.phase, Streaming)
        self.assertEqual(rig.surface.unread(), ["note 0\n", "note 0\n"])
