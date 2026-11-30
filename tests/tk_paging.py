"""
真实 Tk 窗口下的自动分页核心场景驱动与运行模块。
覆盖绘制期输入拦截、菜单块与单按钮判定、清屏前停顿、隐藏重显、草稿保留及多语言续页提示场景。
同时覆盖满队列退出、控制权接管、流式与等待态即时关窗以及重连历史回放裁剪场景。
"""

import contextlib
import importlib
import threading
import time
import tkinter
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING
from unittest import mock

from tests.tk_session import TOKEN, Results, _Session

if TYPE_CHECKING:
    from Script.Protocol import BackendEvent, RenderOp, ThreadedUiPort

CUE = {"zh_CN": "▼继续", "en_US": "▼Continue", "ko_KR": "▼계속"}
"""中英韩三种语言配置下续页提示标签的预期文本映射。"""


def emit(s: _Session, *ops: "RenderOp", then: str = "") -> None:
    """在后台线程中依次发送渲染操作并刷新端口，可选随后调用指定端口方法。"""

    def run(port: "ThreadedUiPort") -> object:
        for op in ops:
            port.emit_op(op)
        port.flush()
        return getattr(port, then)() if then else None

    s.backend(run)


def lines(count: int, word: str = "line") -> tuple["RenderOp", ...]:
    """构造指定数量带序号换行文本的 `TextOp` 元组。"""
    from Script.Protocol import TextOp

    return tuple(TextOp(f"{word} {n}\n") for n in range(count))


def attention(s: _Session) -> str:
    """返回会话前端当前注意力投影中的状态名称。"""
    return s.front.attention.attention


def wait_for(s: _Session, state: str) -> None:
    """推进事件循环直到会话前端注意力状态等于给定值。"""
    s.settle(lambda: attention(s) == state, state)


def turn(s: _Session, widget: "tkinter.Misc | None" = None) -> None:
    """左键点击指定控件（默认指令输入框）并等待前端注意力确认序号递增。"""
    seq = s.front.attention.seq
    s.click(widget or s.window.inputbox)
    s.settle(lambda: s.front.attention.seq > seq, "page turned")


def shows(s: _Session, text: str) -> bool:
    """判断给定文本是否已出现在会话文本框的当前内容中。"""
    return text in s.text.get("1.0", "end")


def page_lines(s: _Session) -> int:
    """通过临时插入并删除探测行计算当前文本框每屏可容纳的普通文本行数。"""
    end = s.text.index("end-1c")
    s.text.insert("end", "probe\n")
    line = s.text.count(end, "end-1c", "update", "ypixels")
    s.text.delete(end, "end-1c")
    inner = s.text.winfo_height() - 2 * (
        int(s.text.cget("highlightthickness")) + int(s.text.cget("pady"))
    )
    return inner // ((line[0] if isinstance(line, tuple) else line) or 1)


def stale_inputs(s: _Session, delay: float) -> list[str]:
    """
    包装分页器的接收与续页方法，在进入绘制等待阶段时延迟发送左键点击与回车，
    并记录续页回调期间的阶段类型名。
    """
    from Script.Frontend.Tk.page_model import Settling

    pager, seen, fired = s.front.pager, [], []
    receive, proceed = pager.receive, pager.proceed
    entry = s.window.inputbox

    def slow_receive(events: "Iterable[BackendEvent]") -> None:
        receive(events)
        if isinstance(pager.phase, Settling) and not fired:
            fired.append(pager.phase)
            time.sleep(delay)
            entry.focus_force()
            entry.event_generate("<ButtonPress-1>", x=2, y=2, when="tail")
            entry.event_generate("<Return>", when="tail")

    def watched() -> None:
        seen.append(type(pager.phase).__name__)
        proceed()

    mock.patch.object(pager, "receive", slow_receive).start()
    mock.patch.object(pager, "proceed", watched).start()
    return seen


