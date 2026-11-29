"""
真实 Tk 窗口下的自动分页测试场景模块。

复用 tests.tk_session._Session 在真实 Tk 窗口与 ThreadedUiPort 上运行分页场景。
本模块内置十二个场景，覆盖超页停顿与继续、缩窄停顿与放大恢复、零尺寸回退、
附着回放、满队退出与结束返回、关窗取消、接管关闭以及中英韩三语继续提示。
入口函数 run 同时查找本模块 SCENARIOS 与 tests.tk_paging_screens.SCREENS，
按 (状态, 输入) 键汇总检查结果。
"""

import importlib
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from tests.tk_session import TOKEN, Results, _Session

if TYPE_CHECKING:
    from Script.Protocol import RenderOp, ThreadedUiPort

_CUE = {"zh_CN": "▼继续", "en_US": "▼Continue", "ko_KR": "▼계속"}


def _emit(s: _Session, lines: list[str], *ops: "RenderOp") -> None:
    from Script.Protocol import TextOp

    def emit(port: "ThreadedUiPort") -> None:
        for line in lines:
            port.emit_op(TextOp(f"{line}\n"))
        for op in ops:
            port.emit_op(op)
        port.flush()

    s.call(emit)


def _lines(prefix: str, count: int) -> list[str]:
    return [f"{prefix} {line}" for line in range(count)]


def wide(s: _Session) -> str:
    """
    按文本框当前像素宽度与字体度量生成约占 85% 宽度的全角测试文本行。
    参数：
    s (_Session) -- 当前真实 Tk 测试会话
    返回值类型：str -- 由连续 "宽" 字构成的测试字符串
    """
    from tkinter import font

    glyph = font.Font(root=s.root, font=s.text.cget("font")).measure("宽")
    return "宽" * int(0.85 * s.text.winfo_width() / glyph)


def _attention(s: _Session) -> str:
    return s.front.attention.attention


def _inset(s: _Session) -> int:
    names = ("bd", "highlightthickness", "pady")
    return sum(int(str(s.text.cget(name))) for name in names)


def _lines_box(s: _Session) -> tuple[tuple | None, tuple | None]:
    from Script.Frontend.Tk.surface import PAGE_MARK

    return s.text.dlineinfo(PAGE_MARK), s.text.dlineinfo("end-1c")


def _whole_page(s: _Session) -> bool:
    (first, last), inset = _lines_box(s), _inset(s)
    if first is None or last is None:
        return False
    bottom = s.text.winfo_height() - inset
    return inset <= first[1] and last[1] + last[3] <= bottom


def _top_at_page(s: _Session) -> bool:
    (first, last), inset = _lines_box(s), _inset(s)
    bottom = s.text.winfo_height() - inset
    cut = last is None or last[1] + last[3] > bottom
    return first is not None and first[1] == inset and cut


def _held(s: _Session, cue: str = "▼继续") -> bool:
    now = s.front.attention
    shown = s.window.cue.cget("text") == cue and s.window.cue.winfo_ismapped()
    return (
        now.attention == "hold_page"
        and now.actions == ("continue",)
        and shown
        and not s.front.gate.armed
    )


def _release(s: _Session) -> None:
    for _ in range(40):
        if _attention(s) != "hold_page":
            return
        s.key("Return")


def _resize(s: _Session, width: int, height: int) -> None:
    s.root.attributes("-zoomed", False)
    for _ in range(20):
        s.root.geometry(f"{width}x{height}")
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            s.root.update()
            if (s.root.winfo_width(), s.root.winfo_height()) == (width, height):
                s.root.update()
                return
            time.sleep(0.01)
    raise TimeoutError(f"window not resized to {width}x{height}")


