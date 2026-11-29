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

from Script.Config import game_config
from Script.Core import game_type, get_text, text_handle
from Script.Frontend.Tk import fonts, screen
from Script.Frontend.Tk.paging import ViewMode
from Script.Protocol import FrontendInitConfig

CURSOR_TEXT = "~$"
"""指令输入框左侧显示的命令提示符文本。"""
SCROLL_TAG = "PlayerScroll"
"""插在文本框默认类标签之后的绑定标签名，用于在滚轮滚动或中键拖动滚动后更新视口模式。"""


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
        self.on_scroll: Callable[[bool], None] = lambda at_bottom: None
        """玩家滚动结束后接收文本框是否触底布尔值的回调函数，默认为空操作。"""
        self.measuring = False
        """当前是否处于临时排版测量中，为 True 时忽略文本框发往滚动条的进度更新。"""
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
        textbox.configure(yscrollcommand=self._scrolled)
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
        self.cue = Label(
            holder,
            text=get_text._("▼继续"),
            foreground=style["foreground"],
            background=style["background"],
            font=entry_font,
            bd=0,
            padx=4,
            pady=0,
        )
        """位于输入行第 3 列、固定保留本地化文案所需最小宽度的继续阅读提示标签。"""
        self.cue_text = str(self.cue.cget("text"))
        """初始化时缓存的本地化继续阅读提示文案（`get_text._("▼继续")`）。"""
        self.cue.grid(column=3, row=0, sticky=(N, S))
        holder.columnconfigure(3, minsize=self.cue.winfo_reqwidth())
        self.cue.configure(text="")
        return inputbox

    def _scrolled(self, first: float, last: float) -> None:
        if not self.measuring:
            self.scrollbar.set(first, last)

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

    def player_scrolled(self, event: Event | None = None) -> None:
        """
        读取文本框底部比例是否达到 1.0，并将结果交由 `on_scroll` 回调处理。

        参数：
        event (Event | None) -- Tk 滚轮事件对象，滚动条或翻页键调用时为 None

        返回值类型：None
        """
        self.on_scroll(self.textbox.yview()[1] >= 1.0)

    def show_cue(self, shown: bool) -> None:
        """
        按给定开关显示或清空输入行右侧的继续阅读提示文案，文案未变时跳过重配。

        参数：
        shown (bool) -- 为 True 时显示 `cue_text`，为 False 时清空标签文本

        返回值类型：None
        """
        text = self.cue_text if shown else ""
        if self.cue.cget("text") != text:
            self.cue.configure(text=text)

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
