"""基于 Tk 文本框实现 `Surface` 协议的画布适配器模块，桥接分页器与主窗口及渲染器。"""

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from typing import Literal

from Script.Frontend.Tk import image_cache
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.spans import parse_index
from Script.Frontend.Tk.window import PANEL_START, UNREAD, Window
from Script.Protocol import (
    BarOp,
    ButtonOp,
    ClearTarget,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    NarrativeOp,
    RenderOp,
    TextOp,
)

_BODY_END = "unread_body"
_SPACER_START = "spacer_start"
_SPACER_END = "spacer_end"

type SlotState = Literal["idle", "panel", "spacer"]


class TextSurface:
    """在 Tk 文本框上实现分页画布接口，管理未读标记、像素测量、渲染、裁剪与重绘回调。"""

    def __init__(
        self,
        window: Window,
        renderer: Renderer,
        settled: Callable[[int], None],
    ) -> None:
        """
        初始化 Tk 画布适配器，并在文本框末尾设置向左附着的未读标记 `unread`。

        参数：
        window (Window) -- Tk 主窗口实例
        renderer (Renderer) -- 负责写入文本框的渲染器实例
        settled (Callable[[int], None]) -- 空闲重绘完成后以代次编号调用的回调

        返回值类型：None
        """
        self._window = window
        self._text = window.textbox
        self._renderer = renderer
        self._settled = settled
        self._shown: tuple[int | None, bool] | None = (None, False)
        self._has_visible = False
        self._body_dirty = False
        self._slot: SlotState = "idle"
        self._text.mark_set(UNREAD, "end-1c")
        self._text.mark_gravity(UNREAD, "left")

    def height(self) -> int | None:
        """
        返回文本框当前内部可见像素高度，控件不可见或高度非正时返回 `None`。

        参数：无

        返回值类型：int | None -- 可见内部像素高度，不可见或高度非正时返回 None
        """
        if not self._text.winfo_viewable():
            return None
        height = self._window.inner()
        return height if height > 0 else None

    def span(self) -> int:
        """
        计算未读标记到文本有效末尾之间的垂直像素跨度。
        若未读标记已在末尾或之后，则返回 0。

        参数：无

        返回值类型：int -- 未读内容的垂直像素高度
        """
        if self._text.compare(UNREAD, ">=", "end-1c"):
            return 0
        return self._window.pixels(UNREAD, self._window.end())

    def visible(self) -> bool:
        """
        判断未读标记到末尾之间是否存在非空白字符或嵌入式图片。

        参数：无

        返回值类型：bool -- 存在可见文本或图片时返回 True，否则返回 False
        """
        return self._has_visible and not self._text.compare(
            UNREAD, ">=", "end-1c"
        )

    def body(self) -> int:
        """
        计算未读标记到最后一行可见内容之间的垂直像素跨度，不计末尾空白行。
        最后一行含可见文本或图片时直接返回 `span()`，否则自末尾向上逐行跳过空白行。

        参数：无

        返回值类型：int -- 不含末尾空白行的未读内容像素高度
        """
        if not self._has_visible or self._text.compare(UNREAD, ">=", "end-1c"):
            return 0
        text = self._text
        last = _row(text.index("end-1c"))
        if self._body_dirty:
            row = self._last_visible_row(last)
            if row is None:
                self._has_visible = False
                self._body_dirty = False
                return 0
            text.mark_set(_BODY_END, f"{row}.0")
            text.mark_gravity(_BODY_END, "left")
            self._body_dirty = False
        else:
            row = _row(text.index(_BODY_END))
        return self._body_pixels(row, last)

    def _body_pixels(self, row: int, last: int) -> int:
        if row == last:
            return self.span()
        return self._window.pixels(UNREAD, f"{row + 1}.0")

    def _last_visible_row(self, last: int) -> int | None:
        text = self._text
        first = _row(text.index(UNREAD))
        for row in range(last, first - 1, -1):
            start = UNREAD if row == first else f"{row}.0"
            if text.get(start, f"{row}.end").strip() or text.dump(
                start, f"{row}.end", image=True
            ):
                return row
        return None

    def measure(
        self, ops: Sequence[TextOp | ImageOp | ImageBatchOp | BarOp]
    ) -> int:
        """
        临时关闭滚动条回调并将候选操作试绘到末尾，测量包含该行后的未读总像素高度后再删除试绘内容。

        参数：
        ops (Sequence[TextOp | ImageOp | ImageBatchOp | BarOp]) -- 待测量的单行文本、图片与比例条操作序列

        返回值类型：int -- 追加该行后的未读区域总像素高度
        """
        with self._sketch(ops):
            return self.span()

    def fit(self, ops: Sequence[NarrativeOp]) -> int:
        """
        临时关闭滚动条回调并将整块操作连同块内样式定义试绘到末尾，测量不计末尾空白行的未读高度后删除试绘内容。

        参数：
        ops (Sequence[NarrativeOp]) -- 待测量的节拍块叙事操作序列

        返回值类型：int -- 追加该块后不含末尾空白行的未读区域像素高度
        """
        with self._sketch(ops):
            if not _ops_visible(ops):
                return self.body()
            text = self._text
            if text.compare(UNREAD, ">=", "end-1c"):
                return 0
            last = _row(text.index("end-1c"))
            row = self._last_visible_row(last)
            if row is None:
                return 0
            return self._body_pixels(row, last)

    @contextmanager
    def _sketch(self, ops: Sequence[NarrativeOp]) -> Generator[None]:
        text = self._text
        scroll = text.cget("yscrollcommand")
        text.configure(yscrollcommand="")
        try:
            with self._renderer.sketch(ops):
                yield
        finally:
            text.configure(yscrollcommand=scroll)

    def draw(self, ops: Sequence[RenderOp]) -> None:
        """
        顺序渲染协议操作并清除视口展示缓存，使下一次 `show` 重新应用视口位置。

        参数：
        ops (Sequence[RenderOp]) -- 要绘制的协议渲染操作序列

        返回值类型：None
        """
        for op in ops:
            self._renderer.render(op)
        if _ops_visible(ops):
            self._has_visible = True
            self._body_dirty = True
        self._shown = None

    def draw_panel(self, ops: Sequence[RenderOp], *, replace: bool) -> None:
        """
        将面板操作批量写入文本框尾部的活跃面板槽位，同帧收起未收起的叙事隔断空白，replace 为真时先覆写已有活跃面板。

        参数：
        ops (Sequence[RenderOp]) -- 要绘制的面板协议渲染操作序列
        replace (bool) -- 为真时先清除当前活跃面板再绘制，为假时追加到槽位末尾

        返回值类型：None
        """
        if self._slot == "spacer":
            self._collapse_spacer()
        if replace and self._slot == "panel":
            self._renderer.clear_range(PANEL_START, "end-1c")
            self._slot = "idle"
        if self._slot == "idle":
            self._text.mark_set(PANEL_START, "end-1c")
            self._text.mark_gravity(PANEL_START, "left")
            self._slot = "panel"
        self._renderer.render_batch(ops)
        self._shown = None

    def dismiss_panel(self) -> None:
        """
        清除文本框尾部的活跃面板槽位及其按钮绑定，前方有历史时插入视口等高空白隔断，并将未读标记重置至末尾。

        参数：无

        返回值类型：None
        """
        if self._slot != "panel":
            return
        self._renderer.clear_range(PANEL_START, "end-1c")
        self._text.mark_unset(PANEL_START)
        self._slot = "idle"
        self._open_spacer()
        self._text.mark_set(UNREAD, "end-1c")
        self._has_visible = False
        self._body_dirty = False
        self._shown = None

    def _open_spacer(self) -> None:
        text = self._text
        end_idx = text.index("end-1c")
        if end_idx == "1.0":
            return
        if parse_index(end_idx)[1] > 0:
            text.insert("end", "\n", ("standard",))
        text.mark_set(_SPACER_START, "end-1c")
        text.mark_gravity(_SPACER_START, "left")
        text.insert("end", "\n", ("standard",))
        height = self.height()
        if height is not None:
            line_px = self._window.pixels(_SPACER_START, "end-1c")
            if line_px > 0:
                extra = -(-height // line_px) - 1
                if extra > 0:
                    text.insert("end", "\n" * extra, ("standard",))
        text.mark_set(_SPACER_END, "end-1c")
        text.mark_gravity(_SPACER_END, "left")
        self._slot = "spacer"

    def _collapse_spacer(self) -> None:
        text = self._text
        start_line, _ = parse_index(text.index(_SPACER_START))
        end_line, _ = parse_index(text.index(_SPACER_END))
        has_history = start_line > 1
        has_narrative = text.compare(_SPACER_END, "<", "end-1c")
        keep = 1 if has_history and has_narrative else 0
        delete_start = start_line + keep
        if delete_start < end_line:
            self._renderer.clear_range(f"{delete_start}.0", f"{end_line}.0")
        text.mark_unset(_SPACER_START)
        text.mark_unset(_SPACER_END)
        self._slot = "idle"

    def clear(self, target: ClearTarget) -> None:
        """
        按清除目标清空屏幕、命令按钮或输入框。
        清屏时会清空展示缓存、关闭活跃面板或隔断空白、将未读标记重置到 `"1.0"` 并将视口切回 `"follow"`。

        参数：
        target (ClearTarget) -- 清除目标，可为 "screen"、"buttons" 或 "input"

        返回值类型：None
        """
        match target:
            case "screen":
                self._shown = None
                self._has_visible = False
                self._body_dirty = False
                if self._slot == "panel":
                    self._text.mark_unset(PANEL_START)
                elif self._slot == "spacer":
                    self._text.mark_unset(_SPACER_START)
                    self._text.mark_unset(_SPACER_END)
                self._slot = "idle"
                self._renderer.clear_screen()
                self._text.mark_set(UNREAD, "1.0")
                self._window.set_view("follow")
            case "buttons":
                self._renderer.clear_buttons(None)
            case "input":
                self._window.order.set("")

    def confirm(self) -> None:
        """
        将未读标记 `unread` 移动到当前文本末尾 `"end-1c"`。

        参数：无

        返回值类型：None
        """
        self._text.mark_set(UNREAD, "end-1c")
        self._has_visible = False
        self._body_dirty = False

    def trim(self) -> None:
        """
        调用渲染器按当前视口模式裁剪超出上限的旧行。

        参数：无

        返回值类型：None
        """
        self._renderer.trim()

    def show(self, top: int | None, cue: bool) -> None:
        """
        在页偏移或翻页提示开关发生变化时更新窗口锚点、翻页提示并重新应用视口位置。
        参数与上次展示状态一致时直接返回。

        参数：
        top (int | None) -- 固定在视口顶部的未读页偏移像素，为 None 时跟随模式贴齐最后一行实际内容
        cue (bool) -- 是否在输入行右侧显示翻页继续提示

        返回值类型：None
        """
        if self._shown == (top, cue):
            return
        self._shown = (top, cue)
        self._window.top = top
        self._window.show_cue(cue)
        self._window.apply_viewport()

    def settle(self, gen: int) -> None:
        """
        通过根窗口 `after_idle` 安排在界面空闲重绘完成后以代次编号触发回调。

        参数：
        gen (int) -- 本次等待重绘的代次编号

        返回值类型：None
        """
        self._window.root.after_idle(self._settled, gen)


def _ops_visible(ops: Sequence[RenderOp]) -> bool:
    for op in ops:
        match op:
            case TextOp(text=text) if text.strip():
                return True
            case ButtonOp(label=label) if label.strip():
                return True
            case ImageOp(asset_id=asset_id) if (
                asset_id in image_cache.image_data
            ):
                return True
            case ImageBatchOp(asset_ids=asset_ids) if any(
                asset_id in image_cache.image_data for asset_id in asset_ids
            ):
                return True
            case BarOp(width=width) if width > 0:
                return True
            case ImageButtonOp(asset_id=asset_id) if (
                asset_id in image_cache.image_data
            ):
                return True
    return False


def _row(index: str) -> int:
    return int(index.split(".")[0])
