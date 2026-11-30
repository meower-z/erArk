"""
Tk 自动分页模型定义模块，不依赖 Tk。
定义剧情单元、等待与就绪阶段类型、渲染块拆分函数以及画布与应答端口协议。
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from Script.Protocol import (
    BgColorOp,
    ButtonOp,
    Clear,
    ClearButtonsOp,
    ClearTarget,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    RenderChunk,
    RenderOp,
    SkipPauses,
    StyleDefOp,
    SyncPanel,
    TextOp,
    UiRequest,
    UiResponse,
)

type View = Literal["follow", "browsing"]
type Wait = Literal["page"] | UiRequest


@dataclass(frozen=True)
class Narrative:
    """表示一段不可分割的剧情渲染单元，包含至多一行的文本、图片或图片批渲染操作元组。"""

    ops: tuple[TextOp | ImageOp | ImageBatchOp, ...]


type Shown = Narrative | ButtonOp | ImageButtonOp
type Item = (
    Shown
    | StyleDefOp
    | BgColorOp
    | ClearButtonsOp
    | Clear
    | SkipPauses
    | SyncPanel
    | UiRequest
)


@dataclass(frozen=True)
class Settling:
    """表示等待本次绘制与已入队事件处理完成的过渡阶段，记录匹配用的代次编号与待就绪目标。"""

    gen: int
    wait: Wait


@dataclass(frozen=True)
class Armed:
    """表示绘制已就绪并开始接收对应玩家操作的停留阶段，持有分页停顿标记或后端输入请求。"""

    wait: Wait


type Phase = Literal["streaming", "closed"] | Settling | Armed


def units(chunk: RenderChunk) -> list[Item]:
    """
    将渲染块拆分为按顺序排队的分页项目列表，在换行符及按钮或样式控制操作处切分剧情单元

    参数：
    chunk (RenderChunk) -- 后端发来的协议渲染块

    返回值类型：list[Item] -- 拆分后的剧情单元与独立控制操作列表
    """
    items: list[Item] = []
    run: list[TextOp | ImageOp | ImageBatchOp] = []

    def cut() -> None:
        if run:
            items.append(Narrative(tuple(run)))
            run.clear()

    for op in chunk.ops:
        match op:
            case TextOp():
                *lines, rest = op.text.split("\n")
                for line in lines:
                    run.append(replace(op, text=f"{line}\n"))
                    cut()
                if rest or not lines:
                    run.append(replace(op, text=rest))
            case ImageOp() | ImageBatchOp():
                run.append(op)
            case (
                ButtonOp()
                | ImageButtonOp()
                | StyleDefOp()
                | BgColorOp()
                | ClearButtonsOp()
            ):
                cut()
                items.append(op)
    cut()
    return items


class Surface(Protocol):
    """分页器依赖的画布抽象协议，定义像素量测、内容渲染、清屏、未读确认、呈现与就绪排程接口。"""

    def height(self) -> int | None:
        """
        返回画布当前单屏可用的像素高度，不可用时返回 None

        参数：无

        返回值类型：int | None -- 单屏像素高度，未映射或无有效高度时为 None
        """

    def span(self) -> int:
        """
        返回未读标记到当前内容末尾之间的像素高度

        参数：无

        返回值类型：int -- 未读区域像素高度
        """

    def measure(self, items: Sequence[Shown]) -> int:
        """
        在不保留绘制结果的前提下预量测追加给定展示项序列后的未读像素总高度

        参数：
        items (Sequence[Shown]) -- 待预量测的剧情单元或按钮操作序列

        返回值类型：int -- 假设追加绘出这些项目后的未读区域像素总高度
        """

    def render(self, ops: Sequence[RenderOp]) -> None:
        """
        按顺序将渲染操作序列写入画布

        参数：
        ops (Sequence[RenderOp]) -- 待写入的渲染操作序列

        返回值类型：None
        """

    def clear(self, target: ClearTarget) -> None:
        """
        清除指定目标的画布内容、按钮绑定或输入框文本

        参数：
        target (ClearTarget) -- 清除目标，可为 "screen"、"buttons" 或 "input"

        返回值类型：None
        """

    def confirm(self) -> None:
        """
        将当前画布上的已有内容标记为已读

        参数：无

        返回值类型：None
        """

    def unread(self) -> bool:
        """
        判断未读标记之后是否存在可见文本或图片内容

        参数：无

        返回值类型：bool -- 存在可见未读内容时返回 True，否则返回 False
        """

    def buttons(self) -> Collection[str]:
        """
        返回画布上当前已实际绘出且可点击的按钮命令标识集合

        参数：无

        返回值类型：Collection[str] -- 当前活跃按钮的命令标识集合
        """

    def show(self, view: View, top: int | None, cue: bool) -> None:
        """
        按给定视口模式、未读顶部偏移与续页提示开关刷新界面呈现

        参数：
        view (View) -- 目标视口模式，"follow" 或 "browsing"
        top (int | None) -- 相对未读起点的像素偏移，为 None 时对齐内容末尾
        cue (bool) -- 是否显示续页提示

        返回值类型：None
        """

    def settle(self, gen: int) -> None:
        """
        安排一次绘制就绪回调，在绘制与已入队事件处理完毕后以给定代次通知分页器

        参数：
        gen (int) -- 本次等待对应的代次编号

        返回值类型：None
        """

    def trim(self) -> None:
        """
        按当前视口与未读边界执行旧行裁剪

        参数：无

        返回值类型：None
        """

    def focus(self) -> None:
        """
        将输入焦点切至指令输入框

        参数：无

        返回值类型：None
        """


class Responder(Protocol):
    """分页器向会话端口回传玩家应答与查询控制器所有权的最小协议。"""

    def submit(self, response: UiResponse) -> bool:
        """
        向会话端口提交玩家应答并返回端口是否接收

        参数：
        response (UiResponse) -- 待提交的协议应答对象

        返回值类型：bool -- 端口接收该应答时返回 True，否则返回 False
        """

    def controls(self, controller_epoch: int) -> bool:
        """
        非阻塞查询指定控制器代次当前是否仍拥有会话控制权

        参数：
        controller_epoch (int) -- 待查询的控制器代次编号

        返回值类型：bool -- 仍拥有控制权时返回 True，否则返回 False
        """
