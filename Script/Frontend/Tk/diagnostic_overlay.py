"""Tk 文本框右下角带外诊断浮层模块，提供轻量、可关闭且不干扰主画布与输入门控的提示卡片。"""

from dataclasses import dataclass
from tkinter import Event, Frame, Label, TclError, Text, font

from Script.Protocol import DiagnosticLevel, DiagnosticNotice

DEFAULT_WRAPLENGTH = 360
"""视口宽度未知时诊断浮层正文采用的默认换行像素宽度。"""
MIN_WRAPLENGTH = 240
"""诊断浮层正文的最小换行像素宽度。"""
MAX_WRAPLENGTH = 460
"""诊断浮层正文的最大换行像素宽度。"""
EDGE_INSET = 12
"""诊断浮层相对文本框右下角的像素内边距。"""


@dataclass(frozen=True, slots=True)
class _Palette:
    surface: str
    border: str
    heading: str
    summary: str
    detail: str
    tag: str


@dataclass(frozen=True, slots=True)
class _Widgets:
    frame: Frame
    heading: Label
    close: Label
    summary: Label
    detail: Label


_PALETTES: dict[DiagnosticLevel, _Palette] = {
    "info": _Palette(
        "#182230", "#38bdf8", "#7dd3fc", "#f1f5f9", "#94a3b8", "提示"
    ),
    "warning": _Palette(
        "#261f12", "#f59e0b", "#fcd34d", "#fef3c7", "#cbd5e1", "警告"
    ),
    "error": _Palette(
        "#2a1618", "#f87171", "#fca5a5", "#fee2e2", "#cbd5e1", "异常"
    ),
}


def format_heading(notice: DiagnosticNotice) -> str:
    """按诊断级别、可选来源与重复次数格式化浮层标题文本。"""
    tag = _PALETTES[notice.level].tag
    source = notice.source.strip()
    parts = [f"{tag} · {source}" if source else tag]
    if notice.count > 1:
        parts.append(f"×{notice.count}")
    return f"[{' '.join(parts)}]"


def overlay_wraplength(viewport_width: int) -> int:
    """根据视口像素宽度计算诊断浮层正文换行宽度。"""
    if viewport_width <= 0:
        return DEFAULT_WRAPLENGTH
    return min(max(MIN_WRAPLENGTH, viewport_width // 3), MAX_WRAPLENGTH)


class DiagnosticOverlay:
    """管理附着在文本框右下角的轻量诊断浮层，按需延迟建控件，点击关闭不夺焦点也不推进门控。"""

    def __init__(self, textbox: Text, family: str, size: int) -> None:
        """绑定目标文本框并记录诊断文字字体参数，不立即创建任何 Tk 控件。"""
        self._textbox = textbox
        self._family = family
        self._size = size
        self._current: DiagnosticNotice | None = None
        self._visible = False
        self._ui: _Widgets | None = None
        self._widgets: set[object] = set()
        self._fonts: tuple[font.Font, ...] = ()

    @property
    def current(self) -> DiagnosticNotice | None:
        """只读属性，返回当前展示中的诊断通知，未展示或已关闭时返回 None。"""
        return self._current

    @property
    def visible(self) -> bool:
        """只读属性，返回诊断浮层当前是否处于可见状态。"""
        return self._visible

    def owns(self, widget: object) -> bool:
        """判断给定控件是否属于当前诊断浮层，供顶层点击路由过滤浮层内点击。"""
        return widget in self._widgets

    def show(self, notice: DiagnosticNotice) -> None:
        """就地展示或更新诊断浮层内容、配色与详情行，并将其置于文本框右下角顶层。"""
        if not self._textbox_alive():
            return
        ui = self._ensure_widgets()
        palette = _PALETTES[notice.level]
        wrap = overlay_wraplength(self._viewport_width())
        ui.frame.configure(
            background=palette.surface,
            highlightbackground=palette.border,
            highlightcolor=palette.border,
        )
        ui.heading.configure(
            text=format_heading(notice),
            background=palette.surface,
            foreground=palette.heading,
        )
        ui.close.configure(
            background=palette.surface, foreground=palette.heading
        )
        ui.summary.configure(
            text=notice.summary,
            background=palette.surface,
            foreground=palette.summary,
            wraplength=wrap,
        )
        detail = notice.detail.strip()
        if detail:
            ui.detail.configure(
                text=detail,
                background=palette.surface,
                foreground=palette.detail,
                wraplength=wrap,
            )
            ui.detail.grid(
                row=2, column=0, columnspan=2, sticky="w", pady=(2, 0)
            )
        else:
            ui.detail.configure(text="")
            ui.detail.grid_remove()
        ui.frame.place(
            relx=1.0, rely=1.0, anchor="se", x=-EDGE_INSET, y=-EDGE_INSET
        )
        ui.frame.lift()
        self._current = notice
        self._visible = True

    def dismiss(self) -> None:
        """隐藏当前诊断浮层并清空当前展示状态，保留已建控件以便后续新通知复用。"""
        self._current = None
        self._visible = False
        if self._ui is not None:
            try:
                self._ui.frame.place_forget()
            except TclError:
                pass

    def destroy(self) -> None:
        """销毁诊断浮层全部 Tk 控件并重置内部状态，用于前端统一关闭阶段。"""
        self._current = None
        self._visible = False
        if self._ui is not None:
            try:
                self._ui.frame.destroy()
            except TclError:
                pass
        self._ui = None
        self._widgets.clear()
        self._fonts = ()

    def _textbox_alive(self) -> bool:
        try:
            return bool(self._textbox.winfo_exists())
        except TclError:
            return False

    def _viewport_width(self) -> int:
        try:
            return int(self._textbox.winfo_width())
        except TclError:
            return 0

    def _ensure_widgets(self) -> _Widgets:
        if self._ui is not None:
            return self._ui
        head_font = font.Font(
            family=self._family, size=max(9, self._size - 2), weight="bold"
        )
        body_font = font.Font(family=self._family, size=max(9, self._size - 1))
        detail_font = font.Font(
            family=self._family, size=max(8, self._size - 2)
        )
        frame = Frame(
            self._textbox,
            bd=0,
            highlightthickness=1,
            padx=10,
            pady=8,
            takefocus=0,
        )
        frame.columnconfigure(0, weight=1)

        def text_label(text_font: font.Font) -> Label:
            return Label(
                frame,
                text="",
                anchor="w",
                justify="left",
                font=text_font,
                bd=0,
                takefocus=0,
            )

        heading = text_label(head_font)
        heading.grid(row=0, column=0, sticky="w")
        close = Label(
            frame,
            text="×",
            anchor="e",
            font=head_font,
            bd=0,
            padx=4,
            cursor="hand2",
            takefocus=0,
        )
        close.grid(row=0, column=1, sticky="ne", padx=(12, 0))
        summary = text_label(body_font)
        summary.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        detail = text_label(detail_font)

        def stop(_event: Event) -> str:
            return "break"

        def dismiss_click(_event: Event) -> str:
            self.dismiss()
            return "break"

        for widget in (frame, heading, summary, detail):
            widget.bind("<ButtonPress-1>", stop)
            widget.bind("<ButtonPress-3>", stop)
        close.bind("<ButtonPress-1>", dismiss_click)
        close.bind("<ButtonPress-3>", stop)

        self._ui = _Widgets(frame, heading, close, summary, detail)
        self._widgets = {frame, heading, close, summary, detail}
        self._fonts = (head_font, body_font, detail_font)
        return self._ui
