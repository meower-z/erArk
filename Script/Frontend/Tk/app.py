"""Tk 前端主控模块，连接 `SessionPort` 消费后端渲染与控制事件并将键鼠操作回传为协议应答。"""

import time
from tkinter import Event
from typing import Literal

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache, warmup
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import Window
from Script.Protocol import (
    AttentionProjection,
    BackendEvent,
    Cancel,
    Clear,
    Exit,
    FrontendInitConfig,
    RenderChunk,
    SessionPort,
    SkipPauses,
    SyncPanel,
    UiRequest,
    UiResponse,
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
        )
        root = self.window.root
        root.bind("<ButtonPress-1>", self._left_click)
        root.bind("<ButtonPress-3>", self._right_click)
        root.bind("<Return>", self._enter)
        root.bind("<KP_Enter>", self._enter)
        root.bind("<Up>", self._older)
        root.bind("<Down>", self._newer)
        for event in self._attachment.projection:
            self._dispatch(event)
        self.gate.skip_requested = self._attachment.skip_pauses
        if self._attachment.pending_request is not None:
            self._dispatch(self._attachment.pending_request)
        self.window.apply_viewport()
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

    @property
    def _closed(self) -> bool:
        return self.gate.attention.attention == "closed"

    def close(self) -> None:
        """
        在窗口尚未关闭时提交窗口关闭取消应答，随后经统一关闭流程断开端口并销毁窗口。
        重复调用本方法不产生任何效果。

        参数：无

        返回值类型：None
        """
        if not self._closed:
            self._port.submit(Cancel(self._epoch, "window closed"))
        self._shutdown()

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
        response = self.gate.submit(text, origin)
        if response is None or not self._answer(response):
            return
        self.history.remember(text)
        self.window.order.set("")
        self.window.follow()

    def _answer(self, response: UiResponse) -> bool:
        if self._port.submit(response):
            self.gate.accepted()
            return True
        if self._port.controls(self._epoch):
            self.gate.rejected()
        else:
            self._shutdown()
        return False

    def _shutdown(self) -> None:
        if self._closed:
            return
        self.gate.close()
        self._port.detach(self._epoch)
        self._tooltip.hide()
        self.window.root.destroy()

    def _pump(self) -> None:
        if self._closed:
            return
        if not self._port.controls(self._epoch):
            self._shutdown()
            return
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        count = 0
        wrote = False
        while not self._closed:
            events = self._port.drain(self._epoch, DRAIN_BATCH)
            if not events:
                break
            count += len(events)
            wrote = wrote or any(
                isinstance(e, RenderChunk | Clear) for e in events
            )
            for event in events:
                self._dispatch(event)
        if wrote and not self._closed:
            self.window.apply_viewport()
        if perf and count:
            perf_hook.hook_time("gui.drain_batch", time.perf_counter() - start)
            perf_hook.hook_count("gui.msg_total", count)
        if not self._closed:
            self.window.root.after(1, self._pump)

    def _dispatch(self, event: BackendEvent) -> None:
        match event:
            case RenderChunk():
                for op in event.ops:
                    self.renderer.render(op)
                self._repaint()
            case Clear(target="screen"):
                self.renderer.clear_screen()
                self.window.set_view("follow")
                self._repaint()
            case Clear(target="buttons"):
                self.renderer.clear_buttons(None)
                self._repaint()
            case Clear():
                self.window.order.set("")
                self._repaint()
            case SyncPanel() | SkipPauses():
                self.gate.observe(event)
            case Exit():
                self._shutdown()
            case _:
                self._on_request(event)

    def _on_request(self, request: UiRequest) -> None:
        answer = self.gate.offer(request)
        if answer is None:
            self._settle_later()
        else:
            self._answer(answer)

    def _repaint(self) -> None:
        self.gate.repaint()
        self._settle_later()

    def _settle_later(self) -> None:
        gen = self.gate.fence
        if gen is not None:
            self.window.root.after_idle(self._settled, gen)

    def _settled(self, gen: int) -> None:
        if self.gate.settled(gen):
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
        answer = self.gate.continue_pause()
        if answer is not None:
            self._answer(answer)

    def _right_click(self, event: Event) -> None:
        self.window.follow()
        answer = self.gate.right_click()
        if answer is not None:
            self._answer(answer)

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
