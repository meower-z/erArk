"""不依赖 Tk 的纯状态输入门控模块，管理翻页停顿、请求重绘等待、输入就绪、跳过暂停开关与注意力投影。"""

from dataclasses import dataclass, replace
from typing import Literal

from Script.Protocol import (
    Attention,
    AttentionProjection,
    Choose,
    Continue,
    InputText,
    Pause,
    RequestKind,
    SkipPauses,
    SubmitChoice,
    SubmitText,
    SyncPanel,
    UiRequest,
    UiResponse,
)


@dataclass(frozen=True)
class Streaming:
    """表示当前没有挂起输入请求的流式阶段。"""


@dataclass(frozen=True)
class HoldPage:
    """表示叙事分页产生的翻页停顿等待标记，等待玩家确认后继续显示后续内容。"""


type Wait = UiRequest | HoldPage


@dataclass(frozen=True)
class Settling:
    """表示后端输入请求或翻页停顿已登记但窗口尚未完成重绘的等待重绘阶段。"""

    gen: int
    """本次进入等待重绘阶段时分配的递增重绘代次编号。"""
    wait: Wait
    """正在等待窗口重绘完成的后端输入请求或翻页停顿标记。"""


@dataclass(frozen=True)
class Armed:
    """表示后端输入请求或翻页停顿已完成重绘并可接收玩家操作的输入就绪阶段。"""

    wait: Wait
    """当前已就绪并等待玩家确认的后端输入请求或翻页停顿标记。"""


@dataclass(frozen=True)
class Closed:
    """表示门控已关闭的终态阶段。"""


type Phase = Streaming | Settling | Armed | Closed


