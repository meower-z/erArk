"""
通信协议叙事与交互面板双输出通道契约的单元测试。
验证 emit_narrative 与 emit_panel 的事件类型、静态与运行时按钮校验、切换刷出与分块上限。
验证 ScriptedUiPort 监听直出与 ThreadedUiPort 重连快照对通道类型的保持。
"""

from collections.abc import Callable, Iterator
from typing import Any, get_args, get_type_hints

from Script.Protocol import (
    BackendEvent,
    BarOp,
    BgColorOp,
    ButtonOp,
    Clear,
    ClearButtonsOp,
    Exit,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    NarrativeChunk,
    NarrativeOp,
    PanelChunk,
    RenderChunk,
    RenderOp,
    ScriptedUiPort,
    StyleDefOp,
    TextOp,
    ThreadedUiPort,
    UiPort,
    default_first_option,
)
from tests.fast.base import FastTestCase

TOKEN = "token"
STYLE = StyleDefOp("warn", "#f00", "#000", "mono", 12, True, False, False)
GO = ButtonOp("go", "cmd-go")
ICON = ImageButtonOp("icon", "cmd-icon")
PICTURE = ImageOp("portrait")
GALLERY = ImageBatchOp(("a", "b"))
BAR = BarOp("hpbar_true", "hpbar_null", 10, 5, 10)
SHADE = BgColorOp("#222")
NARRATIVE_OPS: tuple[NarrativeOp, ...] = (
    TextOp("story"),
    PICTURE,
    GALLERY,
    BAR,
    STYLE,
    SHADE,
)
BUTTON_OPS: tuple[RenderOp, ...] = (GO, ICON, ClearButtonsOp(("cmd-go",)))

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


