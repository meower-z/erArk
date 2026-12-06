"""
通信协议叙事包契约的单元测试。
验证 emit_story 与 emit_summary 的整包发布、先刷缓冲的先后顺序、校验失败不动缓冲，
以及 ScriptedUiPort 监听直出与 ThreadedUiPort 重连快照对包结构的保持。
"""

from collections.abc import Callable, Iterator
from typing import Any

from Script.Protocol import (
    BackendEvent,
    BgColorOp,
    ButtonOp,
    ImageOp,
    NarrativeChunk,
    NarrativePacket,
    RenderChunk,
    ScriptedUiPort,
    SessionCancelled,
    StoryPacket,
    StoryPreview,
    StorySegment,
    StyleDefOp,
    SummaryPacket,
    TextOp,
    ThreadedUiPort,
    UiPort,
    default_first_option,
)
from Script.Protocol._core import MAX_CHUNK_BYTES, MAX_CHUNK_OPS
from tests.fast.base import FastTestCase

TOKEN = "token"
STYLE = StyleDefOp("warn", "#f00", "#000", "mono", 12, True, False, False)
NOTICE = (TextOp("climax\n", ("warn",)),)
STORY = (TextOp("she gasps\n"), ImageOp("face"))
NUMBERS = (TextOp("pleasure +30\n"),)

type Read = Callable[[], list[BackendEvent]]


def _scripted() -> tuple[UiPort, Read]:
    port = ScriptedUiPort(default_first_option(), session_id="s")

    def read() -> list[BackendEvent]:
        events = list(port.events)
        port.events.clear()
        return events

    return port, read


def _threaded() -> tuple[UiPort, Read]:
    port = ThreadedUiPort(TOKEN, session_id="s")
    epoch = port.attach(TOKEN).controller_epoch
    return port, lambda: port.drain(epoch, 4096)


def _ports() -> Iterator[tuple[str, UiPort, Read]]:
    for make in (_scripted, _threaded):
        port, read = make()
        yield make.__name__, port, read


