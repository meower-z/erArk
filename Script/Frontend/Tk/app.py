"""Tk 前端主控模块，连接 `SessionPort` 消费后端渲染与控制事件并将键鼠操作回传为协议应答。"""

import time
from tkinter import Event
from typing import Literal

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Frontend.Tk import image_cache, warmup
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.presenter import Presenter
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


class TkFrontend:
    """Tk 前端应用控制器，负责驱动窗口、渲染器、悬停提示、输入历史及与会话端口的事件交互。"""

    def __init__(self, port: SessionPort, auth_token: str) -> None:
        """
        创建主窗口、提示浮窗、渲染器与输入历史，设置图片字体缩放并附着到会话端口。
        随后初始化输入门控与呈现协调器，将窗口的文本区可显示查询接入门控，
        并为文本框绑定 `<Configure>`、`<Map>` 与 `<Unmap>` 回调。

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
        self.presenter = Presenter(self.gate, self._dispatch)
        """按到达顺序缓存后端事件并在门控允许时调用 `_dispatch` 的 `Presenter` 实例。"""
        self._arm_id: str | None = None
        self._sized = False
        self.window.on_close(self.close)
        self.window.ready = lambda: self.gate.ready
        textbox = self.window.textbox
        textbox.bind("<Configure>", self._resized, add="+")
        textbox.bind("<Map>", self._geometry, add="+")
        textbox.bind("<Unmap>", self._geometry, add="+")

    def run(self) -> None:
        """
        执行常用字符预热并绑定键鼠事件，直接回放附着投影并按附着快照恢复跳过开关。
        随后将挂起请求交由呈现协调器入队，并启动事件泵与 Tk 主循环。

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
            self.presenter.receive([self._attachment.pending_request])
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
        提交窗口关闭取消应答、隐藏提示浮窗并销毁 Tk 根窗口，重复调用无效果

        参数：无

        返回值类型：None
        """
        if self._closed:
            return
        self.gate.close()
        self._port.submit(Cancel(self._epoch, "window closed"))
        self._tooltip.hide()
        self.window.root.destroy()

    def submit_input(
        self, origin: Literal["keyboard", "button"] = "keyboard"
    ) -> None:
        """
        在输入就绪时读取输入框文本、记入历史并向门控构造应答，随后清空输入框。
        构造出应答时提交给端口并将视口切回跟随底部，否则重新安排输入就绪。

        参数：
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘回车为 "keyboard"，点击按钮为 "button"

        返回值类型：None
        """
        if not self.gate.armed:
            return
        text = self.window.order.get()
        self.history.remember(text)
        response = self.gate.submit(text, origin)
        self.window.order.set("")
        if response is None:
            self._arm_later()
        else:
            self._answer(response)
            if not self._closed:
                self.window.follow()

    def _press(self, command_id: str) -> None:
        if not self.gate.armed:
            return
        self.window.order.set(command_id)
        self.submit_input("button")

    def _answer(self, response: UiResponse) -> None:
        self._submit(response)
        if self._exit_pending():
            return
        if _shown(self.presenter.reconcile()) and not self._closed:
            self.window.apply_viewport()

    def _submit(self, response: UiResponse) -> None:
        if self._port.submit(response):
            self.gate.accepted(response)
        else:
            self.gate.rejected()

    def _pump(self) -> None:
        if self._closed or self._exit_pending():
            return
        perf = perf_hook.enabled
        start = time.perf_counter() if perf else 0.0
        count = 0
        wrote = False
        while not self._closed and (room := self.presenter.room()):
            events = self._port.drain(self._epoch, room)
            if not events:
                break
            count += len(events)
            wrote = _shown(self.presenter.receive(events)) or wrote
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
            case Clear(target="screen"):
                self.renderer.clear_screen()
                self.window.set_view("follow")
            case Clear(target="buttons"):
                self.renderer.clear_buttons(None)
            case Clear():
                self.window.order.set("")
            case SyncPanel() | SkipPauses():
                self.gate.observe(event)
            case Exit():
                self._exit()
            case _:
                self._on_request(event)

    def _exit_pending(self) -> bool:
        if self._port.pending_exit(self._epoch) is None:
            return False
        self._exit()
        return True

    def _exit(self) -> None:
        self.gate.close()
        self._tooltip.hide()
        self.window.root.destroy()

    def _on_request(self, request: UiRequest) -> None:
        answer = self.gate.offer(request)
        if answer is None:
            self._arm_later()
        else:
            self._submit(answer)

    def _resized(self, event: Event) -> None:
        self._sized = event.width > 1 and event.height > 1
        self._geometry()

    def _geometry(self, _event: Event | None = None) -> None:
        if self._closed:
            return
        ready = self._sized and bool(self.window.textbox.winfo_ismapped())
        if ready == self.gate.ready or self._exit_pending():
            return
        self._cancel_arm()
        self.gate.set_ready(ready)
        if not ready:
            self.window.set_view("follow")
            return
        held = self.gate.request is not None
        self.presenter.reconcile()
        if held:
            self._arm_later()
        self.window.apply_viewport()

    def _arm_later(self) -> None:
        self._cancel_arm()
        self._arm_id = self.window.root.after_idle(self._do_arm)

    def _cancel_arm(self) -> None:
        if self._arm_id is not None:
            self.window.root.after_cancel(self._arm_id)
            self._arm_id = None

    def _do_arm(self) -> None:
        self._arm_id = None
        answer = self.gate.arm()
        if answer is not None:
            self._answer(answer)
            return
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

    def _continue_pause(self, skip_pauses: bool) -> bool:
        answer = self.gate.continue_pause(skip_pauses)
        if answer is None:
            return False
        self._answer(answer)
        return True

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
        if not self._continue_pause(False):
            self.submit_input()

    def _right_click(self, event: Event) -> None:
        on_button = self.renderer.hits_button(event.x_root, event.y_root)
        self.window.follow()
        self.gate.right_click()
        if not self.gate.armed:
            return
        if self._continue_pause(True):
            return
        if not on_button:
            self.submit_input()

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


def _shown(committed: list[BackendEvent]) -> bool:
    return any(isinstance(event, RenderChunk | Clear) for event in committed)
