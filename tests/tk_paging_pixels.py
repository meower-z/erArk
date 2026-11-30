"""
真实 Tk 窗口下按像素度量的自动分页场景驱动模块。
覆盖超屏长文本与高图逐屏步进、样式放大溢出、旧行裁剪保护与超屏触底保持浏览场景。
同时覆盖窗口缩小后按新屏高步进，以及空行位于菜单或超屏长文本之前时不触发停顿的场景。
"""

import time
import tkinter
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest import mock

from tests.tk_paging import attention, emit, lines, page_lines, turn, wait_for
from tests.tk_session import _Session

if TYPE_CHECKING:
    from Script.Protocol import ThreadedUiPort


def pixels(s: _Session, first: str, last: str) -> int:
    """测量文本框两个索引位置之间的纵向像素距离。"""
    value = s.text.count(first, last, "update", "ypixels")
    return (value[0] if isinstance(value, tuple) else value) or 0


def edge(s: _Session) -> int:
    """计算文本框单侧边框、高亮框与纵向内边距的像素总和。"""
    keys = ("borderwidth", "highlightthickness", "pady")
    return sum(int(s.text.cget(key)) for key in keys)


def page(s: _Session) -> int:
    """返回文本框当前单屏可用于绘制内容的内区像素高度。"""
    return s.text.winfo_height() - 2 * edge(s)


def top(s: _Session) -> int:
    """计算当前视口顶端相对文档起点的纵向像素偏移。"""
    first = s.text.index("@0,0")
    info = s.text.dlineinfo(first)
    assert info is not None
    return pixels(s, "1.0", first) + edge(s) - info[1]


def unread_top(s: _Session) -> int:
    """计算未读标记所在位置相对文档起点的纵向像素偏移。"""
    return pixels(s, "1.0", "unread")


def end(s: _Session) -> int:
    """计算文档起点到末行实际内容末尾的纵向像素高度，排除尾换行后的空显示行。"""
    last = "end-1c" if s.text.get("end-2c") == "\n" else "end"
    return pixels(s, "1.0", last)


def step_through(s: _Session) -> list[int]:
    """持续等待停顿就绪并点击翻页直到离开分页停顿，返回每次停顿时的视口顶部像素偏移列表。"""
    from Script.Frontend.Tk.page_model import Armed, Settling

    tops = []
    while True:
        s.settle(
            lambda: not isinstance(s.front.pager.phase, Settling), "settled"
        )
        if s.front.pager.phase != Armed("page"):
            return tops
        tops.append(top(s))
        turn(s)


def stepped(s: _Session, tops: list[int], start: int) -> bool:
    """判断翻页记录是否从起点按整屏高度严格步进，且末页底部恰好对齐内容末尾。"""
    h = page(s)
    gaps = [b - a for a, b in zip(tops, tops[1:], strict=False)]
    whole = top(s) <= tops[-1] + h and top(s) + h == end(s)
    return tops[0] == start and gaps == [h] * len(gaps) and whole


def tall_image(s: _Session, name: str, extra: int) -> None:
    """创建高度超过两屏的测试图片并写入图片缓存供场景使用。"""
    from Script.Frontend.Tk import image_cache

    height = 2 * page(s) + extra
    image = tkinter.PhotoImage(master=s.root, width=40, height=height)
    image_cache.image_data[name] = image


def _long_line(s: _Session, then_lines: bool) -> None:
    from Script.Protocol import TextOp

    emit(s, TextOp("word " * 10000))
    wait_for(s, "hold_page")
    tops = step_through(s)
    long = len(tops) >= 2 and stepped(s, tops, 0)
    s.expect(("hold_page", "long line"), long and s.following())
    if not then_lines:
        return
    tail = tops[-1] + page(s)
    emit(s, *lines(200))
    wait_for(s, "hold_page")
    kept = top(s) <= tail and unread_top(s) <= tail
    s.expect(("hold_page", "lines after long line"), kept)


def _held_long_line(s: _Session) -> None:
    from Script.Protocol import TextOp

    emit(s, TextOp("word " * 10000))
    wait_for(s, "hold_page")


def _scroll_bottom(s: _Session) -> None:
    _held_long_line(s)
    pinned, seq = top(s), s.front.attention.seq
    for _ in range(200):
        if s.text.yview()[1] >= 1.0:
            break
        s.key("Next")
    s.root.update()
    bottom = s.text.yview()[1] >= 1.0 and s.window.view == "browsing"
    s.expect(("hold_page", "scroll to bottom"), bottom and s.badge())
    s.click(s.window.badge)
    back = top(s) == pinned and s.front.attention.seq == seq
    follow = s.window.view == "follow" and not s.badge()
    s.expect(("hold_page", "badge returns"), back and follow)


