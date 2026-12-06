"""将 `Script/Protocol` 渲染操作转换为 Tk 文本框插入、共享交互标签、样式与图片按钮的渲染模块。"""

import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from tkinter import END, Event

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache
from Script.Frontend.Tk.bar_render import BarImageCache, bar_metrics
from Script.Frontend.Tk.image_loader import AsyncImageLoader, ImageSlotTracker
from Script.Frontend.Tk.spans import (
    ButtonSpan,
    SpanIndex,
    TooltipSpan,
    parse_index,
)
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import PANEL_START, UNREAD, Window
from Script.Protocol import (
    BarOp,
    BgColorOp,
    ButtonOp,
    ClearButtonsOp,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    NarrativeOp,
    PreloadImagesOp,
    RenderOp,
    StyleDefOp,
    TextOp,
)

SKETCH_TAG = "sketch style"
"""试绘测量时临时样式标签名的前缀，含空格因而不会与去掉空格后的协议样式名相同。"""
BUTTON_TAG = "cmd button"
"""所有活跃命令按钮共用的常驻 Tk 交互标签名，含空格避免与协议样式名冲突。"""
TOOLTIP_TAG = "text tooltip"
"""所有带悬停提示的纯文本共用的常驻 Tk 交互标签名，含空格避免与协议样式名冲突。"""


def _timed(key: str, start: float) -> None:
    perf_hook.hook_time(key, time.perf_counter() - start)


