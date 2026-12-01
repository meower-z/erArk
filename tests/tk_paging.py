"""
真实 Tk 窗口叙事分页测试的辅助函数模块。
提供通过会话端口发送剧情与菜单、读取像素坐标与高度、等待注意力状态及执行翻页的工具。
"""

from typing import TYPE_CHECKING

from tests.tk_session import _Session

if TYPE_CHECKING:
    from Script.Protocol import (
        NarrativeKind,
        NarrativeOp,
        TextOp,
        ThreadedUiPort,
    )


def narrate(s: _Session, *ops: "NarrativeOp", then: str = "") -> None:
    """在后台线程向会话端口发送叙事操作、刷出缓冲并可选执行后续端口方法。"""

    def run(port: "ThreadedUiPort") -> object:
        for op in ops:
            port.emit_narrative(op)
        port.flush()
        return getattr(port, then)() if then else None

    s.backend(run)


def blocks(
    s: _Session,
    *parts: tuple["NarrativeKind", tuple["NarrativeOp", ...]],
    then: str = "",
) -> None:
    """在后台线程向会话端口依次发送语义块，并可选执行后续端口方法。"""

    def run(port: "ThreadedUiPort") -> object:
        for kind, ops in parts:
            port.emit_block(kind, ops)
        return getattr(port, then)() if then else None

    s.backend(run)


def menu(s: _Session, count: int, *before: "NarrativeOp") -> None:
    """在后台线程先发前置叙事再经面板通道绘制指定数量按钮并发起选择请求。"""
    from Script.Protocol import ButtonOp

    def run(port: "ThreadedUiPort") -> object:
        for op in before:
            port.emit_narrative(op)
        for n in range(count):
            port.emit_panel(ButtonOp(f"[{n}] option {n}\n", str(n)))
        return port.choose(tuple(str(n) for n in range(count)))

    s.backend(run)


def lines(count: int, word: str = "line") -> tuple["TextOp", ...]:
    """生成指定行数的编号 `TextOp` 元组。"""
    from Script.Protocol import TextOp

    return tuple(TextOp(f"{word} {n}\n") for n in range(count))


def paragraphs(count: int, size: int, word: str) -> tuple["TextOp", ...]:
    """生成 count 段、每段 size 行且段间隔一个空行的编号 `TextOp` 元组。"""
    from Script.Protocol import TextOp

    ops: list[TextOp] = []
    for p in range(count):
        ops.extend(TextOp(f"{word} {p}.{n}\n") for n in range(size))
        if p < count - 1:
            ops.append(TextOp("\n"))
    return tuple(ops)


def attention(s: _Session) -> str:
    """读取会话前端当前注意力投影中的状态名字符串。"""
    return s.front.attention.attention


def wait_for(s: _Session, *states: str) -> str:
    """轮询事件循环直至前端注意力进入任一目标状态并返回该状态名。"""
    s.settle(lambda: attention(s) in states, "/".join(states))
    return attention(s)


def turn(s: _Session) -> None:
    """点击输入框触发一次翻页并等待注意力确认序号递增。"""
    seq = s.front.attention.seq
    s.click(s.window.inputbox)
    s.settle(lambda: s.front.attention.seq > seq, "page turned")


def shows(s: _Session, text: str) -> bool:
    """判断文本框全部内容中是否包含指定子串。"""
    return text in s.text.get("1.0", "end")


def pixels(s: _Session, first: str, last: str) -> int:
    """使用 Tk `count` 测量文本框内两个索引之间的垂直像素高度。"""
    value = s.text.count(first, last, "update", "ypixels")
    return (value[0] if isinstance(value, tuple) else value) or 0


def edge(s: _Session) -> int:
    """计算文本框单侧边框、焦点高亮边与纵向内边距像素之和。"""
    keys = ("borderwidth", "highlightthickness", "pady")
    return sum(int(s.text.cget(key)) for key in keys)


def page(s: _Session) -> int:
    """计算文本框当前内部可见区域的垂直像素高度。"""
    return s.text.winfo_height() - 2 * edge(s)


def budget(s: _Session) -> int:
    """计算文本框当前可见区域对应的页面填充预算像素高度。"""
    from Script.Frontend.Tk.paging import page_budget

    return page_budget(page(s))


def line_height(s: _Session) -> int:
    """通过试插并删除探测行测量当前文本框单行普通文本的垂直像素高度。"""
    end = s.text.index("end-1c")
    s.text.insert("end", "probe\n")
    height = pixels(s, end, "end-1c")
    s.text.delete(end, "end-1c")
    return height


def page_lines(s: _Session) -> int:
    """通过试插单行估算当前可见页可容纳的普通文本行数。"""
    return page(s) // (line_height(s) or 1)


def top(s: _Session) -> int:
    """计算当前视口顶部相对文档起点的垂直像素偏移。"""
    first = s.text.index("@0,0")
    info = s.text.dlineinfo(first)
    assert info is not None
    return pixels(s, "1.0", first) + edge(s) - info[1]


def unread_top(s: _Session) -> int:
    """计算未读标记 `unread` 相对文档起点的垂直像素偏移。"""
    return pixels(s, "1.0", "unread")


def end(s: _Session) -> int:
    """计算文档起点到最后一行可见内容末尾的垂直像素高度，不计末尾空白行。"""
    last = s.window.end()
    return 0 if last is None else pixels(s, "1.0", last)


def step_through(s: _Session) -> list[int]:
    """连续翻页直至退出 `hold_page` 状态并返回每次停顿时的视口顶部像素列表。"""
    tops = []
    while True:
        s.settle(lambda: s.front.gate.fence is None, "settled")
        if attention(s) != "hold_page":
            return tops
        tops.append(top(s))
        turn(s)
