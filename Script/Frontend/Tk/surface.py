"""基于 Tk 文本框实现 `Surface` 协议的画布适配器模块，桥接分页器与主窗口及渲染器。"""

from collections.abc import Callable, Sequence

from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.window import UNREAD, Window
from Script.Protocol import (
    ClearTarget,
    NarrativeKind,
    NarrativeOp,
    RenderOp,
)

MILESTONE = "__tk_pager_milestone__"
"""用于高亮 milestone 语义块范围的内部 Tk 文本标签名，避免与协议样式名冲突。"""
MILESTONE_BACKGROUND = "#3a2c08"
"""milestone 语义块背景色，仅调整底色不影响行高。"""
_START = "drawn"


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
        计算未读标记到最后一行可见内容末尾之间的垂直像素跨度，不计末尾空白行。
        未读范围内没有非空白文字或图片时返回 0。

        参数：无

        返回值类型：int -- 未读内容的垂直像素高度
        """
        last = self._window.end(UNREAD)
        return 0 if last is None else self._window.pixels(UNREAD, last)

    def visible(self) -> bool:
        """
        判断未读标记到末尾之间是否存在非空白字符或嵌入式图片。

        参数：无

        返回值类型：bool -- 存在可见文本或图片时返回 True，否则返回 False
        """
        return self._window.end(UNREAD) is not None

    def measure(self, ops: Sequence[NarrativeOp]) -> int:
        """
        临时关闭滚动条回调并试绘候选叙事操作，测量未读总像素高度后删除试绘内容与临时样式标签。

        参数：
        ops (Sequence[NarrativeOp]) -- 待测量的叙事渲染操作序列

        返回值类型：int -- 追加该单元后的未读区域总像素高度
        """
        text = self._text
        start = text.index("end-1c")
        scroll = text.cget("yscrollcommand")
        text.configure(yscrollcommand="")
        temp: tuple[str, ...] = ()
        try:
            temp = self._renderer.sketch(ops)
            return self.span()
        finally:
            text.delete(start, "end-1c")
            if temp:
                text.tag_delete(*temp)
            text.configure(yscrollcommand=scroll)

    def draw(
        self, ops: Sequence[RenderOp], kind: NarrativeKind | None = None
    ) -> None:
        """
        按顺序渲染协议操作并清除视口展示缓存，使下一次 `show` 重新定位视口。
        kind 为 "milestone" 时为本次绘制范围添加置顶高亮背景标签。

        参数：
        ops (Sequence[RenderOp]) -- 待绘制的协议渲染操作序列
        kind (NarrativeKind | None) -- 语义块种类，面板与未分块叙事为 None

        返回值类型：None
        """
        text = self._text
        marked = kind == "milestone"
        if marked:
            text.mark_set(_START, "end-1c")
            text.mark_gravity(_START, "left")
        for op in ops:
            self._renderer.render(op)
        if marked:
            text.tag_configure(MILESTONE, background=MILESTONE_BACKGROUND)
            text.tag_add(MILESTONE, _START, "end-1c")
            text.tag_raise(MILESTONE)
        self._shown = None

    def clear(self, target: ClearTarget) -> None:
        """
        按清除目标清空屏幕、命令按钮或输入框。
        清屏时会清空展示缓存、将未读标记重置到 `"1.0"` 并将视口切回 `"follow"`。

        参数：
        target (ClearTarget) -- 清除目标，可为 "screen"、"buttons" 或 "input"

        返回值类型：None
        """
        match target:
            case "screen":
                self._shown = None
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
