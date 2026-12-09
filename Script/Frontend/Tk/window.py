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
from typing import Any, Literal, Protocol
from unicodedata import east_asian_width

from Script.Frontend.Tk import fonts, screen
from Script.Protocol import FrontendBootstrap, FrontendInitConfig, InputBoxStyle

CURSOR_TEXT = "~$"
"""指令输入框左侧显示的命令提示符文本。"""
SCROLL_TAG = "PlayerScroll"
"""插在文本框默认类标签之后的绑定标签名，用于在滚轮滚动或中键拖动滚动后更新视口模式。"""
UNREAD = "unread"
"""文本框内标记未读叙事起点的 Tk 文本标记名称。"""
PANEL_START = "panel_start"
"""文本框内标记尾部活跃面板槽位起点的 Tk 文本标记名称。"""

type ViewMode = Literal["follow", "browsing"]


class WindowConfig(screen.ScreenConfig, Protocol):
    """创建主窗口与输入控件所需的最小配置协议。"""

    game_name: str
    verson: str
    textbox_width: int
    textbox_hight: int
    inputbox_width: int
    font: str


def _display_width(text: str) -> int:
    """按东亚字符宽度计算文本显示列数。"""
    return sum(2 if east_asian_width(c) in "FW" else 1 for c in text)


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


def _resolve_input_style(
    default_font: str, font_size: int, style: InputBoxStyle
) -> dict[str, Any]:
    """结合默认字体和钳制后的字号，解析指令输入框最终样式。"""
    size = font_size - 2 if style.font_size is None else style.font_size
    return {
        "foreground": style.foreground,
        "background": style.background,
        "selectbackground": style.selectbackground,
        "font": style.font or default_font,
        "font_size": size,
    }


def _fixed_label(
    holder: Text, text: str, label_font: font.Font, style: dict, column: int
) -> Label:
    width = -(-label_font.measure(text) // label_font.measure("0"))
    label = Label(
        holder,
        text="",
        width=width,
        foreground=style["foreground"],
        background=style["background"],
        font=label_font,
        bd=0,
        padx=4,
        pady=0,
    )
    label.grid(column=column, row=0, sticky=(N, S))
    return label


def create_root(
    normal: screen.ScreenConfig,
) -> tuple[Tk, FrontendInitConfig]:
    """启用 Windows DPI 感知，创建并隐藏 Tk 根窗口，加载本地字体并计算前端初始配置。"""
    _enable_dpi_awareness()
    root = Tk()
    root.withdraw()
    fonts.load_local_fonts(root)
    config = screen.init_config(
        normal,
        root.winfo_screenwidth(),
        root.winfo_screenheight(),
    )
    return root, config


class Window:
    """封装 Tk 根窗口、文本框、滚动条、指令输入框以及视口跟随与浏览状态的主窗口类。"""

    def __init__(
        self,
        normal: WindowConfig,
        bootstrap: FrontendBootstrap | None = None,
        *,
        root: Tk | None = None,
        config: FrontendInitConfig | None = None,
    ) -> None:
        """创建或复用已隐藏的 Tk 根窗口，设置缩放与最大化并按引导数据装配控件后显示。"""
        self._bootstrap = (
            FrontendBootstrap() if bootstrap is None else bootstrap
        )
        if root is None:
            root, computed = create_root(normal)
            config = computed if config is None else config
        elif config is None:
            config = screen.init_config(
                normal,
                root.winfo_screenwidth(),
                root.winfo_screenheight(),
            )
        self.root = root
        self.config: FrontendInitConfig = config
        self.root.tk.call(
            "tk",
            "scaling",
            screen.scaling(
                getattr(normal, "tk_dpi", 0), self.root.winfo_fpixels("1i")
            ),
        )
        self.root.title(f"{normal.game_name} {normal.verson} -α测")
        self.root.deiconify()
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            self.root.attributes("-zoomed", True)
        else:
            self.root.state("zoomed")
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
        order_style = _resolve_input_style(
            normal.font, self.config.font_size, self._bootstrap.input_style
        )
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

    def _textbox(self, frame: ttk.Frame, normal: WindowConfig) -> Text:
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
        for sequence in (
            "<<PasteSelection>>",
            "<ButtonRelease-2>",
            "<<Paste>>",
        ):
            textbox.bind(sequence, lambda _event: "break")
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
        self, frame: ttk.Frame, normal: WindowConfig, style: dict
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
            width=_display_width(CURSOR_TEXT),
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
        self._badge_text = self._bootstrap.scroll_bottom_label
        self._badge_fg = style["foreground"]
        self._badge_bg = style["background"]
        self.badge = _fixed_label(
            holder, self._badge_text, entry_font, style, 2
        )
        """位于输入行右侧、采用固定宽度并在浏览模式显示回底提示文本的回底标签。"""
        self._cue_text = self._bootstrap.continue_label
        self.cue = _fixed_label(holder, self._cue_text, entry_font, style, 3)
        """位于输入行最右侧、采用固定宽度显示翻页继续提示的标签控件。"""
        return inputbox

    def _return_focus(self, event: Event | None = None) -> None:
        self.inputbox.focus_set()

    def on_close(self, handler: Callable[[], None]) -> None:
        """为窗口管理器关闭事件 `WM_DELETE_WINDOW` 绑定无参关闭回调。"""
        self.root.protocol("WM_DELETE_WINDOW", handler)

    def focus_input(self) -> None:
        """尝试将输入焦点切至指令输入框，异常时静默返回。"""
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
        仅在 `"follow"` 模式下更新文本框视口位置，浏览模式下直接返回。
        更新时先滚至最底部，若文本框不可见或内部高度非正即停止。
        设置 `top` 时将未读标记 `unread` 向下偏移 `top` 像素后的位置对齐视口顶部。
        未设置 `top` 且文本以换行结尾时向上回滚末尾空行高度，使最后一行实际内容贴齐底部。

        参数：无

        返回值类型：None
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
        elif self.end() == "end-1c":
            text.yview_scroll(-self.pixels("end-1c", "end"), "pixels")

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

    def end(self) -> str:
        """
        返回用于像素统计的有效末尾索引，跳过文本框末尾换行后附带的空行。

        参数：无

        返回值类型：str -- 末尾字符为换行符时返回 `"end-1c"`，否则返回 `"end"`
        """
        return "end-1c" if self.textbox.get("end-2c") == "\n" else "end"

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
        切换视口模式，更新输入行右侧固定占位回底标签的文本、配色与光标。
        目标模式与当前相同时直接返回；切至 "follow" 后调用 on_follow 回调。

        参数：
        view (ViewMode) -- 目标视口模式，"follow" 或 "browsing"

        返回值类型：None
        """
        if view == self.view:
            return
        self.view = view
        browsing = view == "browsing"
        self.badge.configure(
            text=self._badge_text if browsing else "",
            foreground=self._badge_bg if browsing else self._badge_fg,
            background=self._badge_fg if browsing else self._badge_bg,
            cursor="hand2" if browsing else "",
        )
        if not browsing:
            self.on_follow()
