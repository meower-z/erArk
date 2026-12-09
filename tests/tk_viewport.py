"""
真实 Tk 窗口下的视口模式测试场景模块。

复用 tests.tk_session._Session 在真实 Tk 窗口与 ThreadedUiPort 上运行视口场景。
内置十二个场景，覆盖流式输出、等待请求、四组浏览态退出、旧行保留与裁剪、
窄窗回底标签布局、待答点按回底聚焦输入框及中英韩三语回底标签。
通过 run 与 failures 按 (状态, 输入) 键汇总检查结果与失败摘要。
"""

import importlib
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest import mock

from tests.tk_session import Results, _Session

if TYPE_CHECKING:
    from Script.Protocol import ThreadedUiPort

_LINES = 200
_BADGE = {
    "zh_CN": "↓最新",
    "en_US": "↓Latest",
    "ko_KR": "↓최신",
}


def _flowing(s: _Session) -> None:
    from Script.Protocol import Continue, SubmitChoice

    entry, start = s.window.inputbox, s.front.attention

    def same() -> bool:
        return s.front.attention is start

    s.write(_LINES, "flow")
    s.expect(("flowing/follow", "output"), s.following() and same())
    end = s.text.index("end-1c")
    s.text.insert("end", "measure\n" * 40)
    s.text.count("1.0", "end", "update", "ypixels")
    kept = s.window.view == "follow"
    s.text.delete(end, "end-1c")
    s.write(5, "fit")
    s.expect(("flowing/follow", "measure"), kept and s.following())
    top = s.top()
    s.wheel(1)
    s.expect(
        ("flowing/follow", "scroll back"), s.following() and s.top() == top
    )
    s.wheel(-1)
    s.expect(("flowing/follow", "scroll away"), s.browsing() and same())
    top = s.top()
    s.wheel(-2, mouse=True)
    s.expect(("flowing/browsing", "scroll away"), s.browsing() and s.above(top))
    top = s.top()
    s.write(20, "more")
    s.expect(("flowing/browsing", "output"), s.browsing(top) and same())
    for on, name in ((True, "skip on"), (False, "skip off")):
        s.call(lambda port, on=on: port.set_skip_pauses(on))
        s.settle(lambda on=on: s.front.gate.skip_requested == on, name)
        s.expect(("flowing/browsing", name), s.browsing(top) and same())
    s.key("Return", "abc")
    kept = s.window.order.get() == "abc"
    s.expect(
        ("flowing/browsing", "answer"), s.browsing(top) and kept and same()
    )
    s.wheel_to_end()
    s.expect(("flowing/browsing", "scroll back"), s.following() and same())
    for act in (
        lambda: s.click(entry),
        lambda: s.key("Return"),
        lambda: s.click(s.window.badge),
    ):
        s.wheel(-2)
        browsing = s.browsing()
        act()
        followed = browsing and s.following() and same()
        s.expect(("flowing/browsing", "continue"), followed)
    s.wheel(-2)
    s.click(entry, 3)
    skip = s.front.gate.skip_requested
    s.expect(("flowing/browsing", "player skip"), skip and s.following())
    s.wheel(-2)
    top = s.top()
    s.ask(lambda port: port.choose(("1", "2")))
    focused = s.root.focus_get() is entry
    now = s.front.attention
    arrived = now.request_kind == "choose" and now.version == start.version + 1
    ok = s.browsing(top) and focused and arrived
    s.expect(("flowing/browsing", "request"), ok)
    s.key("Return", "1")
    sent = s.answer() == SubmitChoice(1, 1, "1")
    s.expect(("awaiting/browsing", "answer"), sent and s.following())
    s.click(entry, 3)
    s.wheel(-2)
    top = s.top()
    skipped = s.call(lambda port: port.pause()) == Continue(1, 2, True)
    s.expect(("flowing/browsing", "request"), skipped and s.browsing(top))
    s.call(lambda port: port.clear("screen"))
    s.write(_LINES, "new")
    s.expect(("flowing/browsing", "clear"), s.following())