class NarrativePacketsTest(FastTestCase):
    """验证剧情包与摘要包在发布顺序、整包、校验、监听与重连快照上的契约。"""

    def test_packets_follow_buffered_narrative_in_order(self) -> None:
        """验证发包前先把缓冲叙事刷成 NarrativeChunk，包按调用顺序以递增序号整包发布且保留 notice 与 story 分栏。"""
        for name, port, read in _ports():
            with self.subTest(name):
                port.emit_narrative(TextOp("before\n"))
                port.emit_story(notice=NOTICE, story=STORY)
                port.emit_story(notice=NOTICE)
                port.emit_story(story=STORY)
                port.emit_summary(NUMBERS)
                port.emit_narrative(TextOp("after\n"))
                port.flush()
                events = read()
                self.assertEqual(
                    events,
                    [
                        NarrativeChunk("s", 1, (TextOp("before\n"),)),
                        StoryPacket("s", 2, NOTICE, STORY),
                        StoryPacket("s", 3, NOTICE, ()),
                        StoryPacket("s", 4, (), STORY),
                        SummaryPacket("s", 5, NUMBERS),
                        NarrativeChunk("s", 6, (TextOp("after\n"),)),
                    ],
                )
                self.assertEqual(
                    StoryPacket("s", 2, NOTICE, STORY).ops, (*NOTICE, *STORY)
                )

    def test_ordered_segments_preserve_interleaving_and_validate(self) -> None:
        """验证 StorySegment 与 StoryPacket 支持有序交错分段、规范合并、简写等价以及非法构造校验。"""
        tail = (TextOp("after\n", ("warn",)),)
        segs = (
            StorySegment("notice", NOTICE),
            StorySegment("story", STORY),
            StorySegment("notice", tail),
        )
        pkt = StoryPacket("s", 1, segments=segs)
        self.assertEqual(pkt.segments, segs)
        self.assertEqual(pkt.notice, (*NOTICE, *tail))
        self.assertEqual(pkt.story, STORY)
        self.assertEqual(pkt.ops, (*NOTICE, *STORY, *tail))
        self.assertEqual(
            StoryPacket("s", 1, NOTICE, STORY),
            StoryPacket(
                "s",
                1,
                segments=(
                    StorySegment("notice", NOTICE),
                    StorySegment("story", STORY),
                ),
            ),
        )
        self.assertEqual(
            StoryPacket(
                "s",
                1,
                segments=(
                    StorySegment("notice", NOTICE),
                    StorySegment("notice", tail),
                ),
            ).segments,
            (StorySegment("notice", (*NOTICE, *tail)),),
        )
        loose_seg: Any = StorySegment
        loose_pkt: Any = StoryPacket
        with self.assertRaises(ValueError):
            loose_seg("summary", NOTICE)
        with self.assertRaises(ValueError):
            StorySegment("notice", ())
        with self.assertRaises(TypeError):
            loose_seg("notice", (ButtonOp("b", "1"),))
        with self.assertRaises(ValueError):
            StoryPacket("s", 1, NOTICE, segments=segs)
        with self.assertRaises(ValueError):
            loose_pkt("s", 1, segments=[segs[0]])

        for name, port, read in _ports():
            with self.subTest(name):
                port.emit_story(segments=segs)
                self.assertEqual(read(), [StoryPacket("s", 1, segments=segs)])
                with self.assertRaises(ValueError):
                    port.emit_story(notice=NOTICE, segments=segs)
                loose_port: Any = port
                with self.assertRaises(TypeError):
                    loose_port.emit_story(segments=(TextOp("raw"),))

        port = ThreadedUiPort(TOKEN, session_id="s")
        port.attach(TOKEN)
        port.emit_story(
            segments=(
                StorySegment("notice", (STYLE, *NOTICE)),
                StorySegment("story", (BgColorOp("#111"),)),
                StorySegment("notice", tail),
            )
        )
        self.assertEqual(
            port.attach(TOKEN).projection,
            (
                RenderChunk("s", 1, (STYLE, BgColorOp("#111"))),
                StoryPacket("s", 1, (*NOTICE, *tail)),
            ),
        )

    def test_packet_is_never_split_by_chunk_limits(self) -> None:
        """验证超过分块条数与字节阈值的剧情包与摘要包仍各自整包作为单个事件发布。"""
        many = tuple(TextOp(f"{n}\n") for n in range(MAX_CHUNK_OPS * 2))
        wide = (TextOp("x" * MAX_CHUNK_BYTES * 2),)
        for name, port, read in _ports():
            with self.subTest(name):
                port.emit_story(notice=wide, story=many)
                port.emit_summary(many)
                self.assertEqual(
                    read(),
                    [
                        StoryPacket("s", 1, wide, many),
                        SummaryPacket("s", 2, many),
                    ],
                )

    def test_invalid_packet_leaves_the_buffer_untouched(self) -> None:
        """验证空剧情包、空摘要包与含按钮的包被拒绝时不发布事件、不刷出缓冲也不消耗序号。"""
        for name, port, read in _ports():
            with self.subTest(name):
                loose: Any = port
                port.emit_narrative(TextOp("kept\n"))
                with self.assertRaises(ValueError):
                    port.emit_story()
                with self.assertRaises(ValueError):
                    port.emit_story(notice=(), story=())
                with self.assertRaises(ValueError):
                    port.emit_summary(())
                with self.assertRaises(TypeError):
                    loose.emit_story(notice=NOTICE, story=(ButtonOp("b", "1"),))
                with self.assertRaises(TypeError):
                    loose.emit_summary((ButtonOp("b", "1"),))
                self.assertEqual(read(), [])
                port.flush()
                self.assertEqual(
                    read(), [NarrativeChunk("s", 1, (TextOp("kept\n"),))]
                )

    def test_closed_session_refuses_packets(self) -> None:
        """验证会话关闭后发包抛出 SessionCancelled。"""
        for name, port, _ in _ports():
            with self.subTest(name):
                port.close()
                with self.assertRaises(SessionCancelled):
                    port.emit_story(story=STORY)
                with self.assertRaises(SessionCancelled):
                    port.emit_summary(NUMBERS)

    def test_listener_receives_packets_after_flushed_buffer(self) -> None:
        """验证带监听的 ScriptedUiPort 按先叙事块后剧情包的顺序直接交出事件。"""
        seen: list[BackendEvent] = []
        port = ScriptedUiPort(
            default_first_option(), session_id="s", listener=seen.append
        )
        port.emit_narrative(TextOp("before\n"))
        port.emit_story(notice=NOTICE, story=STORY)
        self.assertEqual(
            seen,
            [
                NarrativeChunk("s", 1, (TextOp("before\n"),)),
                StoryPacket("s", 2, NOTICE, STORY),
            ],
        )

    def test_snapshot_replays_packets_with_their_structure(self) -> None:
        """验证重连快照保留剧情包与摘要包的类型和分栏，包内样式与背景移入汇总块，清屏后不再保留。"""
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.attach(TOKEN)
        port.emit_story(
            notice=(STYLE, *NOTICE), story=(*STORY, BgColorOp("#111"))
        )
        port.emit_summary((STYLE, *NUMBERS))
        port.emit_story(notice=(STYLE,), story=STORY)
        snapshot = port.attach(TOKEN)
        self.assertEqual(
            snapshot.projection,
            (
                RenderChunk("s", 3, (STYLE, BgColorOp("#111"))),
                StoryPacket("s", 1, NOTICE, STORY),
                SummaryPacket("s", 2, NUMBERS),
                StoryPacket("s", 3, (), STORY),
            ),
        )
        port.clear("screen")
        self.assertEqual(
            port.attach(TOKEN).projection,
            (RenderChunk("s", 3, (STYLE, BgColorOp("#111"))),),
        )

    def test_snapshot_trims_old_packet_text_but_keeps_packets(self) -> None:
        """验证留存文本超限时按最旧文本裁剪，被裁空的包整体移除而余下的包保持分栏。"""
        from Script.Protocol._projection import RETAINED_TEXT_OPS

        port = ThreadedUiPort(TOKEN, session_id="s")
        port.attach(TOKEN)
        old = tuple(TextOp(f"old {n}\n") for n in range(RETAINED_TEXT_OPS))
        port.emit_summary(old)
        port.emit_story(notice=NOTICE, story=STORY)
        port.emit_summary(old)
        port.emit_summary((TextOp("last\n"),))
        projection = port.attach(TOKEN).projection
        self.assertEqual(
            projection,
            (
                StoryPacket("s", 2, (), (ImageOp("face"),)),
                SummaryPacket("s", 3, old),
                SummaryPacket("s", 4, (TextOp("last\n"),)),
            ),
        )

    def test_preview_story_validation_ordering_and_closing_match(self) -> None:
        """验证 preview_story 刷缓冲、不拆分、校验失败不动缓冲，闭合包标记 previewed 并在内容不匹配时报错。"""
        head = (StorySegment("notice", NOTICE),)
        body1 = (StorySegment("story", (TextOp("part 1\n"),)),)
        body2 = (StorySegment("story", (TextOp("part 2\n"),)),)
        merged = (
            StorySegment("notice", NOTICE),
            StorySegment("story", (TextOp("part 1\n"), TextOp("part 2\n"))),
        )
        many = (
            StorySegment(
                "story",
                tuple(TextOp(f"{n}\n") for n in range(MAX_CHUNK_OPS * 2)),
            ),
        )
        self.assertNotIn(StoryPreview, NarrativePacket.__value__.__args__)

        for name, port, read in _ports():
            with self.subTest(name):
                loose: Any = port
                port.emit_narrative(TextOp("kept\n"))
                with self.assertRaises(ValueError):
                    port.preview_story(())
                with self.assertRaises(TypeError):
                    loose.preview_story((TextOp("raw"),))
                self.assertEqual(read(), [])

                port.preview_story(head)
                port.preview_story(body1)
                port.preview_story(body2)
                port.emit_narrative(TextOp("mid\n"))
                with self.assertRaises(ValueError):
                    port.emit_story(notice=NOTICE)
                port.emit_story(segments=merged)
                port.emit_story(notice=NOTICE)
                port.preview_story(many)
                port.emit_story(segments=many)
                self.assertEqual(
                    read(),
                    [
                        NarrativeChunk("s", 1, (TextOp("kept\n"),)),
                        StoryPreview("s", 2, head),
                        StoryPreview("s", 3, body1),
                        StoryPreview("s", 4, body2),
                        NarrativeChunk("s", 5, (TextOp("mid\n"),)),
                        StoryPacket("s", 6, segments=merged, previewed=True),
                        StoryPacket("s", 7, NOTICE),
                        StoryPreview("s", 8, many),
                        StoryPacket("s", 9, segments=many, previewed=True),
                    ],
                )
                port.preview_story(head)
                port.close()
                with self.assertRaises(SessionCancelled):
                    port.preview_story(head)

    def test_projection_merges_previews_and_replaces_with_closing_packet(
        self,
    ) -> None:
        """验证重连投影合并多次 StoryPreview、支持开放预览快照，并在闭合包到达时原地替换成单条记录。"""
        tail = (TextOp("after\n", ("warn",)),)
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.attach(TOKEN)
        port.preview_story((StorySegment("notice", (STYLE, *NOTICE)),))
        port.preview_story((StorySegment("story", (TextOp("a\n"),)),))
        port.preview_story(
            (
                StorySegment("story", (TextOp("b\n"), BgColorOp("#111"))),
                StorySegment("notice", tail),
            )
        )
        open_snap = port.attach(TOKEN)
        expected_segments = (
            StorySegment("notice", NOTICE),
            StorySegment("story", (TextOp("a\n"), TextOp("b\n"))),
            StorySegment("notice", tail),
        )
        self.assertEqual(
            open_snap.projection,
            (
                RenderChunk("s", 3, (STYLE, BgColorOp("#111"))),
                StoryPreview("s", 3, expected_segments),
            ),
        )
        full = (
            StorySegment("notice", (STYLE, *NOTICE)),
            StorySegment(
                "story", (TextOp("a\n"), TextOp("b\n"), BgColorOp("#111"))
            ),
            StorySegment("notice", tail),
        )
        port.emit_story(segments=full)
        closed_snap = port.attach(TOKEN)
        self.assertEqual(
            closed_snap.projection,
            (
                RenderChunk("s", 3, (STYLE, BgColorOp("#111"))),
                StoryPacket(
                    "s", 3, segments=expected_segments, previewed=False
                ),
            ),
        )
        port.preview_story((StorySegment("story", STORY),))
        port.clear("screen")
        port.emit_story(story=STORY)
        self.assertEqual(
            port.attach(TOKEN).projection,
            (RenderChunk("s", 3, (STYLE, BgColorOp("#111"))),),
        )

    def test_projection_preview_interleave_clear_look_and_trim(self) -> None:
        """验证重连投影在穿插输出、清屏、覆盖背景和裁剪旧预览时与实时画面一致。"""
        a = (StorySegment("story", (BgColorOp("#111"), TextOp("a\n"))),)
        c = (StorySegment("story", (TextOp("c\n"),)),)
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.attach(TOKEN)
        port.preview_story(a)
        port.emit_narrative(BgColorOp("#222"))
        port.emit_narrative(TextOp("mid\n"))
        port.preview_story(c)
        self.assertEqual(
            port.attach(TOKEN).projection,
            (
                RenderChunk("s", 2, (BgColorOp("#222"),)),
                StoryPreview(
                    "s", 1, (StorySegment("story", (TextOp("a\n"),)),)
                ),
                NarrativeChunk("s", 2, (TextOp("mid\n"),)),
                StoryPreview("s", 3, c),
            ),
        )
        port.emit_story(
            segments=(
                StorySegment(
                    "story",
                    (BgColorOp("#111"), TextOp("a\n"), TextOp("c\n")),
                ),
            )
        )
        self.assertEqual(
            port.attach(TOKEN).projection,
            (
                RenderChunk("s", 2, (BgColorOp("#222"),)),
                StoryPacket(
                    "s",
                    1,
                    segments=(StorySegment("story", (TextOp("a\n"),)),),
                    previewed=False,
                ),
                NarrativeChunk("s", 2, (TextOp("mid\n"),)),
                StoryPacket("s", 3, segments=c, previewed=False),
            ),
        )

        port.clear("screen")
        port.preview_story((StorySegment("story", (TextOp("before\n"),)),))
        port.clear("screen")
        port.preview_story((StorySegment("story", (TextOp("after\n"),)),))
        port.emit_story(story=(TextOp("before\n"), TextOp("after\n")))
        self.assertEqual(
            port.attach(TOKEN).projection,
            (
                RenderChunk("s", 2, (BgColorOp("#222"),)),
                StoryPacket(
                    "s",
                    8,
                    segments=(StorySegment("story", (TextOp("after\n"),)),),
                    previewed=False,
                ),
            ),
        )

        port.clear("screen")
        port.preview_story((StorySegment("story", (TextOp("old\n"),)),))
        for i in range(4005):
            port.emit_narrative(TextOp(f"n{i}\n"))
        port.emit_story(story=(TextOp("old\n"),))
        after_trim = port.attach(TOKEN).projection
        self.assertFalse(
            any(
                isinstance(ev, (StoryPreview, StoryPacket)) for ev in after_trim
            )
        )
