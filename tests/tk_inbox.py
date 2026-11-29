"""
真实 Tk 窗口下的事件队列与尺寸未知测试场景模块。

复用 tests.tk_session._Session 在真实 Tk 窗口与 ThreadedUiPort 上运行事件队列场景。
内置十二个场景，覆盖尺寸未知时暂存事件与恢复释放、端口退出与关窗、清屏、浏览态进入尺寸未知、
待答期间后续事件排队等待以及重新附着隔离。
另提供 attach_results 验证窗口显示前的附着回放与挂起请求等待，通过 run 按 (状态, 输入) 键汇总结果。
"""

import queue
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from tests.tk_session import _TOKEN, Key, Results, _Session

if TYPE_CHECKING:
    from Script.Protocol import AttentionProjection, ThreadedUiPort

type _Emit = Callable[["ThreadedUiPort"], object]

_LINES = 200
_SIZES = ("900x700", "1000x760", "1000x600", "800x600", "960x720")


def _text(lines: int, prefix: str) -> _Emit:
    body = "".join(f"{prefix} {n}\n" for n in range(lines))

    def emit(port: "ThreadedUiPort") -> None:
        from Script.Protocol import TextOp

        port.emit_op(TextOp(body))
        port.flush()

    return emit


_ARRIVALS: tuple[tuple[str, _Emit], ...] = (
    ("output", _text(1, "short")),
    ("overflow", _text(20, "long")),
    ("oversized", _text(120, "huge")),
)


class _Probe:
    def __init__(self, s: _Session) -> None:
        self.s = s
        self.sizes = iter(_SIZES)

    def unzoom(self) -> None:
        self.s.root.attributes("-zoomed", False)
        self.resize()

    def resize(self) -> None:
        s, size = self.s, next(self.sizes)
        width = int(size.split("x")[0])
        asked = [0.0]

        def reached() -> bool:
            if s.front.gate.ready and s.root.winfo_width() == width:
                return True
            if time.monotonic() - asked[0] > 0.5:
                s.root.geometry(size)
                asked[0] = time.monotonic()
            return False

        s.settle(reached, size)

    def collapse(self, width: int = 1, height: int = 1) -> None:
        self.s.text.event_generate("<Configure>", width=width, height=height)

    def side(self, emit: _Emit) -> None:
        worker = threading.Thread(target=emit, args=(self.s.port,))
        worker.start()
        worker.join(5.0)
        self.quiet()

    def quiet(self) -> None:
        deadline = time.monotonic() + 0.3
        self.s.settle(lambda: time.monotonic() > deadline, "quiet period")

    def frozen(self) -> Callable[[], bool]:
        s = self.s
        text, now, view = self.transcript(), s.front.attention, _view(s)
        skip, armed = s.front.gate.skip_requested, s.front.gate.armed
        return lambda: (
            self.transcript() == text
            and s.front.attention is now
            and _view(s) == view
            and s.front.gate.skip_requested == skip
            and s.front.gate.armed == armed
        )

    def transcript(self) -> str:
        return self.s.text.get("1.0", "end")

    def ends_with(self, line: str) -> bool:
        return self.transcript().rstrip("\n").endswith(line)


def _view(s: _Session) -> tuple[str, bool, str]:
    return s.window.view, s.badge(), s.top()


def _not_ready(
    now: "AttentionProjection", before: "AttentionProjection"
) -> bool:
    return now.attention == "not_ready" and now.version == before.version + 1


