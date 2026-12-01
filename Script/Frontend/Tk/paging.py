"""
Tk 前端叙事分页模块，定义分页单元、队列上限、0.85 溢出预算、语义停顿规则与画布/应答协议。
"""

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, get_args

from Script.Protocol import (
    BgColorOp,
    Clear,
    ClearTarget,
    ImageBatchOp,
    ImageOp,
    NarrativeChunk,
    NarrativeKind,
    NarrativeOp,
    RenderOp,
    SkipPauses,
    StyleDefOp,
    SyncPanel,
    TextOp,
    UiRequest,
    UiResponse,
)

QUEUE_LIMIT = 1024
"""分页器输出队列允许缓存的最大事件条数。"""

QUEUE_OPS_LIMIT = 4096
"""分页器输出队列内未绘制叙事操作的最大缓存条数，用于背压。"""

PAGE_FILL_PERCENT = 85
"""单页叙事填充上限占文本框可见高度的百分比，用于计算页面填充预算。"""

SUMMARY_FILL_PERCENT = 40
"""连续 summary 语义块合并停顿所采用的最小合理未读高度比例。"""

type Shown = TextOp | ImageOp | ImageBatchOp

_ANY: frozenset[NarrativeKind | None] = frozenset(
    (None, *get_args(NarrativeKind.__value__))
)
_JOINS: dict[NarrativeKind | None, frozenset[NarrativeKind | None]] = {
    None: _ANY,
    "receipt": _ANY,
    "beat": frozenset(),
    "cue": frozenset(),
    "milestone": frozenset({"milestone"}),
    "summary": frozenset({"summary"}),
}


@dataclass(slots=True)
class Unit:
    """
    整体测量、整体绘制的叙事分页单元。
    kind 为 None 时是未分块叙事中按空行切出的段落，open 表示末行尚未换行且含可见内容，后续批次可续接。
    kind 非 None 时是一个完整语义块，ops 可含样式与背景指令。
    """

    kind: NarrativeKind | None
    """语义块种类，未分块段落为 None。"""
    ops: list[NarrativeOp]
    """组成该单元的叙事渲染操作列表，入队后可原地续接。"""
    open: bool = False
    """未分块段落末行是否仍未换行且含可见内容。"""


@dataclass(slots=True)
class Blank:
    """未分块叙事中连续的空白行单元，绘制时从不触发停顿。"""

    ops: list[NarrativeOp]
    """组成这些空白行的文本操作列表，入队后可原地续接。"""
    pending: bool = False
    """是否仅含尚未换行的空白前缀，后续遇到可见行时并入该段落。"""


@dataclass(frozen=True)
class Panel:
    """表示需要整体一次绘制的交互面板或普通渲染块单元。"""

    ops: tuple[RenderOp, ...]
    """该面板单元包含的全部协议渲染操作元组。"""


type Item = (
    Unit
    | Blank
    | StyleDefOp
    | BgColorOp
    | Panel
    | Clear
    | SkipPauses
    | SyncPanel
    | UiRequest
)


def units(ops: Iterable[NarrativeOp], open_line: bool = False) -> list[Item]:
    """
    将未分块叙事操作按空行切分为段落 `Unit` 与空白单元 `Blank`。
    含非空白文字或图片的行视为可见行，连续可见行归入同一段落，连续空白行归入同一空白单元。
    `StyleDefOp` 与 `BgColorOp` 会先结束当前单元，再作为独立项按原序入列。

    参数：
    ops (Iterable[NarrativeOp]) -- 待切分的叙事指令序列
    open_line (bool) -- 首行是否续接前一段落尚未换行的可见行

    返回值类型：list[Item] -- 按顺序生成的分页队列项列表
    """
    items: list[Item] = []
    run: list[NarrativeOp] = []
    line: list[NarrativeOp] = []
    blank = False
    seen = open_line

    def cut(open: bool = False) -> None:
        nonlocal run
        if run:
            items.append(Blank(run) if blank else Unit(None, run, open))
            run = []

    def take(empty: bool) -> None:
        nonlocal blank, line
        if run and blank != empty:
            cut()
        blank = empty
        run.extend(line)
        line = []

    def finish(pending_ok: bool) -> None:
        nonlocal line
        if not line:
            cut()
            return
        if seen:
            take(False)
            cut(True)
            return
        cut()
        items.append(Blank(line, pending=pending_ok))
        line = []

    for op in ops:
        match op:
            case TextOp():
                *done, rest = op.text.split("\n")
                for part in done:
                    line.append(replace(op, text=f"{part}\n"))
                    take(not (seen or part.strip()))
                    seen = False
                if rest:
                    line.append(replace(op, text=rest))
                    seen = seen or bool(rest.strip())
            case ImageOp() | ImageBatchOp():
                line.append(op)
                seen = True
            case StyleDefOp() | BgColorOp():
                finish(False)
                items.append(op)
    finish(True)
    return items


