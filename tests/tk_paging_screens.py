"""
真实 Tk 窗口下的多屏翻页、清屏停顿与末尾超高图片测试场景模块。

复用 tests.tk_paging 的会话辅助函数，在真实 Tk 窗口中验证跨多屏阅读、清屏等待与末尾超高图片后的分页。
内置四个场景，覆盖超长单行逐屏推进、缩矮后多屏阅读并应答选项、清屏前停顿与跳过直清，
以及末尾无换行超高图片继续后保持分页。
各场景登记在 SCREENS 中，由 tests.tk_paging.run 统一驱动。
"""

from collections.abc import Callable

from tests.tk_paging import (
    _attention,
    _emit,
    _held,
    _inset,
    _lines,
    _resize,
    _top_at_page,
    wide,
)
from tests.tk_session import _Session


def shown(s: _Session) -> set[str]:
    """
    按文本框有效阅读区上下边界与每行完整像素高度，收集当前完整可见的逻辑行文本集合。
    参数：
    s (_Session) -- 当前真实 Tk 测试会话
    返回值类型：set[str] -- 当前在阅读区内完整显示的逻辑行文本集合
    """
    text, inset = s.text, _inset(s)
    bottom = text.winfo_height() - inset
    first = int(text.index("@0,0").split(".")[0])
    last = int(text.index(f"@0,{text.winfo_height()}").split(".")[0])
    lines = set()
    for number in range(first, last + 1):
        box = text.dlineinfo(f"{number}.0")
        span = (f"{number}.0", f"{number + 1}.0")
        height = int(text.tk.call(str(text), "count", "-ypixels", *span))
        if box is not None and box[1] >= inset and box[1] + height <= bottom:
            lines.add(text.get(f"{number}.0", f"{number}.end"))
    return lines


def _walk(s: _Session) -> tuple[list[set[str]], bool]:
    screens, tops = [], []
    for _ in range(40):
        if _attention(s) != "hold_page":
            break
        screens.append(shown(s))
        tops.append(_top_at_page(s))
        s.key("Return")
    return screens, all(tops[:-1])


def _oversized(s: _Session) -> None:
    s.write(3, "unread")
    _emit(s, [wide(s) * (s.text.winfo_height() // 5)])
    s.unanswered()
    s.expect(
        ("flowing/follow", "oversized output"),
        _held(s) and "宽" not in s.text.get("1.0", "end"),
    )
    s.key("Return")
    s.expect(("hold/follow", "oversized output"), _held(s) and _top_at_page(s))
    screens, _ = _walk(s)
    s.expect(
        ("hold/follow", "continue"),
        len(screens) >= 3 and _attention(s) == "flowing" and s.following(),
    )


def _screens(s: _Session) -> None:
    from Script.Protocol import SubmitChoice

    s.write(200, "history", read=True)
    _resize(s, 1000, 900)
    unread = _lines("unread", 30)
    _emit(s, unread)
    s.ask(lambda port: port.choose(("1", "2")))
    _resize(s, 1000, 130)
    page = len(shown(s))
    s.expect(("awaiting/follow", "shrink"), _held(s) and _top_at_page(s))
    screens, tops = _walk(s)
    seen = set().union(*screens)
    s.expect(
        ("hold/follow", "continue"),
        len(screens) >= 3
        and page <= 8
        and set(unread) <= seen
        and tops
        and s.front.gate.armed,
    )
    s.key("Return", "1")
    s.expect(
        ("awaiting/follow", "answer"), s.answer() == SubmitChoice(1, 1, "1")
    )


def _clear(s: _Session) -> None:
    s.write(200, "history", read=True)
    _emit(s, _lines("before clear", 120))
    s.settle(lambda: _attention(s) == "hold_page", "page held")
    s.call(lambda port: port.clear("screen"))
    _emit(s, ["new scene"])
    last = False
    for _ in range(20):
        if "new scene" in s.text.get("1.0", "end"):
            break
        last = "before clear 119" in shown(s) and _held(s)
        s.key("Return")
    s.expect(("hold/follow", "clear"), last)
    s.expect(
        ("hold/follow", "continue"),
        s.text.get("1.0", "end").strip() == "new scene"
        and _attention(s) == "flowing",
    )
    s.click(s.window.inputbox, 3)
    _emit(s, ["skipped"])
    s.call(lambda port: port.clear("screen"))
    _emit(s, ["after skip"])
    s.settle(lambda: "after skip" in s.text.get("1.0", "end"), "skip clear")
    s.expect(
        ("flowing/follow", "clear with skip"),
        s.text.get("1.0", "end").strip() == "after skip",
    )


def _image(s: _Session) -> None:
    import tkinter
    from unittest import mock

    from Script.Core import image_catalog
    from Script.Frontend.Tk import image_cache
    from Script.Protocol import ImageOp

    tall = tkinter.PhotoImage(master=s.text, width=40, height=2400)
    dict.__setitem__(image_cache.image_data, "tall", tall)
    with mock.patch.dict(image_catalog.image_path_data, {"tall": "tall"}):
        s.write(200, "history", read=True)
        _emit(s, [], ImageOp("tall"))
        s.settle(lambda: _attention(s) == "hold_page", "image held")
        s.key("Return")
        s.expect(
            ("hold/follow", "image without newline"),
            _attention(s) == "flowing" and not s.front.pager.queue,
        )
        _emit(s, _lines("after image", 200))
        s.settle(lambda: _attention(s) == "hold_page", "page held after image")
        s.expect(
            ("flowing/follow", "output after image"),
            _held(s) and "after image 199" not in s.text.get("1.0", "end"),
        )
    dict.pop(image_cache.image_data, "tall")


SCREENS: dict[str, Callable[[_Session], None]] = {
    "oversized": _oversized,
    "screens": _screens,
    "clear": _clear,
    "image": _image,
}
"""多屏翻页、清屏停顿与末尾超高图片场景名称到驱动函数的映射，共包含四个真实 Tk 场景。"""