def _awaiting(s: _Session) -> None:
    from Script.Protocol import (
        ButtonOp,
        Continue,
        SubmitChoice,
        SubmitText,
        TextOp,
    )

    entry, aw, fo = s.window.inputbox, "awaiting/browsing", "awaiting/follow"
    s.write(_LINES, "wait")
    s.ask(lambda port: port.pause())
    before = s.front.attention

    def same() -> bool:
        return s.front.attention is before

    s.drag_scrollbar(10)
    s.expect((fo, "scroll away"), s.browsing() and s.unanswered() and same())
    for act in (lambda: s.key("Prior"), lambda: s.wheel(-1)):
        top = s.top()
        act()
        s.expect((aw, "scroll away"), s.browsing() and s.above(top) and same())
    for _ in range(50):
        if s.window.view == "follow":
            break
        s.key("Next")
    s.expect((aw, "scroll back"), s.following() and same())
    top = s.top()
    s.wheel(2)
    s.expect((fo, "scroll back"), s.following() and s.top() == top and same())
    s.wheel(-1)
    s.click(entry)
    s.expect((aw, "continue"), s.following() and s.unanswered() and same())
    s.click(entry)
    s.expect((fo, "continue"), s.answer() == Continue(1, 1))

    def choose_under_button(port: "ThreadedUiPort") -> object:
        port.emit_op(ButtonOp("[1]one", "1"))
        port.emit_op(TextOp("\nafter\n" * 4))
        return port.choose(("1", "2"))

    s.ask(choose_under_button)
    before = s.front.attention
    s.wheel(-1)
    s.key("Return")
    s.expect((aw, "continue"), s.following() and s.unanswered() and same())
    s.wheel(-1)
    s.click_button("1")
    sent = s.answer() == SubmitChoice(1, 2, "1", "button")
    s.expect((aw, "answer"), sent and s.following())
    s.ask(lambda port: port.input_text(8))
    s.wheel(-1)
    s.key("Return", "abc")
    sent = s.answer() == SubmitText(1, 3, "abc")
    s.expect((aw, "answer"), sent and s.following())
    s.ask(lambda port: port.pause())
    s.wheel(-1)
    s.click(entry, 3)
    sent = s.answer() == Continue(1, 4, skip_pauses=True)
    s.expect((aw, "player skip"), sent and s.following())
    s.ask(lambda port: port.choose(("1", "2")))
    before = s.front.attention
    s.wheel(-1)
    s.click(entry, 3)
    off = not s.front.gate.skip_requested
    s.expect((aw, "player skip"), off and s.unanswered() and s.following())
    s.key("Return", "2")
    s.expect((fo, "answer"), s.answer() == SubmitChoice(1, 5, "2"))


def _scrollback(s: _Session) -> None:
    from Script.Config import normal_config

    limit = 20
    with mock.patch.object(normal_config.config_normal, "text_hight", limit):
        s.write(150, "old")
        s.middle_drag(100)
        s.expect(("flowing/follow", "scroll away"), s.browsing())
        top, line = s.top(), s.reading()
        s.write(100, "new")
        first = s.text.get("1.0", "1.0 lineend") == "old 0"
        kept = s.browsing(top) and s.reading() == line and first
        s.expect(("flowing/browsing", "output"), kept)
        s.wheel_to_end()
        gone = "old 0\n" not in s.text.get("1.0", "end")
        bounded = s.lines() <= limit * 5 + 2 and gone
        s.expect(("flowing/browsing", "scroll back"), s.following() and bounded)
        s.middle_drag(100)
        line = s.reading()
        s.write(750, "flood")
        first = s.text.get("1.0", "1.0 lineend") == line
        kept = s.browsing() and s.reading() == line and first
        s.expect(("flowing/browsing", "output"), kept)
        s.write(800, "more")
        capped = s.browsing() and s.lines() <= limit * 80
        s.expect(("flowing/browsing", "output"), capped)