class OutputChannelsTest(FastTestCase):
    """验证 UiPort 叙事与面板输出通道在载体类型、按钮拦截、切换顺序、分块、监听与重连快照上的契约。"""

    def test_each_channel_publishes_its_own_carrier(self) -> None:
        """
        验证在 ScriptedUiPort 与 ThreadedUiPort 上，emit_narrative、emit_panel 与 emit_op 各自发布对应载体。
        验证六类叙事指令、含按钮在内的全部面板指令与普通文本刷出后，
        分别产出精确类型为 NarrativeChunk、PanelChunk 与 RenderChunk 的顺序批次事件。
        """
        panel_ops = (*NARRATIVE_OPS, *BUTTON_OPS)
        for name, port, read in _ports():
            with self.subTest(name):
                for op in NARRATIVE_OPS:
                    port.emit_narrative(op)
                port.flush()
                for op in panel_ops:
                    port.emit_panel(op)
                port.flush()
                port.emit_op(TextOp("flat"))
                port.flush()
                expected = [
                    NarrativeChunk("s", 1, NARRATIVE_OPS),
                    PanelChunk("s", 2, panel_ops),
                    RenderChunk("s", 3, (TextOp("flat"),)),
                ]
                events = read()
                self.assertEqual(events, expected)
                self.assertEqual(
                    list(map(type, events)), list(map(type, expected))
                )

    def test_narrative_type_excludes_interactive_ops(self) -> None:
        """
        验证 NarrativeOp 联合成员恰好为 TextOp、ImageOp、ImageBatchOp、BarOp、StyleDefOp 与 BgColorOp。
        验证 UiPort.emit_narrative 与 NarrativeChunk.ops 分别标注为 NarrativeOp 与 tuple[NarrativeOp, ...]。
        验证 UiPort.emit_panel 的 op 参数标注为 RenderOp。
        """
        allowed = {TextOp, ImageOp, ImageBatchOp, BarOp, StyleDefOp, BgColorOp}
        self.assertEqual(set(get_args(NarrativeOp.__value__)), allowed)
        self.assertIs(get_type_hints(UiPort.emit_narrative)["op"], NarrativeOp)
        hints = get_type_hints(NarrativeChunk)
        self.assertEqual(hints["ops"], tuple[NarrativeOp, ...])
        self.assertEqual(get_type_hints(UiPort.emit_panel)["op"], RenderOp)

    def test_narrative_rejects_button_ops_without_side_effects(self) -> None:
        """
        验证在两类端口上，向 emit_narrative 传入 ButtonOp、ImageButtonOp 或 ClearButtonsOp 均抛出 TypeError。
        验证报错不会提前刷出已缓冲的面板文本，也不会将非法指令写入缓冲。
        验证继续写入面板文本并刷出后，仅产出一条包含两条面板文本的 PanelChunk。
        """
        for name, port, read in _ports():
            for op in BUTTON_OPS:
                with self.subTest(name, op=op):
                    port.emit_panel(TextOp("menu"))
                    loose: Any = port
                    with self.assertRaises(TypeError):
                        loose.emit_narrative(op)
                    port.emit_panel(TextOp("more"))
                    port.flush()
                    events = read()
                    self.assertEqual(len(events), 1)
                    self.assertIsInstance(events[0], PanelChunk)
                    ops = (TextOp("menu"), TextOp("more"))
                    self.assertEqual(events[0].ops, ops)

    def test_channel_switch_flushes_previous_channel_in_order(self) -> None:
        """
        验证在两类端口上，交替调用 emit_narrative、emit_panel 与 emit_op 时，切换通道会先按原类型刷出已有缓冲。
        验证同通道的连续指令仍合并在同一批次中，且 clear 与 finish 按序先刷出当前通道缓冲再发布自身事件。
        """
        one, two, three, four, five = (TextOp(str(i)) for i in range(1, 6))
        for name, port, read in _ports():
            with self.subTest(name):
                port.emit_narrative(one)
                port.emit_narrative(two)
                port.emit_panel(GO)
                port.emit_panel(three)
                port.emit_op(four)
                port.emit_narrative(five)
                port.emit_op(ICON)
                port.emit_panel(SHADE)
                port.clear("screen")
                port.emit_narrative(one)
                port.finish("normal")
                self.assertEqual(
                    read(),
                    [
                        NarrativeChunk("s", 1, (one, two)),
                        PanelChunk("s", 2, (GO, three)),
                        RenderChunk("s", 3, (four,)),
                        NarrativeChunk("s", 4, (five,)),
                        RenderChunk("s", 5, (ICON,)),
                        PanelChunk("s", 6, (SHADE,)),
                        Clear("s", 7, "screen"),
                        NarrativeChunk("s", 8, (one,)),
                        Exit("s", 9, "normal"),
                    ],
                )

    def test_chunk_limits_keep_channel_identity(self) -> None:
        """
        验证在两类端口上，emit_narrative 触发 256 条数量上限或 32 KiB 字节上限自动分块时，
        拆分出的多条批次事件保持 NarrativeChunk 类型与连续序号；
        而 emit_panel 不受分块上限自动拆分，显式 flush 后整帧产出单个 PanelChunk。
        """
        many = tuple(TextOp(str(i)) for i in range(259))
        large = (TextOp("x" * 10_000),) * 5
        for name, port, read in _ports():
            for ops, cut in ((many, 256), (large, 4)):
                with self.subTest(name, carrier=NarrativeChunk, cut=cut):
                    for op in ops:
                        port.emit_narrative(op)
                    port.flush()
                    events = read()
                    seq = events[0].seq
                    expected = [
                        NarrativeChunk("s", seq, ops[:cut]),
                        NarrativeChunk("s", seq + 1, ops[cut:]),
                    ]
                    self.assertEqual(events, expected)
            for ops in (many, large):
                with self.subTest(name, carrier=PanelChunk, size=len(ops)):
                    for op in ops:
                        port.emit_panel(op)
                    port.flush()
                    events = read()
                    self.assertEqual(
                        events, [PanelChunk("s", events[0].seq, ops)]
                    )

    def test_scripted_listener_receives_each_channel_at_once(self) -> None:
        """
        验证传入 listener 的 ScriptedUiPort 在未显式 flush 时，
        emit_narrative 与 emit_panel 每次调用都立即向回调交付对应载体事件。
        验证回调按序收到 NarrativeChunk、PanelChunk 与 NarrativeChunk，且 port.events 保持为空。
        """
        seen: list[BackendEvent] = []
        port = ScriptedUiPort(
            default_first_option(), session_id="s", listener=seen.append
        )
        port.emit_narrative(TextOp("story"))
        port.emit_panel(GO)
        port.emit_narrative(PICTURE)
        expected = [
            NarrativeChunk("s", 1, (TextOp("story"),)),
            PanelChunk("s", 2, (GO,)),
            NarrativeChunk("s", 3, (PICTURE,)),
        ]
        self.assertEqual(seen, expected)
        self.assertEqual(port.events, [])

    def test_reconnect_snapshot_replays_channel_identity(self) -> None:
        """
        验证 ThreadedUiPort 重连快照按历史区与尾部活跃面板区保留各留存块的原载体类型与序号，
        并将样式与背景指令汇总到首个普通 RenderChunk。
        验证面板内的 ClearButtonsOp 与 clear("buttons") 仅移除对应按钮并保持所属 PanelChunk 类型。
        验证接入后实时发出的 NarrativeChunk 撤除尾部活跃面板并在重连快照中仅保留历史区。
        """
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.emit_narrative(STYLE)
        port.emit_narrative(TextOp("old"))
        port.clear("screen")
        port.emit_narrative(SHADE)
        port.emit_narrative(TextOp("story"))
        port.emit_panel(TextOp("menu"))
        port.emit_panel(GO)
        port.emit_panel(ICON)
        port.emit_op(TextOp("flat"))
        port.emit_panel(ClearButtonsOp(("cmd-go",)))
        port.emit_panel(TextOp("after"))
        port.flush()
        snap = port.attach(TOKEN)
        looks = RenderChunk("s", 3, (STYLE, SHADE))
        story = NarrativeChunk("s", 3, (TextOp("story"),))
        flat = RenderChunk("s", 5, (TextOp("flat"),))
        after = PanelChunk("s", 6, (TextOp("after"),))
        self.assertEqual(
            snap.projection,
            (
                looks,
                story,
                flat,
                PanelChunk("s", 4, (TextOp("menu"), ICON)),
                after,
            ),
        )
        self.assertEqual(snap.watermark_seq, 6)
        port.clear("buttons")
        menu = PanelChunk("s", 4, (TextOp("menu"),))
        self.assertEqual(
            port.attach(TOKEN).projection, (looks, story, flat, menu, after)
        )
        epoch = port.attach(TOKEN).controller_epoch
        port.emit_narrative(TextOp("live"))
        port.flush()
        live = [NarrativeChunk("s", 8, (TextOp("live"),))]
        self.assertEqual(port.drain(epoch), live)
        port.detach(epoch)
        later = port.attach(TOKEN).projection
        self.assertEqual(later, (looks, story, flat, live[0]))
