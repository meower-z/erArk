"""
Tk 自动分页状态机模块，不依赖 Tk。
提供顺序状态机 `Pager` 以统一管理未读分页、绘制就绪门限、跳过开关、视口状态与注意力投影。
"""

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Literal

from Script.Frontend.Tk.page_model import (
    Armed,
    Item,
    Narrative,
    Phase,
    Responder,
    Settling,
    Shown,
    Surface,
    View,
    Wait,
    units,
)
from Script.Protocol import (
    AttachmentSnapshot,
    Attention,
    AttentionProjection,
    BackendEvent,
    BgColorOp,
    ButtonOp,
    Choose,
    Clear,
    ClearButtonsOp,
    Continue,
    Exit,
    ImageButtonOp,
    InputText,
    Pause,
    RenderChunk,
    RequestKind,
    SkipPauses,
    StyleDefOp,
    SubmitChoice,
    SubmitText,
    SyncPanel,
    UiRequest,
    UiResponse,
)

QUEUE_LIMIT = 1024
"""分页器内部待处理端口事件队列允许积压的最大事件条数。"""


class Pager:
    """顺序驱动自动分页与输入调度的状态机，负责队列排程、翻页与清屏停顿、应答提交及注意力投影发布。"""

    def __init__(self, surface: Surface, port: Responder, epoch: int) -> None:
        """
        初始化分页状态机并绑定画布适配器、应答端口与当前控制器代次

        参数：
        surface (Surface) -- 实现量测、渲染与视口呈现的画布对象
        port (Responder) -- 提交应答与查询控制权的端口对象
        epoch (int) -- 当前前端附着获得的控制器代次编号

        返回值类型：None
        """
        self._surface = surface
        self._port = port
        self._epoch = epoch
        self._events: deque[Item | RenderChunk] = deque()
        self._items: deque[Item] = deque()
        self._gen = 0
        self._seq = 0
        self._offset = 0
        self._menu = False
        self.phase: Phase = "streaming"
        """当前所处阶段，可为 "streaming"、"closed"、Settling 或 Armed。"""
        self.view: View = "follow"
        """当前视口模式，"follow" 表示跟随最新内容，"browsing" 表示保持浏览位置。"""
        self.skip = False
        """当前是否开启跳过暂停与自动分页的开关状态。"""
        self.attention = AttentionProjection(0, "flowing", None, 0, ())
        """当前对外发布的不可变注意力投影实例。"""

    @property
    def armed(self) -> bool:
        """
        只读属性，判断当前阶段是否已绘制就绪并处于等待玩家操作状态

        参数：无

        返回值类型：bool -- 当前阶段为 Armed 时返回 True，否则返回 False
        """
        return isinstance(self.phase, Armed)

    @property
    def request(self) -> UiRequest | None:
        """
        只读属性，返回当前已就绪等待应答的后端输入请求，无就绪请求时返回 None

        参数：无

        返回值类型：UiRequest | None -- 已就绪的 Pause、Choose 或 InputText 请求，否则为 None
        """
        match self.phase:
            case Armed(wait=Pause() | Choose() | InputText() as request):
                return request
        return None

    def room(self) -> int:
        """
        计算待处理端口事件队列距离上限还可继续入队的事件条数

        参数：无

        返回值类型：int -- 队列剩余可用容量，满载或超限时小于等于 0
        """
        return QUEUE_LIMIT - len(self._events)

    def attach(self, snapshot: AttachmentSnapshot) -> None:
        """
        回放附着快照中的历史渲染与清屏投影，标记为已读后执行一次旧行裁剪，并按活跃按钮更新菜单状态。
        随后恢复快照中的跳过开关，将挂起请求入队并推进状态机。

        参数：
        snapshot (AttachmentSnapshot) -- 附着会话端口时返回的状态快照

        返回值类型：None
        """
        for event in snapshot.projection:
            match event:
                case RenderChunk():
                    self._surface.render(event.ops)
                case Clear():
                    self._surface.clear(event.target)
        self._confirm()
        self._surface.trim()
        self._menu = bool(self._surface.buttons())
        self.skip = snapshot.skip_pauses
        if snapshot.pending_request is not None:
            self._events.append(snapshot.pending_request)
        self._step()

    def receive(self, events: Iterable[BackendEvent]) -> None:
        """
        接收一批后端事件，遇退出事件立即关闭分页器，其余事件按序入队并推进状态机

        参数：
        events (Iterable[BackendEvent]) -- 从会话端口拉取的后端事件可迭代对象

        返回值类型：None
        """
        for event in events:
            if self.phase == "closed":
                break
            match event:
                case Exit():
                    self._close()
                case _:
                    self._events.append(event)
        self._step()

    def proceed(self) -> None:
        """
        处理玩家继续操作：浏览态下先切回跟随模式，跟随态下放行已就绪的分页停顿或后端暂停请求

        参数：无

        返回值类型：None
        """
        if self.phase == "closed":
            return
        if self.view == "browsing":
            self.view = "follow"
        else:
            match self.phase:
                case Armed(wait="page"):
                    self._turn()
                case Armed(wait=Pause() as request):
                    self._respond(Continue(self._epoch, request.request_id))
        self._present()

    def answer(self, text: str, origin: Literal["keyboard", "button"]) -> bool:
        """
        按当前就绪的后端请求构造玩家应答并提交到端口，同步刷新界面呈现与注意力投影

        参数：
        text (str) -- 玩家输入的文本内容或点击按钮对应的命令标识
        origin (Literal["keyboard", "button"]) -- 应答来源，键盘提交为 "keyboard"，按钮点击为 "button"

        返回值类型：bool -- 构造出合法应答且端口接收时返回 True，否则返回 False
        """
        response = self._response(text, origin)
        accepted = response is not None and self._respond(response)
        self._present()
        return accepted

    def fast_forward(self) -> None:
        """
        处理玩家右键跳过：切回跟随模式，并在流式、分页停顿或暂停请求下开启跳过并放行或提交应答

        参数：无

        返回值类型：None
        """
        if self.phase == "closed":
            return
        self.view = "follow"
        match self.phase:
            case "streaming":
                self.skip = True
                self._confirm()
            case Settling(wait="page") | Armed(wait="page"):
                self.skip = True
                self._seq += 1
                self._confirm()
                self._stream()
            case Settling(wait=Pause(skippable=True) as request) | Armed(
                wait=Pause() as request
            ):
                self.skip = True
                self._respond(Continue(self._epoch, request.request_id, True))
            case Settling(wait=Pause()):
                self.skip = True
        self._step()

    def settled(self, gen: int) -> None:
        """
        处理绘制就绪回调：代次与当前 Settling 阶段匹配时转为 Armed，并在选择或文本请求时聚焦输入框

        参数：
        gen (int) -- 回调携带的等待代次编号

        返回值类型：None
        """
        match self.phase:
            case Settling(gen=current, wait=wait) if current == gen:
                self.phase = Armed(wait)
                if isinstance(wait, Choose | InputText):
                    self._surface.focus()
        self._present()

    def scroll(self, view: View) -> None:
        """
        处理玩家手动滚动后的视口模式切换，超屏未读内容固定显示期间保持浏览模式，并刷新界面呈现

        参数：
        view (View) -- 滚动后文本框上报的目标视口模式，"follow" 或 "browsing"

        返回值类型：None
        """
        if self.phase != "closed":
            pinned = self._overflows(self._surface.height())
            self.view = "browsing" if pinned else view
        self._present()

    def close(self) -> None:
        """
        清空内部队列、递增代次并进入终态 "closed"，随后发布关闭注意力投影

        参数：无

        返回值类型：None
        """
        self._close()
        self._present()

    def _step(self) -> None:
        self._reconcile()
        self._present()

    def _reconcile(self) -> None:
        while self.phase == "streaming" and (item := self._head()) is not None:
            height = self._page()
            if height is not None and not self._surface.unread():
                self._confirm()
            if self._holds(item, height):
                self._wait("page")
                return
            self._items.popleft()
            self._apply(item)

    def _head(self) -> Item | None:
        while not self._items and self._events:
            self._items.extend(_split(self._events.popleft()))
        return self._items[0] if self._items else None

    def _ahead(self) -> Iterator[Item]:
        yield from self._items
        for event in self._events:
            yield from _split(event)

    def _page(self) -> int | None:
        return None if self._menu or self.skip else self._surface.height()

    def _unread(self) -> int:
        return max(0, self._surface.span() - self._offset)

    def _overflows(self, height: int | None) -> bool:
        return height is not None and self._unread() > height

    def _holds(self, item: Item, height: int | None) -> bool:
        if height is None or self._unread() == 0:
            return False
        match item:
            case Narrative():
                shown: list[Shown] = [item]
            case ButtonOp() | ImageButtonOp():
                shown = self._menu_block()
            case Clear(target="screen"):
                return True
            case _:
                return False
        return self._surface.measure(shown) - self._offset > height

    def _menu_block(self) -> list[Shown]:
        block: list[Shown] = []
        for item in self._ahead():
            match item:
                case Clear(target="input"):
                    continue
                case Clear() | Pause() | Choose() | InputText():
                    break
                case Narrative() | ButtonOp() | ImageButtonOp():
                    block.append(item)
        return block

    def _apply(self, item: Item) -> None:
        match item:
            case Narrative():
                self._surface.render(item.ops)
                if self._menu or self.skip:
                    self._confirm()
                elif self._overflows(self._surface.height()):
                    self._wait("page")
            case ButtonOp() | ImageButtonOp():
                self._surface.render((item,))
                if item.command_id in self._surface.buttons():
                    self._menu = True
                    self._confirm()
            case StyleDefOp():
                self._surface.render((item,))
                if self._overflows(self._page()):
                    self._wait("page")
            case BgColorOp():
                self._surface.render((item,))
            case ClearButtonsOp():
                self._surface.render((item,))
                self._menu = self._menu and bool(self._surface.buttons())
            case Clear(target="screen"):
                self._surface.clear("screen")
                self._offset = 0
                self._menu = False
                self.view = "follow"
            case Clear(target=target):
                self._surface.clear(target)
                self._menu = self._menu and target != "buttons"
            case SkipPauses() | SyncPanel():
                self.skip = isinstance(item, SkipPauses) and item.enabled
                if self.skip:
                    self._confirm()
            case Pause(skippable=True) if self.skip:
                skip = Continue(self._epoch, item.request_id, True)
                if self._port.submit(skip):
                    self._seq += 1
                    self._confirm()
            case Pause() | Choose() | InputText():
                self.skip = self.skip and isinstance(item, Pause)
                self._wait(item)

    def _turn(self) -> None:
        self._seq += 1
        height = self._surface.height()
        if height is not None and self._unread() > height:
            self._offset += height
            if self._unread() > height:
                self._wait("page")
                return
        else:
            self._confirm()
        self._stream()
        self._reconcile()

    def _response(
        self, text: str, origin: Literal["keyboard", "button"]
    ) -> UiResponse | None:
        epoch = self._epoch
        match self.request:
            case Pause() as request if text == "":
                return Continue(epoch, request.request_id)
            case Choose() as request if text != "":
                return SubmitChoice(epoch, request.request_id, text, origin)
            case InputText() as request if _fits(request, text):
                return SubmitText(epoch, request.request_id, text)
        return None

    def _respond(self, response: UiResponse) -> bool:
        accepted = self._port.submit(response)
        if accepted:
            self._seq += 1
            self.view = "follow"
            self._confirm()
            self._menu = self._menu and isinstance(response, Continue)
        elif not self._port.controls(self._epoch):
            self._close()
            return False
        self._stream()
        self._reconcile()
        return accepted

    def _confirm(self) -> None:
        self._surface.confirm()
        self._offset = 0

    def _wait(self, wait: Wait) -> None:
        self._gen += 1
        self.phase = Settling(self._gen, wait)
        self._surface.settle(self._gen)

    def _stream(self) -> None:
        self._gen += 1
        self.phase = "streaming"

    def _close(self) -> None:
        if self.phase != "closed":
            self._gen += 1
            self._events.clear()
            self._items.clear()
            self.phase = "closed"

    def _present(self) -> None:
        if self.phase != "closed":
            top = (
                self._offset
                if self._overflows(self._surface.height())
                else None
            )
            cue = self.phase == Armed("page")
            self._surface.show(self.view, top, cue)
        now = self.attention
        attention, kind, actions = self._view()
        view = AttentionProjection(
            now.version, attention, kind, self._seq, actions
        )
        if now.attention != "closed" and view != now:
            self.attention = replace(view, version=now.version + 1)

    def _view(self) -> tuple[Attention, RequestKind | None, tuple[str, ...]]:
        match self.phase:
            case "closed":
                return "closed", None, ()
            case Armed(wait="page"):
                return "hold_page", None, ("continue",)
            case Armed(wait=Choose() as request):
                return "awaiting_backend", "choose", request.valid_ids
            case Armed(wait=InputText()):
                return "awaiting_backend", "text", ("text",)
            case Armed(wait=Pause()):
                return "awaiting_backend", "wait", ("continue",)
        return "flowing", None, ()


def _split(event: Item | RenderChunk) -> list[Item]:
    return units(event) if isinstance(event, RenderChunk) else [event]


def _fits(request: InputText, text: str) -> bool:
    return (request.allow_empty or text != "") and len(text) <= request.max_len
