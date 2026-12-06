"""
通信协议整帧面板（PanelChunk.replace / begin_panel_frame）与双区 Projection 单元测试。
验证面板块不按分块上限拆分、begin_panel_frame 保留样式并丢弃过期缓冲、跨空刷出保持 replace 标记，
以及 Projection 的历史区与尾部活跃面板槽位覆写、叙事撤除、重连快照顺序与裁剪保护。
"""

from collections.abc import Callable, Iterator

from Script.Protocol import (
    BackendEvent,
    BgColorOp,
    ButtonOp,
    Clear,
    ClearButtonsOp,
    ImageButtonOp,
    NarrativeChunk,
    PanelChunk,
    RenderChunk,
    ScriptedUiPort,
    SessionCancelled,
    SkipPauses,
    StorySegment,
    StyleDefOp,
    SummaryPacket,
    SyncPanel,
    TextOp,
    ThreadedUiPort,
    UiPort,
    default_first_option,
)
from Script.Protocol._core import MAX_CHUNK_OPS
from Script.Protocol._projection import (
    RETAINED_CONTROL_OPS,
    RETAINED_TEXT_OPS,
)
from tests.fast.base import FastTestCase

TOKEN = "token"
STYLE = StyleDefOp("warn", "#f00", "#000", "mono", 12, True, False, False)
SHADE = BgColorOp("#111")
BTN_A = ButtonOp("A", "1")
BTN_B = ButtonOp("B", "2")
IMG_BTN = ImageButtonOp("icon", "3")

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


class PanelFrameProtocolTest(FastTestCase):
    """验证 PortCore 对原子面板帧与 begin_panel_frame 的缓冲与替换语义。"""

    def test_panel_chunk_is_atomic_above_op_and_byte_limits(self) -> None:
        """验证面板通道超过 256 条指令或 32 KiB 字节阈值时仍整帧发出单个 PanelChunk，叙事与普通通道仍分块。"""
        many = tuple(TextOp(f"p{i}\n") for i in range(MAX_CHUNK_OPS + 20))
        wide = tuple(TextOp("z" * 10_000) for _ in range(5))
        for name, port, read in _ports():
            for ops in (many, wide):
                with self.subTest(name, count=len(ops)):
                    port.begin_panel_frame()
                    for op in ops:
                        port.emit_panel(op)
                    port.flush()
                    events = read()
                    self.assertEqual(len(events), 1)
                    self.assertEqual(
                        events[0],
                        PanelChunk("s", events[0].seq, ops, replace=True),
                    )
            with self.subTest(name, kind="narrative_and_flat_split"):
                for op in many:
                    port.emit_narrative(op)
                port.flush()
                narr = read()
                self.assertEqual(len(narr), 2)
                self.assertTrue(
                    all(isinstance(ev, NarrativeChunk) for ev in narr)
                )
                for op in wide:
                    port.emit_op(op)
                port.flush()
                flat = read()
                self.assertEqual(len(flat), 2)
                self.assertTrue(all(type(ev) is RenderChunk for ev in flat))

    def test_begin_panel_frame_filters_stale_panel_ops_and_flushes_narrative(
        self,
    ) -> None:
        """验证 begin_panel_frame 保留未刷出面板缓冲中的样式与背景、丢弃过期面板操作，并先刷出叙事缓冲。"""
        for name, port, read in _ports():
            with self.subTest(name):
                port.emit_narrative(TextOp("story\n"))
                port.begin_panel_frame()
                port.emit_panel(TextOp("echo\n"))
                port.emit_panel(STYLE)
                port.emit_panel(ClearButtonsOp())
                port.emit_panel(SHADE)
                port.emit_panel(BTN_A)
                port.begin_panel_frame()
                port.emit_panel(TextOp("menu\n"))
                port.flush()
                port.emit_panel(TextOp("append\n"))
                port.flush()
                self.assertEqual(
                    read(),
                    [
                        NarrativeChunk("s", 1, (TextOp("story\n"),)),
                        PanelChunk(
                            "s",
                            2,
                            (STYLE, SHADE, TextOp("menu\n")),
                            replace=True,
                        ),
                        PanelChunk(
                            "s", 3, (TextOp("append\n"),), replace=False
                        ),
                    ],
                )

    def test_begin_panel_frame_survives_empty_flushes_and_resets_on_clear(
        self,
    ) -> None:
        """验证空缓冲时 set_skip_pauses、sync_panel 与 flush 不清除 replace 标记，而 clear("screen") 清除它。"""
        for name, port, read in _ports():
            with self.subTest(name):
                port.begin_panel_frame()
                port.flush()
                port.set_skip_pauses(False)
                port.sync_panel(1, "pick")
                port.emit_panel(TextOp("frame\n"))
                port.flush()
                port.begin_panel_frame()
                port.clear("screen")
                port.emit_panel(TextOp("fresh\n"))
                port.flush()
                self.assertEqual(
                    read(),
                    [
                        SkipPauses("s", 1, False),
                        SyncPanel("s", 2, 1, "pick"),
                        PanelChunk("s", 3, (TextOp("frame\n"),), replace=True),
                        Clear("s", 4, "screen"),
                        PanelChunk("s", 5, (TextOp("fresh\n"),), replace=False),
                    ],
                )

    def test_begin_panel_frame_rejects_closed_session(self) -> None:
        """验证会话关闭后调用 begin_panel_frame 抛出 SessionCancelled。"""
        for name, port, _ in _ports():
            with self.subTest(name):
                port.close()
                with self.assertRaises(SessionCancelled):
                    port.begin_panel_frame()


