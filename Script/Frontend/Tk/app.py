"""Tk 前端主控模块，连接 `SessionPort` 消费后端渲染与控制事件并将键鼠操作回传为协议应答。"""

import time
from tkinter import Event
from typing import Literal

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache, warmup
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import Window
from Script.Protocol import (
    AttentionProjection,
    Cancel,
    Choose,
    FrontendInitConfig,
    InputText,
    SessionPort,
)

DRAIN_BATCH = 256
"""事件泵每次调用 `port.drain` 最多拉取的后端事件条数。"""


class TkFrontend:
    """Tk 前端应用控制器，负责组装主窗口、渲染器、悬停提示、输入历史与分页器，并驱动会话端口事件循环。"""

    def __init__(self, port: SessionPort, auth_token: str) -> None:
        """
        创建主窗口、提示浮窗、渲染器、输入历史与分页器，设置图片字体缩放并附着到会话端口

        参数：
        port (SessionPort) -- 前端侧会话端口
        auth_token (str) -- 附着端口所用的鉴权令牌

        返回值类型：None
        """
        normal = normal_config.config_normal
        self.window = Window(normal)
        """当前前端持有的 Tk 主窗口实例。"""
        self.init_config: FrontendInitConfig = self.window.config
        """主窗口按实际屏幕分辨率算出的前端初始配置。"""
        self._tooltip = Tooltip(
            self.window.textbox, normal.font, self.init_config.font_size
        )
        self.renderer = Renderer(self.window, self._tooltip, self._press)
        """负责将协议渲染操作写入文本框的渲染器实例。"""
        self.window.on_follow = self.renderer.trim
        self.history = InputHistory()
        """前端输入框使用的本地输入历史管理器。"""
        image_cache.set_font_scaling(self.window.normal_font.measure("A") / 11)
        self._port = port
        self._attachment = port.attach(auth_token)
        self._epoch = self._attachment.controller_epoch
        surface = TextSurface(self.window, self.renderer, self._settled)
        self.pager = Pager(surface, port, self._epoch)
        """统一管理自动分页、输入就绪、跳过开关、视口模式与注意力投影的顺序状态机实例。"""
        self.window.on_scroll = self.pager.scroll
        self._down = False
        self.window.on_close(self.close)

    def run(self) -> None:
        """
        执行常用字符预热并绑定键鼠事件，将附着快照交由分页器回放，随后启动事件泵与 Tk 主循环

        参数：无

        返回值类型：None
        """
        warmup.warm_up(
            self.window,
            normal_config.config_normal.font,
            self.init_config.font_size,
        )
        root = self.window.root
        root.bind("<ButtonPress-1>", self._left_click)
        root.bind("<ButtonPress-3>", self._right_click)
        root.bind("<Return>", self._enter)
        root.bind("<KP_Enter>", self._enter)
        root.bind("<Up>", self._older)
        root.bind("<Down>", self._newer)
        self.pager.attach(self._attachment)
        root.after(1, self._pump)
        root.mainloop()

    @property
    def attention(self) -> AttentionProjection:
        """
        只读属性，返回分页器当前发布的注意力投影，供外部驱动与测试安全读取

        参数：无

        返回值类型：AttentionProjection -- 当前不可变注意力投影实例
        """
        return self.pager.attention

    @property
    def _closed(self) -> bool:
        return self.pager.phase == "closed"

    def close(self) -> None:
        """
        在前端尚未关闭时关闭分页器并向会话端口提交取消应答。
        随后同步执行一次关闭清理，隐藏提示浮窗并销毁主窗口。

        参数：无

        返回值类型：None
        """
        if not self._closed:
            self.pager.close()
            self._port.submit(Cancel(self._epoch, "window closed"))
        self._shutdown()

    def submit_input(
        self, origin: Literal["keyboard", "button"] = "keyboard"
    ) -> None:
        """
        当存在就绪的后端请求时将输入框当前文本交给分页器应答，仅在应答被接收时记录历史并清空输入框

        参数：
        origin (Literal["keyboard", "button"]) -- 提交来源，默认为 "keyboard"，按钮触发时为 "button"

        返回值类型：None
        """
        if self.pager.request is not None:
            self._submit(self.window.order.get(), origin)

    def _press(self, command_id: str) -> None:
        if self.pager.request is not None:
            self._submit(command_id, "button")

    def _submit(self, text: str, origin: Literal["keyboard", "button"]) -> None:
        if self.pager.answer(text, origin):
            self.history.remember(text)
            self.window.order.set("")
        self._shut_if_closed()

    def _shut_if_closed(self) -> None:
        if self._closed:
            self._shutdown()

    def _shutdown(self) -> None:
        if self._down:
            return
        self._down = True
        self._tooltip.hide()
        self.window.root.destroy()

    def _pump(self) -> None:
        if not self._closed:
            self._drain()
        if self._closed:
            self._shutdown()
        else:
            self.window.root.after(1, self._pump)

    def _drain(self) -> None:
        port, epoch = self._port, self._epoch
        if port.pending_exit(epoch) is not None:
            port.detach(epoch)
            self.pager.close()
        elif not port.controls(epoch):
            self.pager.close()
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        count = 0
        while not self._closed:
            room = min(DRAIN_BATCH, self.pager.room())
            events = port.drain(epoch, room) if room > 0 else []
            if not events:
                break
            count += len(events)
            self.pager.receive(events)
        if perf and count:
            perf_hook.hook_time("gui.drain_batch", time.perf_counter() - start)
            perf_hook.hook_count("gui.msg_total", count)

    def _settled(self, gen: int) -> None:
        self.pager.settled(gen)
        if self.pager.request is None or not perf_hook.enabled:
            return
        now = time.perf_counter()
        extra = {}
        enqueued = perf_hook.get_mark("flow.enqueue_done")
        if enqueued:
            extra["enqueue_to_interactive_ms"] = round(
                (now - enqueued) * 1000, 3
            )
        first = perf_hook.get_mark("flow.screen_first_msg")
        if first:
            extra["screen_total_ms"] = round((now - first) * 1000, 3)
        try:
            perf_hook.hook_value(
                "gui.textbox_tag_count", len(self.window.textbox.tag_names())
            )
        except Exception:
            pass
        perf_hook.flush_screen_report(extra)
        perf_hook.clear_mark("flow.screen_first_msg")

    def _left_click(self, event: Event) -> None:
        window = self.window
        if event.widget is window.scrollbar:
            return
        if event.widget is not window.badge and self.renderer.hits_button(
            event.x_root, event.y_root
        ):
            return
        if self.pager.view == "browsing":
            self.pager.proceed()
            if self.pager.request is not None:
                window.focus_input()
            return
        if self.pager.armed:
            window.focus_input()
        if isinstance(self.pager.request, Choose | InputText):
            self.submit_input()
        else:
            self.pager.proceed()
        self._shut_if_closed()

    def _right_click(self, event: Event) -> None:
        on_button = self.renderer.hits_button(event.x_root, event.y_root)
        request = self.pager.request
        self.pager.fast_forward()
        if isinstance(request, Choose | InputText) and not on_button:
            self.submit_input()
        self._shut_if_closed()

    def _enter(self, event: Event | None = None) -> None:
        pager = self.pager
        typed = self.window.order.get() != ""
        if typed or (
            pager.view == "follow" and isinstance(pager.request, InputText)
        ):
            self.submit_input()
        else:
            pager.proceed()
        self._shut_if_closed()

    def _older(self, event: Event | None = None) -> None:
        text = self.history.older(self.window.order.get())
        if text is not None:
            self.window.order.set(text)

    def _newer(self, event: Event | None = None) -> None:
        text = self.history.newer()
        if text is not None:
            self.window.order.set(text)