def _notready(s: _Session) -> None:
    from Script.Protocol import ButtonOp, Continue, SubmitChoice

    p, nr = _Probe(s), "notready/follow"
    p.unzoom()
    s.write(_LINES, "flow")
    s.call(
        lambda port: (port.emit_op(ButtonOp("[7]seven\n", "7")), port.flush())
    )
    s.settle(lambda: "7" in s.front.renderer.cmd_tag_map, "button shown")
    before = s.front.attention
    p.collapse()
    now = s.front.attention
    s.expect(
        ("flowing/follow", "unknown"),
        _not_ready(now, before) and s.window.view == "follow",
    )
    same = p.frozen()
    p.collapse(800, 1)
    s.expect((nr, "unknown"), same())
    for name, emit in _ARRIVALS:
        s.backend(emit)
        s.answer()
        p.quiet()
        s.expect((nr, name), same())
    s.backend(lambda port: port.choose(("1", "2")))
    p.quiet()
    s.expect((nr, "request"), same() and not s.front.gate.armed)
    entry = s.window.inputbox
    s.click(entry)
    s.key("Return")
    s.expect((nr, "continue"), same() and s.unanswered())
    s.key("Return", "1")
    s.click_button("7")
    kept = s.window.order.get() == "1"
    s.expect((nr, "answer"), same() and s.unanswered() and kept)
    s.wheel(-3)
    s.drag_scrollbar(40)
    s.key("Prior")
    s.expect((nr, "scroll away"), s.window.view == "follow" and not s.badge())
    s.wheel(5)
    s.key("Next")
    s.expect((nr, "scroll back"), s.window.view == "follow" and not s.badge())
    p.resize()
    now = s.front.attention
    s.settle(lambda: s.front.gate.armed, "choose armed")
    armed = s.front.attention
    committed = p.ends_with("huge 119") and "short 0\nlong 0" in p.transcript()
    s.expect(
        (nr, "grow"),
        committed
        and now.version > before.version + 1
        and armed.request_kind == "choose"
        and s.following(),
    )
    s.key("Return", "2")
    s.expect(
        ("awaiting/follow", "answer"), s.answer() == SubmitChoice(1, 1, "2")
    )
    p.collapse()
    same = p.frozen()
    s.call(lambda port: port.clear("screen"))
    s.call(_text(3, "after"))
    s.call(lambda port: port.set_skip_pauses(True))
    p.quiet()
    s.expect((nr, "clear confirmed"), same())
    s.expect((nr, "skip on"), same())
    p.resize()
    s.expect(
        (nr, "shrink"),
        p.transcript().strip() == "after 0\nafter 1\nafter 2"
        and s.front.gate.skip_requested
        and s.following()
        and s.front.attention.attention == "flowing",
    )
    s.write(5, "unseen")
    p.collapse()
    same = p.frozen()
    s.call(lambda port: port.clear("screen"))
    s.call(_text(2, "later"))
    s.call(lambda port: port.set_skip_pauses(False))
    p.quiet()
    s.expect((nr, "clear unconfirmed"), same())
    s.expect((nr, "skip off"), same() and s.front.gate.skip_requested)
    p.resize()
    s.expect(
        (nr, "narrow"),
        p.transcript().strip() == "later 0\nlater 1"
        and not s.front.gate.skip_requested
        and s.following(),
    )
    p.collapse()
    before = s.front.attention
    s.click(entry, 3)
    recorded = s.front.gate.skip_requested and s.front.attention is before
    s.backend(lambda port: port.pause())
    held = s.unanswered()
    p.resize()
    skipped = s.answer() == Continue(1, 2, skip_pauses=True)
    s.expect(
        (nr, "player skip"), recorded and held and skipped and s.following()
    )


def _finish(port: "ThreadedUiPort") -> None:
    from Script.Protocol import SessionCancelled

    try:
        port.finish("normal")
    except SessionCancelled:
        return


def _exit(
    s: _Session, hide: Callable[[_Probe], None] = _Probe.collapse
) -> None:
    p = _Probe(s)
    s.write(5, "before")
    hide(p)
    before, text = s.front.attention, p.transcript()
    s.backend(lambda port: [_text(1, "flood")(port) for _ in range(2000)])
    p.quiet()
    queued = p.transcript() == text and s.front.attention is before
    finisher = threading.Thread(target=_finish, args=(s.port,))
    finisher.start()
    s.settle(s.closed, "window closed")
    now = s.front.attention
    closed = now.attention == "closed" and now.version == before.version + 1
    s.expect(("notready/follow", "exit"), queued and closed)
    s.port.close()
    finisher.join(5.0)


