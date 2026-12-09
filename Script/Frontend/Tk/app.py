"""Tk 前端主控模块，连接 `SessionPort` 消费后端渲染与控制事件并将键鼠操作回传为协议应答。"""

import time
from tkinter import Event, TclError, Tk
from typing import Literal

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache, warmup
from Script.Frontend.Tk.diagnostic_overlay import DiagnosticOverlay
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import Window
from Script.Protocol import (
    AttentionProjection,
    Cancel,
    FrontendBootstrap,
    FrontendInitConfig,
    SessionPort,
)

DRAIN_BATCH = 256
"""事件泵每次调用 `port.drain` 最多拉取的后端事件条数。"""

ACTIVE_POLL_MS = 1
"""活跃阶段（收到事件、回填图片或刚提交输入后）的事件泵轮询间隔（毫秒）。"""

IDLE_POLL_MS = 16
"""空闲阶段按约 60 FPS 限频的事件泵轮询间隔（毫秒）。"""

ACTIVE_HOLD_SECONDS = 0.1
"""最近一次活跃或玩家输入后维持活跃轮询的短窗口时长（秒）。"""


class TkFrontend:
    """Tk 前端应用控制器，负责驱动窗口、渲染器、悬停提示、输入历史及与会话端口的事件交互。"""

    _pump_id: str | None = None
    _pump_delay: int | None = None
    _active_until: float = 0.0
    _bootstrap: FrontendBootstrap = FrontendBootstrap()
    user_closed: bool = False
    _close_requested: bool = False

    def __init__(
        self,
        port: SessionPort,
        auth_token: str,
        bootstrap: FrontendBootstrap | None = None,
        *,
        root: Tk | None = None,
        init_config: FrontendInitConfig | None = None,
    ) -> None:
        """
        创建或复用主窗口、提示浮窗、渲染器与输入历史，设置图片字体缩放并附着到会话端口

        参数：
        port (SessionPort) -- 前端侧会话端口
        auth_token (str) -- 附着端口所用的鉴权令牌
        bootstrap (FrontendBootstrap | None) -- 后端准备的前端启动引导数据
        root (Tk | None) -- 可选的已预创建根窗口
        init_config (FrontendInitConfig | None) -- 与预创建根窗口配套的前端初始配置

        返回值类型：None
        """
        normal = normal_config.config_normal
        self._bootstrap = (
            FrontendBootstrap() if bootstrap is None else bootstrap
        )
        self.user_closed: bool = False
        """是否由前端主动调用 close()（如关闭窗口或收到终止信号）结束会话。"""
        self._close_requested: bool = False
        self.window = Window(
            normal, self._bootstrap, root=root, config=init_config
        )
        """当前前端持有的 Tk 主窗口实例。"""
        self.init_config: FrontendInitConfig = self.window.config
        """主窗口按实际屏幕分辨率算出的前端初始配置。"""
        self._tooltip = Tooltip(
            self.window.textbox, normal.font, self.init_config.font_size
        )
        self._overlay = DiagnosticOverlay(
            self.window.textbox, normal.font, self.init_config.font_size
        )
        self.renderer = Renderer(self.window, self._tooltip, self._press)
        """负责将协议渲染操作写入文本框的渲染器实例。"""
        self.window.on_follow = self.renderer.trim
        self.history = InputHistory()
        """前端输入框使用的本地输入历史管理器。"""
        image_cache.set_font_scaling(self.window.normal_font.measure("A") / 11)
        image_cache.image_paths()
        self._port = port
        self._attachment = port.attach(auth_token)
        self._epoch = self._attachment.controller_epoch
        self.gate = InputGate(self._epoch)
        """管理挂起请求、输入就绪门控与跳过暂停开关并持有当前注意力投影的 `InputGate` 实例。"""
        surface = TextSurface(self.window, self.renderer, self._settled)
        self.pager = Pager(self.gate, surface, port, self._teardown)
        """管理事件队列、叙事分页停顿与门控推进的 `Pager` 实例。"""
        self.window.on_close(self.close)

    def run(self) -> None:
        """
        执行常用字符预热并绑定键鼠事件，回放附着投影并按附着快照恢复跳过开关。
        随后分发挂起请求、应用一次视口位置，并启动事件泵与 Tk 主循环。

        参数：无

        返回值类型：None
        """
        warmup.warm_up(
            self.window,
            normal_config.config_normal.font,
            self.init_config.font_size,
            self._bootstrap.warmup_lines,
        )
        root = self.window.root
        root.bind("<ButtonPress-1>", self._left_click)
        root.bind("<ButtonPress-3>", self._right_click)
        root.bind("<Return>", self._enter)
        root.bind("<KP_Enter>", self._enter)
        root.bind("<Up>", self._older)
        root.bind("<Down>", self._newer)
        self.pager.attach(self._attachment)
        self._active_until = time.monotonic() + ACTIVE_HOLD_SECONDS
        self._schedule_pump(ACTIVE_POLL_MS)
        root.mainloop()

    @property
    def attention(self) -> AttentionProjection:
        """
        只读属性，返回门控当前发布的注意力投影，供外部驱动与测试安全读取

        参数：无

        返回值类型：AttentionProjection -- 当前不可变注意力投影实例
        """
        return self.gate.attention

    @property
    def _closed(self) -> bool:
        return self.gate.attention.attention == "closed"

    def request_close(self) -> None:
        """以信号安全方式标记待关闭状态，由事件泵在下一次主线程周期执行完整关闭。"""
        self._close_requested = True

    def close(self) -> None:
        """
        在窗口尚未关闭时提交窗口关闭取消应答，随后经统一关闭流程断开端口并销毁窗口。
        重复调用本方法不产生任何效果。

        参数：无

        返回值类型：None
        """
        if not self._closed:
            self.user_closed = True
            self._port.submit(Cancel(self._epoch, "window closed"))
        self.pager.close()

    def submit_input(
        self, origin: Literal["keyboard", "button"] = "keyboard"
    ) -> None:
        """
        读取输入框文本并向门控构造与提交应答。
        仅当端口接受应答后，才将文本记入输入历史、清空输入框并将视口切回跟随底部。
        未构造出应答或应答被端口拒绝时，保留输入框文本与输入历史。

        参数：
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘回车为 "keyboard"，按钮为 "button"

        返回值类型：None
        """
        self._submit(self.window.order.get(), origin)

    def _press(self, command_id: str) -> None:
        self._submit(command_id, "button")

    def _submit(self, text: str, origin: Literal["keyboard", "button"]) -> None:
        if not self.pager.answer(text, origin):
            return
        self.history.remember(text)
        self.window.order.set("")
        self.window.follow()
        self._wake_pump()

    def _teardown(self) -> None:
        self._cancel_pump()
        self._port.detach(self._epoch)
        self._tooltip.hide()
        self._overlay.destroy()
        self.renderer.close()
        self.window.root.destroy()

    def _cancel_pump(self) -> None:
        pump_id = self._pump_id
        self._pump_id = None
        self._pump_delay = None
        if pump_id is None:
            return
        cancel = getattr(self.window.root, "after_cancel", None)
        if cancel is None:
            return
        try:
            cancel(pump_id)
        except TclError:
            pass

    def _schedule_pump(self, delay_ms: int) -> None:
        if self._closed:
            return
        self._cancel_pump()
        self._pump_delay = delay_ms
        self._pump_id = self.window.root.after(delay_ms, self._pump)

    def _wake_pump(self) -> None:
        self._active_until = time.monotonic() + ACTIVE_HOLD_SECONDS
        if (
            not self._closed
            and self._pump_id is not None
            and self._pump_delay != ACTIVE_POLL_MS
        ):
            self._schedule_pump(ACTIVE_POLL_MS)

    def _drain_diagnostics(self) -> int:
        notices = self._port.drain_diagnostics(self._epoch, DRAIN_BATCH)
        for notice in notices:
            self._overlay.show(notice)
        return len(notices)

    def _pump(self) -> None:
        self._pump_id = None
        self._pump_delay = None
        if self._closed:
            return
        if self._close_requested:
            self.close()
            return
        if not self._port.controls(self._epoch):
            self.pager.close()
            return
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        count = 0
        self.pager.tick()
        count += self._drain_diagnostics()
        while not self._closed and (room := self.pager.room()) > 0:
            events = self._port.drain(self._epoch, min(DRAIN_BATCH, room))
            if not events:
                break
            count += len(events)
            self.pager.receive(events)
        images = 0
        if not self._closed:
            images = self.renderer.poll_images()
        if perf and count:
            perf_hook.hook_time("gui.drain_batch", time.perf_counter() - start)
            perf_hook.hook_count("gui.msg_total", count)
        if not self._closed:
            now = time.monotonic()
            if count or images:
                self._active_until = now + ACTIVE_HOLD_SECONDS
                delay = ACTIVE_POLL_MS
            elif now < self._active_until:
                delay = ACTIVE_POLL_MS
            else:
                delay = IDLE_POLL_MS
            self._schedule_pump(delay)

    def _settled(self, gen: int) -> None:
        if self.pager.settled(gen):
            self._do_arm()

    def _do_arm(self) -> None:
        if self.gate.wants_focus():
            self.window.focus_input()
        if not perf_hook.enabled:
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
        if self._overlay.owns(event.widget):
            return
        window = self.window
        if event.widget is window.scrollbar:
            return
        if event.widget is not window.badge and self.renderer.hits_button(
            event.x_root, event.y_root
        ):
            return
        if window.view == "browsing":
            window.follow()
            if self.gate.armed:
                window.focus_input()
            return
        if not self.gate.armed:
            return
        window.focus_input()
        if self.pager.proceed():
            self._wake_pump()

    def _right_click(self, event: Event) -> None:
        if self._overlay.owns(event.widget):
            return
        self.window.follow()
        self.pager.skip()
        self._wake_pump()

    def _enter(self, event: Event | None = None) -> None:
        if self.window.view == "browsing" and not self.window.order.get():
            self.window.follow()
            return
        self.submit_input()

    def _older(self, event: Event | None = None) -> None:
        text = self.history.older(self.window.order.get())
        if text is not None:
            self.window.order.set(text)

    def _newer(self, event: Event | None = None) -> None:
        text = self.history.newer()
        if text is not None:
            self.window.order.set(text)