def _narrow(s: _Session) -> None:
    entry, badge = s.window.inputbox, s.window.badge
    s.write(_LINES, "narrow")
    s.root.attributes("-zoomed", False)
    s.root.geometry("640x480")
    s.settle(lambda: s.root.winfo_width() == 640, "window narrowed")
    entry.configure(width=4 * int(entry.cget("width")))
    s.wheel(-2)
    x, y = badge.winfo_rootx(), badge.winfo_rooty()
    width, height = badge.winfo_width(), badge.winfo_height()
    whole = (
        width >= badge.winfo_reqwidth() and height >= badge.winfo_reqheight()
    )
    inside = x + width <= s.root.winfo_rootx() + s.root.winfo_width()
    below = y >= s.text.winfo_rooty() + s.text.winfo_height()
    hit = s.root.winfo_containing(x + width // 2, y + height // 2) is badge
    shown = s.browsing() and whole and inside and below and hit
    s.expect(("flowing/follow", "scroll away"), shown)
    s.click(badge)
    s.expect(("flowing/browsing", "continue"), s.following())


def _focus(s: _Session) -> None:
    from Script.Protocol import SubmitChoice

    entry = s.window.inputbox
    prompt = entry.master.grid_slaves(row=0, column=0)[0]
    s.write(_LINES, "focus")
    s.ask(lambda port: port.choose(("1", "2")))
    before = s.front.attention
    for widget in (prompt, entry.master):
        s.wheel(-1)
        browsing = s.browsing()
        s.click(widget)
        focused = s.root.focus_get() is entry and s.following()
        quiet = s.unanswered() and s.front.attention is before
        s.expect(
            ("awaiting/browsing", "continue"), browsing and focused and quiet
        )
    s.key("Return", "1")
    s.expect(
        ("awaiting/follow", "answer"), s.answer() == SubmitChoice(1, 1, "1")
    )


def _badge(s: _Session, language: str) -> None:
    s.write(_LINES, "badge")
    badge = s.window.badge
    before = (
        s.text.winfo_width(),
        s.text.winfo_height(),
        s.window.inputbox.winfo_width(),
        badge.winfo_reqwidth(),
        badge.winfo_reqheight(),
    )
    bottom = s.text.winfo_rooty() + s.text.winfo_height()
    s.wheel(-2)
    after = (
        s.text.winfo_width(),
        s.text.winfo_height(),
        s.window.inputbox.winfo_width(),
        badge.winfo_reqwidth(),
        badge.winfo_reqheight(),
    )
    below = badge.winfo_rooty() >= bottom and after == before
    text = badge.cget("text") == _BADGE[language]
    s.expect(("flowing/follow", "scroll away"), s.browsing() and below and text)


def _language(language: str) -> None:
    from Script.Config import normal_config
    from Script.Core import get_text

    normal_config.config_normal.language = language
    importlib.reload(get_text)


def _exit(s: _Session, awaiting: bool, closer: str) -> None:
    from Script.Protocol import SessionCancelled

    s.write(_LINES, "exit")
    if awaiting:
        s.ask(lambda port: port.choose(("1",)))
    s.wheel(-2)
    browsing, before = s.browsing(), s.front.attention
    if closer == "port":
        s.port.close("exit")
        s.settle(s.closed, "window destroyed")
    else:
        s.root.tk.eval(s.root.protocol("WM_DELETE_WINDOW"))
    cancelled = not awaiting or isinstance(s.answer(), SessionCancelled)
    now = s.front.attention
    closed = now.attention == "closed" and now.version == before.version + 1
    key = ("awaiting/browsing" if awaiting else "flowing/browsing", "exit")
    s.expect(key, browsing and closed and s.closed() and cancelled)


SCENARIOS: dict[str, Callable[[_Session], None]] = {
    "flowing": _flowing,
    "awaiting": _awaiting,
    "exit-flowing-port": lambda s: _exit(s, False, "port"),
    "exit-flowing-window": lambda s: _exit(s, False, "window"),
    "exit-awaiting-port": lambda s: _exit(s, True, "port"),
    "exit-awaiting-window": lambda s: _exit(s, True, "window"),
    "scrollback": _scrollback,
    "narrow": _narrow,
    "focus": _focus,
    **{
        f"badge-{lang}": lambda s, lang=lang: _badge(s, lang) for lang in _BADGE
    },
}
"""视口测试场景名称到驱动函数的映射，包含流式、等待、四组退出、旧行裁剪、窄窗布局、回底聚焦与三语标签共十二个场景。"""


def run(name: str) -> Results:
    """
    在单个真实 Tk 会话中运行指定名称的视口场景，并将未捕获异常记入驱动失败项
    参数：
    name (str) -- SCENARIOS 中登记的场景名称
    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    if name.startswith("badge-"):
        _language(name.removeprefix("badge-"))
    with _Session() as session:
        try:
            SCENARIOS[name](session)
        except Exception as error:
            failure = (False, repr(error))
            session.results.setdefault((name, "drive"), []).append(failure)
    return session.results


def failures(results: Results) -> list[str]:
    """
    从检查结果字典中提取未通过项，每条格式化为一行摘要
    参数：
    results (Results) -- 按 (状态, 输入) 归类的检查结果字典
    返回值类型：list[str] -- 失败项摘要列表，无失败项时为空列表
    """
    return [
        f"{state} / {name}: {detail}"
        for (state, name), checks in results.items()
        for ok, detail in checks
        if not ok
    ]