def _fence_page(s: _Session) -> None:
    seen = stale_inputs(s, 0.3)
    emit(s, *lines(100))
    wait_for(s, "hold_page")
    s.unanswered()
    fenced = seen == ["Settling", "Settling"] and s.front.attention.seq == 0
    s.expect(("settling/page", "stale click and enter"), fenced)
    count = page_lines(s)
    held = shows(s, f"line {count - 1}\n") and not shows(s, f"line {count}\n")
    s.expect(("settling/page", "held text"), held)
    turn(s)
    s.expect(
        ("hold_page", "click"), seen[2:] == ["Armed"] and shows(s, "line 99")
    )


def _fence_wait(s: _Session) -> None:
    from Script.Protocol import Continue

    seen = stale_inputs(s, 0.3)
    emit(s, *lines(3), then="pause")
    wait_for(s, "awaiting_backend")
    quiet = s.unanswered() and seen == ["Settling", "Settling"]
    s.expect(("settling/wait", "stale click and enter"), quiet)
    s.click(s.window.inputbox)
    s.expect(("awaiting/wait", "click"), s.answer() == Continue(1, 1))


def _menu(s: _Session, clear: bool, count: int) -> None:
    from Script.Protocol import ButtonOp, SubmitChoice

    buttons = [ButtonOp(f"[{n}] option {n}\n", str(n)) for n in range(100)]
    s.write(count, "story", read=clear)
    before = s.front.attention.seq

    def menu(port: "ThreadedUiPort") -> object:
        if clear:
            port.clear("screen")
        for button in buttons:
            port.emit_op(button)
        return port.choose(tuple(str(n) for n in range(100)))

    s.backend(menu)
    if not clear:
        wait_for(s, "hold_page")
        story = shows(s, f"story {count - 1}")
        empty = not s.front.renderer.cmd_tag_map and story
        key = "menu after story" if count > 3 else "menu after short story"
        s.expect(("hold_page", key), empty)
        turn(s)
    wait_for(s, "awaiting_backend")
    live = len(s.front.renderer.cmd_tag_map) == 100
    turns = s.front.attention.seq - before
    key = "menu after clear" if clear else "menu after turn"
    s.expect(("awaiting/choose", key), live and turns == (0 if clear else 1))
    s.click_button("99")
    sent = s.answer() == SubmitChoice(1, 1, "99", "button")
    s.expect(("awaiting/choose", "click last button"), sent)


def _pre_clear(s: _Session) -> None:
    from Script.Protocol import Continue, SubmitChoice

    def story(port: "ThreadedUiPort") -> None:
        for op in lines(5, "story"):
            port.emit_op(op)
        port.clear("screen")

    s.call(story)
    wait_for(s, "hold_page")
    s.expect(("hold_page", "clear waits"), shows(s, "story 4"))
    turn(s)
    s.settle(lambda: not shows(s, "story 4"), "cleared")
    s.expect(("hold_page", "click clears"), attention(s) == "flowing")
    for ask, reply, answer in (
        ("pause", "", Continue(1, 1)),
        ("choose", "1", SubmitChoice(1, 2, "1")),
    ):

        def asked(port: "ThreadedUiPort", ask: str = ask) -> object:
            for op in lines(5, ask):
                port.emit_op(op)
            if ask == "pause":
                return port.pause()
            return port.choose(("1",))

        s.ask(asked)
        version = s.front.attention.version
        s.key("Return", reply)
        replied = s.answer() == answer
        s.call(lambda port: port.clear("screen"))
        s.settle(lambda ask=ask: not shows(s, f"{ask} 4"), "cleared")
        once = s.front.attention.version == version + 1
        s.expect((f"awaiting/{ask}", "answer then clear"), replied and once)


def _hidden(s: _Session) -> None:
    count = page_lines(s) + 5
    s.root.withdraw()
    s.settle(lambda: not s.text.winfo_ismapped(), "withdrawn")
    s.write(count, "hidden")
    s.expect(("fallback", "output"), attention(s) == "flowing")
    s.root.deiconify()
    s.settle(s.text.winfo_ismapped, "mapped")
    emit(s, *lines(1, "after"))
    wait_for(s, "hold_page")
    first = s.text.get("@0,0", "@0,0 lineend") == "hidden 0"
    s.expect(("fallback", "mapped again"), first and not shows(s, "after 0"))


