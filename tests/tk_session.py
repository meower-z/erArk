"""
真实 Tk 窗口视口测试的会话驱动模块。

定义 Key 与 Results 结果类型，并提供供视口测试场景复用的单会话驱动类 _Session。
每次会话绑定一组 ThreadedUiPort 与 TkFrontend，屏蔽 root.mainloop 并以 root.update 推进事件泵。
后台工作线程执行端口调用。
主线程发送滚轮、中键拖动、滚动条拖动、按键、点击与点按钮等真实 Tk 事件，并按 (状态, 输入) 键记录检查结果。
"""

import queue
import threading
import time
import tkinter
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest import mock

if TYPE_CHECKING:
    from Script.Protocol import ThreadedUiPort

_TOKEN = "tk-viewport"
_SETTLE_S = 5.0
_QUIET_S = 0.3

type Key = tuple[str, str]
type Results = dict[Key, list[tuple[bool, str]]]
type _Call = Callable[["ThreadedUiPort"], object]


class _Session:
    def __init__(self) -> None:
        from Script.Core.frontend_bootstrap import build_frontend_bootstrap
        from Script.Frontend.Tk.app import TkFrontend
        from Script.Protocol import ThreadedUiPort

        self.port = ThreadedUiPort(_TOKEN)
        self.front = TkFrontend(self.port, _TOKEN, build_frontend_bootstrap())
        self.window = self.front.window
        self.text = self.window.textbox
        self.root = self.window.root
        self.results: Results = {}
        self._calls: queue.Queue[_Call | None] = queue.Queue()
        self._answers: queue.Queue[object] = queue.Queue()
        self._worker = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> "_Session":
        self._worker.start()
        with mock.patch.object(self.root, "mainloop"):
            self.front.run()
        self.settle(self.root.winfo_ismapped, "window mapped")
        return self

    def __exit__(self, *exc: object) -> None:
        self.front.close()
        self._calls.put(None)
        self._worker.join(_SETTLE_S)

    def expect(self, key: Key, ok: bool) -> None:
        if self.closed():
            detail = f"window destroyed, {self.front.attention}"
        else:
            detail = (
                f"view={self.window.view} badge={self.badge()} "
                f"yview={self.text.yview()} top={self.top()} "
                f"{self.front.attention}"
            )
        self.results.setdefault(key, []).append((ok, detail))

    def closed(self) -> bool:
        try:
            self.root.winfo_exists()
        except tkinter.TclError:
            return True
        return False

    def settle(self, done: Callable[[], bool], what: str) -> None:
        deadline = time.monotonic() + _SETTLE_S
        while not done():
            if time.monotonic() > deadline:
                raise TimeoutError(f"not reached in {_SETTLE_S} s: {what}")
            self.root.update()
            time.sleep(0.01)
        if not self.closed():
            self.root.update()

    def backend(self, call: _Call) -> None:
        self._calls.put(call)

    def answer(self) -> object:
        if self.closed():
            return self._answers.get(timeout=_SETTLE_S)
        self.settle(lambda: not self._answers.empty(), "backend returned")
        return self._answers.get()

    def call(self, call: _Call) -> object:
        self.backend(call)
        return self.answer()

    def unanswered(self) -> bool:
        deadline = time.monotonic() + _QUIET_S
        self.settle(lambda: time.monotonic() > deadline, "quiet period")
        return self._answers.empty()

    def write(self, count: int, prefix: str) -> None:
        from Script.Protocol import TextOp

        def emit(port: "ThreadedUiPort") -> None:
            for line in range(count):
                port.emit_op(TextOp(f"{prefix} {line}\n"))
            port.flush()

        self.call(emit)
        last = f"{prefix} {count - 1}"
        self.settle(lambda: last in self.text.get("1.0", "end"), last)

    def ask(self, call: _Call) -> None:
        self.backend(call)
        self.settle(lambda: self.front.gate.armed, "request armed")

    def top(self) -> str:
        return self.text.index("@0,0")

    def above(self, top: str) -> bool:
        return self.text.compare(self.top(), "<", top)

    def badge(self) -> bool:
        self.root.update_idletasks()
        badge = self.window.badge
        return bool(
            badge.winfo_ismapped()
            and badge.cget("text")
            and badge.cget("cursor") == "hand2"
            and badge.cget("background") != self.window.cue.cget("background")
        )

    def following(self) -> bool:
        last = self.text.dlineinfo("end-2c")
        keys = ("borderwidth", "highlightthickness", "pady")
        edge = sum(int(self.text.cget(key)) for key in keys)
        bottom = self.text.winfo_height() - edge
        badge = self.window.badge
        idle_badge = (
            badge.winfo_ismapped()
            and not badge.cget("text")
            and badge.cget("cursor") == ""
            and badge.cget("background") == self.window.cue.cget("background")
        )
        return (
            self.window.view == "follow"
            and idle_badge
            and last is not None
            and (last[1] + last[3] == bottom or self.text.yview() == (0.0, 1.0))
        )

    def browsing(self, top: str | None = None) -> bool:
        return (
            self.window.view == "browsing"
            and self.badge()
            and self.text.yview()[1] < 1.0
            and (top is None or self.top() == top)
        )

    def wheel(self, notches: int, mouse: bool = False) -> None:
        x, y = self.text.winfo_width() // 2, self.text.winfo_height() // 2
        if mouse:
            delta = -120 * notches
            self.text.event_generate("<MouseWheel>", x=x, y=y, delta=delta)
        for _ in range(0 if mouse else abs(notches)):
            button = 4 if notches < 0 else 5
            self.text.event_generate(f"<Button-{button}>", x=x, y=y)
        self.root.update()

    def key(self, name: str, text: str = "") -> None:
        self.window.order.set(text)
        self.window.inputbox.focus_force()
        self.window.inputbox.event_generate(f"<{name}>")
        self.root.update()

    def drag_scrollbar(self, pixels: int) -> None:
        bar = self.window.scrollbar
        x = bar.winfo_width() // 2
        rows = [
            y
            for y in range(bar.winfo_height())
            if bar.identify(x, y) == "thumb"
        ]
        y = (rows[0] + rows[-1]) // 2
        bar.event_generate("<ButtonPress-1>", x=x, y=y)
        bar.event_generate("<B1-Motion>", x=x, y=y - pixels)
        bar.event_generate("<ButtonRelease-1>", x=x, y=y - pixels)
        self.root.update()

    def middle_drag(self, pixels: int) -> None:
        x, y = self.text.winfo_width() // 2, self.text.winfo_height() // 2
        self.text.event_generate("<ButtonPress-2>", x=x, y=y)
        self.text.event_generate("<B2-Motion>", x=x, y=y + pixels)
        self.text.event_generate("<ButtonRelease-2>", x=x, y=y + pixels)
        self.root.update()

    def lines(self) -> int:
        return int(self.text.index("end-1c").split(".")[0])

    def reading(self) -> str:
        return self.text.get("@0,0", "@0,0 lineend")

    def wheel_to_end(self) -> None:
        for _ in range(200):
            if self.window.view == "follow":
                return
            self.wheel(1)

    def click(self, widget: tkinter.Misc, button: int = 1) -> None:
        widget.event_generate(f"<ButtonPress-{button}>", x=2, y=2)
        self.root.update()

    def click_button(self, command_id: str) -> None:
        span = self.front.renderer.button_span(command_id)
        if span is None:
            raise LookupError(f"button {command_id} not found")
        box = self.text.bbox(span[0])
        if box is None:
            raise LookupError(f"button {command_id} is off screen")
        for sequence in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
            self.text.event_generate(sequence, x=box[0] + 2, y=box[1] + 2)
        self.root.update()

    def _serve(self) -> None:
        while (call := self._calls.get()) is not None:
            try:
                self._answers.put(call(self.port))
            except BaseException as error:
                self._answers.put(error)
