"""不依赖 Tk 的纯状态分页控制器模块，定义输出表面协议、按行切片函数与分页状态机。"""

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Literal, Protocol

from Script.Frontend.Tk.gate import InputGate
from Script.Protocol import (
    AttachmentSnapshot,
    BackendEvent,
    BgColorOp,
    ButtonOp,
    Clear,
    ClearButtonsOp,
    Exit,
    RenderChunk,
    RenderOp,
    SkipPauses,
    StyleDefOp,
    SyncPanel,
    TextOp,
    UiRequest,
    UiResponse,
)

QUEUE_LIMIT = 1024
"""分页控制器待处理事件队列的最大容量。"""
CONTROL_OPS = (StyleDefOp, BgColorOp, ClearButtonsOp)
"""不产生显示高度、独立切片且不触发分页停顿的渲染控制操作类型元组。"""

type ViewMode = Literal["follow", "browsing"]
type Item = RenderChunk | Clear | SyncPanel | SkipPauses | UiRequest
type Ops = tuple[RenderOp, ...]


class Surface(Protocol):
    """分页控制器依赖的渲染表面协议，抽象文本提交、像素测量、页首确认与视口展示。"""

    def commit(self, ops: Ops) -> None:
        """
        将一组协议渲染操作提交到显示表面。

        参数：
        ops (Ops) -- 待渲染的协议操作元组

        返回值类型：None
        """

    def clear(self, event: Clear) -> None:
        """
        执行一条协议清理事件。

        参数：
        event (Clear) -- 协议清理事件，目标可为屏幕、按钮或输入框

        返回值类型：None
        """

    def measure(self, ops: Ops) -> int:
        """
        试算提交给定操作后当前未读页的总像素高度，调用后保持表面内容不变。

        参数：
        ops (Ops) -- 待试算的单行渲染操作元组

        返回值类型：int -- 试算得到的当前页像素高度
        """

    def page_px(self) -> int:
        """
        返回当前未读页已提交内容的像素高度。

        参数：无

        返回值类型：int -- 从未读页首到文本末尾的像素高度
        """

    def confirm(self) -> bool:
        """
        将当前未读内容标记为已读并推进页首位置。

        参数：无

        返回值类型：bool -- 页首位置发生推进时返回 True，本就无未读内容时返回 False
        """

    def advance(self, height: int) -> bool:
        """
        将超页未读内容的页首位置按给定阅读区高度向后推进一屏。

        参数：
        height (int) -- 当前阅读区可用像素高度

        返回值类型：bool -- 页首位置发生推进时返回 True，未能推进时返回 False
        """

    def unread(self) -> bool:
        """
        判断当前页是否存在尚未确认的未读内容。

        参数：无

        返回值类型：bool -- 存在未读内容时返回 True，否则返回 False
        """

    def armed(self, focus: bool) -> None:
        """
        通知表面后端请求已进入可应答状态。

        参数：
        focus (bool) -- 为 True 时应将键盘焦点切回输入框

        返回值类型：None
        """

    def show(self, view: ViewMode, top: bool, cue: bool, align: bool) -> None:
        """
        同步表面的视口模式、继续提示可见性与滚动对齐位置。

        参数：
        view (ViewMode) -- 目标视口模式，"follow" 或 "browsing"
        top (bool) -- 为 True 且需对齐时将视口对齐到未读页首，否则对齐到末尾
        cue (bool) -- 是否显示继续阅读提示
        align (bool) -- 在跟随模式下是否需要重新对齐视口位置

        返回值类型：None
        """

    def close(self) -> None:
        """
        关闭并清理底层显示表面资源。

        参数：无

        返回值类型：None
        """


def take_line(ops: Ops) -> tuple[Ops, Ops]:
    """
    从渲染操作元组头部切出单个分页单元，按换行符边界与控制操作拆分。
    首项为空或属于控制操作时单独切出首项，多行文本操作按首个换行符拆分为两段。

    参数：
    ops (Ops) -- 待切片的协议渲染操作元组

    返回值类型：tuple[Ops, Ops] -- 切出的首个分页单元与剩余操作组成的二元组
    """
    if not ops or isinstance(ops[0], CONTROL_OPS):
        return ops[:1], ops[1:]
    for i, op in enumerate(ops):
        if isinstance(op, CONTROL_OPS):
            return ops[:i], ops[i:]
        if isinstance(op, TextOp) and "\n" in op.text:
            cut = op.text.index("\n") + 1
            head = (*ops[:i], replace(op, text=op.text[:cut]))
            tail = (replace(op, text=op.text[cut:]),) if op.text[cut:] else ()
            return head, (*tail, *ops[i + 1 :])
        if isinstance(op, ButtonOp) and "\n" in op.label:
            return ops[: i + 1], ops[i + 1 :]
    return ops, ()


