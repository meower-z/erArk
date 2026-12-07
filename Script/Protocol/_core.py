"""
协议端口共享核心模块。
提供渲染指令字节估算、会话生命周期阶段枚举以及 UiPort 通用状态机基类 PortCore。
"""

import dataclasses
import enum
import threading
from abc import abstractmethod
from collections.abc import Sequence
from typing import get_args, override

from Script.Protocol.messages import (
    BackendEvent,
    BgColorOp,
    Cancel,
    Choose,
    Clear,
    ClearTarget,
    Continue,
    Exit,
    ExitReason,
    InputText,
    NarrativeChunk,
    NarrativeOp,
    NarrativePacket,
    PanelChunk,
    PanelMode,
    Pause,
    RenderChunk,
    RenderOp,
    SessionCancelled,
    SkipPauses,
    StoryPacket,
    StoryPreview,
    StorySegment,
    StyleDefOp,
    SubmitChoice,
    SubmitText,
    SummaryPacket,
    SyncPanel,
    UiRequest,
    UiResponse,
)
from Script.Protocol._projection import Projection
from Script.Protocol.diagnostic_events import (
    DiagnosticLevel,
    DiagnosticNotice,
    validate_diagnostic,
)
from Script.Protocol.narrative_events import _merged
from Script.Protocol.ports import UiPort

MAX_CHUNK_OPS = 256
MAX_CHUNK_BYTES = 32 * 1024

type Answer = Continue | SubmitChoice | SubmitText

_NARRATIVE_OPS = get_args(NarrativeOp.__value__)


def _payload_bytes(value: object) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, tuple):
        return sum(_payload_bytes(item) for item in value)
    return 8


def op_bytes(op: RenderOp) -> int:
    """估算单条渲染指令的 UTF-8 与字段负载字节数，用于判断是否触发分块刷新阈值。"""
    return sum(
        _payload_bytes(getattr(op, field.name))
        for field in dataclasses.fields(op)
    )


class Phase(enum.Enum):
    """会话生命周期阶段枚举：开放中 OPEN、已正常结束 FINISHED 与已关闭或取消 CLOSED。"""

    OPEN = enum.auto()
    FINISHED = enum.auto()
    CLOSED = enum.auto()


