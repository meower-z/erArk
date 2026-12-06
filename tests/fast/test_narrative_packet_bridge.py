"""
结构化叙事回调、IO 叙事包出口与 Tk 桥接测试
============================================
- 回调登记（NarrativeHooksTest）：验证故事与数值载荷回调的空登记、返回值与按序派发。
- IO 出口（IoPacketTest）：验证 io_init 先刷缓冲再整包发布、不受面板通道影响、空包报错与性能计数。
- Tk 桥接（BridgeTest）：验证提示与剧情同包、片段只带自身样式、按文本宽度折行，
  以及数值变化与行为结算文本发布为数值包。
"""

from unittest import mock

from Script.Config import normal_config
from Script.Core import io_init, perf_hook, text_handle
from Script.Modules import load_order
from Script.Modules.gameplay_resolution import narrative_hooks, settle_hooks
from Script.Modules.gameplay_resolution import ui_hooks
from Script.Modules.tk_ui import narrative_callbacks
from Script.Protocol import (
    BackendEvent,
    BgColorOp,
    ImageOp,
    NarrativeChunk,
    NarrativeOp,
    PanelChunk,
    ScriptedUiPort,
    StoryPacket,
    StorySegment,
    StyleDefOp,
    SummaryPacket,
    TextOp,
    default_first_option,
)
from Script.Protocol.delta_events import DeltaEntry
from Script.Protocol.narrative_payloads import (
    Divider,
    Image,
    RichText,
    Segment,
    StoryPayload,
    SummaryPayload,
    Text,
)
from tests.fast.base import FastTestCase

NOTICE = (TextOp("胸部绝顶\n", ("warning",)),)
""" 测试用的提示段叙事指令。 """
STORY = (TextOp("口上\n"), ImageOp("face"))
""" 测试用的剧情段叙事指令。 """
STORY_PAYLOAD = StoryPayload(notice=(Text("提示\n"),))
""" 测试用的纯提示故事载荷。 """
SUMMARY_PAYLOAD = SummaryPayload((Text("体力 -10\n"),))
""" 测试用的数值载荷。 """


class PortCase(FastTestCase):
    """把 io_init 接到记录全部后端事件的 ScriptedUiPort 的测试基类。"""

    def setUp(self) -> None:
        """创建 ScriptedUiPort 存入 self.port 并经 io_init.configure 接入。"""
        super().setUp()
        self.port = ScriptedUiPort(default_first_option(), session_id="s")
        io_init.configure(self.port)

    def events(self) -> list[BackendEvent]:
        """刷出缓冲后返回端口至今收到的全部后端事件。"""
        self.port.flush()
        return list(self.port.events)


class NarrativeHooksTest(FastTestCase):
    """narrative_hooks 的登记与派发测试。"""

    def test_hooks_reach_only_registered_callbacks(self) -> None:
        """验证未登记时两种派发不执行操作，登记函数原样返回并按登记顺序收到同一载荷。"""
        seen: list[tuple[str, object]] = []
        self.enterContext(mock.patch.object(narrative_hooks, "_stories", []))
        self.enterContext(mock.patch.object(narrative_hooks, "_summaries", []))
        narrative_hooks.emit_story(STORY_PAYLOAD)
        narrative_hooks.emit_summary(SUMMARY_PAYLOAD)
        self.assertEqual(seen, [])
        for name in ("first", "second"):

            def story(payload: StoryPayload, name: str = name) -> None:
                seen.append((name, payload))

            def summary(payload: SummaryPayload, name: str = name) -> None:
                seen.append((name, payload))

            self.assertIs(narrative_hooks.on_story(story), story)
            self.assertIs(narrative_hooks.on_summary(summary), summary)
        narrative_hooks.emit_story(STORY_PAYLOAD)
        narrative_hooks.emit_summary(SUMMARY_PAYLOAD)
        self.assertEqual(
            seen,
            [
                ("first", STORY_PAYLOAD),
                ("second", STORY_PAYLOAD),
                ("first", SUMMARY_PAYLOAD),
                ("second", SUMMARY_PAYLOAD),
            ],
        )