def _draft(s: _Session) -> None:
    from Script.Protocol import Continue

    entry = s.window.inputbox
    emit(s, *lines(page_lines(s) + 1), then="pause")
    wait_for(s, "hold_page")
    s.key("Return", "draft")
    kept = attention(s) == "hold_page" and entry.get() == "draft"
    s.expect(("hold_page", "enter with draft"), kept)
    turn(s, s.text)
    s.expect(("hold_page", "click with draft"), entry.get() == "draft")
    s.settle(lambda: s.front.pager.request is not None, "armed")
    s.key("Return", "draft")
    quiet = s.unanswered() and entry.get() == "draft"
    s.expect(("awaiting/wait", "enter with draft"), quiet)
    s.click(s.text)
    sent = s.answer() == Continue(1, 1) and entry.get() == "draft"
    s.expect(("awaiting/wait", "click with draft"), sent)


def _exit_full(s: _Session, closer: str) -> None:
    from Script.Protocol import SessionCancelled

    def flood(port: "ThreadedUiPort") -> object:
        for op in lines(3000):
            port.emit_op(op)
            port.flush()
        return "flooded"

    s.backend(flood)
    wait_for(s, "hold_page")
    s.settle(lambda: s.front.pager.room() <= 0, "queue full")
    blocked = s.unanswered()
    version = s.front.attention.version
    finisher = threading.Thread(target=s.port.finish, args=("normal",))
    if closer == "window":
        s.root.tk.eval(s.root.protocol("WM_DELETE_WINDOW"))
    else:
        finisher.start()
    s.settle(s.closed, "window destroyed")
    cancelled = isinstance(s.answer(), SessionCancelled)
    if closer == "finish":
        finisher.join(5)
    returned = not finisher.is_alive()
    now = s.front.attention
    closed = now.attention == "closed" and now.version == version + 1
    ok = blocked and cancelled and returned and closed
    s.expect(("hold_page", f"{closer} on full queue"), ok)


def _takeover(s: _Session) -> None:
    emit(s, *lines(100))
    wait_for(s, "hold_page")
    version = s.front.attention.version
    epoch = s.port.attach(TOKEN).controller_epoch
    s.settle(s.closed, "window destroyed")
    now = s.front.attention
    closed = now.attention == "closed" and now.version == version + 1
    s.expect(("hold_page", "takeover"), closed and s.port.controls(epoch))
    s.port.detach(epoch)


def _takeover_input(s: _Session) -> None:
    from Script.Protocol import Continue

    s.ask(lambda port: port.pause())
    version = s.front.attention.version
    epoch = s.port.attach(TOKEN).controller_epoch
    s.window.inputbox.focus_force()
    s.window.inputbox.event_generate("<Return>")
    gone = s.closed()
    now = s.front.attention
    closed = now.attention == "closed" and now.version == version + 1
    s.expect(("awaiting/wait", "takeover then enter"), gone and closed)
    s.port.submit(Continue(epoch, 1))
    s.answer()
    s.port.detach(epoch)


def _close_now(s: _Session, awaiting: bool) -> None:
    from Script.Protocol import SessionCancelled

    s.write(3, "close")
    if awaiting:
        s.ask(lambda port: port.choose(("1",)))
    version = s.front.attention.version
    s.root.tk.eval(s.root.protocol("WM_DELETE_WINDOW"))
    gone = s.closed()
    cancelled = not awaiting or isinstance(s.answer(), SessionCancelled)
    now = s.front.attention
    closed = now.attention == "closed" and now.version == version + 1
    key = ("awaiting/choose" if awaiting else "flowing", "window close")
    s.expect(key, gone and cancelled and closed)


def _lone_button(s: _Session) -> None:
    from Script.Protocol import ButtonOp

    emit(s, *lines(3), ButtonOp("[1]one", "1"))
    s.settle(lambda: "1" in s.front.renderer.cmd_tag_map, "button drawn")
    drawn = attention(s) == "flowing" and shows(s, "line 2")
    s.expect(("flowing", "lone button"), drawn)


