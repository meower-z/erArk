"""
真实 Tk 主循环下的注意力投影测试辅助模块。

每个进程仅驱动一组 ThreadedUiPort 与 TkFrontend 会话（图片缓存绑定首个 Tk 根窗口）：
后台线程经端口发出请求，驱动发送真实 Tk 事件（点击输入框、右键、点按钮、回车与窗口关闭），
并按 (状态, 输入) 键记录检查结果，供慢速层测试复用。
"""

import dataclasses
import json
import os
import tempfile
import threading
import time
import tkinter
from collections.abc import Callable, Generator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from Script.Protocol import (
        AttentionProjection,
        RequestKind,
        UiPort,
        UiResponse,
    )

_TOKEN = "tk-attention"
_SETTLE_S = 0.3
_LIMIT_S = 10.0

type Key = tuple[str, str]
type Results = dict[Key, list[tuple[bool, str]]]
type _Wait = Callable[[], bool] | float
type _Drive = Generator[_Wait, None, None]


class _Session:
    def __init__(self, backend: Callable[["_Session"], None]) -> None:
        from Script.Core.frontend_bootstrap import build_frontend_bootstrap
        from Script.Frontend.Tk.app import TkFrontend
        from Script.Protocol import ThreadedUiPort

        self.port = ThreadedUiPort(_TOKEN)
        self.frontend = TkFrontend(
            self.port, _TOKEN, build_frontend_bootstrap()
        )
        self.window = self.frontend.window
        self.answers: list[UiResponse] = []
        self.results: Results = {}
        self.go = threading.Semaphore(0)
        self.failure: BaseException | None = None
        self.backend_error: BaseException | None = None
        self._backend = threading.Thread(
            target=self._run_backend, args=(backend,), daemon=True
        )

    @property
    def attention(self) -> "AttentionProjection":
        return self.frontend.attention

    def expect(self, key: Key, ok: bool, detail: str) -> None:
        self.results.setdefault(key, []).append((ok, detail))

    def run(self, drive: _Drive) -> None:
        self.window.root.after(1, self._step, drive, None, time.monotonic())
        self._backend.start()
        self.frontend.run()
        self.go.release(100)
        self._backend.join(_LIMIT_S)

    def click_input(self) -> None:
        self.window.inputbox.event_generate("<ButtonPress-1>", x=4, y=4)

    def right_click(self) -> None:
        self.window.inputbox.event_generate("<ButtonPress-3>", x=4, y=4)

    def click_button(self, command_id: str) -> None:
        textbox = self.window.textbox
        span = self.frontend.renderer.button_span(command_id)
        if span is None:
            raise LookupError(f"button {command_id} not found")
        box = textbox.bbox(span[0])
        if box is None:
            raise LookupError(f"button {command_id} is off screen")
        x, y, _, _ = box
        for sequence in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
            textbox.event_generate(sequence, x=x + 2, y=y + 2)

    def press_enter(self, text: str = "") -> None:
        self.window.order.set(text)
        self.window.inputbox.focus_force()
        self.window.inputbox.event_generate("<Return>")

    def close_window(self) -> None:
        root = self.window.root
        root.tk.eval(root.protocol("WM_DELETE_WINDOW"))

    def kind(self, kind: str) -> Callable[[], bool]:
        return lambda: self.attention.request_kind == kind

    def shows(self, command_id: str) -> Callable[[], bool]:
        return (
            lambda: self.frontend.renderer.button_span(command_id) is not None
        )

    def _run_backend(self, backend: Callable[["_Session"], None]) -> None:
        try:
            backend(self)
        except BaseException as error:
            self.backend_error = error

    def _step(self, drive: _Drive, wait: _Wait | None, since: float) -> None:
        while True:
            if wait is not None:
                elapsed = time.monotonic() - since
                if not (wait() if callable(wait) else elapsed >= wait):
                    if elapsed > _LIMIT_S:
                        self.failure = TimeoutError(f"waited {_LIMIT_S} s")
                        self.frontend.close()
                    else:
                        self.window.root.after(
                            10, self._step, drive, wait, since
                        )
                    return
            try:
                wait, since = next(drive), time.monotonic()
            except StopIteration:
                return
            except Exception as error:
                self.failure = error
                self.frontend.close()
                return


def _ignored(session: _Session, key: Key, act: Callable[[], None]) -> _Drive:
    now, count = session.attention, len(session.answers)
    entry = session.window.order.get()
    act()
    yield _SETTLE_S
    session.expect(
        key,
        session.attention is now
        and len(session.answers) == count
        and session.window.order.get() == entry,
        f"{now} -> {session.attention}, sent {session.answers[count:]}",
    )