class InputGate:
    """
    管理单个控制器代次下的门控阶段、重绘代次编号与跳过暂停开关。
    本类维护注意力投影，并将键鼠操作转换为 `UiResponse`。
    """

    def __init__(self, epoch: int) -> None:
        """
        按控制器代次初始化输入门控。
        初始阶段为 `Streaming`，跳过暂停开关关闭，初始投影为 `flowing`。

        参数：
        epoch (int) -- 当前附着连接的控制器代次编号

        返回值类型：None
        """
        self.epoch = epoch
        """当前门控绑定的控制器代次编号。"""
        self.phase: Phase = Streaming()
        """门控当前所处的阶段对象。"""
        self.skip_requested = False
        """前端当前的跳过暂停开关，指示是否处于跳过可跳过暂停的状态。"""
        self.attention = AttentionProjection(0, "flowing", None, 0, ())
        """当前对外发布的注意力投影，每次状态变化时替换为新实例而不原地修改。"""
        self._gen = 0

    @property
    def armed(self) -> bool:
        """
        只读属性，判断门控当前是否处于 `Armed` 就绪阶段。

        参数：无

        返回值类型：bool -- 处于 `Armed` 阶段时返回 True，否则返回 False
        """
        return isinstance(self.phase, Armed)

    @property
    def fence(self) -> int | None:
        """
        只读属性，返回当前 `Settling` 阶段的重绘代次编号。
        门控处于其他阶段时返回 `None`。

        参数：无

        返回值类型：int | None -- 处于 `Settling` 阶段时返回重绘代次编号，否则返回 None
        """
        match self.phase:
            case Settling(gen=gen):
                return gen
        return None

    def offer(self, request: UiRequest) -> Continue | None:
        """
        登记新的后端输入请求并进入带新编号的 `Settling` 阶段。
        门控处于 `Closed` 阶段时直接返回 `None` 且不改变状态。
        请求不是 `Pause` 时关闭跳过开关。
        跳过开关开启且请求为可跳过暂停时，本方法返回带跳过标记的 `Continue`。

        参数：
        request (UiRequest) -- 后端发来的新输入请求

        返回值类型：Continue | None -- 命中跳过条件时返回带跳过标记的 `Continue`，否则返回 None
        """
        if isinstance(self.phase, Closed):
            return None
        if not isinstance(request, Pause):
            self.skip_requested = False
        self._settle(request)
        return self._queued_skip(request)

    def hold(self) -> None:
        """
        登记一次翻页停顿，分配新的重绘代次编号并进入 `Settling` 阶段。
        若门控已处于 `Closed` 阶段，则本方法不改变状态。

        参数：无

        返回值类型：None
        """
        if not isinstance(self.phase, Closed):
            self._settle(HoldPage())

    @property
    def holding(self) -> bool:
        """
        只读属性，判断门控当前等待项是否为翻页停顿标记 `HoldPage`。

        参数：无

        返回值类型：bool -- 处于等待重绘或就绪的翻页停顿阶段时返回 True，否则返回 False
        """
        match self.phase:
            case Settling(wait=HoldPage()) | Armed(wait=HoldPage()):
                return True
        return False

    @property
    def request(self) -> UiRequest | None:
        """
        只读属性，返回当前挂起的后端输入请求。
        处于 `Streaming`、`Closed` 或翻页停顿阶段时返回 `None`。

        参数：无

        返回值类型：UiRequest | None -- 挂起的 `Pause`、`Choose` 或 `InputText` 请求，否则返回 None
        """
        match self.phase:
            case Settling(wait=Pause() | Choose() | InputText() as request):
                return request
            case Armed(wait=Pause() | Choose() | InputText() as request):
                return request
        return None

    def settled(self, gen: int) -> bool:
        """
        处理窗口重绘完成信号。
        当门控处于 `Settling` 且 `gen` 与当前编号一致时，切入 `Armed`、刷新投影并返回 `True`。
        编号过期或门控不在 `Settling` 阶段时返回 `False` 且不改变状态。

        参数：
        gen (int) -- 重绘完成信号携带的重绘代次编号

        返回值类型：bool -- 编号匹配并切入 `Armed` 时返回 True，否则返回 False
        """
        match self.phase:
            case Settling(gen=live, wait=wait) if live == gen:
                self.phase = Armed(wait)
                self._refresh()
                return True
        return False

    def wants_focus(self) -> bool:
        """
        判断当前门控是否需要把焦点切到输入框。
        仅在处于 `Armed` 阶段且请求为 `Choose` 或 `InputText` 时返回 `True`。

        参数：无

        返回值类型：bool -- 需要聚焦输入框时返回 True，否则返回 False
        """
        match self.phase:
            case Armed(wait=Choose() | InputText()):
                return True
        return False

    def submit(
        self, text: str, origin: Literal["keyboard", "button"]
    ) -> UiResponse | None:
        """
        在 `Armed` 阶段按当前请求类型构造协议应答，本方法不改变门控阶段。
        `Pause` 接受空文本。`Choose` 接受非空文本。`InputText` 按空串允许位与最大长度校验文本。
        门控不在 `Armed` 阶段或文本不满足条件时返回 `None`。

        参数：
        text (str) -- 提交的输入文本
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘为 "keyboard"，按钮为 "button"

        返回值类型：UiResponse | None -- 合法时返回 `Continue`、`SubmitChoice` 或 `SubmitText`，否则返回 None
        """
        if not isinstance(self.phase, Armed):
            return None
        match self.phase.wait:
            case Pause() as request if text == "":
                return Continue(self.epoch, request.request_id)
            case Choose() as request if text != "":
                return SubmitChoice(
                    self.epoch, request.request_id, text, origin
                )
            case InputText() as request if _fits(request, text):
                return SubmitText(self.epoch, request.request_id, text)
        return None

    def continue_pause(self) -> Continue | None:
        """
        在处于 `Armed` 阶段且请求为 `Pause` 时构造并返回 `Continue` 应答。
        本方法不改变门控阶段，其他阶段或请求类型下返回 `None`。

        参数：无

        返回值类型：Continue | None -- 处于就绪的 `Pause` 阶段时返回 `Continue`，否则返回 None
        """
        match self.phase:
            case Armed(wait=Pause() as request):
                return Continue(self.epoch, request.request_id)
        return None

    def right_click(self) -> Continue | None:
        """
        处理玩家右键跳过操作。
        在 `Streaming` 与翻页停顿阶段开启跳过开关并返回 `None`。
        在 `Armed` 阶段的 `Pause` 请求下开启开关并返回带跳过标记的 `Continue`。
        在 `Settling` 阶段的 `Pause` 请求下开启开关，仅在请求可跳过时返回该 `Continue`。
        其余情况返回 `None` 且不修改状态。

        参数：无

        返回值类型：Continue | None -- 需立即继续暂停时返回带跳过标记的 `Continue`，否则返回 None
        """
        match self.phase:
            case (
                Streaming() | Settling(wait=HoldPage()) | Armed(wait=HoldPage())
            ):
                self.skip_requested = True
            case Armed(wait=Pause() as request):
                self.skip_requested = True
                return Continue(
                    self.epoch, request.request_id, skip_pauses=True
                )
            case Settling(wait=Pause() as request):
                self.skip_requested = True
                return self._queued_skip(request)
        return None

    def observe(self, event: SkipPauses | SyncPanel) -> None:
        """
        根据后端事件更新跳过开关。收到 `SkipPauses` 时按 `event.enabled` 设置开关。
        收到 `SyncPanel` 时将开关置为 `False`。

        参数：
        event (SkipPauses | SyncPanel) -- 后端事件流中的 `SkipPauses` 或 `SyncPanel` 事件

        返回值类型：None
        """
        self.skip_requested = isinstance(event, SkipPauses) and event.enabled

    def accepted(self) -> None:
        """
        在应答被端口接受后切回 `Streaming` 阶段，并将确认序号 `seq` 加一后刷新投影。
        门控处于 `Closed` 阶段时本方法不执行操作，且本方法不修改跳过开关。

        参数：无

        返回值类型：None
        """
        if not isinstance(self.phase, Closed):
            self.phase = Streaming()
            self._refresh(confirmed=1)

    def rejected(self) -> None:
        """
        在应答被端口拒绝后切回 `Streaming` 阶段并刷新投影，确认序号 `seq` 保持不变。
        门控处于 `Closed` 阶段时本方法不执行操作。

        参数：无

        返回值类型：None
        """
        if not isinstance(self.phase, Closed):
            self.phase = Streaming()
            self._refresh()

    def close(self) -> None:
        """
        将门控切入终态 `Closed` 阶段并发布 `closed` 注意力投影。
        门控已关闭时重复调用不改变投影版本或状态。

        参数：无

        返回值类型：None
        """
        self.phase = Closed()
        self._publish("closed", None, (), self.attention.seq)

    def _settle(self, wait: Wait) -> None:
        self._gen += 1
        self.phase = Settling(self._gen, wait)
        self._refresh()

    def _publish(
        self,
        attention: Attention,
        kind: RequestKind | None,
        actions: tuple[str, ...],
        seq: int,
    ) -> None:
        now = self.attention
        view = replace(
            now,
            attention=attention,
            request_kind=kind,
            seq=seq,
            actions=actions,
        )
        if now.attention != "closed" and view != now:
            self.attention = replace(view, version=now.version + 1)

    def _refresh(self, confirmed: int = 0) -> None:
        self._publish(*self._view(), self.attention.seq + confirmed)

    def _view(self) -> tuple[Attention, RequestKind | None, tuple[str, ...]]:
        match self.phase:
            case Armed(wait=HoldPage()):
                return "hold_page", None, ("continue",)
            case Armed(wait=Choose() as request):
                return "awaiting_backend", "choose", request.valid_ids
            case Armed(wait=InputText()):
                return "awaiting_backend", "text", ("text",)
            case Armed(wait=Pause()):
                return "awaiting_backend", "wait", ("continue",)
        return "flowing", None, ()

    def _queued_skip(self, request: UiRequest) -> Continue | None:
        if (
            self.skip_requested
            and isinstance(request, Pause)
            and request.skippable
        ):
            return Continue(self.epoch, request.request_id, skip_pauses=True)
        return None


def _fits(request: InputText, text: str) -> bool:
    return (request.allow_empty or text != "") and len(text) <= request.max_len