def admit(queue: deque[Item], chunk: NarrativeChunk) -> int:
    """
    将新到达的叙事批次按 O(n) 复杂度接入分页队尾，返回新增的单元操作数。
    未分块批次按空行切段，并将首段、空白前缀或空白行原地续接到队尾同类未绘制单元；
    带语义种类的批次整块成单元，并将队尾未绘制的 cue 与紧随的 cue 或 beat 合成同一节拍。

    参数：
    queue (deque[Item]) -- 分页器待消费队列
    chunk (NarrativeChunk) -- 新到达的叙事批次

    返回值类型：int -- 本次新增计入队列 `Unit` 与 `Blank` 的操作条数
    """
    tail = queue[-1] if queue else None
    kind = chunk.kind
    if kind is not None:
        if isinstance(tail, Unit) and binds(tail.kind, kind):
            tail.ops.extend(chunk.ops)
            tail.kind = kind
        else:
            queue.append(Unit(kind, list(chunk.ops)))
        return len(chunk.ops)
    items = units(chunk.ops, isinstance(tail, Unit) and tail.open)
    added = sum(len(i.ops) for i in items if isinstance(i, Unit | Blank))
    if not items:
        return 0
    if isinstance(tail, Blank) and tail.pending:
        match items[0]:
            case Unit(kind=None) as head:
                queue.pop()
                head.ops[:0] = tail.ops
                tail = queue[-1] if queue else None
            case Blank() as head:
                tail.ops.extend(head.ops)
                tail.pending = head.pending
                del items[0]
    match tail, items[0] if items else None:
        case Unit(kind=None), Unit(kind=None) as head:
            tail.ops.extend(head.ops)
            tail.open = head.open
            del items[0]
        case Blank(pending=False), Blank(pending=False) as head:
            tail.ops.extend(head.ops)
            del items[0]
    queue.extend(items)
    return added


