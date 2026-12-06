"""
Tk 前端叙事分页的数据单元、队列上限、页面填充预算与端口协议模块。
本模块提供叙事行单元切分、叙事包转节拍块与页面填充预算计算函数。
本模块同时定义分页器依赖的画布与应答端口协议。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from Script.Protocol import (
    BarOp,
    BgColorOp,
    Clear,
    ClearTarget,
    ImageBatchOp,
    ImageOp,
    NarrativeOp,
    NarrativePacket,
    RenderOp,
    SkipPauses,
    StoryPacket,
    StyleDefOp,
    SyncPanel,
    TextOp,
    UiRequest,
    UiResponse,
)

QUEUE_LIMIT = 1024
"""分页器输出队列允许缓存的最大事件条数。"""

PAGE_FILL_PERCENT = 85
"""单页叙事填充上限占文本框可见高度的百分比，用于计算页面填充预算。"""

SUMMARY_FILL_PERCENT = 40
"""连续数值摘要包合并停顿所采用的最小合理未读高度比例。"""

type Beat = Literal["notice", "story", "summary"]

type Shown = TextOp | ImageOp | ImageBatchOp | BarOp


@dataclass(frozen=True)
class Line:
    """表示单条叙事渲染行单元，包含同一行内的文本与图片操作。"""

    ops: tuple[Shown, ...]
    """组成该叙事行的文本与图片渲染操作元组。"""
    live: bool = False
    """为真时表示该行属于正在实时预览中的剧情包。"""


@dataclass(frozen=True)
class Panel:
    """表示需要整体一次绘制的交互面板或普通渲染块单元。"""

    ops: tuple[RenderOp, ...]
    """该面板单元包含的全部协议渲染操作元组。"""
    replace: bool = False
    """为真时先清空当前活跃面板槽位再绘制。"""
    slotted: bool = True
    """为真时写入尾部活跃面板槽位，为假时按普通渲染块追加。"""


@dataclass(frozen=True)
class Block:
    """表示由一个叙事包转成、需要整体绘制的节拍块，beat 决定停顿方式，样式只来自 ops。"""

    beat: Beat
    """节拍种类：纯提示 "notice"、含剧情 "story" 或数值摘要 "summary"。"""
    ops: tuple[NarrativeOp, ...]
    """按绘制顺序排列的包内叙事操作元组。"""
    previewed: bool = False
    """为真时表示该剧情包内容已通过实时预览绘制，闭合时不重复绘制。"""


type Item = (
    Line
    | Block
    | StyleDefOp
    | BgColorOp
    | Panel
    | Clear
    | SkipPauses
    | SyncPanel
    | UiRequest
)


def units(ops: Iterable[NarrativeOp], *, live: bool = False) -> list[Item]:
    """
    将叙事块中的操作序列切分为分页队列项。
    文本操作按换行符拆分为独立的 `Line` 单元，图片操作并入当前所在行。
    `StyleDefOp` 与 `BgColorOp` 会先结束当前行，再作为独立队列项保留原序。

    参数：
    ops (Iterable[NarrativeOp]) -- 叙事块内的渲染操作序列
    live (bool) -- 为真时将切分出的 `Line` 标记为实时剧情预览行

    返回值类型：list[Item] -- 按顺序切分后的分页队列项列表
    """
    items: list[Item] = []
    run: list[Shown] = []

    def cut() -> None:
        if run:
            items.append(Line(tuple(run), live=live))
            run.clear()

    for op in ops:
        match op:
            case TextOp():
                *lines, rest = op.text.split("\n")
                for line in lines:
                    run.append(replace(op, text=f"{line}\n"))
                    cut()
                if rest:
                    run.append(replace(op, text=rest))
            case ImageOp() | ImageBatchOp() | BarOp():
                run.append(op)
            case StyleDefOp() | BgColorOp():
                cut()
                items.append(op)
    cut()
    return items


def block(packet: NarrativePacket) -> Block:
    """
    将叙事包转为节拍块。无剧情的剧情包为纯提示块，含剧情的剧情包先提示后剧情，摘要包为摘要块。

    参数：
    packet (NarrativePacket) -- 后端发布的剧情包或摘要包

    返回值类型：Block -- 保留包内全部操作原序的节拍块
    """
    match packet:
        case StoryPacket(story=()):
            return Block("notice", packet.ops, previewed=packet.previewed)
        case StoryPacket():
            return Block("story", packet.ops, previewed=packet.previewed)
    return Block("summary", packet.ops)


def blank(ops: Iterable[NarrativeOp]) -> bool:
    """
    判断操作序列是否不含可见内容，即没有非空图片且全部文本只含空白。

    参数：
    ops (Iterable[NarrativeOp]) -- 待判断的叙事操作序列

    返回值类型：bool -- 不含可见内容时返回 True，否则返回 False
    """
    return all(
        isinstance(op, StyleDefOp | BgColorOp)
        or (isinstance(op, TextOp) and not op.text.strip())
        or (isinstance(op, ImageBatchOp) and not op.asset_ids)
        or (isinstance(op, BarOp) and op.width <= 0)
        for op in ops
    )


def summary_room(height: int) -> int:
    """
    按可见页高计算相邻摘要块继续合并的未读高度上限像素。

    参数：
    height (int) -- 文本框当前可见区域的垂直像素高度

    返回值类型：int -- `height * SUMMARY_FILL_PERCENT // 100`
    """
    return height * SUMMARY_FILL_PERCENT // 100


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
        返回未读标记到内容末尾的垂直像素高度。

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

    def body(self) -> int:
        """
        返回未读标记到最后一行可见内容的垂直像素高度，忽略末尾空白行。

        参数：无

        返回值类型：int -- 排除末尾空白行后的未读像素高度
        """
        ...

    def fit(self, ops: Sequence[NarrativeOp]) -> int:
        """
        在不改动当前内容与全局样式的前提下，试绘整包指令并返回排除末尾空白行后的未读像素高度。
        包内样式定义仅作用于本次试绘，不泄漏到全局标签。

        参数：
        ops (Sequence[NarrativeOp]) -- 待测量的叙事包指令序列

        返回值类型：int -- 试绘后排除末尾空白行的未读像素高度
        """
        ...

    def measure(self, ops: Sequence[Shown]) -> int:
        """
        在不改变当前内容的前提下测量追加渲染操作后的未读总像素高度。

        参数：
        ops (Sequence[Shown]) -- 待测量的单行文本与图片操作序列

        返回值类型：int -- 假设追加后的未读区域像素高度
        """
        ...

    def draw(self, ops: Sequence[RenderOp]) -> None:
        """
        将渲染操作顺序绘制到画布。

        参数：
        ops (Sequence[RenderOp]) -- 要绘制的协议渲染操作序列

        返回值类型：None
        """
        ...

    def draw_panel(self, ops: Sequence[RenderOp], *, replace: bool) -> None:
        """
        将面板渲染操作批量写入尾部活跃面板槽位，replace 为真时先覆写已有活跃面板。

        参数：
        ops (Sequence[RenderOp]) -- 要绘制的面板渲染操作序列
        replace (bool) -- 为真时先清除当前活跃面板再绘制，为假时追加到槽位末尾

        返回值类型：None
        """
        ...

    def dismiss_panel(self) -> None:
        """
        清除尾部活跃面板槽位及按钮绑定，使后续叙事紧接历史末尾绘制。

        参数：无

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
