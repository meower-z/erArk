"""不依赖 Tk 的叙事分页器模块，协调输出队列、翻页与节拍停顿、后端输入请求与视口锚点。"""

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Literal

from Script.Frontend.Tk.gate import Armed, Closed, HoldPage, InputGate
from Script.Frontend.Tk.gate import Streaming
from Script.Frontend.Tk.paging import (
    QUEUE_LIMIT,
    Beat,
    Block,
    Item,
    Line,
    Panel,
    Responder,
    Surface,
    blank,
    block,
    page_budget,
    summary_room,
    units,
)
from Script.Protocol import (
    AttachmentSnapshot,
    BackendEvent,
    BgColorOp,
    Clear,
    Continue,
    DiagnosticNotice,
    Exit,
    NarrativeChunk,
    PanelChunk,
    Pause,
    RenderChunk,
    SkipPauses,
    StoryPacket,
    StoryPreview,
    StyleDefOp,
    SummaryPacket,
    SyncPanel,
    UiRequest,
    UiResponse,
)


class Pager:
    """管理前端事件队列与叙事分页状态的控制器，决定何时绘制内容、触发翻页停顿与提交玩家应答。"""

    def __init__(
        self,
        gate: InputGate,
        surface: Surface,
        port: Responder,
        on_close: Callable[[], None],
    ) -> None:
        """
        初始化分页器并绑定输入门控、画布端口、应答端口与关闭回调。

        参数：
        gate (InputGate) -- 管理门控阶段、跳过开关与注意力投影的输入门控实例
        surface (Surface) -- 提供测量、绘制、未读标记与视口更新的画布实现
        port (Responder) -- 提交应答与检查控制权的会话端口
        on_close (Callable[[], None]) -- 分页器关闭时执行的清理回调

        返回值类型：None
        """
        self.gate = gate
        """分页器持有的输入门控实例，维护当前阶段、跳过开关与注意力投影。"""
        self._surface = surface
        self._port = port
        self._on_close = on_close
        self._queue: deque[Item] = deque()
        self._offset = 0
        self._hidden = False
        self._beat: Beat | None = None
        self._live = False

    @property
    def closed(self) -> bool:
        """只读属性，判断门控当前是否已处于 `Closed` 终态。"""
        return isinstance(self.gate.phase, Closed)

    def room(self) -> int:
        """返回输出队列当前还能容纳的事件条数，供事件泵控制每次拉取上限。"""
        return QUEUE_LIMIT - len(self._queue)

    def attach(self, snapshot: AttachmentSnapshot) -> None:
        """回放附着快照的历史投影与尾部活跃面板并确认已读，随后裁剪旧行、恢复跳过开关并接入挂起请求。"""
        if self.closed:
            return
        surface = self._surface
        for event in snapshot.projection:
            match event:
                case Clear():
                    surface.clear(event.target)
                case SyncPanel():
                    self.gate.observe(event)
                case PanelChunk():
                    surface.draw_panel(event.ops, replace=event.replace)
                case _:
                    surface.draw(event.ops)
        self._confirm()
        self._live = bool(
            snapshot.projection
            and isinstance(snapshot.projection[-1], StoryPreview)
        )
        surface.trim()
        self.gate.skip_requested = snapshot.skip_pauses
        if snapshot.pending_request is not None:
            self._queue.append(snapshot.pending_request)
        self._step(self._reconcile)

    def receive(self, events: Iterable[BackendEvent]) -> None:
        """接收后端事件流并按顺序入队，流式阶段立即推进消费；遇 `Exit` 立即关闭并丢弃后续事件。"""
        if self.closed:
            return
        for event in events:
            match event:
                case Exit():
                    self.close()
                    return
                case DiagnosticNotice():
                    continue
                case NarrativeChunk():
                    self._queue.extend(units(event.ops))
                case StoryPreview():
                    self._queue.extend(units(event.ops, live=True))
                case StoryPacket() | SummaryPacket():
                    self._queue.append(block(event))
                case PanelChunk():
                    self._queue.append(Panel(event.ops, replace=event.replace))
                case RenderChunk():
                    self._queue.append(Panel(event.ops, slotted=False))
                case _:
                    self._queue.append(event)
        self._step(self._reconcile)

    def proceed(self) -> bool:
        """
        处理玩家的继续操作，用于翻页或应答已就绪的 `Pause` 请求。
        若隐藏窗口期间积压的未读内容在恢复可见后超过一页，会先转入翻页停顿而不提交应答。

        参数：无

        返回值类型：bool -- 翻页成功或 `Pause` 应答被端口接受时返回 True，否则返回 False
        """
        return self._step(self._proceed)

    def answer(self, text: str, origin: Literal["keyboard", "button"]) -> bool:
        """
        按当前就绪等待项提交文本或按钮应答。
        空文本在就绪的翻页停顿或 `Pause` 阶段按继续处理，其余情况经门控校验后提交至会话端口。

        参数：
        text (str) -- 玩家提交的文本或命令编号
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘为 "keyboard"，按钮为 "button"

        返回值类型：bool -- 翻页成功或应答被端口接受时返回 True，否则返回 False
        """
        match self.gate.phase:
            case Armed(wait=HoldPage() | Pause()) if text == "":
                return self.proceed()
        response = self.gate.submit(text, origin)
        if response is None:
            return False
        return self._step(lambda: self._reply(response))

    def skip(self) -> None:
        """
        处理玩家右键跳过操作，开启跳过开关并解除当前翻页停顿或跳过当前暂停请求。
        解除停顿或应答成功后确认未读内容，并继续消费队列中的后续事件。

        参数：无

        返回值类型：None
        """
        self._step(self._skip)

    def settled(self, gen: int) -> bool:
        """
        处理界面重绘完成信号，在代次编号匹配时使门控进入就绪阶段。
        若隐藏期间挂起的 `Pause` 在窗口重新可见后存在超页未读内容，会先转为翻页停顿并返回 False。

        参数：
        gen (int) -- 重绘完成信号携带的代次编号

        返回值类型：bool -- 编号匹配并保持就绪时返回 True，过期或转为翻页停顿时返回 False
        """
        return self._step(
            lambda: self.gate.settled(gen) and not self._recover()
        )

    def tick(self) -> None:
        """
        在事件泵轮询周期检查隐藏期间挂起的暂停请求是否已随窗口重新可见而需要恢复分页。

        参数：无

        返回值类型：None
        """
        if self._hidden:
            self._step(self._recover)

    def close(self) -> None:
        """
        关闭分页器并清空输出队列，同步关闭输入门控后调用一次关闭回调。
        分页器已关闭时重复调用不产生任何效果。

        参数：无

        返回值类型：None
        """
        if self.closed:
            return
        self.gate.close()
        self._queue.clear()
        self._hidden = False
        self._live = False
        self._on_close()

    def _step[T](self, act: Callable[[], T]) -> T:
        if self.closed:
            return act()
        before = self.gate.attention
        result = act()
        if not self.closed:
            self._present()
        now = self.gate.attention
        if now.version > before.version + 1:
            self.gate.attention = replace(now, version=before.version + 1)
        return result

    def _proceed(self) -> bool:
        match self.gate.phase:
            case Armed(wait=HoldPage()):
                self._turn()
                return True
            case Armed(wait=Pause() as request) if not self._recover():
                return self._reply(
                    Continue(self.gate.epoch, request.request_id)
                )
        return False

    def _skip(self) -> None:
        gate = self.gate
        holding = gate.holding
        answer = gate.right_click()
        if holding:
            gate.accepted()
            self._confirm()
            self._reconcile()
        elif answer is not None:
            self._reply(answer)
        elif isinstance(gate.phase, Streaming):
            self._confirm()

    def _turn(self) -> None:
        height = self._surface.height()
        self.gate.accepted()
        if height is not None and self._unconfirmed() > height:
            self._offset += page_budget(height)
            if self._unconfirmed() > height:
                self._hold()
                return
        else:
            self._confirm()
        self._reconcile()

    def _reply(self, response: UiResponse) -> bool:
        accepted = self._respond(response)
        self._reconcile()
        return accepted

    def _respond(self, response: UiResponse) -> bool:
        if self._port.submit(response):
            self.gate.accepted()
            self._hidden = False
            self._confirm()
            return True
        if self._port.controls(self.gate.epoch):
            self.gate.rejected()
        else:
            self.close()
        return False

    def _recover(self) -> bool:
        request = self.gate.request
        height = self._surface.height()
        if (
            not self._hidden
            or not isinstance(request, Pause)
            or height is None
            or self.gate.skip_requested
            or not self._surface.visible()
            or self._unconfirmed() <= height
        ):
            return False
        self._hidden = False
        self._queue.appendleft(request)
        self._hold()
        return True

    def _reconcile(self) -> None:
        while isinstance(self.gate.phase, Streaming) and self._queue:
            if not self._consume(self._queue[0]):
                return

    def _consume(self, item: Item) -> bool:
        surface = self._surface
        match item:
            case Line():
                return self._line(item)
            case Block():
                return self._block(item)
            case StyleDefOp():
                self._queue.popleft()
                surface.draw((item,))
                return not self._overflow()
            case BgColorOp():
                self._queue.popleft()
                surface.draw((item,))
            case Panel() | Clear(target="screen"):
                if self._unread():
                    self._hold()
                    return False
                self._queue.popleft()
                if isinstance(item, Panel):
                    if item.slotted:
                        surface.draw_panel(item.ops, replace=item.replace)
                    else:
                        surface.draw(item.ops)
                else:
                    surface.clear("screen")
                self._live = False
                self._confirm()
            case Clear():
                self._queue.popleft()
                surface.clear(item.target)
            case SkipPauses() | SyncPanel():
                self._queue.popleft()
                self.gate.observe(item)
                if self.gate.skip_requested:
                    self._confirm()
            case _:
                return self._request(item)
        return True

    def _line(self, item: Line) -> bool:
        surface = self._surface
        if any(not isinstance(op, StyleDefOp | BgColorOp) for op in item.ops):
            surface.dismiss_panel()
        height = surface.height()
        if height is not None:
            if not surface.visible():
                self._confirm()
            elif item.live and not self._live:
                self._hold()
                return False
            elif not item.live and self._beat is not None:
                if not blank(item.ops):
                    self._hold()
                    return False
            elif surface.span() - self._offset > 0 and surface.measure(
                item.ops
            ) - self._offset > page_budget(height):
                self._hold()
                return False
        self._queue.popleft()
        surface.draw(item.ops)
        if item.live:
            self._live = True
        elif not blank(item.ops):
            self._live = False
        if self.gate.skip_requested or not surface.visible():
            self._confirm()
            return True
        if not blank(item.ops):
            self._beat = "story" if item.live else None
        return not self._overflow()

    def _block(self, item: Block) -> bool:
        if item.previewed:
            self._queue.popleft()
            if self._live and self._surface.visible():
                self._beat = "story"
            self._live = False
            return True
        surface = self._surface
        if any(not isinstance(op, StyleDefOp | BgColorOp) for op in item.ops):
            surface.dismiss_panel()
        height = surface.height()
        if height is not None:
            if not surface.visible():
                self._confirm()
            elif not (blank(item.ops) or self._joins(item, height)):
                self._hold()
                return False
        self._queue.popleft()
        surface.draw(item.ops)
        if not blank(item.ops):
            self._live = False
        if self.gate.skip_requested or not surface.visible():
            self._confirm()
            return True
        if not blank(item.ops):
            self._beat = item.beat
        return not self._overflow()

    def _joins(self, item: Block, height: int) -> bool:
        if self._beat != item.beat or item.beat == "story":
            return False
        if item.beat == "summary" and (
            self._unconfirmed() >= summary_room(height)
        ):
            return False
        before = self._surface.body()
        after = self._surface.fit(item.ops)
        return after <= before or after - self._offset <= page_budget(height)

    def _request(self, request: UiRequest) -> bool:
        gate = self.gate
        if (
            isinstance(request, Pause)
            and request.skippable
            and gate.skip_requested
        ):
            self._queue.popleft()
            skip = Continue(gate.epoch, request.request_id, skip_pauses=True)
            self._respond(skip)
            return not self.closed
        height = self._surface.height()
        visible = self._surface.visible()
        if height is not None and visible and self._unconfirmed() > height:
            self._hold()
            return False
        self._queue.popleft()
        live = self._surface.height() is None
        self._hidden = isinstance(request, Pause) and live and visible
        gate.offer(request)
        self._settle()
        return False

    def _unconfirmed(self) -> int:
        surface = self._surface
        span = surface.span() if self._beat is None else surface.body()
        return max(0, span - self._offset)

    def _unread(self) -> bool:
        return (
            self._surface.height() is not None
            and self._surface.visible()
            and self._unconfirmed() > 0
        )

    def _overflow(self) -> bool:
        height = self._surface.height()
        if (
            height is None
            or not self._surface.visible()
            or self._unconfirmed() <= height
        ):
            return False
        self._hold()
        return True

    def _hold(self) -> None:
        self.gate.hold()
        self._settle()

    def _settle(self) -> None:
        gen = self.gate.fence
        if gen is not None:
            self._surface.settle(gen)

    def _confirm(self) -> None:
        self._surface.confirm()
        self._offset = 0
        self._beat = None

    def _present(self) -> None:
        height = self._surface.height()
        span = self._surface.span() - self._offset
        pin = height is not None and self._unconfirmed() > 0 and span > height
        paged = isinstance(self.gate.phase, Armed) and self.gate.holding
        self._surface.show(self._offset if pin else None, paged)