def page_budget(height: int) -> int:
    """
    按可见页高计算单页填充预算像素，结果不小于 1 像素。
    分页器用该预算限制普通页绘制高度，并在未读内容超页时按该步长推进页偏移。
    判断未读内容是否超出可见底边与是否固定视口时使用完整页高，使完全可见的内容在输入请求前不触发翻页停顿。

    参数：
    height (int) -- 文本框当前可见区域的垂直像素高度

    返回值类型：int -- 单页填充预算像素值，取 `height * PAGE_FILL_PERCENT // 100` 与 1 中的较大值
    """
    return max(1, height * PAGE_FILL_PERCENT // 100)


def binds(first: NarrativeKind | None, then: NarrativeKind) -> bool:
    """
    判断尚未绘制的语义块能否与紧随的语义块合成一个不可拆散的节拍。
    一个或多个连续 cue 与紧随的 beat 合成一个节拍。

    参数：
    first (NarrativeKind | None) -- 队尾尚未绘制的单元种类
    then (NarrativeKind) -- 新到达语义块的种类

    返回值类型：bool -- 可合成时返回 True
    """
    return first == "cue" and then in ("cue", "beat")


def pauses(
    last: NarrativeKind | None,
    kind: NarrativeKind | None,
    unread: int,
    height: int,
) -> bool:
    """
    判断上一个已绘制单元与下一个单元之间是否触发语义停顿。
    beat 与独立 cue 后总停顿，milestone 仅与紧邻 milestone 合并，
    summary 仅与紧邻 summary 合并且未读高度达到 `SUMMARY_FILL_PERCENT` 后停顿，
    未分块流式内容与 receipt 后不主动停顿。

    参数：
    last (NarrativeKind | None) -- 本轮未读区间内最后绘制的单元种类
    kind (NarrativeKind | None) -- 下一个待绘制单元的种类
    unread (int) -- 当前未读像素高度
    height (int) -- 文本框当前可见像素高度

    返回值类型：bool -- 需在下一个单元前停顿时返回 True
    """
    if kind not in _JOINS[last]:
        return True
    floor = max(1, height * SUMMARY_FILL_PERCENT // 100)
    return last == "summary" and unread >= floor


class Surface(Protocol):
    """分页器访问显示画布的协议，封装页高测量、渲染、未读标记与视口更新。"""

    def height(self) -> int | None:
        """
        返回当前可见区域的像素高度，窗口不可见或高度尚未就绪时返回 None。

        参数：无

        返回值类型：int | None -- 可见区域像素高度，不可见时返回 None
        """
        ...

    def span(self) -> int:
        """
        返回未读标记到最后一行可见内容末尾的垂直像素高度，不计末尾的空白行。

        参数：无

        返回值类型：int -- 未读内容的像素高度
        """
        ...

    def visible(self) -> bool:
        """
        判断未读范围内是否存在非空白文本或图片。

        参数：无

        返回值类型：bool -- 存在可见未读内容时返回 True，否则返回 False
        """
        ...

    def measure(self, ops: Sequence[NarrativeOp]) -> int:
        """
        在不改变当前内容与全局样式的前提下测量追加叙事操作后的未读总像素高度。

        参数：
        ops (Sequence[NarrativeOp]) -- 待测量的叙事渲染操作序列

        返回值类型：int -- 假设追加后的未读区域像素高度
        """
        ...

    def draw(
        self, ops: Sequence[RenderOp], kind: NarrativeKind | None = None
    ) -> None:
        """
        将渲染操作顺序绘制到画布，并按叙事语义块种类给予对应的视觉区分。

        参数：
        ops (Sequence[RenderOp]) -- 要绘制的协议渲染操作序列
        kind (NarrativeKind | None) -- 这些操作所属的语义块种类，面板与未分块叙事为 None

        返回值类型：None
        """
        ...

    def clear(self, target: ClearTarget) -> None:
        """
        按指定清除目标清空画布屏幕、按钮或输入框。

        参数：
        target (ClearTarget) -- 清除目标，可为 "screen"、"buttons" 或 "input"

        返回值类型：None
        """
        ...

    def confirm(self) -> None:
        """
        将未读标记移动到当前内容末尾，确认现有内容已读。

        参数：无

        返回值类型：None
        """
        ...

    def trim(self) -> None:
        """
        按视口规则裁剪画布中超出上限的旧内容。

        参数：无

        返回值类型：None
        """
        ...

    def show(self, top: int | None, cue: bool) -> None:
        """
        按给定的页偏移与翻页提示开关更新视口位置与提示状态。

        参数：
        top (int | None) -- 固定在视口顶部的未读页偏移像素，为 None 时滚至内容末尾
        cue (bool) -- 是否显示翻页继续提示

        返回值类型：None
        """
        ...

    def settle(self, gen: int) -> None:
        """
        安排在下一次界面重绘完成后以指定代次编号回调分页器。

        参数：
        gen (int) -- 本次等待重绘对应的代次编号

        返回值类型：None
        """
        ...


class Responder(Protocol):
    """分页器向会话提交玩家应答与查询控制权的端口协议。"""

    def submit(self, response: UiResponse) -> bool:
        """
        向会话端口提交玩家应答并返回是否被接受。

        参数：
        response (UiResponse) -- 要提交的协议应答对象

        返回值类型：bool -- 应答被接受时返回 True，被拒绝时返回 False
        """
        ...

    def controls(self, controller_epoch: int) -> bool:
        """
        判断指定控制器代次是否仍拥有会话控制权。

        参数：
        controller_epoch (int) -- 当前前端持有的控制器代次编号

        返回值类型：bool -- 仍持有控制权时返回 True，否则返回 False
        """
        ...
