"""`Surface` 协议的 Tk 文本框实现模块，封装未读标记、像素量测、草稿试绘、视口滚动与绘制就绪调度。"""

from collections.abc import Callable, Collection, Sequence

from Script.Frontend.Tk.page_model import Narrative, Shown, View
from Script.Frontend.Tk.render import UNREAD, Renderer
from Script.Frontend.Tk.window import Window
from Script.Protocol import ClearTarget, RenderOp


class TextSurface:
    """基于 Tk `Text` 控件实现 `Surface` 协议的画布适配器，供 `Pager` 查询高度、渲染内容并更新窗口呈现。"""

    def __init__(
        self,
        window: Window,
        renderer: Renderer,
        settled: Callable[[int], None],
    ) -> None:
        """
        关联主窗口、渲染器与就绪回调，并在文本框末尾初始化左侧附着的未读标记

        参数：
        window (Window) -- Tk 主窗口实例
        renderer (Renderer) -- 负责写入文本框内容的渲染器
        settled (Callable[[int], None]) -- 绘制完成后以代次编号调用的回调函数

        返回值类型：None
        """
        self._window = window
        self._text = window.textbox
        self._renderer = renderer
        self._settled = settled
        self._text.mark_set(UNREAD, "end-1c")
        self._text.mark_gravity(UNREAD, "left")

    def height(self) -> int | None:
        """
        返回文本框当前可用于显示内容的内区像素高度，未映射或非正数时返回 None

        参数：无

        返回值类型：int | None -- 扣除边框、高亮框与纵向内边距后的像素高度，不可用时为 None
        """
        if not self._text.winfo_ismapped():
            return None
        height = self._inner()
        return height if height > 0 else None

    def span(self) -> int:
        """
        计算未读标记到末行实际内容末尾之间的像素高度，排除尾换行后的空显示行

        参数：无

        返回值类型：int -- 未读区域的纵向像素高度，无未读内容时为 0
        """
        if self._text.compare(UNREAD, ">=", "end-1c"):
            return 0
        return self._pixels(UNREAD, self._end())

    def measure(self, items: Sequence[Shown]) -> int:
        """
        以草稿模式临时试绘给定展示项序列以量测追加后的未读像素高度，随后删除试绘内容

        参数：
        items (Sequence[Shown]) -- 待预量测的剧情单元或按钮操作序列

        返回值类型：int -- 假设追加绘出这些项目后的未读区域像素高度
        """
        text = self._text
        start = text.index("end-1c")
        try:
            for item in items:
                ops = item.ops if isinstance(item, Narrative) else (item,)
                self._renderer.sketch(ops)
            return self.span()
        finally:
            text.delete(start, "end-1c")

    def render(self, ops: Sequence[RenderOp]) -> None:
        """
        依次调用渲染器执行给定序列中的全部协议渲染操作

        参数：
        ops (Sequence[RenderOp]) -- 待执行的协议渲染操作序列

        返回值类型：None
        """
        for op in ops:
            self._renderer.render(op)

    def clear(self, target: ClearTarget) -> None:
        """
        按清屏目标清除文本框内容、按钮绑定或输入框文本，清屏时将未读标记重置到起点

        参数：
        target (ClearTarget) -- 清除目标，可为 "screen"、"buttons" 或 "input"

        返回值类型：None
        """
        match target:
            case "screen":
                self._renderer.clear_screen()
                self._text.mark_set(UNREAD, "1.0")
            case "buttons":
                self._renderer.clear_buttons(None)
            case "input":
                self._window.order.set("")

    def confirm(self) -> None:
        """
        将未读标记移动到文本框当前末尾，把现有内容记为已读

        参数：无

        返回值类型：None
        """
        self._text.mark_set(UNREAD, "end-1c")

    def unread(self) -> bool:
        """
        判断未读标记之后是否包含非空白文本或嵌入图片

        参数：无

        返回值类型：bool -- 存在可见未读文本或图片时返回 True，否则返回 False
        """
        text = self._text
        if text.get(UNREAD, "end-1c").strip():
            return True
        return bool(text.dump(UNREAD, "end-1c", image=True))

    def buttons(self) -> Collection[str]:
        """
        返回渲染器当前在文本框中已绘出的可点击按钮命令标识集合

        参数：无

        返回值类型：Collection[str] -- 当前活跃按钮的命令标识键视图
        """
        return self._renderer.cmd_tag_map.keys()

    def show(self, view: View, top: int | None, cue: bool) -> None:
        """
        同步窗口视口模式与续页提示显示，并在跟随模式下将文本框滚动到目标像素位置

        参数：
        view (View) -- 目标视口模式，"follow" 或 "browsing"
        top (int | None) -- 相对未读标记的顶部像素偏移，为 None 时将末行底部对齐视口底部
        cue (bool) -- 是否在输入行右侧显示续页提示文本

        返回值类型：None
        """
        self._window.set_view(view)
        self._window.show_cue(cue)
        if view != "follow":
            return
        if top is None:
            top = self._pixels("1.0", self._end()) - self._inner()
        else:
            top += self._pixels("1.0", UNREAD)
        self._text.yview_moveto(0)
        self._text.yview_scroll(max(0, top), "pixels")

    def settle(self, gen: int) -> None:
        """
        经由 `after_idle` 接 `after(0)` 排程就绪回调，待本次绘制与已入队事件处理完毕后通知分页器

        参数：
        gen (int) -- 本次等待对应的代次编号

        返回值类型：None
        """
        root = self._window.root
        root.after_idle(lambda: root.after(0, lambda: self._settled(gen)))

    def trim(self) -> None:
        """
        调用渲染器按当前视口模式与未读保护边界裁剪文本框旧行

        参数：无

        返回值类型：None
        """
        self._renderer.trim()

    def focus(self) -> None:
        """
        将输入焦点切换到主窗口的指令输入框

        参数：无

        返回值类型：None
        """
        self._window.focus_input()

    def _end(self) -> str:
        return "end-1c" if self._text.get("end-2c") == "\n" else "end"

    def _inner(self) -> int:
        text = self._text
        edges = ("borderwidth", "highlightthickness", "pady")
        return text.winfo_height() - 2 * sum(int(text.cget(k)) for k in edges)

    def _pixels(self, first: str, last: str) -> int:
        text = self._text
        value = text.tk.call(text, "count", "-update", "-ypixels", first, last)
        return int(value[0] if isinstance(value, tuple) else value or 0)