def _answered(
    session: _Session,
    key: Key,
    act: Callable[[], None],
    expected: "UiResponse",
) -> Generator[_Wait, None, "AttentionProjection"]:
    now, count = session.attention, len(session.answers)
    act()
    after = session.attention
    yield lambda: len(session.answers) > count
    flowing = dataclasses.replace(
        now,
        version=now.version + 1,
        attention="flowing",
        request_kind=None,
        seq=now.seq + 1,
        actions=(),
    )
    session.expect(
        key,
        after == flowing and session.answers[count:] == [expected],
        f"{now} -> {after}, sent {session.answers[count:]}",
    )
    return after


def _arrived(
    session: _Session,
    before: "AttentionProjection",
    kind: "RequestKind",
    actions: tuple[str, ...],
) -> _Drive:
    yield session.kind(kind)
    now = session.attention
    awaiting = dataclasses.replace(
        before,
        version=before.version + 1,
        attention="awaiting_backend",
        request_kind=kind,
        actions=actions,
    )
    focused = session.window.root.focus_get() is session.window.inputbox
    session.expect(
        ("flowing", "request"),
        now == awaiting and (kind == "wait" or focused),
        f"{before} -> {now}, entry focused {focused}",
    )


def _answer_steps(session: _Session) -> list[tuple]:
    from Script.Protocol import ButtonOp, Continue, SubmitChoice, SubmitText

    def pause_under_button(port: "UiPort") -> Continue:
        port.emit_op(ButtonOp("[3]three", "3"))
        return port.pause()

    noops = (session.click_input, session.press_enter)
    answer, cont = ("awaiting", "answer"), ("awaiting", "continue")
    return [
        (
            lambda port: port.choose(("1", "2")),
            "choose",
            ("1", "2"),
            noops,
            answer,
            lambda: session.click_button("1"),
            SubmitChoice(1, 1, "1", "button"),
        ),
        (
            lambda port: port.choose(("1", "2")),
            "choose",
            ("1", "2"),
            (),
            answer,
            lambda: session.press_enter("2"),
            SubmitChoice(1, 2, "2", "keyboard"),
        ),
        (
            lambda port: port.input_text(8),
            "text",
            ("text",),
            noops,
            answer,
            lambda: session.press_enter("abc"),
            SubmitText(1, 3, "abc"),
        ),
        (
            lambda port: port.pause(),
            "wait",
            ("continue",),
            (),
            cont,
            session.click_input,
            Continue(1, 4),
        ),
        (
            lambda port: port.pause(),
            "wait",
            ("continue",),
            (),
            cont,
            session.press_enter,
            Continue(1, 5),
        ),
        (
            pause_under_button,
            "wait",
            ("continue",),
            (lambda: session.click_button("3"),),
            cont,
            session.click_input,
            Continue(1, 6),
        ),
    ]


def _requests(session: _Session) -> None:
    from Script.Protocol import ButtonOp, TextOp

    port = session.port
    port.emit_op(TextOp("flowing\n"))
    port.emit_op(ButtonOp("[1]one", "1"))
    port.flush()
    session.go.acquire()
    for ask, *_ in _answer_steps(session):
        session.answers.append(ask(port))
    session.go.acquire()
    session.answers.append(port.pause())
    session.go.acquire()
    session.answers.append(port.choose(("1", "2")))
    session.answers.append(port.pause())
    session.go.acquire()
    port.finish("normal")


def _request_drive(
    session: _Session, last: list["AttentionProjection"]
) -> _Drive:
    from Script.Protocol import Continue

    yield session.shows("1")
    yield _SETTLE_S
    after = session.attention
    session.expect(
        ("flowing", "answer"), after.attention == "flowing", str(after)
    )
    session.window.order.set("abc")
    for act in (
        lambda: session.press_enter("abc"),
        lambda: session.click_button("1"),
    ):
        yield from _ignored(session, ("flowing", "answer"), act)
    session.window.order.set("")
    session.go.release()
    for _, kind, actions, noops, key, act, expected in _answer_steps(session):
        yield from _arrived(session, after, kind, actions)
        for noop in noops:
            yield from _ignored(session, ("awaiting", "continue"), noop)
        after = yield from _answered(session, key, act, expected)
    yield _SETTLE_S
    yield from _ignored(session, ("flowing", "request"), session.right_click)
    session.go.release()
    yield lambda: len(session.answers) == 7
    yield _SETTLE_S
    skipped = dataclasses.replace(
        after, version=after.version + 1, seq=after.seq + 1
    )
    session.expect(
        ("flowing", "request"),
        session.attention == skipped
        and session.answers[-1] == Continue(1, 7, skip_pauses=True),
        f"queued skip {after} -> {session.attention}, sent {session.answers[-1]}",
    )
    session.right_click()
    session.go.release()
    yield session.kind("choose")
    session.press_enter("1")
    yield from _arrived(session, session.attention, "wait", ("continue",))
    session.click_input()
    last.append(session.attention)
    session.go.release()
    yield lambda: False