class Renderer:
    """Tk 文本框渲染器，经两个共享交互标签与跨度索引分发悬停点击并在超行时裁剪旧文本。"""

    def __init__(
        self,
        window: Window,
        tooltip: Tooltip,
        press: Callable[[str], None],
        bar_cache: BarImageCache | None = None,
        image_loader: AsyncImageLoader | None = None,
    ) -> None:
        """初始化渲染器、比例条与图片槽位缓存并一次性绑定共享按钮与提示标签。参数：window/tooltip/press/bar_cache/image_loader；返回：None。"""
        self._window = window
        self._textbox = window.textbox
        self._tooltip = tooltip
        self._press = press
        self._spans = SpanIndex()
        self._bars = (
            BarImageCache(*bar_metrics(getattr(window, "normal_font", None)))
            if bar_cache is None
            else bar_cache
        )
        loader = getattr(image_cache, "loader", None)
        self._image_slots = ImageSlotTracker(
            loader if image_loader is None else image_loader,
            self._textbox,
            lambda: image_cache.image_data,
        )
        self._bar_bias = 0
        self._hovered_button: str | None = None
        self._hovered_tooltip: TooltipSpan | None = None
        self._hover_sync_pending = False
        self._bind_shared_tags()

    def _bind_shared_tags(self) -> None:
        tb = self._textbox
        tb.tag_configure(BUTTON_TAG)
        tb.tag_configure(TOOLTIP_TAG)
        for tag, seq, fn in (
            (BUTTON_TAG, "<1>", self._on_button_press),
            (BUTTON_TAG, "<Enter>", self._on_button_motion),
            (BUTTON_TAG, "<Motion>", self._on_button_motion),
            (BUTTON_TAG, "<Leave>", self._on_button_leave),
            (TOOLTIP_TAG, "<Enter>", self._on_tooltip_motion),
            (TOOLTIP_TAG, "<Motion>", self._on_tooltip_motion),
            (TOOLTIP_TAG, "<Leave>", self._on_tooltip_leave),
        ):
            tb.tag_bind(tag, seq, fn)

    def button_span(self, command_id: str) -> tuple[str, str] | None:
        """查询指定按钮当前 Tk 起止索引对。参数：command_id (str)；返回：tuple[str, str] | None。"""
        return self._spans.button_span(command_id)

    def button_spans(self) -> dict[str, tuple[str, str]]:
        """返回全部活跃按钮命令编号到当前 Tk 起止索引对的映射。参数：无；返回：dict[str, tuple[str, str]]。"""
        return self._spans.button_spans()

    def render(self, op: RenderOp) -> None:
        """执行单条协议渲染操作，含换行时调用 trim。参数：op (RenderOp)；返回：None。"""
        if self._apply(op):
            self.trim()

    def render_batch(self, ops: Sequence[RenderOp]) -> None:
        """批量执行协议渲染操作，仅在含换行时于末尾调用一次 trim。参数：ops (Sequence[RenderOp])；返回：None。"""
        if any([self._apply(op) for op in ops]):
            self.trim()

    def _apply(self, op: RenderOp) -> bool:
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        match op:
            case TextOp():
                self._print_text(op.text, _tags(op.style), op.tooltip)
                key, label = "gui.now_print", op.text
            case ButtonOp():
                self._print_button(op)
                key, label = "gui.cmd_render", op.label
            case ImageButtonOp():
                self._print_image_button(op)
                key, label = "gui.image_cmd_render", op.asset_id
            case ImageOp():
                self._image(op.asset_id, op.tooltip)
                key, label = "gui.image_create", ""
            case ImageBatchOp():
                for asset_id in op.asset_ids:
                    self._image(asset_id)
                key, label = "gui.image_create", ""
            case BarOp():
                self._bar(op)
                key, label = "gui.image_create", ""
            case PreloadImagesOp():
                self._image_slots.preheat(op.asset_ids)
                return False
            case StyleDefOp():
                self._style(op, op.name.replace(" ", ""))
                return False
            case BgColorOp():
                self._window.set_background(op.color)
                return False
            case ClearButtonsOp():
                self.clear_buttons(op.command_ids)
                return False
        if perf:
            _timed(key, start)
        return "\n" in label

    @contextmanager
    def sketch(self, ops: Sequence[NarrativeOp]) -> Generator[None]:
        """在上下文内试绘叙事操作以测量高度，退出时删除试绘内容与临时样式标签。参数：ops；返回：Generator[None]。"""
        tb = self._textbox
        start = tb.index("end-1c")
        defs = {
            op.name.replace(" ", ""): op
            for op in ops
            if isinstance(op, StyleDefOp)
        }
        styles = {name: f"{SKETCH_TAG} {n}" for n, name in enumerate(defs)}
        sketch_bars: list[object] = []
        try:
            existing = set(tb.tag_names()) if defs else ()
            for name, op in defs.items():
                self._style(op, styles[name])
                if name in existing:
                    tb.tag_raise(styles[name], name)
            for op in ops:
                match op:
                    case TextOp():
                        tags = tuple(styles.get(t, t) for t in _tags(op.style))
                        tb.insert("end", op.text, tags)
                    case ImageOp():
                        self._image_slots.sketch(op.asset_id, sketch_bars)
                    case ImageBatchOp():
                        for asset_id in op.asset_ids:
                            self._image_slots.sketch(asset_id, sketch_bars)
                    case BarOp():
                        img = self._bars.get(op)
                        if img is not None:
                            sketch_bars.append(img)
                            tb.image_create("end", image=img)
            yield
        finally:
            tb.delete(start, "end-1c")
            if styles:
                tb.tag_delete(*styles.values())

    def clear_range(self, start: str, end: str) -> None:
        """删除 `[start, end)` 范围内容并同步裁剪跨度索引与比例条图片引用。参数：start/end (str)；返回：None。"""
        tb = self._textbox
        start_idx, end_idx = tb.index(start), tb.index(end)
        to_end = end == END or end_idx == tb.index("end-1c")
        tb.delete(start, end)
        self._drop_hovered(*self._spans.delete_range(start_idx, end_idx))
        s_line, s_col = parse_index(start_idx)
        e_line, e_col = parse_index(end_idx)
        b = self._bar_bias
        for pins in (self._bars, self._image_slots):
            pins.drop_range(
                s_line + b,
                e_line + b,
                start_col=s_col,
                end_col=e_col,
                to_end=to_end,
            )
        self._schedule_hover_sync()

    def clear_screen(self) -> None:
        """清空跨度索引、比例条与图片槽位引用、隐藏提示并删除文本框所有内容。参数：无；返回：None。"""
        self._hovered_button = None
        self._hovered_tooltip = None
        self._tooltip.hide()
        self._spans.clear()
        self._bars.clear_pins()
        self._image_slots.clear()
        self._bar_bias = 0
        start = time.perf_counter()
        self._textbox.delete("1.0", END)
        if perf_hook.enabled:
            _timed("gui.clear_screen_delete", start)

    def clear_buttons(self, command_ids: tuple[str, ...] | None) -> None:
        """移除指定按钮的共享与样式标签并恢复 `standard` 样式。参数：command_ids (tuple[str, ...] | None)；返回：None。"""
        start = time.perf_counter()
        spans = (
            self._spans.pop_all_buttons()
            if command_ids is None
            else self._spans.remove_buttons(command_ids)
        )
        tb = self._textbox
        for span in spans:
            first, last = self._spans.tk_range(span)
            for tag in (BUTTON_TAG, *span.normal_tags, *span.hover_tags):
                tb.tag_remove(tag, first, last)
            tb.tag_add("standard", first, last)
            if self._hovered_button == span.command_id:
                self._hovered_button = None
                self._tooltip.hide()
        if perf_hook.enabled:
            _timed("gui.clear_cmd", start)
            perf_hook.hook_count("gui.clear_cmd_tags", len(spans))

    def hits_button(self, x_root: int, y_root: int) -> bool:
        """判断给定屏幕坐标是否落在文本框内且命中活跃按钮共享标签。参数：x_root/y_root (int)；返回：bool。"""
        tb = self._textbox
        x, y = x_root - tb.winfo_rootx(), y_root - tb.winfo_rooty()
        if not (0 <= x < tb.winfo_width() and 0 <= y < tb.winfo_height()):
            return False
        return BUTTON_TAG in tb.tag_names(f"@{x},{y}")

    def _at(self, event: Event) -> str:
        return self._textbox.index(f"@{event.x},{event.y}")

    def _drop_hovered(
        self, removed_btns: set[str], removed_tips: set[TooltipSpan]
    ) -> None:
        hit = False
        if self._hovered_button in removed_btns:
            self._hovered_button, hit = None, True
        if self._hovered_tooltip in removed_tips:
            self._hovered_tooltip, hit = None, True
        if hit:
            self._tooltip.hide()

    def _set_button_hover(self, span: ButtonSpan, inside: bool) -> None:
        if span.is_image:
            return
        first, last = self._spans.tk_range(span)
        removed = span.normal_tags if inside else span.hover_tags
        added = span.hover_tags if inside else span.normal_tags
        tb = self._textbox
        for tag in removed:
            tb.tag_remove(tag, first, last)
        for tag in added:
            tb.tag_add(tag, first, last)

    def _unhover_button(self) -> None:
        if self._hovered_button is None:
            return
        prev = self._spans.get_button(self._hovered_button)
        if prev is not None:
            self._set_button_hover(prev, False)
        self._hovered_button = None

    def _schedule_hover_sync(self) -> None:
        if self._hover_sync_pending:
            return
        after_idle = getattr(self._textbox, "after_idle", None)
        if after_idle is not None:
            self._hover_sync_pending = True
            after_idle(self.sync_hover)

    def sync_hover(self) -> None:
        """按当前鼠标位置同步共享标签悬停与提示，解决原地重绘后指针静止不触发 Enter 的问题。参数：无；返回：None。"""
        self._hover_sync_pending = False
        tb = self._textbox
        if not hasattr(tb, "winfo_pointerxy") or (
            hasattr(tb, "winfo_exists") and not tb.winfo_exists()
        ):
            return
        px, py = tb.winfo_pointerxy()
        x, y = px - tb.winfo_rootx(), py - tb.winfo_rooty()
        if not (0 <= x < tb.winfo_width() and 0 <= y < tb.winfo_height()):
            return
        spec = f"@{x},{y}"
        tags = tb.tag_names(spec)
        if BUTTON_TAG in tags:
            self._hover_button(tb.index(spec), (px, py))
        elif TOOLTIP_TAG in tags:
            self._unhover_button()
            self._hover_tooltip(tb.index(spec), (px, py))
        elif (
            self._hovered_button is not None
            or self._hovered_tooltip is not None
        ):
            self._unhover_button()
            self._hovered_tooltip = None
            self._tooltip.hide()

    def _on_button_press(self, event: Event) -> None:
        span = self._spans.button_at(self._at(event))
        if span is None:
            return
        self._tooltip.hide()
        self._press(span.command_id)

    def _hover_button(self, idx: str, coords: tuple[int, int]) -> None:
        span = self._spans.button_at(idx)
        if span is None:
            if self._hovered_button is not None:
                self._on_button_leave()
            return
        if self._hovered_button == span.command_id:
            if span.tooltip:
                self._tooltip.move(coords)
            return
        had_prev = (self._hovered_button, self._hovered_tooltip) != (None, None)
        self._unhover_button()
        self._hovered_tooltip = None
        self._hovered_button = span.command_id
        self._set_button_hover(span, True)
        if span.tooltip:
            self._tooltip.schedule(span.tooltip, coords)
        elif had_prev:
            self._tooltip.hide()

    def _on_button_motion(self, event: Event) -> None:
        self._hover_button(self._at(event), (event.x_root, event.y_root))

    def _on_button_leave(self, event: Event | None = None) -> None:
        self._unhover_button()
        self._tooltip.hide()

    def _hover_tooltip(self, idx: str, coords: tuple[int, int]) -> None:
        tip = self._spans.tooltip_at(idx)
        if tip is None:
            if self._hovered_tooltip is not None:
                self._on_tooltip_leave()
            return
        if self._hovered_tooltip == tip:
            self._tooltip.move(coords)
            return
        self._hovered_tooltip = tip
        self._tooltip.schedule(tip.text, coords)

    def _on_tooltip_motion(self, event: Event) -> None:
        self._hover_tooltip(self._at(event), (event.x_root, event.y_root))

    def _on_tooltip_leave(self, event: Event | None = None) -> None:
        self._hovered_tooltip = None
        self._tooltip.hide()

    def _print_text(
        self, text: str, style: tuple[str, ...], tooltip: str
    ) -> None:
        tb = self._textbox
        perf = perf_hook.enabled
        has_tip = bool(tooltip and text)
        start_index = tb.index("end-1c") if has_tip else None
        tags = (*style, TOOLTIP_TAG) if has_tip else style
        start = time.perf_counter() if perf else 0.0
        tb.insert("end", text, tags)
        if perf:
            _timed("gui.text_insert", start)
            start = time.perf_counter()
        if start_index is not None:
            self._spans.add_tooltip(start_index, tb.index("end-1c"), tooltip)
            self._schedule_hover_sync()
            if perf:
                _timed("gui.tooltip_tag", start)
                perf_hook.hook_count("gui.tooltip_tag_created")
        if not text and tooltip:
            self._tooltip.hide()

    def _print_button(self, op: ButtonOp) -> None:
        tb = self._textbox
        if self._spans.get_button(op.command_id) is not None:
            self.clear_buttons((op.command_id,))
        normal_tags, hover_tags = _tags(op.normal_style), _tags(op.hover_style)
        start_index = tb.index("end-1c")
        tb.insert("end", op.label, (BUTTON_TAG, *normal_tags))
        end = tb.index("end-1c")
        self._spans.add_button(
            op.command_id, start_index, end, normal_tags, hover_tags, op.tooltip
        )
        self._schedule_hover_sync()

    def _print_image_button(self, op: ImageButtonOp) -> None:
        if not self._image_slots.has_asset(op.asset_id):
            return
        tb = self._textbox
        if self._spans.get_button(op.command_id) is not None:
            self.clear_buttons((op.command_id,))
        index = tb.index("end -1c")
        self._image_slots.insert(index, op.asset_id, self._bar_bias)
        end_index = tb.index("end-1c")
        tb.tag_add(BUTTON_TAG, index, end_index)
        self._spans.add_button(
            op.command_id, index, end_index, (), (), op.tooltip, is_image=True
        )
        self._schedule_hover_sync()

    def _image(self, asset_id: str, tooltip: str = "") -> None:
        tb = self._textbox
        start = tb.index("end-1c") if tooltip else "end"
        if self._image_slots.insert(start, asset_id, self._bar_bias) is None:
            return
        if tooltip:
            end = tb.index("end-1c")
            tb.tag_add(TOOLTIP_TAG, start, end)
            self._spans.add_tooltip(start, end, tooltip)
            self._schedule_hover_sync()

    def poll_images(self) -> int:
        """拉取后台已解码图片并回填仍在屏的占位图槽位。参数：无；返回值类型：int。"""
        return self._image_slots.poll()

    def close(self) -> None:
        """清理比例条与图片槽位引用并关闭后台图片解码线程。参数：无；返回值类型：None。"""
        self._bars.clear_pins()
        self._image_slots.close()

    def _bar(self, op: BarOp) -> None:
        if (img := self._bars.get(op)) is None:
            return
        line, col = parse_index(self._textbox.index("end-1c"))
        self._textbox.image_create("end", image=img)
        self._bars.pin(line + self._bar_bias, col, img)

    def _style(self, op: StyleDefOp, tag: str) -> None:
        mods = [n for n in ("bold", "underline", "italic") if getattr(op, n)]
        self._textbox.tag_configure(
            tag,
            foreground=op.fg,
            background=op.bg,
            font=(op.font, op.size, *mods),
        )

    def trim(self) -> None:
        """按当前视口模式与 `text_hight` 裁剪旧行并推进跨度虚拟行偏移，保留 `unread` 与活跃面板起点。参数：无；返回：None。"""
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        tb = self._textbox
        limit = normal_config.config_normal.text_hight
        lines = parse_index(tb.index("end-1c"))[0]
        browsing = self._window.view == "browsing"
        cap, target = limit * 10, limit * 5 + 2
        if browsing:
            cap, target = limit * 40, limit * 30 + 2
        last = 0
        if lines > cap:
            keep = parse_index(tb.index(UNREAD))[0]
            if PANEL_START in tb.mark_names():
                keep = min(keep, parse_index(tb.index(PANEL_START))[0])
            if browsing and lines <= limit * 80:
                keep = min(keep, parse_index(tb.index("@0,0"))[0])
            last = min(lines - target, keep - 1)
        if last > 0:
            if perf:
                perf_hook.hook_count("gui.line_trim_delete")
            tb.delete("1.0", f"{last + 1}.0")
            self._drop_hovered(*self._spans.trim_top(last))
            self._bar_bias += last
            self._bars.drop_top_lines(self._bar_bias + 1)
            slots = getattr(self, "_image_slots", None)
            if slots is not None:
                slots.drop_top_lines(self._bar_bias + 1)
        if perf:
            _timed("gui.line_trim_scan", start)


def _tags(style: tuple[str, ...]) -> tuple[str, ...]:
    return (style[0].replace(" ", ""), *style[1:]) if style else style
