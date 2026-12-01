"""Tk 主窗口创建与控件装配模块，负责根窗口、字体与缩放、文本框、滚动条、输入框及视口模式管理。"""

import sys
from collections.abc import Callable
from tkinter import (
    VERTICAL,
    E,
    Entry,
    Event,
    Label,
    N,
    PhotoImage,
    S,
    StringVar,
    Text,
    Tk,
    W,
    font,
    ttk,
)
from typing import Literal

from Script.Config import game_config
from Script.Core import game_type, get_text, text_handle
from Script.Frontend.Tk import fonts, screen
from Script.Protocol import FrontendInitConfig

CURSOR_TEXT = "~$"
"""指令输入框左侧显示的命令提示符文本。"""
SCROLL_TAG = "PlayerScroll"
"""插在文本框默认类标签之后的绑定标签名，用于在滚轮滚动或中键拖动滚动后更新视口模式。"""
UNREAD = "unread"
"""文本框内标记未读叙事起点的 Tk 文本标记名称。"""

type ViewMode = Literal["follow", "browsing"]


def _enable_dpi_awareness() -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except AttributeError:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _order_font(normal: game_type.NormalConfig, font_size: int) -> dict:
    standard = game_config.config_font[0].__dict__
    order = game_config.config_font[1].__dict__
    style = {**standard, **order}
    if not order.get("font"):
        style["font"] = normal.font
    if "font_size" not in order:
        style["font_size"] = font_size - 2
    return style