def _shrink(s: _Session) -> None:
    _held_long_line(s)
    first = top(s)
    s.root.attributes("-zoomed", False)
    for _ in range(20):
        s.root.geometry("640x480")
        s.root.update()
        if s.root.winfo_width() == 640:
            break
        time.sleep(0.5)
    small = page(s)
    turn(s)
    s.settle(lambda: s.front.pager.armed, "held again")
    stepped = top(s) == first + small
    s.expect(("hold_page", "shrunk window turn"), stepped)


def _blank(s: _Session) -> None:
    from Script.Protocol import ButtonOp, TextOp

    count = page_lines(s)
    ids = tuple(str(n) for n in range(count))
    blank = [TextOp("\n")] * (count // 2)

    def menu(port: "ThreadedUiPort") -> object:
        port.clear("screen")
        for op in (*blank, *(ButtonOp(f"[{n}]\n", n) for n in ids)):
            port.emit_op(op)
        return port.choose(ids)

    seq = s.front.attention.seq
    s.backend(menu)
    wait_for(s, "awaiting_backend")
    drawn = len(s.front.renderer.cmd_tag_map) == count
    unheld = drawn and s.front.attention.seq == seq
    s.expect(("awaiting/choose", "blank lines before menu"), unheld)
    s.key("Return", "0")
    s.answer()
    s.call(lambda port: port.clear("screen"))
    emit(s, *blank, TextOp("word " * 10000))
    wait_for(s, "hold_page")
    first = s.text.get("@0,0", "@0,0 lineend").startswith("word")
    s.expect(("hold_page", "blank lines before long line"), first)


def _image(s: _Session, beside: bool) -> None:
    from Script.Protocol import ImageOp, TextOp

    tall_image(s, "tall-page", 137)
    ops = (ImageOp("tall-page"), TextOp("\n"))
    if beside:
        ops = (TextOp("before "), ImageOp("tall-page"), TextOp(" after\n"))
    emit(s, *ops)
    wait_for(s, "hold_page")
    tops = step_through(s)
    shown = s.text.get("@0,0", "end").endswith(" after\n\n") or not beside
    key = "text beside image" if beside else "tall image"
    s.expect(("hold_page", key), stepped(s, tops, 0) and shown)


def _style(s: _Session) -> None:
    from Script.Config import normal_config
    from Script.Protocol import StyleDefOp, TextOp

    font = normal_config.config_normal.font
    small = StyleDefOp("grow", "#fff", "#000", font, 10, False, False, False)
    big = StyleDefOp("grow", "#fff", "#000", font, 60, False, False, False)
    emit(s, small, *(TextOp(f"grow {n}\n", ("grow",)) for n in range(30)))
    s.settle(lambda: "grow 29" in s.text.get("1.0", "end"), "small text")
    grew = attention(s) == "flowing"
    emit(s, big)
    wait_for(s, "hold_page")
    pinned = top(s) == unread_top(s) == 0
    s.expect(("hold_page", "style growth"), grew and pinned)


def _trim_unread(s: _Session) -> None:
    from Script.Config import normal_config

    s.write(100, "old", read=True)
    emit(s, *lines(200))
    wait_for(s, "hold_page")
    with mock.patch.object(normal_config.config_normal, "text_hight", 5):
        s.front.renderer.trim()
    first = s.text.get("1.0", "1.0 lineend") == "line 0"
    kept = s.text.get("unread", "unread lineend") == "line 0"
    shown = top(s) <= unread_top(s) and s.following()
    s.expect(("hold_page", "trim stops at unread"), first and kept and shown)


def _trim_offset(s: _Session) -> None:
    from Script.Config import normal_config
    from Script.Protocol import ImageOp, TextOp

    s.write(100, "old", read=True)
    tall_image(s, "trim-page", 50)
    emit(s, ImageOp("trim-page"), TextOp("\n"))
    wait_for(s, "hold_page")
    turn(s)
    wait_for(s, "hold_page")
    offset, before = top(s) - unread_top(s), s.lines()
    with mock.patch.object(normal_config.config_normal, "text_hight", 5):
        s.front.renderer.trim()
    trimmed = s.lines() < before and "old 0\n" not in s.text.get("1.0", "end")
    image = bool(s.text.dump("unread", "unread lineend", image=True))
    kept = top(s) - unread_top(s) == offset == page(s)
    s.expect(("hold_page", "trim keeps offset"), trimmed and image and kept)


SCENARIOS: dict[str, Callable[[_Session], None]] = {
    "long-line": lambda s: _long_line(s, False),
    "long-line-then-lines": lambda s: _long_line(s, True),
    "tall-image": lambda s: _image(s, False),
    "beside-image": lambda s: _image(s, True),
    "style-growth": _style,
    "trim-unread": _trim_unread,
    "trim-offset": _trim_offset,
    "scroll-bottom": _scroll_bottom,
    "shrink": _shrink,
    "blank": _blank,
}
"""按像素度量的自动分页场景名称到驱动函数的映射。"""
