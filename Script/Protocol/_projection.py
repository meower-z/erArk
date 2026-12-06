"""
前端重连屏幕投影模块。
提供 Projection 类，增量维护有界的样式、背景、面板与屏幕指令状态以生成接入快照，叙事包保持原有包结构。
"""

import dataclasses
from collections import Counter
from collections.abc import Callable, Iterable

from Script.Protocol.messages import (
    BackendEvent,
    BgColorOp,
    ButtonOp,
    Clear,
    ClearButtonsOp,
    ImageButtonOp,
    NarrativeChunk,
    NarrativeOp,
    NarrativePacket,
    PanelChunk,
    PreloadImagesOp,
    RenderChunk,
    RenderOp,
    StoryPacket,
    StoryPreview,
    StorySegment,
    StyleDefOp,
    SummaryPacket,
    SyncPanel,
    TextOp,
)

RETAINED_TEXT_OPS = 2000
RETAINED_CONTROL_OPS = 1000

type Entry = RenderChunk | NarrativePacket | StoryPreview


class Projection:
    """
    维护可供前端重连恢复的有界屏幕投影状态，区分为永久历史区与尾部活跃面板槽位。
    保留各样式名最新 StyleDefOp、最新 BgColorOp、最新 SyncPanel，
    历史区留存叙事与普通渲染块，活跃面板区仅保留当前交互面板并在叙事到达或 replace=True 时清除。
    处理 Clear("buttons") 与 ClearButtonsOp 时直接移除对应留存按钮，
    文本或非文本指令超限时仅裁剪历史区最旧指令并保持活跃面板完整。
    """

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._styles: dict[str, StyleDefOp] = {}
        self._background: BgColorOp | None = None
        self._looks_seq = 0
        self._sync_panel: SyncPanel | None = None
        self._history: list[Entry] = []
        self._panel: list[PanelChunk] = []
        self._texts = 0
        self._controls = 0
        self._buttons: Counter[str] = Counter()

    def record(self, event: BackendEvent) -> None:
        """
        按后端事件增量更新历史区与活跃面板区投影，并按上限裁剪历史区旧指令。
        收到 replace=True 的面板块或含非样式指令的叙事事件时清空活跃面板槽位。
        收到清屏事件时同时清空两区，收到清按钮事件时移除对应按钮，收到 SyncPanel 时记录最新面板状态。
        本方法忽略 Clear("input")、SkipPauses、输入请求与退出事件。

        参数：
        event (BackendEvent) -- 刚发布的后端事件

        返回值：None
        """
        match event:
            case PanelChunk():
                self._record_panel(event)
            case NarrativeChunk():
                self._record_narrative_chunk(event)
            case RenderChunk():
                self._record_chunk(event)
            case StoryPreview():
                self._record_preview(event)
            case StoryPacket(previewed=True):
                self._close_preview()
            case StoryPacket() | SummaryPacket():
                for op in event.ops:
                    self._look(op, event.seq)
                shown = _filtered(event, _is_shown)
                if shown is not None:
                    self._clear_panel()
                    self._add_history(shown)
                    self._trim()
            case Clear(target="screen"):
                self._history.clear()
                self._panel.clear()
                self._count()
            case Clear(target="buttons"):
                self._drop_buttons(None)
            case SyncPanel():
                self._sync_panel = event

    def snapshot(
        self,
    ) -> tuple[
        RenderChunk | NarrativePacket | StoryPreview | Clear | SyncPanel, ...
    ]:
        """
        按样式与背景汇总块、最新面板同步事件、历史区事件、尾部活跃面板事件的顺序生成重连快照序列。

        参数：无

        返回值：tuple[RenderChunk | NarrativePacket | StoryPreview | Clear | SyncPanel, ...] -- 供前端按序重放的事件元组
        """
        head: list[
            RenderChunk | NarrativePacket | StoryPreview | Clear | SyncPanel
        ] = []
        looks: list[RenderOp] = [*self._styles.values()]
        if self._background is not None:
            looks.append(self._background)
        if looks:
            head.append(
                RenderChunk(self._session_id, self._looks_seq, tuple(looks))
            )
        if self._sync_panel is not None:
            head.append(self._sync_panel)
        return (*head, *self._history, *self._panel)

    def _record_preview(self, event: StoryPreview) -> None:
        for op in event.ops:
            self._look(op, event.seq)
        shown = _filtered(event, _is_shown)
        if not isinstance(shown, StoryPreview):
            return
        self._clear_panel()
        if self._history and isinstance(self._history[-1], StoryPreview):
            prev = self._history[-1]
            self._history[-1] = StoryPreview(
                shown.session_id,
                shown.seq,
                (*prev.segments, *shown.segments),
            )
            self._tally_history(shown.ops)
        else:
            self._add_history(shown)
        self._trim()

    def _close_preview(self) -> None:
        for index, entry in enumerate(self._history):
            if isinstance(entry, StoryPreview):
                self._history[index] = StoryPacket(
                    entry.session_id,
                    entry.seq,
                    segments=entry.segments,
                    previewed=False,
                )

    def _record_panel(self, chunk: PanelChunk) -> None:
        if chunk.replace:
            self._clear_panel()
        kept: list[RenderOp] = []
        for op in chunk.ops:
            match op:
                case StyleDefOp() | BgColorOp():
                    self._look(op, chunk.seq)
                case PreloadImagesOp():
                    continue
                case ClearButtonsOp():
                    if kept:
                        self._add_panel(
                            dataclasses.replace(
                                chunk,
                                ops=tuple(kept),
                                replace=chunk.replace and not self._panel,
                            )
                        )
                        kept = []
                    self._drop_buttons(op.command_ids)
                case _:
                    kept.append(op)
        if kept:
            self._add_panel(
                dataclasses.replace(
                    chunk,
                    ops=tuple(kept),
                    replace=chunk.replace and not self._panel,
                )
            )
        self._trim()

    def _record_narrative_chunk(self, chunk: NarrativeChunk) -> None:
        kept: list[NarrativeOp] = []
        for op in chunk.ops:
            match op:
                case StyleDefOp() | BgColorOp():
                    self._look(op, chunk.seq)
                case _:
                    kept.append(op)
        if kept:
            self._clear_panel()
            self._add_history(dataclasses.replace(chunk, ops=tuple(kept)))
            self._trim()

    def _record_chunk(self, chunk: RenderChunk) -> None:
        kept: list[RenderOp] = []
        for op in chunk.ops:
            match op:
                case StyleDefOp() | BgColorOp():
                    self._look(op, chunk.seq)
                case PreloadImagesOp():
                    continue
                case ClearButtonsOp():
                    self._add_history(_part(chunk, kept))
                    kept = []
                    self._drop_buttons(op.command_ids)
                case _:
                    kept.append(op)
        self._add_history(_part(chunk, kept))
        self._trim()

    def _look(self, op: RenderOp, seq: int) -> None:
        match op:
            case StyleDefOp():
                self._styles[op.name] = op
                self._looks_seq = seq
            case BgColorOp():
                self._background = op
                self._looks_seq = seq

    def _clear_panel(self) -> None:
        if self._panel:
            self._panel.clear()
            self._recount_buttons()

    def _trim(self) -> None:
        if self._texts > 2 * RETAINED_TEXT_OPS:
            self._drop_oldest(_is_text, self._texts - RETAINED_TEXT_OPS)
        if self._controls > 2 * RETAINED_CONTROL_OPS:
            excess = self._controls - RETAINED_CONTROL_OPS
            self._drop_oldest(_is_control, excess)

    def _tally_history(self, ops: tuple[RenderOp, ...]) -> None:
        texts = sum(map(_is_text, ops))
        self._texts += texts
        self._controls += len(ops) - texts
        self._buttons.update(_button_ids(ops))

    def _add_history(self, entry: Entry | None) -> None:
        if entry is not None:
            self._history.append(entry)
            self._tally_history(entry.ops)

    def _add_panel(self, chunk: PanelChunk) -> None:
        self._panel.append(chunk)
        self._buttons.update(_button_ids(chunk.ops))

    def _drop_buttons(self, command_ids: tuple[str, ...] | None) -> None:
        stale = set(self._buttons if command_ids is None else command_ids)
        left = sum(self._buttons.pop(command, 0) for command in stale)
        index = len(self._panel)
        while left and index:
            index -= 1
            chunk = self._panel[index]
            ops, dropped = _strip_buttons(chunk.ops, stale)
            left -= dropped
            if not ops:
                del self._panel[index]
            elif dropped:
                self._panel[index] = dataclasses.replace(chunk, ops=ops)
        index = len(self._history)
        while left and index:
            index -= 1
            entry = self._history[index]
            if not isinstance(entry, RenderChunk):
                continue
            ops, dropped = _strip_buttons(entry.ops, stale)
            left -= dropped
            self._controls -= dropped
            if not ops:
                del self._history[index]
            elif dropped:
                self._history[index] = dataclasses.replace(entry, ops=ops)

    def _drop_oldest(
        self, kind: Callable[[RenderOp], bool], excess: int
    ) -> None:
        left = [excess]

        def keep(op: RenderOp) -> bool:
            if left[0] and kind(op):
                left[0] -= 1
                return False
            return True

        self._keep(keep)

    def _keep(self, keep: Callable[[RenderOp], bool]) -> None:
        history = [_filtered(entry, keep) for entry in self._history]
        self._history = [entry for entry in history if entry is not None]
        self._count()

    def _recount_buttons(self) -> None:
        self._buttons = Counter(
            _button_ids(
                op
                for entry in (*self._history, *self._panel)
                for op in entry.ops
            )
        )

    def _count(self) -> None:
        history_ops = [op for entry in self._history for op in entry.ops]
        self._texts = sum(map(_is_text, history_ops))
        self._controls = len(history_ops) - self._texts
        self._recount_buttons()


