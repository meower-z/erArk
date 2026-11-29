"""基于 Tk `Text` 控件实现的分页显示表面模块，负责文本提交、像素高度测量与视口对齐。"""

from collections.abc import Callable

from Script.Frontend.Tk.paging import Ops, ViewMode
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import Window
from Script.Protocol import Clear

PAGE_MARK = "page_top"
"""在 Tk 文本框中标记当前未读页起点的左侧重力标记名。"""


class TextSurface:
    """实现 `Surface` 协议的 Tk 文本框表面适配器，衔接 `Window`、`Renderer` 与 `Tooltip`。"""

    def __init__(
        self,
        window: Window,
        renderer: Renderer,
        tooltip: Tooltip,
        armed: Callable[[bool], None],
    ) -> None:
        """
        绑定主窗口、渲染器、悬停提示与请求就绪回调，并在文本框末尾初始化左侧重力页首标记。

        参数：
        window (Window) -- Tk 主窗口对象
        renderer (Renderer) -- 负责写入文本框的渲染器实例
        tooltip (Tooltip) -- 悬停提示浮窗管理器
        armed (Callable[[bool], None]) -- 后端请求进入就绪状态时调用的回调

        返回值类型：None
        """
        self._window = window
        self._text = window.textbox
        self._renderer = renderer
        self._tooltip = tooltip
        self._armed = armed
        self._text.mark_set(PAGE_MARK, "end-1c")
        self._text.mark_gravity(PAGE_MARK, "left")

    def commit(self, ops: Ops) -> None:
        """
        按序将一组协议渲染操作交由渲染器写入文本框。

        参数：
        ops (Ops) -- 待提交的协议渲染操作元组

        返回值类型：None
        """
        for op in ops:
            self._renderer.render(op)

    def clear(self, event: Clear) -> None:
        """
        按清理目标清屏并重置页首标记至 `"1.0"`、清除全部按钮或清空输入框。

        参数：
        event (Clear) -- 协议清理事件

        返回值类型：None
        """
        match event.target:
            case "screen":
                self._renderer.clear_screen()
                self._text.mark_set(PAGE_MARK, "1.0")
            case "buttons":
                self._renderer.clear_buttons(None)
            case _:
                self._window.order.set("")

    def measure(self, ops: Ops) -> int:
        """
        在文本框末尾临时绘制待测操作并读取未读页像素高度，随后删除临时内容并恢复测量标记。

        参数：
        ops (Ops) -- 待试算的单行渲染操作元组

        返回值类型：int -- 包含待测操作时的未读页像素高度
        """
        start = self._text.index("end-1c")
        self._window.measuring = True
        try:
            self._renderer.sketch(ops)
            return self.page_px()
        finally:
            self._text.delete(start, "end-1c")
            self._window.measuring = False

    def page_px(self) -> int:
        """
        调用 Tk `count -update -ypixels` 测量从 `PAGE_MARK` 到文本末尾的像素高度。

        参数：无

        返回值类型：int -- 当前未读页的像素高度
        """
        return self._pixels(PAGE_MARK)

    def unread(self) -> bool:
        """
        通过比较 `PAGE_MARK` 与 `"end-1c"` 判断是否存在尚未确认的未读内容。

        参数：无

        返回值类型：bool -- `PAGE_MARK` 位于 `"end-1c"` 之前时返回 True，否则返回 False
        """
        return self._text.compare(PAGE_MARK, "<", "end-1c")

    def advance(self, height: int) -> bool:
        """
        将 `PAGE_MARK` 对齐至视口顶部后，按给定高度将 `PAGE_MARK` 移至首个未完整显示的显示行行首。
        若当前页首所在显示行本身超过该高度，则至少向后推进一个显示行。
        目标位置若超过 `"end-1c"`，则设为 `"end-1c"`。

        参数：
        height (int) -- 当前阅读区可用像素高度

        返回值类型：bool -- 成功推进 `PAGE_MARK` 时返回 True，已无法推进时返回 False
        """
        text = self._text
        start = text.index(PAGE_MARK)
        text.yview(PAGE_MARK)
        top = text.dlineinfo(PAGE_MARK)
        edge = (top[1] if top else 0) + height
        line = text.index(f"@0,{edge - 1} display linestart")
        after = text.index(f"{line} +1 display lines display linestart")
        if self._pixels(start, after) <= height:
            line = after
        if text.compare(line, "<=", start):
            line = text.index(f"{start} +1 display lines display linestart")
        if text.compare(line, ">", "end-1c"):
            line = text.index("end-1c")
        if text.compare(line, "<=", start):
            return False
        text.mark_set(PAGE_MARK, line)
        return True

    def confirm(self) -> bool:
        """
        在存在未读内容时将 `PAGE_MARK` 移至 `"end-1c"`，返回是否发生了移动。

        参数：无

        返回值类型：bool -- 成功推进页首标记时返回 True，本就无未读内容时返回 False
        """
        if not self.unread():
            return False
        self._text.mark_set(PAGE_MARK, "end-1c")
        return True

    def armed(self, focus: bool) -> None:
        """
        将请求就绪通知与聚焦标志转发给前端注册的回调函数。

        参数：
        focus (bool) -- 为 True 时需要把焦点切至输入框

        返回值类型：None
        """
        self._armed(focus)

    def show(self, view: ViewMode, top: bool, cue: bool, align: bool) -> None:
        """
        同步窗口视口模式与继续提示，在跟随且需对齐时定位至页首或刷新行高后滚至末尾。

        参数：
        view (ViewMode) -- 目标视口模式，"follow" 或 "browsing"
        top (bool) -- 为 True 时将 `PAGE_MARK` 对齐至视口顶部，否则滚至文本末尾
        cue (bool) -- 是否显示继续阅读提示
        align (bool) -- 在跟随模式下是否执行视口对齐

        返回值类型：None
        """
        self._window.set_view(view)
        self._window.show_cue(cue)
        if view != "follow" or not align:
            return
        if top:
            self._text.yview(PAGE_MARK)
        else:
            self._pixels("1.0")
            self._text.yview_moveto(1.0)

    def _pixels(self, first: str, last: str = "end") -> int:
        text = self._text
        value = text.tk.call(
            str(text), "count", "-update", "-ypixels", first, last
        )
        return int(value[0] if isinstance(value, tuple) else value or 0)

    def close(self) -> None:
        """
        隐藏悬停提示浮窗并销毁 Tk 根窗口。

        参数：无

        返回值类型：None
        """
        self._tooltip.hide()
        self._window.root.destroy()
