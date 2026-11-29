"""不依赖 Tk 的纯状态输入门控模块，管理挂起请求、输入就绪门控与跳过暂停开关，发布注意力投影并生成协议应答。"""

from dataclasses import replace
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


class InputGate:
    """管理单个控制器代次下的挂起请求、就绪门控与跳过暂停开关，发布注意力投影并将键鼠提交转换为 `UiResponse`。"""

    def __init__(self, epoch: int) -> None:
        """
        按控制器代次初始化输入门控，初始无挂起请求、未就绪、跳过开关关闭且文本区不可显示。
        初始注意力投影处于 "not_ready" 状态，版本与确认序号均为 0。

        参数：
        epoch (int) -- 当前附着连接的控制器代次编号

        返回值类型：None
        """
        self.epoch = epoch
        """当前门控绑定的控制器代次编号。"""
        self.request: UiRequest | None = None
        """当前等待应答的后端输入请求，空闲时为 `None`。"""
        self.armed = False
        """输入门控当前是否已就绪并允许提交玩家操作。"""
        self.skip_requested = False
        """前端当前的跳过暂停开关，指示是否处于跳过可跳过暂停的状态。"""
        self.ready = False
        """文本区是否可显示，未关闭且为 False 时投影为 "not_ready"，`close` 也设为 False 且终态为 "closed"。"""
        self.attention = AttentionProjection(0, "not_ready", None, 0, ())
        """当前对外发布的注意力投影，每次状态变化时替换为新实例而不原地修改。"""

    def offer(self, request: UiRequest) -> Continue | None:
        """
        登记新的后端输入请求并解除就绪状态，门控已关闭时直接忽略并返回 `None`。
        请求不是 `Pause` 时，本方法关闭跳过开关。
        跳过开关开启且请求为可跳过暂停时，本方法直接返回带跳过标记的 `Continue`。

        参数：
        request (UiRequest) -- 后端发来的新输入请求

        返回值类型：Continue | None -- 命中跳过条件时返回带跳过标记的 `Continue`，否则返回 `None`
        """
        if self.attention.attention == "closed":
            return None
        self.request = request
        self.armed = False
        if not isinstance(request, Pause):
            self.skip_requested = False
        self._refresh()
        return self._queued_skip()

    def arm(self) -> Continue | None:
        """
        尝试开启输入就绪门控。
        文本区不可显示时，本方法保持未就绪并返回 `None`。
        文本区可显示、跳过开关开启且挂起请求为可跳过暂停时，返回带跳过标记的 `Continue` 而不置为就绪。
        其余文本区可显示且存在挂起请求的情况下，本方法将门控置为就绪。

        参数：无

        返回值类型：Continue | None -- 文本区可显示且命中跳过条件时返回带跳过标记的 `Continue`，否则返回 `None`
        """
        answer = self._queued_skip() if self.ready else None
        self.armed = self.ready and answer is None and self.request is not None
        self._refresh()
        return answer

    def set_ready(self, ready: bool) -> None:
        """
        更新文本区是否可显示的状态并刷新注意力投影。
        设为 `False` 时同时解除输入就绪状态，并保留当前挂起请求。

        参数：
        ready (bool) -- 文本区是否可显示（文本区已映射且宽高均大于 1 像素时为 True）

        返回值类型：None
        """
        self.ready = ready
        self.armed = self.armed and ready
        self._refresh()

    def wants_focus(self) -> bool:
        """
        判断当前挂起请求是否需要把焦点切到输入框，请求为 `Choose` 或 `InputText` 时为 `True`

        参数：无

        返回值类型：bool -- 需要聚焦输入框时返回 True，否则返回 False
        """
        return isinstance(self.request, (Choose, InputText))

    def submit(
        self, text: str, origin: Literal["keyboard", "button"]
    ) -> UiResponse | None:
        """
        在门控已就绪时按当前请求类型构造应答，不解除就绪状态（保持就绪直至 `accepted` 或 `rejected`）；
        未就绪、`Choose` 收到空文本或文本不符合要求时返回 `None`

        参数：
        text (str) -- 提交的输入文本
        origin (Literal["keyboard", "button"]) -- 触发来源，键盘为 "keyboard"，按钮为 "button"

        返回值类型：UiResponse | None -- 合法时返回对应 `Continue`、`SubmitChoice` 或 `SubmitText`，否则返回 None
        """
        if not self.armed:
            return None
        match self.request:
            case Pause() as request if text == "":
                return Continue(self.epoch, request.request_id)
            case Choose() as request if text != "":
                return SubmitChoice(
                    self.epoch, request.request_id, text, origin
                )
            case InputText() as request if _fits(request, text):
                return SubmitText(self.epoch, request.request_id, text)
        return None

    def continue_pause(self, skip_pauses: bool) -> Continue | None:
        """
        在门控已就绪且当前请求为 `Pause` 时构造并返回 `Continue` 应答，不解除就绪状态

        参数：
        skip_pauses (bool) -- 是否在应答中请求开启跳过暂停模式

        返回值类型：Continue | None -- 处于就绪暂停状态时返回 `Continue`，否则返回 None
        """
        request = self.request
        if not self.armed or not isinstance(request, Pause):
            return None
        return Continue(self.epoch, request.request_id, skip_pauses=skip_pauses)

    def right_click(self) -> None:
        """
        记录玩家右键触发的跳过请求。仅在无挂起请求或当前请求为 `Pause` 时将跳过开关置为 `True`。

        参数：无

        返回值类型：None
        """
        if self.request is None or isinstance(self.request, Pause):
            self.skip_requested = True

    def observe(self, event: SkipPauses | SyncPanel) -> None:
        """
        根据后端事件更新跳过开关。收到 `SkipPauses` 时按 `event.enabled` 设置开关。
        收到 `SyncPanel` 时将开关置为 `False`。

        参数：
        event (SkipPauses | SyncPanel) -- 后端事件流中的 `SkipPauses` 或 `SyncPanel` 事件

        返回值类型：None
        """
        self.skip_requested = isinstance(event, SkipPauses) and event.enabled

    def accepted(self, response: UiResponse) -> None:
        """
        应答被端口接受后清空挂起请求并解除就绪状态，计入一次确认（`seq` 加一）并重新发布投影。
        本方法保持跳过开关当前值不变。

        参数：
        response (UiResponse) -- 已被端口接受的应答对象，本方法不读取该参数

        返回值类型：None
        """
        self.request = None
        self.armed = False
        self._refresh(confirmed=1)

    def rejected(self) -> None:
        """
        应答被端口拒绝时丢弃过期的挂起请求并解除就绪状态

        参数：无

        返回值类型：None
        """
        self.request = None
        self.armed = False
        self._refresh()

    def close(self) -> None:
        """
        丢弃挂起请求、解除输入就绪并发布终态 `closed` 注意力投影，此后投影不再变化

        参数：无

        返回值类型：None
        """
        self.request = None
        self.armed = False
        self.ready = False
        self._publish("closed", None, (), self.attention.seq)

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
        if not self.ready:
            return "not_ready", None, ()
        match self.request:
            case Choose() as request if self.armed:
                return "awaiting_backend", "choose", request.valid_ids
            case InputText() if self.armed:
                return "awaiting_backend", "text", ("text",)
            case Pause() if self.armed:
                return "awaiting_backend", "wait", ("continue",)
        return "flowing", None, ()

    def _queued_skip(self) -> Continue | None:
        request = self.request
        if (
            self.skip_requested
            and isinstance(request, Pause)
            and request.skippable
        ):
            return Continue(self.epoch, request.request_id, skip_pauses=True)
        return None


def _fits(request: InputText, text: str) -> bool:
    return (request.allow_empty or text != "") and len(text) <= request.max_len