class PortCore(UiPort):
    """
    UiPort 的抽象基类，集中实现渲染指令缓冲分块、事件序号与请求编号递增、暂停跳过状态、
    屏幕投影记录以及响应合法性校验。
    子类通过实现事件投递、等待应答与取消清理三个内部钩子提供具体传输方式。
    """

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._cond = threading.Condition()
        self._phase = Phase.OPEN
        self._close_reason = ""
        self._seq = 0
        self._epoch = 0
        self._attached = False
        self._request_id = 0
        self._pending: UiRequest | None = None
        self._answer: Answer | None = None
        self._skip = False
        self._ops: list[RenderOp] = []
        self._carrier: type[RenderChunk] = RenderChunk
        self._ops_bytes = 0
        self._panel_replace = False
        self._exit: Exit | None = None
        self._projection = Projection(session_id)
        self._preview: list[StorySegment] | None = None

    @abstractmethod
    def _deliver(self, event: BackendEvent) -> None:
        raise NotImplementedError

    @abstractmethod
    def _deliver_oob(self, notice: DiagnosticNotice) -> None:
        raise NotImplementedError

    @abstractmethod
    def _wait_answer(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def _cancelled(self, exit_event: Exit) -> None:
        raise NotImplementedError

    @override
    def emit_op(self, op: RenderOp) -> None:
        self._buffer(RenderChunk, op)

    @override
    def emit_narrative(self, op: NarrativeOp) -> None:
        _narrative((op,))
        self._buffer(NarrativeChunk, op)

    @override
    def emit_story(
        self,
        *,
        notice: Sequence[NarrativeOp] = (),
        story: Sequence[NarrativeOp] = (),
        segments: Sequence[StorySegment] = (),
    ) -> None:
        packed = _story_segments(notice, story, segments)
        packet = StoryPacket(self._session_id, 0, segments=packed)
        with self._cond:
            self._require_open()
            if self._preview is not None:
                expected = tuple(
                    StorySegment(kind, ops)
                    for kind, ops in _merged(
                        (seg.kind, seg.ops) for seg in self._preview
                    )
                )
                if packet.segments != expected:
                    raise ValueError(
                        "closing story packet does not match open previews"
                    )
                packet = dataclasses.replace(packet, previewed=True)
            self._flush()
            self._preview = None
            self._publish(dataclasses.replace(packet, seq=self._next_seq()))

    @override
    def preview_story(self, segments: Sequence[StorySegment]) -> None:
        packed = _preview_segments(segments)
        preview = StoryPreview(self._session_id, 0, packed)
        with self._cond:
            self._require_open()
            self._flush()
            event = dataclasses.replace(preview, seq=self._next_seq())
            if self._preview is None:
                self._preview = list(event.segments)
            else:
                self._preview.extend(event.segments)
            self._publish(event)

    @override
    def emit_summary(self, ops: Sequence[NarrativeOp]) -> None:
        packet = SummaryPacket(self._session_id, 0, _narrative(ops))
        if not packet.ops:
            raise ValueError("summary packet carries no ops")
        self._publish_packet(packet)

    def _publish_packet(self, packet: NarrativePacket) -> None:
        with self._cond:
            self._require_open()
            self._flush()
            self._publish(dataclasses.replace(packet, seq=self._next_seq()))

    @override
    def emit_panel(self, op: RenderOp) -> None:
        self._buffer(PanelChunk, op)

    @override
    def begin_panel_frame(self, *, discard_buffered: bool = True) -> None:
        with self._cond:
            self._require_open()
            if self._carrier is PanelChunk and self._ops:
                if discard_buffered:
                    self._ops = [
                        op
                        for op in self._ops
                        if isinstance(op, StyleDefOp | BgColorOp)
                    ]
                    self._ops_bytes = sum(op_bytes(op) for op in self._ops)
            elif self._ops:
                self._flush()
            self._carrier = PanelChunk
            self._panel_replace = True

    def _buffer(self, carrier: type[RenderChunk], op: RenderOp) -> None:
        with self._cond:
            self._require_open()
            if carrier is not self._carrier:
                self._flush()
                self._carrier = carrier
            self._ops.append(op)
            self._ops_bytes += op_bytes(op)
            if carrier is not PanelChunk and (
                len(self._ops) >= MAX_CHUNK_OPS
                or self._ops_bytes >= MAX_CHUNK_BYTES
            ):
                self._flush()

    @override
    def flush(self) -> None:
        with self._cond:
            self._require_open()
            self._flush()

    @override
    def clear(self, target: ClearTarget) -> None:
        with self._cond:
            self._require_open()
            self._flush()
            if target == "screen":
                self._panel_replace = False
            self._publish(Clear(self._session_id, self._next_seq(), target))

    @override
    def sync_panel(self, panel_id: int, mode: PanelMode) -> None:
        with self._cond:
            self._require_open()
            self._flush()
            self._skip = False
            self._publish(
                SyncPanel(self._session_id, self._next_seq(), panel_id, mode)
            )

    @override
    def set_skip_pauses(self, enabled: bool) -> None:
        with self._cond:
            self._require_open()
            self._flush()
            self._skip = enabled
            self._publish(
                SkipPauses(self._session_id, self._next_seq(), enabled)
            )

    @override
    def pause(
        self, *, skippable: bool = True, line_mode: bool = False
    ) -> Continue:
        with self._cond:
            self._require_open()
            self._flush()
            if skippable and self._skip:
                return Continue(self._epoch, 0, skip_pauses=True)
            request = Pause(
                self._session_id,
                self._next_seq(),
                self._epoch,
                self._next_request_id(),
                skippable,
                line_mode,
            )
            return self._ask(request, Continue)

    @override
    def choose(
        self, valid_ids: tuple[str, ...], *, echo: bool = False
    ) -> SubmitChoice:
        with self._cond:
            self._require_open()
            self._flush()
            self._skip = False
            request = Choose(
                self._session_id,
                self._next_seq(),
                self._epoch,
                self._next_request_id(),
                valid_ids,
                echo,
            )
            return self._ask(request, SubmitChoice)

    @override
    def input_text(
        self, max_len: int, *, allow_empty: bool = False
    ) -> SubmitText:
        with self._cond:
            self._require_open()
            self._flush()
            self._skip = False
            request = InputText(
                self._session_id,
                self._next_seq(),
                self._epoch,
                self._next_request_id(),
                max_len,
                allow_empty,
            )
            return self._ask(request, SubmitText)

    @override
    def emit_diagnostic(
        self,
        level: DiagnosticLevel,
        summary: str,
        *,
        detail: str = "",
        source: str = "",
        count: int = 1,
    ) -> None:
        validate_diagnostic(level, summary, count)
        with self._cond:
            if self._phase is not Phase.OPEN or self._exit is not None:
                return
            notice = DiagnosticNotice(
                self._session_id,
                self._next_seq(),
                level,
                summary,
                detail,
                source,
                count,
            )
            self._deliver_oob(notice)

    @override
    def finish(self, reason: ExitReason, save_slot: str | None = None) -> None:
        with self._cond:
            self._require_open()
            chunk = self._take_chunk()
            exit_event = Exit(
                self._session_id, self._next_seq(), reason, save_slot
            )
            self._exit = exit_event
            if chunk is not None:
                self._publish(chunk)
            self._publish(exit_event)
            if self._phase is Phase.OPEN:
                self._phase = Phase.FINISHED

    @override
    def close(self, reason: str = "closed") -> None:
        with self._cond:
            self._close(reason)

    def _close(self, reason: str) -> None:
        self._preview = None
        if self._phase is Phase.OPEN:
            self._ops.clear()
            self._ops_bytes = 0
            self._panel_replace = False
            self._close_reason = reason
            self._pending = None
            if self._exit is None:
                self._exit = Exit(
                    self._session_id, self._next_seq(), "cancelled"
                )
            self._cancelled(self._exit)
        self._phase = Phase.CLOSED
        self._cond.notify_all()

    def _accept(self, response: UiResponse) -> bool:
        if (
            self._phase is not Phase.OPEN
            or not self._attached
            or response.controller_epoch != self._epoch
        ):
            return False
        if isinstance(response, Cancel):
            self._close(response.reason)
            return True
        request = self._pending
        if request is None or response.request_id != request.request_id:
            return False
        match request, response:
            case Pause(), Continue():
                self._skip = self._skip or response.skip_pauses
            case Choose(), SubmitChoice():
                pass
            case InputText(), SubmitText() if _text_fits(request, response):
                pass
            case _:
                return False
        self._pending = None
        self._answer = response
        self._cond.notify_all()
        return True

    def _ask[A: Answer](self, request: UiRequest, kind: type[A]) -> A:
        self._pending = request
        self._publish(request)
        self._wait_answer()
        answer, self._answer = self._answer, None
        if isinstance(answer, kind):
            return answer
        raise SessionCancelled(self._close_reason)

    def _require_open(self) -> None:
        if self._phase is not Phase.OPEN:
            raise SessionCancelled(self._close_reason or self._phase.name)

    def _flush(self) -> None:
        chunk = self._take_chunk()
        if chunk is not None:
            self._publish(chunk)

    def _take_chunk(self) -> RenderChunk | None:
        if not self._ops:
            return None
        ops = tuple(self._ops)
        self._ops.clear()
        self._ops_bytes = 0
        if self._carrier is PanelChunk:
            replace = self._panel_replace
            self._panel_replace = False
            return PanelChunk(
                self._session_id, self._next_seq(), ops, replace=replace
            )
        return self._carrier(self._session_id, self._next_seq(), ops)

    def _publish(self, event: BackendEvent) -> None:
        self._projection.record(event)
        self._deliver(event)

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _next_request_id(self) -> int:
        self._request_id += 1
        return self._request_id


def _narrative(ops: Sequence[NarrativeOp]) -> tuple[NarrativeOp, ...]:
    packed = tuple(ops)
    for op in packed:
        if not isinstance(op, _NARRATIVE_OPS):
            raise TypeError(f"narrative output cannot carry {op!r}")
    return packed


def _preview_segments(
    segments: Sequence[StorySegment],
) -> tuple[StorySegment, ...]:
    packed = tuple(segments)
    for seg in packed:
        if not isinstance(seg, StorySegment):
            raise TypeError(f"story segment expected, got {seg!r}")
    return packed


def _story_segments(
    notice: Sequence[NarrativeOp],
    story: Sequence[NarrativeOp],
    segments: Sequence[StorySegment],
) -> tuple[StorySegment, ...]:
    packed = tuple(segments)
    if packed:
        if notice or story:
            raise ValueError(
                "story packet cannot mix segments with notice or story"
            )
        for seg in packed:
            if not isinstance(seg, StorySegment):
                raise TypeError(f"story segment expected, got {seg!r}")
        return packed
    built: list[StorySegment] = []
    notice_ops = _narrative(notice)
    if notice_ops:
        built.append(StorySegment("notice", notice_ops))
    story_ops = _narrative(story)
    if story_ops:
        built.append(StorySegment("story", story_ops))
    return tuple(built)


def _text_fits(request: InputText, response: SubmitText) -> bool:
    return len(response.text) <= request.max_len and (
        request.allow_empty or response.text != ""
    )