def _paging(s: _Session) -> None:
    from Script.Protocol import ButtonOp, Choose, SubmitChoice, TextOp

    entry, bar = s.window.inputbox, s.window.scrollbar
    before, during = s.front.attention, []
    scrolled = bar.set

    def watch(first: float | str, last: float | str) -> None:
        during.append(s.window.measuring)
        scrolled(first, last)

    bar.set = watch
    units = [
        (TextOp(f"unit {i} "), ButtonOp(f"[{i}]\n", str(i))) for i in range(200)
    ]
    s.call(
        lambda port: [port.emit_op(op) for unit in units for op in unit]
        and port.flush()
    )
    s.settle(lambda: _attention(s) == "hold_page", "page held")
    text = s.text.get("1.0", "end-1c")
    held = next(i for i in range(200) if f"unit {i} " not in text)
    shown = (
        text.endswith(f"[{held - 1}]\n")
        and str(held) not in s.front.renderer.cmd_tag_map
    )
    paged = (
        s.front.attention.version == before.version + 1
        and _held(s)
        and s.following()
    )
    s.expect(
        ("flowing/follow", "overflow output"),
        paged and _whole_page(s) and shown,
    )
    page = s.front.attention
    s.backend(
        lambda port: port.emit_op(TextOp("after\n")) or port.choose(("1", "2"))
    )
    quiet = (
        s.unanswered()
        and s.front.attention is page
        and "after" not in s.text.get("1.0", "end")
    )
    s.expect(
        ("hold/follow", "request"),
        quiet and isinstance(s.front.pager.queue[-1], Choose),
    )
    s.key("Return", "1")
    kept = s.window.order.get() == "1" and s.front.attention is page
    s.expect(("hold/follow", "answer"), kept and s.unanswered())
    s.key("Return")
    moved = (
        s.front.attention.seq == page.seq + 1
        and f"unit {held} " in s.text.get("1.0", "end")
        and len(during) > 0
        and not any(during)
    )
    s.expect(
        ("hold/follow", "continue"), moved and _whole_page(s) and s.following()
    )
    for _ in range(10):
        if _attention(s) == "awaiting_backend":
            break
        s.click(s.text)
    armed = (
        s.front.gate.armed
        and "after" in s.text.get("1.0", "end")
        and s.root.focus_get() is entry
    )
    s.expect(
        ("hold/follow", "continue"), armed and s.window.cue.cget("text") == ""
    )
    s.key("Return", "1")
    s.expect(
        ("awaiting/follow", "answer"), s.answer() == SubmitChoice(1, 1, "1")
    )
    _browsing(s)


def _browsing(s: _Session) -> None:
    from Script.Protocol import Continue

    s.write(10, "fill", read=True)
    s.wheel(-2)
    top = s.top()
    _emit(s, _lines("burst", 200))
    s.settle(lambda: _attention(s) == "hold_page", "page held while browsing")
    s.expect(
        ("flowing/browsing", "overflow output"), s.browsing(top) and _held(s)
    )
    page = s.front.attention
    _emit(s, _lines("late", 3))
    s.backend(lambda port: port.pause())
    s.unanswered()
    s.expect(
        ("hold/browsing", "output"),
        s.browsing(top) and s.front.attention is page,
    )
    s.key("Return")
    s.expect(
        ("hold/browsing", "continue"),
        s.following() and s.front.attention is page and _held(s),
    )
    s.wheel(-2)
    s.expect(
        ("hold/follow", "scroll away"),
        s.browsing() and s.front.attention is page,
    )
    s.wheel_to_end()
    s.expect(
        ("hold/browsing", "scroll back"),
        s.following() and s.front.attention is page,
    )
    s.wheel(-2)
    s.click(s.window.inputbox, 3)
    skipped = s.answer() == Continue(1, 2, skip_pauses=True)
    s.settle(lambda: "late 2" in s.text.get("1.0", "end"), "skip drained")
    drained = (
        _attention(s) == "flowing"
        and s.front.gate.skip_requested
        and not s.front.pager.queue
    )
    s.expect(
        ("hold/browsing", "player skip"), skipped and drained and s.following()
    )
    s.call(lambda port: port.set_skip_pauses(False))
    s.write(5, "kept")
    s.key("Return")
    s.wheel(-2)
    s.call(lambda port: port.clear("screen"))
    s.settle(lambda: "kept" not in s.text.get("1.0", "end"), "cleared")
    s.expect(
        ("flowing/browsing", "clear"),
        s.following() and _attention(s) == "flowing",
    )
    _emit(s, _lines("before clear", 200))
    s.settle(lambda: _attention(s) == "hold_page", "page held before clear")
    s.call(lambda port: port.clear("screen"))
    _emit(s, ["new scene"])
    s.unanswered()
    queued = "before clear 0" in s.text.get(
        "1.0", "end"
    ) and "new scene" not in s.text.get("1.0", "end")
    s.expect(("hold/follow", "clear"), queued and _held(s))
    for _ in range(10):
        s.key("Return")
        if "new scene" in s.text.get("1.0", "end"):
            break
    cleared = (
        s.text.get("1.0", "end").strip() == "new scene"
        and _attention(s) == "flowing"
    )
    s.expect(("hold/follow", "continue"), cleared)