class IoPacketTest(PortCase):
    """io_init.emit_story 与 emit_summary 的端口发布测试。"""

    def test_story_flushes_buffer_then_keeps_both_sections(self) -> None:
        """验证故事包前的缓冲文本先刷成 NarrativeChunk，随后整包发布并保留有序分段。"""
        io_init.era_print("前文\n")
        segs = (StorySegment("notice", NOTICE), StorySegment("story", STORY))
        io_init.emit_story(segs)
        chunk, packet = self.events()
        assert isinstance(chunk, NarrativeChunk)
        assert isinstance(packet, StoryPacket)
        self.assertEqual(chunk.ops, (TextOp("前文\n"),))
        self.assertEqual(packet.segments, segs)
        self.assertEqual((packet.notice, packet.story), (NOTICE, STORY))

    def test_packets_ignore_panel_channel(self) -> None:
        """验证在面板通道内发出的故事包与数值包仍是叙事包，面板文本照旧刷成 PanelChunk。"""
        with io_init.channel("panel"):
            io_init.era_print("菜单\n")
            io_init.emit_summary(STORY)
            io_init.emit_story((StorySegment("story", STORY),))
        self.assertEqual(
            [type(event) for event in self.events()],
            [PanelChunk, SummaryPacket, StoryPacket],
        )

    def test_empty_packets_raise(self) -> None:
        """验证空分段故事包与空数值包抛出 ValueError 且不发事件。"""
        with self.assertRaises(ValueError):
            io_init.emit_story(())
        with self.assertRaises(ValueError):
            io_init.emit_summary(())
        self.assertEqual(self.events(), [])

    def test_packets_are_counted(self) -> None:
        """验证开启性能埋点时，每个故事包与数值包各计一次总消息数与各自的包类计数，空包被拒时不计数。"""
        self.enterContext(mock.patch.object(perf_hook, "enabled", True))
        self.enterContext(
            mock.patch.object(perf_hook, "get_mark", return_value=1)
        )
        count = self.enterContext(mock.patch.object(perf_hook, "hook_count"))
        with self.assertRaises(ValueError):
            io_init.emit_story(())
        with self.assertRaises(ValueError):
            io_init.emit_summary(())
        io_init.emit_story((StorySegment("notice", NOTICE),))
        io_init.emit_summary(STORY)
        self.assertEqual(
            count.call_args_list,
            [
                mock.call("flow.msg_total"),
                mock.call("flow.msg_story"),
                mock.call("flow.msg_total"),
                mock.call("flow.msg_summary"),
            ],
        )


def styles(ops: tuple[NarrativeOp, ...]) -> list[tuple[str, ...]]:
    """返回 ops 中各 TextOp 的样式元组。"""
    return [op.style for op in ops if isinstance(op, TextOp)]


def text(ops: tuple[NarrativeOp, ...]) -> str:
    """把 ops 中各 TextOp 的文本按序拼成一个字符串。"""
    return "".join(op.text for op in ops if isinstance(op, TextOp))