class Window:
    """封装 Tk 根窗口、文本框、滚动条、指令输入框以及视口跟随与浏览状态的主窗口类。"""

    def __init__(self, normal: game_type.NormalConfig) -> None:
        """
        仅在 Windows（`sys.platform == "win32"`）下启用 DPI 感知，创建并最大化 Tk 根窗口，加载本地字体、
        计算初始配置与缩放并装配控件

        参数：
        normal (game_type.NormalConfig) -- 游戏基础配置对象

        返回值类型：None
        """
        _enable_dpi_awareness()
        self.root = Tk()
        fonts.load_local_fonts(self.root)
        self.config: FrontendInitConfig = screen.init_config(
            normal,
            self.root.winfo_screenwidth(),
            self.root.winfo_screenheight(),
        )
        self.root.tk.call(
            "tk",
            "scaling",
            screen.scaling(
                getattr(normal, "tk_dpi", 0), self.root.winfo_fpixels("1i")
            ),
        )
        self.root.title(f"{normal.game_name} {normal.verson} -α测")
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            self.root.attributes("-zoomed", True)
        else:
            self.root.state("zoomed")
        self.root.deiconify()
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        frame = ttk.Frame(self.root, borderwidth=2)
        frame.grid(column=0, row=0, sticky=(N, W, E, S))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.root.iconphoto(
            True, PhotoImage(file=fonts.resource_path("image/logo.png"))
        )
        self.textbox = self._textbox(frame, normal)
        order_style = _order_font(normal, self.config.font_size)
        self.order = StringVar()
        self.inputbox = self._inputbox(frame, normal, order_style)
        self.normal_font = font.Font(
            family=order_style["font"], size=self.config.font_size
        )
        self.view: ViewMode = "follow"
        """当前视口模式，"follow" 跟随最新输出，"browsing" 保持玩家手动滚动后的位置。"""
        self.on_follow: Callable[[], None] = lambda: None
        """视口模式切换至 "follow" 并隐藏回底标签后调用的无参回调，默认为空操作。"""
        self.top: int | None = None
        """固定在视口顶部的未读页偏移像素，为 None 时跟随模式将最后一行实际内容贴齐底部。"""
        self.root.bind("<Prior>", lambda event: self._page(-1))
        self.root.bind("<Next>", lambda event: self._page(1))

    def _textbox(
        self, frame: ttk.Frame, normal: game_type.NormalConfig
    ) -> Text:
        textbox = Text(
            frame,
            width=normal.textbox_width,
            height=normal.textbox_hight,
            highlightbackground=normal.background,
            bd=0,
            cursor="",
            insertwidth=0,
            selectbackground=normal.background,
            spacing1=1,
            spacing2=1,
            spacing3=1,
        )
        textbox.grid(column=0, row=0, sticky=(N, W, E, S))

        def drag(*args: str) -> None:
            textbox.yview(*args)
            self.player_scrolled()

        self.scrollbar = ttk.Scrollbar(frame, orient=VERTICAL, command=drag)
        """与输出文本框联动的纵向滚动条控件，操作滚动条后会同步更新视口模式。"""
        textbox.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.grid(column=1, row=0, sticky=(N, E, S), rowspan=2)
        textbox.configure(takefocus=0)
        textbox.bind("<FocusIn>", self._return_focus)
        tags = textbox.bindtags()
        textbox.bindtags((*tags[:2], SCROLL_TAG, *tags[2:]))
        for sequence in (
            "<MouseWheel>",
            "<Button-4>",
            "<Button-5>",
            "<B2-Motion>",
        ):
            textbox.bind_class(SCROLL_TAG, sequence, self.player_scrolled)
        return textbox

    def _inputbox(
        self, frame: ttk.Frame, normal: game_type.NormalConfig, style: dict
    ) -> Entry:
        holder = Text(
            frame,
            highlightbackground=normal.background,
            background=normal.background,
            bd=0,
        )
        holder.grid(column=0, row=1, sticky=(W, E, S))
        holder.columnconfigure(1, weight=1)
        cursor = Text(
            holder,
            width=text_handle.get_text_index(CURSOR_TEXT),
            height=1,
            highlightbackground=style["background"],
            background=style["background"],
            bd=0,
        )
        cursor.grid(column=0, row=0, sticky=(W, E, S))
        cursor.insert("end", CURSOR_TEXT)
        cursor.config(foreground=style["foreground"])
        entry_font = font.Font(family=style["font"], size=style["font_size"])
        inputbox = Entry(
            holder,
            borderwidth=0,
            insertborderwidth=0,
            selectborderwidth=0,
            highlightthickness=0,
            bg=style["background"],
            foreground=style["foreground"],
            selectbackground=style["selectbackground"],
            textvariable=self.order,
            font=entry_font,
            width=normal.inputbox_width,
        )
        inputbox.grid(column=1, row=0, sticky=(N, W, E, S))
        self.badge = Label(
            holder,
            text=get_text._("↓最新"),
            foreground=style["background"],
            background=style["foreground"],
            font=entry_font,
            bd=0,
            padx=4,
            pady=0,
            cursor="hand2",
        )
        """浏览模式时显示在输入行右侧、展示 get_text._("↓最新") 且在输入框列先收缩时保持请求宽度的回底标签。"""
        self._cue_text = get_text._("▼继续")
        self.cue = Label(
            holder,
            text="",
            width=-(
                -entry_font.measure(self._cue_text) // entry_font.measure("0")
            ),
            foreground=style["foreground"],
            background=style["background"],
            font=entry_font,
            bd=0,
            padx=4,
            pady=0,
        )
        """位于输入行最右侧、采用固定宽度显示翻页继续提示的标签控件。"""
        self.cue.grid(column=3, row=0, sticky=(N, S))
        return inputbox

    def _return_focus(self, event: Event | None = None) -> None:
        self.inputbox.focus_set()

    def on_close(self, handler: Callable[[], None]) -> None:
        """
        为窗口管理器关闭事件 `WM_DELETE_WINDOW` 绑定处理函数

        参数：
        handler (Callable[[], None]) -- 点击关闭按钮时调用的无参回调

        返回值类型：None
        """
        self.root.protocol("WM_DELETE_WINDOW", handler)

    def focus_input(self) -> None:
        """
        尝试将输入焦点切至指令输入框，异常时静默返回

        参数：无

        返回值类型：None
        """
        try:
            self.inputbox.focus_force()
        except Exception:
            return

    def set_background(self, color: str) -> None:
        """
        设置文本框的背景色、选中背景色与光标背景色

        参数：
        color (str) -- 目标颜色字符串

        返回值类型：None
        """
        self.textbox.config(insertbackground=color)
        self.textbox.configure(background=color, selectbackground=color)

    def follow(self) -> None:
        """
        将视口模式切回 "follow" 并立即将文本框滚至底部最新行

        参数：无

        返回值类型：None
        """
        self.set_view("follow")
        self.apply_viewport()

    def player_scrolled(self, event: Event | None = None) -> None:
        """
        在玩家滚动后更新视口模式。
        滚动到底部且未固定页偏移时调用 `follow` 将模式设为 `"follow"` 并重新应用跟随锚点。
        其余情况将视口模式设为 `"browsing"`。

        参数：
        event (Event | None) -- Tk 滚轮或拖动事件对象，滚动条或翻页键调用时为 None

        返回值类型：None
        """
        if self.textbox.yview()[1] >= 1.0 and self.top is None:
            self.follow()
        else:
            self.set_view("browsing")

    def apply_viewport(self) -> None:
        """
        在 `"follow"` 模式下刷新文本框视口，浏览模式直接返回。
        先滚至底部，文本框不可见或内部高度非正时停止；设置 `top` 时按 `unread` 偏移对齐顶部，
        未设置 `top` 时扣回末尾空白行高度，使最后一行可见内容贴齐底边。
        参数：无；返回值类型：None
        """
        if self.view != "follow":
            return
        text = self.textbox
        text.yview_moveto(1.0)
        if not text.winfo_viewable() or self.inner() <= 0:
            return
        if self.top is not None:
            text.yview_moveto(0)
            top = self.pixels("1.0", UNREAD) + self.top
            text.yview_scroll(top, "pixels")
        elif (last := self.end()) is not None:
            text.yview_scroll(-self.pixels(last, "end"), "pixels")

    def show_cue(self, shown: bool) -> None:
        """
        在输入行右侧的提示标签中显示或清空翻页继续提示文本。

        参数：
        shown (bool) -- 为 True 时显示翻页提示，为 False 时清空标签文本

        返回值类型：None
        """
        self.cue.configure(text=self._cue_text if shown else "")

    def inner(self) -> int:
        """
        计算文本框扣除上下边框、焦点高亮边与纵向内边距后的内部像素高度。

        参数：无

        返回值类型：int -- 文本框内部可见区域的垂直像素高度
        """
        text = self.textbox
        edges = ("borderwidth", "highlightthickness", "pady")
        return text.winfo_height() - 2 * sum(int(text.cget(k)) for k in edges)

    def end(self, start: str = "1.0") -> str | None:
        """
        返回 start 之后最后一行可见内容的行尾下一索引，忽略末尾空白行。
        末行有非空白文字时直接返回，否则仅在末尾空白段内反查文字与图片。
        参数：start (str) -- 起点索引或标记名，默认 "1.0"
        返回值类型：str | None -- 有效末尾索引，无可见内容时返回 None
        """
        text = self.textbox
        if text.compare(start, ">=", "end-1c"):
            return None
        head = text.index("end-2c linestart")
        tail = text.get(
            start if text.compare(head, "<", start) else head, "end-1c"
        )
        if tail.strip():
            return "end-1c" if tail.endswith("\n") else "end"
        found = text.search(
            r"\S", "end-1c", stopindex=start, backwards=True, regexp=True
        )
        for *_, image in text.dump(found or start, "end-1c", image=True)[-1:]:
            if not found or text.compare(image, ">", found):
                found = image
        return f"{found} lineend + 1c" if found else None

    def pixels(self, first: str, last: str) -> int:
        """
        调用 Tk `count -update -ypixels` 测量文本框内两个索引之间的垂直像素距离。

        参数：
        first (str) -- 起始文本索引或标记名
        last (str) -- 结束文本索引或标记名

        返回值类型：int -- 两处位置之间的垂直像素差值
        """
        text = self.textbox
        value = text.tk.call(text, "count", "-update", "-ypixels", first, last)
        return int(value[0] if isinstance(value, tuple) else value or 0)

    def _page(self, pages: int) -> None:
        self.textbox.yview_scroll(pages, "pages")
        self.player_scrolled()

    def set_view(self, view: ViewMode) -> None:
        """
        切换视口模式，并在输入行右侧显示或隐藏回底提示标签。
        目标模式与当前相同时直接返回。
        切换至 "follow" 且隐藏标签后会调用 on_follow 回调。

        参数：
        view (ViewMode) -- 目标视口模式，"follow" 或 "browsing"

        返回值类型：None
        """
        if view == self.view:
            return
        self.view = view
        if view == "browsing":
            self.badge.grid(column=2, row=0, sticky=(N, S))
        else:
            self.badge.grid_remove()
            self.on_follow()