def _resizing(s: _Session) -> None:
    from Script.Protocol import SubmitChoice

    s.write(200, "history", read=True)
    _resize(s, 1000, 900)
    s.write(25, "unread")
    _resize(s, 1000, 300)
    s.expect(("flowing/follow", "shrink"), _held(s) and _top_at_page(s))
    _resize(s, 1000, 900)
    s.expect(
        ("hold/follow", "grow"), _attention(s) == "flowing" and s.following()
    )
    s.key("Return")
    _emit(s, [wide(s)] * 40)
    _resize(s, 640, 900)
    s.expect(("flowing/follow", "narrow"), _held(s) and _top_at_page(s))
    _release(s)
    s.write(20, "unread")
    s.ask(lambda port: port.choose(("1", "2")))
    _resize(s, 640, 300)
    s.expect(("awaiting/follow", "shrink"), _held(s) and _top_at_page(s))
    _resize(s, 1000, 900)
    s.expect(("hold/follow", "grow"), s.front.gate.armed and s.following())
    s.key("Return", "2")
    s.expect(
        ("awaiting/follow", "answer"), s.answer() == SubmitChoice(1, 1, "2")
    )


def _fallback(s: _Session) -> None:
    from Script.Protocol import SubmitChoice

    s.write(200, "history", read=True)
    before = s.front.attention
    s.text.event_generate("<Configure>", width=1, height=1)
    s.expect(
        ("flowing/follow", "zero size"),
        s.front.pager.layout is None and s.front.attention is before,
    )
    _emit(s, _lines("collapsed", 200))
    s.settle(
        lambda: "collapsed 199" in s.text.get("1.0", "end"), "fallback commits"
    )
    s.expect(
        ("flowing/follow", "output in fallback"), s.front.attention is before
    )
    s.ask(lambda port: port.choose(("1", "2")))
    s.expect(
        ("awaiting/follow", "zero size"), _attention(s) == "awaiting_backend"
    )
    _resize(s, 1000, 600)
    s.expect(("awaiting/follow", "valid size"), _held(s) and _top_at_page(s))
    _release(s)
    s.expect(("hold/follow", "continue"), s.front.gate.armed and s.following())
    s.key("Return", "1")
    s.expect(
        ("awaiting/follow", "answer"), s.answer() == SubmitChoice(1, 1, "1")
    )


def _close(s: _Session, closer: str) -> None:
    from Script.Protocol import Cancel, SessionCancelled

    s.write(200, "history", read=True)
    if closer == "awaiting":
        s.ask(lambda port: port.choose(("1",)))
    else:
        s.backend(
            lambda port: [
                port.emit_op(_text(f"flood {i}\n")) or port.flush()
                for i in range(3000)
            ]
        )
        s.settle(
            lambda: _attention(s) == "hold_page" and not s.front.pager.room(),
            "queue full",
        )
    before, sent, drawn = s.front.attention, [], []
    submit, render = s.port.submit, s.front.renderer.render
    s.port.submit = lambda response: sent.append(response) or submit(response)
    s.front.renderer.render = lambda op: drawn.append(op) or render(op)
    ended: list[object] = []
    if closer == "finish":
        port = s.port
        threading.Thread(
            target=lambda: ended.append(port.finish("normal")), daemon=True
        ).start()
    elif closer == "exit":
        s.port.close("exit")
    elif closer == "window":
        s.root.tk.eval(s.root.protocol("WM_DELETE_WINDOW"))
    else:
        s.port.attach(TOKEN)
    s.settle(s.closed, "window destroyed")
    deadline = time.monotonic() + 5
    while closer == "finish" and not ended and time.monotonic() < deadline:
        time.sleep(0.01)
    now = s.front.attention
    closed = now.attention == "closed" and now.version == before.version + 1
    dropped = not s.front.pager.queue and not drawn
    cancel = sent == (
        [Cancel(1, "window closed")] if closer == "window" else []
    )
    state = "awaiting/follow" if closer == "awaiting" else "hold/follow"
    name = {"window": "exit", "awaiting": "takeover"}.get(closer, closer)
    finished = ended == ([None] if closer == "finish" else [])
    s.expect((state, name), closed and dropped and cancel and finished)
    if closer in ("exit", "window"):
        s.expect((state, name), isinstance(s.answer(), SessionCancelled))