class Pager:
    """管理自动分页、事件排队、视口模式与输入门控联动的状态机，不直接依赖 Tk 控件。"""

    def __init__(
        self,
        gate: InputGate,
        surface: Surface,
        send: Callable[[UiResponse], bool],
    ) -> None:
        """
        初始化分页控制器，绑定输入门控、显示表面与应答提交回调，并开启门控延迟发布。

        参数：
        gate (InputGate) -- 管理挂起请求、分页停顿与注意力投影的输入门控
        surface (Surface) -- 实现渲染、测量与展示的显示表面
        send (Callable[[UiResponse], bool]) -- 向会话端口提交协议应答的回调函数

        返回值类型：None
        """
        self.gate = gate
        """分页控制器关联的 `InputGate` 实例。"""
        self.view: ViewMode = "follow"
        """当前视口模式，"follow" 跟随最新输出，"browsing" 保持玩家手动滚动位置。"""
        self.layout: tuple[int, int] | None = None
        """当前有效阅读区尺寸 `(宽, 高)` 像素元组，尺寸无效时为 `None`。"""
        self.queue: deque[Item] = deque()
        """等待提交或激活的后端事件双端队列。"""
        self._surface = surface
        self._send = send
        self._dirty = False
        self._top = False
        gate.deferred = True

    @property
    def closed(self) -> bool:
        """
        只读属性，返回分页控制器是否已进入 `"closed"` 终态。

        参数：无

        返回值类型：bool -- 注意力投影为 `"closed"` 时返回 True，否则返回 False
        """
        return self.gate.attention.attention == "closed"

    def room(self) -> int:
        """
        返回内部事件队列当前还能接收的事件条数，关闭后返回 0。

        参数：无

        返回值类型：int -- 队列剩余可入队条数，最小为 0
        """
        return 0 if self.closed else max(0, QUEUE_LIMIT - len(self.queue))

    def attach(self, snapshot: AttachmentSnapshot) -> None:
        """
        回放附着快照中的屏幕投影并标记为已读，恢复跳过开关并排入挂起请求后刷新展示。

        参数：
        snapshot (AttachmentSnapshot) -- 接入会话端口时返回的附着快照

        返回值类型：None
        """
        if self.closed:
            return
        for event in snapshot.projection:
            if isinstance(event, RenderChunk):
                self._surface.commit(event.ops)
            else:
                self._apply(event)
        self._surface.confirm()
        self._dirty = True
        self.gate.skip_requested = snapshot.skip_pauses
        if snapshot.pending_request is not None:
            self.queue.append(snapshot.pending_request)
        self._drain()
        self.present()

    def receive(self, events: Iterable[BackendEvent]) -> None:
        """
        按序接收一批后端事件，遇到 `Exit` 时立即关闭，否则入队推进排空并在末尾刷新展示。

        参数：
        events (Iterable[BackendEvent]) -- 从会话端口批量取出的后端事件序列

        返回值类型：None
        """
        for event in events:
            if self.closed:
                return
            if isinstance(event, Exit):
                self.close()
                return
            self.queue.append(event)
            self._drain()
        self.present()

    def proceed(self) -> bool:
        """
        处理玩家继续操作，在浏览态切回跟随模式，在暂停态发出继续应答。
        无挂起请求时，未读页超页则先按一屏推进页首，否则确认当前页，随后按需继续排空队列。

        参数：无

        返回值类型：bool -- 已处理、已关闭或已发出暂停应答时返回 True，否则返回 False
        """
        if self.closed:
            return True
        if self.view == "browsing":
            self._follow()
        elif self.gate.request is None:
            if self.layout is not None and self._overflowing():
                moved = self._surface.advance(self.layout[1])
                self._dirty = self._dirty or moved
                self.gate.hold(self._surface.unread())
            else:
                moved = self._surface.confirm()
                self.gate.hold(False)
            self._drain(moved)
        else:
            answer = self.gate.continue_pause(False)
            if answer is None:
                return False
            self._answer(answer)
        self.present()
        return True

    def answer(self, text: str, origin: Literal["keyboard", "button"]) -> bool:
        """
        将玩家输入交由输入门控构造应答，成功提交后确认未读内容、切回跟随并继续排空队列。

        参数：
        text (str) -- 玩家提交的输入文本
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘为 "keyboard"，按钮为 "button"

        返回值类型：bool -- 成功构造并处理应答时返回 True，未就绪或输入不合法时返回 False
        """
        response = None if self.closed else self.gate.submit(text, origin)
        if response is None:
            return False
        self._answer(response)
        self.present()
        return True

    def skip(self) -> bool:
        """
        处理玩家右键跳过：切回跟随并开启跳过开关，解除分页停顿或为可跳过暂停发送跳过应答。

        参数：无

        返回值类型：bool -- 已处理、已关闭或已发出暂停跳过应答时返回 True，否则返回 False
        """
        if self.closed:
            return True
        self._follow()
        self.gate.right_click()
        if self.gate.request is None:
            self.gate.hold(False)
            self._drain(self._surface.confirm())
        else:
            answer = self.gate.continue_pause(True)
            if answer is None:
                self.present()
                return False
            self._answer(answer)
        self.present()
        return True

    def scroll(self, at_bottom: bool) -> None:
        """
        根据玩家滚动后文本框是否触底更新视口模式并刷新展示。

        参数：
        at_bottom (bool) -- 文本框底部是否到达 1.0 位置

        返回值类型：None
        """
        if not self.closed:
            self.view = "follow" if at_bottom else "browsing"
            self.present()

    def resize(self, width: int, height: int) -> None:
        """
        更新阅读区有效像素尺寸，尺寸有效且变化时重检当前页适配状态并刷新展示。

        参数：
        width (int) -- 文本框当前像素宽度，不大于 1 时视为无效尺寸
        height (int) -- 扣除内边距后的阅读区像素高度，不大于 0 时视为无效尺寸

        返回值类型：None
        """
        if self.closed:
            return
        before = self.layout
        self.layout = (width, height) if width > 1 and height > 0 else None
        if self.layout != before:
            self._dirty = True
            if self.layout is not None:
                self._refit()
        self.present()

    def close(self) -> None:
        """
        关闭输入门控、清空待处理队列并关闭显示表面，重复调用无效果。

        参数：无

        返回值类型：None
        """
        if self.closed:
            return
        self.gate.close()
        self.queue.clear()
        self._surface.close()

    def present(self) -> None:
        """
        统一发布注意力投影并依据当前状态驱动表面更新视口模式、继续提示与滚动对齐位置。

        参数：无

        返回值类型：None
        """
        if self.closed:
            return
        self.gate.publish()
        attention = self.gate.attention
        top = attention.attention == "hold_page" and self._overflowing()
        align = self._dirty or top != self._top
        self._dirty, self._top = False, top
        cue = attention.actions == ("continue",)
        self._surface.show(self.view, top, cue, align)

    def _follow(self) -> None:
        self._dirty = self._dirty or self.view == "browsing"
        self.view = "follow"

    def _overflowing(self) -> bool:
        layout = self.layout
        if layout is None or self.gate.skip_requested:
            return False
        return self._surface.unread() and self._surface.page_px() > layout[1]

    def _refit(self) -> None:
        if self._overflowing():
            request = self.gate.withdraw()
            if request is not None:
                self.queue.appendleft(request)
            self.gate.hold(True)
        elif self.gate.holding:
            self.gate.hold(False)
            self._drain()

    def _drain(self, moved: bool = False) -> None:
        while self.queue and not self.gate.holding:
            if self.closed or self.gate.request is not None:
                break
            item = self.queue[0]
            if self._clears_unread(item):
                self.gate.hold(True)
            elif isinstance(item, RenderChunk):
                self._place(item)
            else:
                self.queue.popleft()
                self._apply(item)
            if self.gate.skip_requested:
                moved = self._surface.confirm() or moved
        if moved:
            self.gate.confirm()

    def _clears_unread(self, item: Item) -> bool:
        screen = isinstance(item, Clear) and item.target == "screen"
        if not screen or self.layout is None or self.gate.skip_requested:
            return False
        return self._surface.unread()

    def _place(self, chunk: RenderChunk) -> None:
        unit, rest = take_line(chunk.ops)
        fit = self._fit(unit)
        if fit == "overflow":
            self.gate.hold(True)
            return
        if rest:
            self.queue[0] = replace(chunk, ops=rest)
        else:
            self.queue.popleft()
        if unit:
            self._surface.commit(unit)
            self._dirty = True
        if fit == "oversized":
            self.gate.hold(True)

    def _fit(self, unit: Ops) -> Literal["fits", "overflow", "oversized"]:
        layout = self.layout
        if layout is None or self.gate.skip_requested:
            return "fits"
        if all(isinstance(op, CONTROL_OPS) for op in unit):
            return "fits"
        if self._surface.measure(unit) <= layout[1]:
            return "fits"
        return "overflow" if self._surface.unread() else "oversized"

    def _apply(self, item: Item) -> None:
        match item:
            case RenderChunk():
                self._surface.commit(item.ops)
                self._dirty = True
            case Clear(target="screen"):
                self._surface.clear(item)
                self._follow()
                self._dirty = True
            case Clear():
                self._surface.clear(item)
            case SyncPanel() | SkipPauses():
                self.gate.observe(item)
            case _:
                self._activate(item)

    def _activate(self, request: UiRequest) -> None:
        self.gate.offer(request)
        answer = self.gate.arm()
        if answer is not None:
            self._answer(answer, user=False)
        elif self.gate.armed:
            self._surface.armed(self.gate.wants_focus())

    def _answer(self, response: UiResponse, user: bool = True) -> None:
        if not self._send(response):
            self.gate.rejected()
            return
        self.gate.accepted(response)
        self._surface.confirm()
        if user:
            self._follow()
            self._drain()
