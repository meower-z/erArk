"""Tk 前端主控模块，连接 `SessionPort` 消费后端渲染与控制事件并将键鼠操作回传为协议应答。"""

import time
from tkinter import Event
from typing import Literal

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache, warmup
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.paging import Pager
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import Window
from Script.Protocol import (
    AttentionProjection,
    Cancel,
    FrontendInitConfig,
    SessionPort,
)

DRAIN_BATCH = 256
"""事件泵每次调用 `port.drain` 最多拉取的后端事件条数。"""


class TkFrontend:
    """Tk 前端应用控制器，负责驱动窗口、渲染器、悬停提示、输入历史及与会话端口的事件交互。"""

    def __init__(self, port: SessionPort, auth_token: str) -> None:
        """
        创建主窗口、提示浮窗、渲染器与输入历史，设置图片字体缩放并附着到会话端口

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
        self.gate = InputGate(self._epoch)
        """管理挂起请求、输入就绪门控与跳过暂停开关并持有当前注意力投影的 `InputGate` 实例。"""
        surface = TextSurface(
            self.window, self.renderer, self._tooltip, self._armed
        )
        self.pager = Pager(self.gate, surface, self._port.submit)
        """驱动自动分页、事件排队、视口模式与输入门控联动的核心 `Pager` 实例。"""
        self.window.on_scroll = self.pager.scroll
        self.window.on_close(self.close)

    def run(self) -> None:
        """
        预热常用字符并绑定键鼠与文本框尺寸变化事件，经分页器回放附着快照并同步初始尺寸。
        随后启动事件泵并进入 Tk 主循环。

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
        textbox = self.window.textbox
        textbox.bind("<Configure>", self._resized, add="+")
        self.pager.attach(self._attachment)
        self._resized()
        root.after(1, self._pump)
        root.mainloop()

    @property
    def attention(self) -> AttentionProjection:
        """
        只读属性，返回门控当前发布的注意力投影，供外部驱动与测试安全读取

        参数：无

        返回值类型：AttentionProjection -- 当前不可变注意力投影实例
        """
        return self.gate.attention

    def close(self) -> None:
        """
        提交窗口关闭取消应答、隐藏提示浮窗并销毁 Tk 根窗口，重复调用无效果

        参数：无

        返回值类型：None
        """
        if self.pager.closed:
            return
        self._port.submit(Cancel(self._epoch, "window closed"))
        self.pager.close()

    def submit_input(
        self, origin: Literal["keyboard", "button"] = "keyboard"
    ) -> None:
        """
        在输入就绪时读取输入框文本、记入输入历史并清空输入框，随后交由分页器构造并提交应答。

        参数：
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘为 "keyboard"，按钮为 "button"

        返回值类型：None
        """
        if not self.gate.armed:
            return
        text = self.window.order.get()
        self.history.remember(text)
        self.window.order.set("")
        self.pager.answer(text, origin)

    def _press(self, command_id: str) -> None:
        if not self.gate.armed:
            return
        self.window.order.set(command_id)
        self.submit_input("button")

    def _pump(self) -> None:
        pager = self.pager
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        count = 0
        while not pager.closed:
            port, epoch = self._port, self._epoch
            if port.pending_exit(epoch) or not port.controls(epoch):
                port.detach(epoch)
                pager.close()
                break
            room = min(DRAIN_BATCH, pager.room())
            events = port.drain(epoch, room) if room else []
            if not events:
                break
            count += len(events)
            pager.receive(events)
        if perf and count:
            perf_hook.hook_time("gui.drain_batch", time.perf_counter() - start)
            perf_hook.hook_count("gui.msg_total", count)
        if not pager.closed:
            self.window.root.after(1, self._pump)

    def _resized(self, event: Event | None = None) -> None:
        textbox = self.window.textbox
        inset = sum(
            int(str(textbox.cget(name)))
            for name in ("bd", "highlightthickness", "pady")
        )
        width, height = textbox.winfo_width(), textbox.winfo_height()
        if event is not None:
            width, height = event.width, event.height
        self.pager.resize(width, height - 2 * inset)

    def _armed(self, focus: bool) -> None:
        if focus:
            self.window.focus_input()
        if perf_hook.enabled:
            self.window.root.after_idle(self._report)

    def _report(self) -> None:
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
        if self.gate.armed:
            window.focus_input()
        if not self.pager.proceed():
            self.submit_input()

    def _right_click(self, event: Event) -> None:
        on_button = self.renderer.hits_button(event.x_root, event.y_root)
        if not self.pager.skip() and not on_button:
            self.submit_input()

    def _enter(self, event: Event | None = None) -> None:
        if self.window.order.get() or not self.pager.proceed():
            self.submit_input()

    def _older(self, event: Event | None = None) -> None:
        text = self.history.older(self.window.order.get())
        if text is not None:
            self.window.order.set(text)

    def _newer(self, event: Event | None = None) -> None:
        text = self.history.newer()
        if text is not None:
            self.window.order.set(text)