def _text(text: str) -> "RenderOp":
    from Script.Protocol import TextOp

    return TextOp(text)


def _cue(s: _Session, language: str) -> None:
    s.write(200, "history", read=True)
    _resize(s, 640, 480)
    s.window.inputbox.focus_force()
    _emit(s, _lines("cue", 200))
    s.settle(lambda: _attention(s) == "hold_page", "page held")
    cue, entry = s.window.cue, s.window.inputbox
    s.wheel(-1)
    x, y = cue.winfo_rootx(), cue.winfo_rooty()
    width, height = cue.winfo_width(), cue.winfo_height()
    whole = width >= cue.winfo_reqwidth() and height >= cue.winfo_reqheight()
    inside = x + width <= s.root.winfo_rootx() + s.root.winfo_width()
    hit = s.root.winfo_containing(x + width // 2, y + height // 2) is cue
    badge = s.window.badge.winfo_ismapped()
    focus = s.root.focus_get() is entry
    s.expect(
        ("hold/browsing", "cue"),
        _held(s, _CUE[language])
        and whole
        and inside
        and hit
        and badge
        and focus,
    )
    s.click(cue)
    s.expect(
        ("hold/browsing", "continue"),
        s.following() and _held(s, _CUE[language]),
    )


def _attach(port: "ThreadedUiPort") -> Results:
    from Script.Protocol import SubmitChoice

    answers: list[object] = []

    def prelude() -> None:
        from Script.Protocol import TextOp

        for line in _lines("replay", 200):
            port.emit_op(TextOp(f"{line}\n"))
        port.flush()
        answers.append(port.choose(("1", "2")))

    worker = threading.Thread(target=prelude, daemon=True)
    worker.start()
    time.sleep(0.5)
    with _Session(port) as s:
        s.settle(s.following, "following after replay")
        replayed = (
            "replay 199" in s.text.get("1.0", "end") and s.front.gate.armed
        )
        s.expect(
            ("flowing/follow", "attach replay"),
            replayed and s.following() and _attention(s) == "awaiting_backend",
        )
        s.key("Return", "1")
        worker.join(5)
        s.expect(
            ("awaiting/follow", "answer"), answers == [SubmitChoice(1, 1, "1")]
        )
    return s.results


SCENARIOS: dict[str, Callable[[_Session], None]] = {
    "paging": _paging,
    "resize": _resizing,
    "fallback": _fallback,
    "attach": lambda s: None,
    **{
        f"close-{c}": lambda s, c=c: _close(s, c)
        for c in ("exit", "finish", "window", "takeover", "awaiting")
    },
    **{f"cue-{lang}": lambda s, lang=lang: _cue(s, lang) for lang in _CUE},
}
"""本模块内置的十二个真实 Tk 自动分页测试场景名称到驱动函数的映射。"""


def run(name: str) -> Results:
    """
    在单个真实 Tk 会话中运行指定名称的自动分页场景，并将未捕获异常记入驱动失败项。
    参数：
    name (str) -- SCENARIOS 或 tests.tk_paging_screens.SCREENS 中登记的场景名称
    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    from Script.Protocol import ThreadedUiPort

    if name.startswith("cue-"):
        from Script.Config import normal_config
        from Script.Core import get_text

        normal_config.config_normal.language = name.removeprefix("cue-")
        importlib.reload(get_text)
    if name == "attach":
        try:
            return _attach(ThreadedUiPort(TOKEN))
        except Exception as error:
            return {(name, "drive"): [(False, repr(error))]}
    from tests.tk_paging_screens import SCREENS

    with _Session() as session:
        try:
            {**SCENARIOS, **SCREENS}[name](session)
        except Exception as error:
            session.results.setdefault((name, "drive"), []).append(
                (False, repr(error))
            )
    return session.results