def _check_closed(
    session: _Session, key: Key, last: list["AttentionProjection"]
) -> None:
    from Script.Protocol import SessionCancelled

    now = session.attention
    expected = [
        dataclasses.replace(
            before,
            version=before.version + 1,
            attention="closed",
            request_kind=None,
            actions=(),
        )
        for before in last
    ]
    try:
        session.window.root.winfo_exists()
        window_gone = False
    except tkinter.TclError:
        window_gone = True
    backend_ok = session.backend_error is None or isinstance(
        session.backend_error, SessionCancelled
    )
    session.expect(
        key,
        session.failure is None
        and [now] == expected
        and window_gone
        and backend_ok,
        f"{last} -> {now}, window gone {window_gone}, "
        f"drive {session.failure!r}, backend {session.backend_error!r}",
    )


def request_results() -> Results:
    """
    运行一次完整会话，覆盖 flowing、各类请求与无效输入、应答、右键预排跳过与正常结束，
    并在关闭后仅尝试仍能触达前端的两项输入（在已关闭前端提交应答，以及再次退出：前端与
    端口关闭），确认终态 closed 投影保持同一对象

    参数：无

    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    from Script.Protocol import SessionCancelled

    last: list[AttentionProjection] = []
    session = _Session(_requests)
    session.run(_request_drive(session, last))
    _check_closed(session, ("flowing", "exit"), last)
    closed, frontend = session.attention, session.frontend
    for name, deliver in (
        ("answer", lambda: frontend.submit_input("button")),
        ("exit", lambda: (frontend.close(), session.port.close("again"))),
    ):
        try:
            deliver()
            outcome = "returned"
        except (tkinter.TclError, SessionCancelled) as error:
            outcome = type(error).__name__
        session.expect(
            ("closed", name),
            closed.attention == "closed" and session.attention is closed,
            f"{outcome}: {closed} -> {session.attention}",
        )
    return session.results


def exit_results(closer: str, awaiting: bool) -> Results:
    """
    挂载真实探针钩子（`tk_probe._record_frontend` 与主循环写出），在选项就绪
    或 flowing 态经端口或关窗结束会话；检查投影版本号加一转 closed，且关窗后
    probe.json 的 attention 等于该投影、awaiting/input 为 null、buttons 为 {}
    参数：
    closer (str) -- 关闭方式，"port" 为端口关闭，其余为窗口关闭按钮
    awaiting (bool) -- 为 True 时在选项就绪态关闭，为 False 时在 flowing 态关闭
    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    from unittest import mock

    from Script.Frontend.Tk import app
    from Script.Protocol import ButtonOp
    from tools.verify import tk_probe

    def backend(session: _Session) -> None:
        session.port.emit_op(ButtonOp("[1]one", "1"))
        if awaiting:
            session.answers.append(session.port.choose(("1",)))
        session.port.flush()
        session.go.acquire()
        session.port.flush()

    def drive() -> _Drive:
        yield session.kind("choose") if awaiting else session.shows("1")
        yield _SETTLE_S
        yield lambda: os.path.exists(os.environ["ERARK_PROBE_JSON"])
        last.append(session.attention)
        if closer == "port":
            session.port.close("exit")
        else:
            session.close_window()
        yield lambda: False

    key = ("awaiting" if awaiting else "flowing", "exit")
    last: list[AttentionProjection] = []
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.dict(os.environ, {"ERARK_PROBE_JSON": f"{tmp}/probe.json"}),
        mock.patch.object(app.TkFrontend, "run", app.TkFrontend.run),
        mock.patch.object(tkinter.Misc, "mainloop", tk_probe._mainloop),
    ):
        tk_probe._record_frontend(app)
        session = _Session(backend)
        session.run(drive())
        with open(f"{tmp}/probe.json", encoding="utf-8") as f:
            probe = json.load(f)
    _check_closed(session, key, last)
    now = json.loads(json.dumps(dataclasses.asdict(session.attention)))
    fields = ("attention", "awaiting", "buttons", "input")
    session.expect(
        key,
        now["attention"] == "closed"
        and [probe.get(name, "missing") for name in fields]
        == [now, None, {}, None],
        f"probe.json after close: {probe}",
    )
    return session.results


def failures(results: Results) -> list[str]:
    """
    从检查结果字典中提取全部未通过项，每条格式化为一行摘要

    参数：
    results (Results) -- 按 (状态, 输入) 归类的检查结果字典

    返回值类型：list[str] -- 失败项摘要列表，全部通过时为空列表
    """
    return [
        f"{state} / {name}: {detail}"
        for (state, name), checks in results.items()
        for ok, detail in checks
        if not ok
    ]