def _replay(s: _Session) -> None:
    from Script.Config import normal_config

    cap = normal_config.config_normal.text_hight * 10
    first = s.text.get("1.0", "1.0 lineend") != "old 0"
    kept = shows(s, "old 199") and s.lines() <= cap and first
    s.expect(("flowing", "replay trims history"), kept)


def _replay_port() -> "ThreadedUiPort":
    from Script.Protocol import ThreadedUiPort

    port = ThreadedUiPort(TOKEN)
    for op in lines(200, "old"):
        port.emit_op(op)
    port.flush()
    return port


def _cue(s: _Session, language: str) -> None:
    cue = s.window.cue
    s.root.attributes("-zoomed", False)
    for _ in range(20):
        s.root.geometry("640x480")
        s.root.update()
        if s.root.winfo_width() == 640:
            break
        time.sleep(0.5)
    emit(s, *lines(100))
    wait_for(s, "hold_page")
    s.root.update_idletasks()
    whole = cue.winfo_width() >= cue.winfo_reqwidth() > 0
    right = cue.winfo_rootx() + cue.winfo_width()
    inside = right <= s.root.winfo_rootx() + s.root.winfo_width()
    below = cue.winfo_rooty() >= s.text.winfo_rooty() + s.text.winfo_height()
    text = cue.cget("text") == CUE[language]
    shown = cue.winfo_ismapped() and whole and inside and below and text
    s.expect(("hold_page", f"cue {language}"), shown)
    s.click(s.window.inputbox, 3)
    s.settle(lambda: attention(s) == "flowing", "skipped")
    s.expect(("flowing", f"cue {language} hidden"), cue.cget("text") == "")


def _language(language: str) -> None:
    from Script.Config import normal_config
    from Script.Core import get_text

    normal_config.config_normal.language = language
    importlib.reload(get_text)


def _small_port() -> "ThreadedUiPort":
    from Script.Protocol import ThreadedUiPort

    return ThreadedUiPort(TOKEN, capacity=8)


SCENARIOS: dict[str, Callable[[_Session], None]] = {
    "fence-page": _fence_page,
    "fence-wait": _fence_wait,
    "menu-turn": lambda s: _menu(s, False, page_lines(s)),
    "menu-short": lambda s: _menu(s, False, 3),
    "menu-clear": lambda s: _menu(s, True, page_lines(s)),
    "pre-clear": _pre_clear,
    "hidden": _hidden,
    "draft": _draft,
    "exit-finish": lambda s: _exit_full(s, "finish"),
    "exit-window": lambda s: _exit_full(s, "window"),
    "takeover": _takeover,
    "takeover-input": _takeover_input,
    "close-flowing": lambda s: _close_now(s, False),
    "close-awaiting": lambda s: _close_now(s, True),
    "lone-button": _lone_button,
    "replay": _replay,
    **{f"cue-{lang}": lambda s, lang=lang: _cue(s, lang) for lang in CUE},
}
"""自动分页核心测试场景名称到驱动函数的映射。"""


def run(name: str, scenarios: dict[str, Callable[[_Session], None]]) -> Results:
    """
    在独立真实 Tk 会话中运行指定场景，按场景名准备语言配置、小容量端口或重连历史端口。
    将未捕获异常以及会话结束后主窗口仍未销毁的情况记为失败项并返回检查结果。
    """
    from Script.Config import normal_config

    if name.startswith("cue-"):
        _language(name.removeprefix("cue-"))
    port = _small_port() if name.startswith("exit-") else None
    short = contextlib.nullcontext()
    if name == "replay":
        port = _replay_port()
        short = mock.patch.object(normal_config.config_normal, "text_hight", 5)
    with short, _Session(port) as session:
        try:
            scenarios[name](session)
        except Exception as error:
            failure = (False, repr(error))
            session.results.setdefault((name, "drive"), []).append(failure)
    if not session.closed():
        session.results[(name, "teardown")] = [(False, "root still alive")]
    return session.results