def _close(s: _Session) -> None:
    from Script.Protocol import Cancel, SessionCancelled

    p = _Probe(s)
    s.write(5, "before")
    p.collapse()
    s.backend(_text(3, "queued"))
    s.answer()
    s.backend(lambda port: port.choose(("1", "2")))
    p.quiet()
    before, text = s.front.attention, p.transcript()
    queued = text.count("queued") == 0 and before.attention == "not_ready"
    sent: list[object] = []
    real = s.port.submit
    s.port.submit = lambda response: sent.append(response) or real(response)
    s.root.tk.eval(s.root.protocol("WM_DELETE_WINDOW"))
    now = s.front.attention
    closed = now.attention == "closed" and now.version == before.version + 1
    cancelled = isinstance(s.answer(), SessionCancelled)
    told = sent == [Cancel(1, "window closed")]
    s.expect(
        ("notready/follow", "exit"),
        queued and closed and s.closed() and cancelled and told,
    )


def _clear(s: _Session, browsing: bool) -> None:
    s.write(_LINES, "old")
    if browsing:
        s.wheel(-2)
    before, ok = s.front.attention, not browsing or s.browsing()
    s.call(lambda port: port.clear("screen"))
    s.write(3, "new")
    cleared = _Probe(s).transcript().strip() == "new 0\nnew 1\nnew 2"
    state = "flowing/browsing" if browsing else "flowing/follow"
    same = s.front.attention is before
    s.expect(
        (state, "clear confirmed"), ok and cleared and same and s.following()
    )


def _browsing_unknown(s: _Session) -> None:
    p = _Probe(s)
    s.write(_LINES, "old")
    s.wheel(-2)
    browsing, before = s.browsing(), s.front.attention
    p.collapse()
    now = s.front.attention
    follow = s.window.view == "follow" and not s.window.badge.winfo_manager()
    s.expect(
        ("flowing/browsing", "unknown"),
        browsing and _not_ready(now, before) and follow,
    )


def _reattach(s: _Session, awaiting: bool, browsing: bool) -> None:
    p = _Probe(s)
    s.write(_LINES, "old")
    if awaiting:
        s.ask(lambda port: port.choose(("1", "2")))
    if browsing:
        s.wheel(-2)
    same = p.frozen()
    ok = not browsing or s.browsing()
    s.port.attach(_TOKEN)
    p.quiet()
    still = same()
    p.side(_text(1, "late"))
    rejected = s.port.pending_exit(s.front._epoch) is None
    state = ("awaiting/" if awaiting else "flowing/") + (
        "browsing" if browsing else "follow"
    )
    s.expect((state, "replay"), ok and still and same() and rejected)
    s.port.close()


def _awaiting(s: _Session, browsing: bool) -> None:
    from Script.Protocol import Pause

    p, state = _Probe(s), "awaiting/" + ("browsing" if browsing else "follow")
    entry = s.window.inputbox

    def resume() -> None:
        if s.window.view == "browsing":
            s.click(s.window.badge)
        s.click(entry)

    asks: tuple[tuple[str, _Emit, Callable[[], None]], ...] = (
        (
            "choose",
            lambda port: port.choose(("1", "2")),
            lambda: s.key("Return", "1"),
        ),
        (
            "text",
            lambda port: port.input_text(8),
            lambda: s.key("Return", "abc"),
        ),
        ("wait", lambda port: port.pause(), resume),
    )
    p.unzoom()
    for kind, ask, reply in asks:
        for confirmed in (True, False):
            s.write(_LINES, f"{kind} page")
            if confirmed:
                s.ask(lambda port: port.pause(skippable=False))
                s.click(entry)
                s.answer()
            if browsing:
                s.wheel(-2)
            s.ask(ask)
            same = p.frozen()
            ok = s.front.attention.request_kind == kind
            ok = ok and (s.browsing() if browsing else s.following())
            label = "clear confirmed" if confirmed else "clear unconfirmed"
            p.side(lambda port: port.clear("screen"))
            s.expect((state, label), ok and same())
            if not confirmed:
                reply()
                s.answer()
                s.settle(lambda: p.transcript().strip() == "", "cleared")
                continue
            for name, emit in _ARRIVALS:
                p.side(emit)
                s.expect((state, name), same())
            for on, name in ((True, "skip on"), (False, "skip off")):
                p.side(lambda port, on=on: port.set_skip_pauses(on))
                s.expect((state, name), same())
            epoch, seq = s.front._epoch, 10_000
            rogue = Pause("session", seq, epoch, seq, skippable=False)
            s.front.presenter.receive([rogue])
            p.quiet()
            s.expect((state, "request"), same())
            reply()
            s.answer()
            s.settle(lambda r=rogue: s.front.gate.request is r, "rogue request")
            released = (
                p.ends_with("huge 119") and "short 0\nlong 0" in p.transcript()
            )
            s.expect((state, "output"), released and s.following())
            s.settle(lambda: s.front.gate.armed, "rogue armed")
            s.click(entry)
            s.settle(lambda: s.front.gate.request is None, "rogue rejected")
        s.write(_LINES, f"{kind} collapse")
        if browsing:
            s.wheel(-2)
        s.ask(ask)
        before, ok = s.front.attention, (
            s.browsing() if browsing else s.following()
        )
        p.collapse()
        now = s.front.attention
        held = s.front.gate.request is not None and not s.front.gate.armed
        follow = (
            s.window.view == "follow" and not s.window.badge.winfo_manager()
        )
        p.resize()
        s.settle(lambda: s.front.gate.armed, "re-armed")
        again = s.front.attention.request_kind == kind
        s.expect(
            (state, "unknown"),
            ok and _not_ready(now, before) and held and follow and again,
        )
        reply()
        s.answer()


