"""将 `Script/Protocol` 渲染操作转换为 Tk 文本框插入、标签样式、图片与可点击命令按钮的渲染模块。"""

import time
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from tkinter import END, Event

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache
from Script.Frontend.Tk.tooltip import TAG_PREFIX, Tooltip
from Script.Frontend.Tk.window import PANEL_START, UNREAD, Window
from Script.Protocol import (
    BgColorOp,
    ButtonOp,
    ClearButtonsOp,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    NarrativeOp,
    RenderOp,
    StyleDefOp,
    TextOp,
)

SKETCH_TAG = "sketch style"
"""试绘测量时临时样式标签名的前缀，含空格因而不会与去掉空格后的协议样式名相同。"""


def _timed(key: str, start: float) -> None:
    perf_hook.hook_time(key, time.perf_counter() - start)


class Renderer:
    """Tk 文本框渲染器，负责分发 `RenderOp`、管理按钮标签映射、绑定提示并在超行时裁剪旧文本。"""

    def __init__(
        self, window: Window, tooltip: Tooltip, press: Callable[[str], None]
    ) -> None:
        """
        初始化渲染器并关联主窗口、悬停提示管理器与按钮点击回调

        参数：
        window (Window) -- Tk 主窗口对象
        tooltip (Tooltip) -- 悬停提示浮窗管理器
        press (Callable[[str], None]) -- 点击按钮时以命令编号调用的回调函数

        返回值类型：None
        """
        self._window = window
        self._textbox = window.textbox
        self._tooltip = tooltip
        self._press = press
        self.cmd_tag_map: dict[str, str] = {}
        """当前活跃命令编号到 Tk 文本框按钮标签名的映射。"""

    def render(self, op: RenderOp) -> None:
        """执行单条协议渲染操作，含换行时调用 trim。参数：op (RenderOp)；返回：None。"""
        if self._apply(op):
            self.trim()

    def render_batch(self, ops: Sequence[RenderOp]) -> None:
        """批量执行协议渲染操作，仅在含换行时于末尾调用一次 trim。参数：ops (Sequence[RenderOp])；返回：None。"""
        has_newline = False
        for op in ops:
            if self._apply(op):
                has_newline = True
        if has_newline:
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
                self._image(op.asset_id)
                key, label = "gui.image_create", ""
            case ImageBatchOp():
                for asset_id in op.asset_ids:
                    self._image(asset_id)
                key, label = "gui.image_create", ""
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
        """
        在上下文内把操作试绘到文本框末尾以供高度测量，退出时删除试绘内容与临时样式标签。
        每个样式名的最后一次定义写入一个临时标签，作用于本次试绘中该样式的全部文本，不改动全局样式。

        参数：
        ops (Sequence[NarrativeOp]) -- 待试绘的叙事渲染操作序列

        返回值类型：Generator[None] -- 试绘内容存在期间的上下文
        """
        textbox = self._textbox
        start = textbox.index("end-1c")
        defs = {
            op.name.replace(" ", ""): op
            for op in ops
            if isinstance(op, StyleDefOp)
        }
        styles = {name: f"{SKETCH_TAG} {n}" for n, name in enumerate(defs)}
        try:
            existing = set(textbox.tag_names()) if defs else ()
            for name, op in defs.items():
                self._style(op, styles[name])
                if name in existing:
                    textbox.tag_raise(styles[name], name)
            for op in ops:
                match op:
                    case TextOp():
                        tags = tuple(styles.get(t, t) for t in _tags(op.style))
                        textbox.insert("end", op.text, tags)
                    case ImageOp():
                        self._image(op.asset_id)
                    case ImageBatchOp():
                        for asset_id in op.asset_ids:
                            self._image(asset_id)
            yield
        finally:
            textbox.delete(start, "end-1c")
            if styles:
                textbox.tag_delete(*styles.values())

    def clear_range(self, start: str, end: str) -> None:
        """清除全部按钮绑定、删除 [start, end) 范围内容并清理失效提示标签。参数：start/end (str)；返回：None。"""
        self.clear_buttons(None)
        self._textbox.delete(start, end)
        self._tooltip.drop_stale_tags()

    def clear_screen(self) -> None:
        """清除全部按钮绑定、删除文本框所有内容并清理失效的悬停提示标签。"""
        self.clear_buttons(None)
        start = time.perf_counter()
        self._textbox.delete("1.0", END)
        self._tooltip.drop_stale_tags()
        if perf_hook.enabled:
            _timed("gui.clear_screen_delete", start)

    def clear_buttons(self, command_ids: tuple[str, ...] | None) -> None:
        """
        移除指定命令编号的按钮标签并将对应范围恢复为 `standard` 样式

        参数：
        command_ids (tuple[str, ...] | None) -- 要清除的命令编号元组，为 None 时清除全部按钮

        返回值类型：None
        """
        start = time.perf_counter()
        targets = list(self.cmd_tag_map) if command_ids is None else command_ids
        textbox = self._textbox
        for command_id in targets:
            tag = self.cmd_tag_map.pop(command_id, None)
            if tag is None:
                continue
            ranges = textbox.tag_ranges(tag)
            if len(ranges):
                first, last = ranges[0], ranges[1]
                for tag_name in textbox.tag_names(first):
                    textbox.tag_remove(tag_name, first, last)
                textbox.tag_add("standard", first, last)
            textbox.tag_delete(tag)
        if perf_hook.enabled:
            _timed("gui.clear_cmd", start)
            perf_hook.hook_count("gui.clear_cmd_tags", len(targets))

    def hits_button(self, x_root: int, y_root: int) -> bool:
        """
        判断给定的屏幕坐标是否落在文本框内且命中任一活跃命令按钮标签

        参数：
        x_root (int) -- 事件在屏幕坐标系中的横坐标
        y_root (int) -- 事件在屏幕坐标系中的纵坐标

        返回值类型：bool -- 命中活跃按钮时返回 True，否则返回 False
        """
        textbox = self._textbox
        x = x_root - textbox.winfo_rootx()
        y = y_root - textbox.winfo_rooty()
        if not (
            0 <= x < textbox.winfo_width() and 0 <= y < textbox.winfo_height()
        ):
            return False
        point_tags = set(textbox.tag_names(f"@{x},{y}"))
        return bool(point_tags & set(self.cmd_tag_map.values()))

    def _print_text(
        self, text: str, style: tuple[str, ...], tooltip: str
    ) -> None:
        textbox = self._textbox
        perf = perf_hook.enabled
        start_index = textbox.index("end-1c") if tooltip and text else None
        start = time.perf_counter() if perf else 0.0
        textbox.insert("end", text, style)
        if perf:
            _timed("gui.text_insert", start)
            start = time.perf_counter()
        if start_index is not None:
            end_index = textbox.index("end-1c")
            if textbox.compare(start_index, "<", end_index):
                tag_name = f"{TAG_PREFIX}{uuid.uuid4().hex}"
                textbox.tag_add(tag_name, start_index, end_index)
                self._bind_tooltip(tag_name, tooltip)
            if perf:
                _timed("gui.tooltip_tag", start)
                perf_hook.hook_count("gui.tooltip_tag_created")
        if not text and tooltip:
            self._tooltip.hide()

    def _bind_tooltip(self, tag_name: str, tooltip: str) -> None:
        textbox = self._textbox

        def enter(event: Event | None = None) -> None:
            coords = (event.x_root, event.y_root) if event is not None else None
            self._tooltip.schedule(tooltip, coords)

        def leave(event: Event | None = None) -> None:
            self._tooltip.hide()

        def motion(event: Event | None = None) -> None:
            if event is not None:
                self._tooltip.move((event.x_root, event.y_root))

        textbox.tag_bind(tag_name, "<Enter>", enter)
        textbox.tag_bind(tag_name, "<Leave>", leave)
        textbox.tag_bind(tag_name, "<Motion>", motion)

    def _new_command_tag(self, command_id: str) -> str:
        tag_name = str(uuid.uuid1())
        self._textbox.tag_configure(tag_name)
        if command_id in self.cmd_tag_map:
            self.clear_buttons((command_id,))
        self.cmd_tag_map[command_id] = tag_name
        return tag_name

    def _bind_command(
        self,
        tag_name: str,
        command_id: str,
        tooltip: str,
        hover: Callable[[bool], None] | None = None,
    ) -> None:
        textbox = self._textbox

        def press(event: Event | None = None) -> None:
            self._tooltip.hide()
            self._press(command_id)

        def enter(event: Event | None = None) -> None:
            if hover is not None:
                hover(True)
            if tooltip:
                coords = (
                    (event.x_root, event.y_root) if event is not None else None
                )
                self._tooltip.schedule(tooltip, coords)

        def leave(event: Event | None = None) -> None:
            if hover is not None:
                hover(False)
            self._tooltip.hide()

        def motion(event: Event | None = None) -> None:
            if tooltip and event is not None:
                self._tooltip.move((event.x_root, event.y_root))

        textbox.tag_bind(tag_name, "<1>", press)
        textbox.tag_bind(tag_name, "<Enter>", enter)
        textbox.tag_bind(tag_name, "<Leave>", leave)
        textbox.tag_bind(tag_name, "<Motion>", motion)

    def _print_button(self, op: ButtonOp) -> None:
        textbox = self._textbox
        tag_name = self._new_command_tag(op.command_id)
        normal_tags = _tags(op.normal_style)
        hover_tags = _tags(op.hover_style)

        def hover(inside: bool) -> None:
            first, last = textbox.tag_ranges(tag_name)[:2]
            removed, added = (
                (normal_tags, hover_tags)
                if inside
                else (hover_tags, normal_tags)
            )
            for tag in removed:
                textbox.tag_remove(tag, first, last)
            for tag in added:
                textbox.tag_add(tag, first, last)

        self._bind_command(tag_name, op.command_id, op.tooltip, hover)
        textbox.insert("end", op.label, (tag_name, *normal_tags))

    def _print_image_button(self, op: ImageButtonOp) -> None:
        if op.asset_id not in image_cache.image_data:
            return
        textbox = self._textbox
        tag_name = self._new_command_tag(op.command_id)
        self._bind_command(tag_name, op.command_id, op.tooltip)
        index = textbox.index("end -1c")
        textbox.image_create(index, image=image_cache.image_data[op.asset_id])
        textbox.tag_add(tag_name, index, f"{index} + 1 char")

    def _image(self, asset_id: str) -> None:
        self._textbox.image_create(
            "end", image=image_cache.image_data[asset_id]
        )

    def _style(self, op: StyleDefOp, tag: str) -> None:
        modifiers = [
            name
            for name, enabled in (
                ("bold", op.bold),
                ("underline", op.underline),
                ("italic", op.italic),
            )
            if enabled
        ]
        self._textbox.tag_configure(
            tag,
            foreground=op.fg,
            background=op.bg,
            font=(op.font, op.size, *modifiers),
        )

    def trim(self) -> None:
        """
        按当前视口模式与 `text_hight` 裁剪文本框旧行，并在实际删除后清理失效的悬停提示标签。
        `"follow"` 模式下总行数超过 `10 * text_hight` 时删至最新 `5 * text_hight + 2` 行。
        `"browsing"` 模式下总行数超过 `40 * text_hight` 时删至 `30 * text_hight + 2` 行。
        浏览模式总行数不超过 `80 * text_hight` 时保留首条可见行，超过后可越过首条可见行继续裁剪。
        两种模式下均保留未读标记 `unread` 所在行及其后内容。

        参数：无

        返回值类型：None
        """
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        textbox = self._textbox
        limit = normal_config.config_normal.text_hight
        lines = _line(textbox.index("end-1c"))
        browsing = self._window.view == "browsing"
        cap, target = limit * 10, limit * 5 + 2
        if browsing:
            cap, target = limit * 40, limit * 30 + 2
        last = 0
        if lines > cap:
            keep = _line(textbox.index(UNREAD))
            if PANEL_START in textbox.mark_names():
                keep = min(keep, _line(textbox.index(PANEL_START)))
            if browsing and lines <= limit * 80:
                keep = min(keep, _line(textbox.index("@0,0")))
            last = min(lines - target, keep - 1)
        if last > 0:
            if perf:
                perf_hook.hook_count("gui.line_trim_delete")
            textbox.delete("1.0", f"{last + 1}.0")
            self._tooltip.drop_stale_tags()
        if perf:
            _timed("gui.line_trim_scan", start)


def _line(index: str) -> int:
    return int(index.split(".")[0])


def _tags(style: tuple[str, ...]) -> tuple[str, ...]:
    if not style:
        return style
    return (style[0].replace(" ", ""), *style[1:])