def _filtered(entry: Entry, keep: Callable[[RenderOp], bool]) -> Entry | None:
    match entry:
        case StoryPacket(segments=segments) | StoryPreview(segments=segments):
            kept = _kept_segments(segments, keep)
            if kept:
                return dataclasses.replace(entry, segments=kept)
            return None
        case SummaryPacket(ops=ops) if ops := _kept(ops, keep):
            return dataclasses.replace(entry, ops=ops)
        case RenderChunk(ops=ops) if ops := _kept(ops, keep):
            return dataclasses.replace(entry, ops=ops)
    return None


def _kept_segments(
    segments: tuple[StorySegment, ...], keep: Callable[[RenderOp], bool]
) -> tuple[StorySegment, ...]:
    kept: list[StorySegment] = []
    for segment in segments:
        ops = _kept(segment.ops, keep)
        if ops:
            kept.append(StorySegment(segment.kind, ops))
    return tuple(kept)


def _kept[T: RenderOp](
    ops: tuple[T, ...], keep: Callable[[RenderOp], bool]
) -> tuple[T, ...]:
    return tuple(op for op in ops if keep(op))


def _part(chunk: RenderChunk, ops: list[RenderOp]) -> RenderChunk | None:
    return dataclasses.replace(chunk, ops=tuple(ops)) if ops else None


def _is_shown(op: RenderOp) -> bool:
    return not isinstance(op, StyleDefOp | BgColorOp | PreloadImagesOp)


def _is_text(op: RenderOp) -> bool:
    return isinstance(op, TextOp)


def _is_control(op: RenderOp) -> bool:
    return not isinstance(op, TextOp)


def _strip_buttons(
    ops: tuple[RenderOp, ...], stale: set[str]
) -> tuple[tuple[RenderOp, ...], int]:
    kept = tuple(
        op
        for op in ops
        if not isinstance(op, ButtonOp | ImageButtonOp)
        or op.command_id not in stale
    )
    return kept, len(ops) - len(kept)


def _button_ids(ops: Iterable[RenderOp]) -> list[str]:
    return [
        op.command_id for op in ops if isinstance(op, ButtonOp | ImageButtonOp)
    ]