SCENARIOS: dict[str, Callable[[_Session], None]] = {
    "notready": _notready,
    "exit": _exit,
    "close": _close,
    "clear-follow": lambda s: _clear(s, False),
    "clear-browsing": lambda s: _clear(s, True),
    "unknown-browsing": _browsing_unknown,
    "awaiting-follow": lambda s: _awaiting(s, False),
    "awaiting-browsing": lambda s: _awaiting(s, True),
    **{
        f"reattach-{a}-{b}": lambda s, a=a, b=b: _reattach(
            s, a == "awaiting", b == "browsing"
        )
        for a in ("flowing", "awaiting")
        for b in ("follow", "browsing")
    },
}
"""
事件队列测试场景名称到驱动函数的映射，包含尺寸未知、退出、关窗、清屏、
浏览态尺寸未知、待答排队与四组重附着共十二个场景。
"""


def run(
    name: str, scenario: Callable[[_Session], None] | None = None
) -> Results:
    """
    在单个真实 Tk 会话中运行指定事件队列场景，并将未捕获异常记入驱动失败项

    参数：
    name (str) -- 场景名称，异常时作失败键，scenario 为 None 时按此名查 SCENARIOS
    scenario (Callable[[_Session], None] | None) -- 替代已登记项运行的场景函数，为 None 时按 name 查 SCENARIOS

    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    with _Session() as session:
        try:
            (scenario or SCENARIOS[name])(session)
        except Exception as error:
            failure = (False, repr(error))
            session.results.setdefault((name, "drive"), []).append(failure)
    return session.results


def attach_results() -> Results:
    """
    在窗口首次显示前附着带挂起选项的会话端口，验证回放文本即时渲染而挂起请求等待尺寸已知后再就绪并可应答

    参数：无

    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    from Script.Protocol import SubmitChoice, ThreadedUiPort

    port = ThreadedUiPort(_TOKEN)
    answers: queue.Queue[object] = queue.Queue()

    def backend() -> None:
        _text(5, "old")(port)
        answers.put(port.choose(("1", "2")))

    threading.Thread(target=backend, daemon=True).start()
    deadline = time.monotonic() + 5.0
    while port.attach(_TOKEN).pending_request is None:
        if time.monotonic() > deadline:
            raise TimeoutError("choice never pending")
        time.sleep(0.01)
    s = _Session(port)
    key: Key = ("notready/follow", "replay")
    try:
        s.start()
        gate, now = s.front.gate, s.front.attention
        replayed = _Probe(s).ends_with("old 4")
        waiting = gate.request is None and not gate.armed
        s.expect(key, replayed and waiting and now.attention == "not_ready")
        s.settle(s.root.winfo_ismapped, "window mapped")
        s.settle(lambda: gate.armed, "replayed choice armed")
        s.key("Return", "2")
        answer = answers.get(timeout=5.0)
        sent = isinstance(answer, SubmitChoice) and answer.raw_value == "2"
        s.expect(key, sent and s.front.attention.request_kind is None)
    except Exception as error:
        s.results.setdefault(("attach", "drive"), []).append(
            (False, repr(error))
        )
    finally:
        s.__exit__()
    return s.results