class ProjectionActivePanelTest(FastTestCase):
    """验证 Projection 的历史区与活跃面板区状态转移、快照排序及裁剪保护。"""

    def test_panel_replace_and_append_keep_history_intact(self) -> None:
        """验证 replace=True 覆写尾部活跃面板且不伤历史，replace=False 追加至活跃面板，ClearButtonsOp 拆分保持语义。"""
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.emit_narrative(TextOp("hist\n"))
        port.begin_panel_frame()
        port.emit_panel(TextOp("old\n"))
        port.emit_panel(BTN_A)
        port.flush()
        port.emit_panel(TextOp("err\n"))
        port.flush()
        self.assertEqual(
            port.attach(TOKEN).projection,
            (
                NarrativeChunk("s", 1, (TextOp("hist\n"),)),
                PanelChunk("s", 2, (TextOp("old\n"), BTN_A), replace=True),
                PanelChunk("s", 3, (TextOp("err\n"),), replace=False),
            ),
        )
        port.begin_panel_frame()
        port.emit_panel(STYLE)
        port.emit_panel(TextOp("head\n"))
        port.emit_panel(BTN_A)
        port.emit_panel(ClearButtonsOp(("1",)))
        port.emit_panel(BTN_B)
        port.flush()
        self.assertEqual(
            port.attach(TOKEN).projection,
            (
                RenderChunk("s", 4, (STYLE,)),
                NarrativeChunk("s", 1, (TextOp("hist\n"),)),
                PanelChunk("s", 4, (TextOp("head\n"),), replace=True),
                PanelChunk("s", 4, (BTN_B,), replace=False),
            ),
        )

    def test_narrative_events_dismiss_active_panel_while_looks_only_keeps_it(
        self,
    ) -> None:
        """验证含可见指令的叙事块、预览、剧情包与摘要包撤除活跃面板，仅含样式背景的叙事更新外观而不撤除面板。"""

        def emit_narrative(port: ThreadedUiPort) -> None:
            port.emit_narrative(TextOp("n\n"))
            port.flush()

        emitters: tuple[tuple[str, Callable[[ThreadedUiPort], None]], ...] = (
            ("narrative", emit_narrative),
            (
                "preview",
                lambda p: p.preview_story(
                    (StorySegment("story", (TextOp("p\n"),)),)
                ),
            ),
            ("story", lambda p: p.emit_story(story=(TextOp("s\n"),))),
            ("summary", lambda p: p.emit_summary((TextOp("m\n"),))),
        )
        for label, emit in emitters:
            with self.subTest(label):
                port = ThreadedUiPort(TOKEN, session_id="s")
                port.emit_narrative(TextOp("before\n"))
                port.begin_panel_frame()
                port.emit_panel(TextOp("menu\n"))
                port.emit_panel(BTN_A)
                port.flush()
                port.emit_narrative(SHADE)
                port.flush()
                mid = port.attach(TOKEN).projection
                self.assertTrue(any(isinstance(ev, PanelChunk) for ev in mid))
                emit(port)
                after = port.attach(TOKEN).projection
                self.assertFalse(
                    any(isinstance(ev, PanelChunk) for ev in after)
                )
                self.assertEqual(after[0], RenderChunk("s", 3, (SHADE,)))
                self.assertEqual(
                    after[1], NarrativeChunk("s", 1, (TextOp("before\n"),))
                )
                self.assertEqual(len(after), 3)

    def test_snapshot_ordering_clear_buttons_and_trim_preserves_active_panel(
        self,
    ) -> None:
        """验证快照按外观、SyncPanel、历史、活跃面板排序，清按钮跨区生效，历史超限裁剪保留活跃面板完整。"""
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.sync_panel(2, "pick")
        port.emit_op(BTN_A)
        port.emit_op(TextOp("flat\n"))
        port.flush()
        port.begin_panel_frame()
        port.emit_panel(IMG_BTN)
        port.emit_panel(TextOp("active\n"))
        port.flush()
        port.clear("buttons")
        snap = port.attach(TOKEN).projection
        self.assertEqual(
            snap,
            (
                SyncPanel("s", 1, 2, "pick"),
                RenderChunk("s", 2, (TextOp("flat\n"),)),
                PanelChunk("s", 3, (TextOp("active\n"),), replace=True),
            ),
        )

        port2 = ThreadedUiPort(TOKEN, session_id="s")
        big_text = tuple(
            TextOp(f"h{i}\n") for i in range(RETAINED_TEXT_OPS * 2 + 5)
        )
        port2.emit_summary(big_text)
        port2.begin_panel_frame()
        for i in range(RETAINED_CONTROL_OPS + 10):
            port2.emit_panel(ButtonOp(f"b{i}", str(i)))
        port2.emit_panel(TextOp("tail-panel\n"))
        port2.flush()
        proj = port2.attach(TOKEN).projection
        self.assertIsInstance(proj[-1], PanelChunk)
        self.assertEqual(len(proj[-1].ops), RETAINED_CONTROL_OPS + 11)
        self.assertEqual(proj[-1].ops[-1], TextOp("tail-panel\n"))
        self.assertIsInstance(proj[0], SummaryPacket)
        self.assertLessEqual(len(proj[0].ops), RETAINED_TEXT_OPS)
        port2.clear("screen")
        self.assertEqual(port2.attach(TOKEN).projection, ())

        port3 = ThreadedUiPort(TOKEN, session_id="s")
        small_hist = tuple(TextOp(f"keep-{i}\n") for i in range(10))
        port3.emit_summary(small_hist)
        port3.begin_panel_frame()
        for i in range(RETAINED_TEXT_OPS * 2 + 20):
            port3.emit_panel(TextOp(f"p{i}\n"))
        port3.flush()
        proj3 = port3.attach(TOKEN).projection
        self.assertIsInstance(proj3[0], SummaryPacket)
        self.assertEqual(proj3[0].ops, small_hist)
        self.assertIsInstance(proj3[1], PanelChunk)
        self.assertEqual(len(proj3[1].ops), RETAINED_TEXT_OPS * 2 + 20)