class BridgeTest(PortCase):
    """Tk 桥接回调把结构化载荷与旧数值出口发布成叙事包的测试。"""

    def setUp(self) -> None:
        """只保留 Tk 桥接回调作为故事、数值、数值变化与行为结算文本的登记回调，并记下配置文本宽度。"""
        super().setUp()
        for hooks, name, fn in (
            (narrative_hooks, "_stories", narrative_callbacks.publish_story),
            (
                narrative_hooks,
                "_summaries",
                narrative_callbacks.publish_summary,
            ),
            (ui_hooks, "_deltas", narrative_callbacks.publish_delta),
            (
                settle_hooks,
                "_settle_texts",
                narrative_callbacks.publish_settle_text,
            ),
        ):
            self.assertIn(fn, getattr(hooks, name))
            self.enterContext(mock.patch.object(hooks, name, [fn]))
        self.width = normal_config.config_normal.text_width

    def only[T](self, kind: type[T]) -> T:
        """断言端口恰好收到一个 kind 类型的事件并返回它。"""
        events = self.events()
        self.assertEqual([type(event) for event in events], [kind])
        event = events[0]
        assert isinstance(event, kind)
        return event

    def test_load_order_registers_bridge(self) -> None:
        """验证 LOAD_ORDER 含 narrative_callbacks。"""
        self.assertIn(narrative_callbacks, load_order.LOAD_ORDER)

    def test_notice_and_story_share_one_packet(self) -> None:
        """
        验证同一事件的提示与剧情（图片、富文本口上、分隔线）发布为恰好一个故事包，两段各自保留。
        验证各片段只带自身样式，包内没有样式定义或背景色指令。
        """
        narrative_hooks.emit_story(
            StoryPayload(
                notice=(Text("胸部绝顶\n", style="warning"),),
                story=(
                    Image("face"),
                    RichText("<persian_pink>啊</persian_pink>"),
                    Divider("="),
                ),
            )
        )
        packet = self.only(StoryPacket)
        self.assertEqual(packet.notice, NOTICE)
        self.assertEqual(
            packet.story,
            (
                ImageOp("face"),
                TextOp("啊", ("persian_pink",)),
                TextOp("\n", ("standard",)),
                TextOp("=" * self.width + "\n"),
            ),
        )
        self.assertFalse(
            [op for op in packet.ops if isinstance(op, StyleDefOp | BgColorOp)]
        )

    def test_text_width_wraps_only_when_asked(self) -> None:
        """验证 use_text_width 为真时文本按配置宽度切成多条指令且不改变文本，为假时保持一条。"""
        line = "字" * self.width
        narrative_hooks.emit_summary(
            SummaryPayload((Text(line, use_text_width=True), Text(line)))
        )
        *wrapped, whole = self.only(SummaryPacket).ops
        self.assertEqual(whole, TextOp(line))
        self.assertEqual(text(tuple(wrapped)), line)
        self.assertGreater(len(wrapped), 1)
        self.assertTrue(
            all(
                text_handle.get_text_index(op.text) <= self.width
                for op in wrapped
                if isinstance(op, TextOp)
            )
        )

    def test_delta_publishes_one_summary(self) -> None:
        """验证数值变化按摘要文本或变化项逐行文本发布为恰好一个 standard 样式的数值包。"""
        entries = (
            DeltaEntry("甲", "声望", 3),
            DeltaEntry("乙", "感染率", -1.5, before=10.0, after=8.5, unit="%"),
            DeltaEntry("丙", "库存", None),
            DeltaEntry("丁", "状态", "高", unit="档"),
            DeltaEntry("戊", "人数", 0, before=5),
        )
        lines = (
            "甲 声望：+3\n乙 感染率：-1.5%（10.0% → 8.5%）\n"
            "丙 库存：—\n丁 状态：高档\n戊 人数：0\n"
        )
        for summary, expected in (
            (None, lines),
            ("\n摘要：1\n", "\n摘要：1\n"),
        ):
            with self.subTest(summary=summary):
                self.port.events.clear()
                ui_hooks.emit_delta(entries, source="t", summary_text=summary)
                ops = self.only(SummaryPacket).ops
                self.assertEqual(text(ops), expected)
                self.assertEqual(set(styles(ops)), {("standard",)})
        self.port.events.clear()
        ui_hooks.emit_delta((), source="t")
        ui_hooks.emit_delta(entries, source="t", summary_text="")
        narrative_callbacks.publish_filled("")
        self.assertEqual(self.events(), [])

    def test_settle_text_publishes_rich_summary(self) -> None:
        """验证行为结算富文本连同末尾换行发布为一个数值包，空文本不发布。"""
        settle_hooks.emit_settle_text("")
        self.assertEqual(self.events(), [])
        settle_hooks.emit_settle_text(
            "\n<standard>c1:</standard>\n  <persian_pink>甲+2</persian_pink>\n"
        )
        ops = self.only(SummaryPacket).ops
        self.assertEqual(
            [(op.text, op.style) for op in ops if isinstance(op, TextOp)],
            [
                ("\n", ("standard",)),
                ("c1:", ("standard",)),
                ("\n", ("standard",)),
                ("  ", ("standard",)),
                ("甲+2", ("persian_pink",)),
                ("\n", ("standard",)),
                ("\n", ("standard",)),
            ],
        )

    def test_rich_text_modifiers_on_unconfigured_base_style_stay_flat(
        self,
    ) -> None:
        """验证未配置基础样式叠加富文本修饰符时，TextOp.style 保持扁平字符串元组而不嵌套元组。"""
        narrative_hooks.emit_story(
            StoryPayload(
                story=(
                    RichText(
                        "平<bold>粗<italic>斜</italic></bold>",
                        base_style="未配置角色样式",
                    ),
                )
            )
        )
        ops = self.only(StoryPacket).story
        self.assertEqual(
            [(op.text, op.style) for op in ops if isinstance(op, TextOp)],
            [
                ("平", ("未配置角色样式",)),
                ("粗", ("未配置角色样式", "bold")),
                ("斜", ("未配置角色样式", "bold", "italic")),
                ("\n", ("未配置角色样式",)),
            ],
        )

    def test_ordered_segments_and_tuple_text_style_render_in_order(
        self,
    ) -> None:
        """验证桥接按交错分段原序渲染 StorySegment，并直接保留 Text 的元组样式。"""
        narrative_hooks.emit_story(
            StoryPayload(
                segments=(
                    Segment("story", (Text("正文", ("pink", "bold")),)),
                    Segment("notice", (Text("后提示\n", style="warning"),)),
                )
            )
        )
        packet = self.only(StoryPacket)
        self.assertEqual(
            packet.segments,
            (
                StorySegment("story", (TextOp("正文", ("pink", "bold")),)),
                StorySegment("notice", (TextOp("后提示\n", ("warning",)),)),
            ),
        )
