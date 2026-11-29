"""
真实 Tk 窗口下文本区取消映射与重新映射的测试场景模块。

通过将真实窗口缩至 20x20 触发文本区取消映射（文本区不可显示），复用 tests.tk_inbox.run 执行场景。
内置两个场景，覆盖取消映射时暂存事件、保留挂起请求与重映射恢复，以及取消映射期间端口退出立即关窗。
"""

import time
from collections.abc import Callable

from tests.tk_inbox import _exit, _not_ready, _Probe, _text, run as _run
from tests.tk_session import Results, _Session

_TINY = "20x20"


def _hide(p: _Probe) -> None:
    s, asked = p.s, [0.0]

    def hidden() -> bool:
        if not s.text.winfo_ismapped():
            return True
        if time.monotonic() - asked[0] > 0.5:
            s.root.attributes("-zoomed", False)
            s.root.geometry(_TINY)
            asked[0] = time.monotonic()
        return False

    s.settle(hidden, "text surface unmapped")


def _unmap(s: _Session) -> None:
    from Script.Protocol import SubmitChoice

    p, nr = _Probe(s), "notready/follow"
    s.write(200, "old")
    s.wheel(-2)
    browsing, before = s.browsing(), s.front.attention
    _hide(p)
    now = s.front.attention
    follow = s.window.view == "follow" and not s.window.badge.winfo_manager()
    s.expect(
        ("flowing/browsing", "unmap"),
        browsing and _not_ready(now, before) and follow,
    )
    same = p.frozen()
    s.call(_text(3, "held"))
    s.backend(lambda port: port.choose(("1", "2")))
    s.key("Return", "1")
    held = same() and s.front.gate.request is None and s.unanswered()
    s.expect((nr, "unmap"), held and not s.window.textbox.winfo_ismapped())
    p.resize()
    s.settle(lambda: s.front.gate.armed, "choose armed")
    shown = p.ends_with("held 2") and s.window.order.get() == "1"
    s.expect((nr, "remap"), shown and s.following())
    before = s.front.attention
    _hide(p)
    now = s.front.attention
    held = s.front.gate.request is not None and not s.front.gate.armed
    s.key("Return", "1")
    held = held and s.unanswered() and s.front.attention is now
    s.expect(("awaiting/follow", "unmap"), _not_ready(now, before) and held)
    p.resize()
    s.settle(lambda: s.front.gate.armed, "choose armed again")
    s.key("Return", "2")
    sent = s.answer() == SubmitChoice(1, 1, "2")
    s.expect(("awaiting/follow", "remap"), sent and s.following())


SCENARIOS: dict[str, Callable[[_Session], None]] = {
    "unmap": _unmap,
    "unmap-exit": lambda s: _exit(s, _hide),
}
"""真实取消映射测试场景名称到驱动函数的映射，包含 unmap 与 unmap-exit 两个场景。"""


def run(name: str) -> Results:
    """
    在单个真实 Tk 会话中运行指定名称的文本区取消映射场景，并将未捕获异常记入驱动失败项

    参数：
    name (str) -- SCENARIOS 中登记的场景名称

    返回值类型：Results -- 按 (状态, 输入) 归类的检查结果字典
    """
    return _run(name, SCENARIOS[name])
