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
    NarrativePacket,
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
    维护可供前端重连恢复的有界屏幕投影状态。
    保留各样式名最新 StyleDefOp、最新 BgColorOp、最新 SyncPanel，
    以及最近一次清屏后的 RenderChunk 与叙事包，包内样式与背景指令移入汇总块。
    处理 Clear("buttons") 与 ClearButtonsOp 时直接移除对应留存按钮，
    不保留按钮清理事件本身与 Clear("input")。
    文本指令超 4000 条时裁旧至 2000 条，按钮与图片等非文本指令超 2000 条时裁旧至 1000 条，
    两类上限分别计算且互不挤占。
    """

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._styles: dict[str, StyleDefOp] = {}
        self._background: BgColorOp | None = None
        self._looks_seq = 0
        self._panel: SyncPanel | None = None
        self._screen: list[Entry] = []
        self._texts = 0
        self._controls = 0
        self._buttons: Counter[str] = Counter()

    def record(self, event: BackendEvent) -> None:
        """
        按后端事件增量更新屏幕投影，并按文本与非文本上限分别裁剪旧指令。
        本方法在收到清屏事件时清空留存块，在收到清按钮事件时移除对应留存按钮，在收到 SyncPanel 时记录最新面板状态。
        本方法忽略 Clear("input")、SkipPauses、输入请求与退出事件。

        参数：
        event (BackendEvent) -- 刚发布的后端事件

        返回值：None
        """
        match event:
            case RenderChunk():
                self._record_chunk(event)
            case StoryPreview():
                self._record_preview(event)
            case StoryPacket(previewed=True):
                self._close_preview(event)
            case StoryPacket() | SummaryPacket():
                for op in event.ops:
                    self._look(op, event.seq)
                self._add(_filtered(event, _is_shown))
                self._trim()
            case Clear(target="screen"):
                self._screen.clear()
                self._count()
            case Clear(target="buttons"):
                self._drop_buttons(None)
            case SyncPanel():
                self._panel = event

    def snapshot(
        self,
    ) -> tuple[
        RenderChunk | NarrativePacket | StoryPreview | Clear | SyncPanel, ...
    ]:
        """
        按样式与背景汇总块、最新面板同步事件、留存屏幕事件的顺序生成重连快照序列。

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
        if self._panel is not None:
            head.append(self._panel)
        return (*head, *self._screen)

    def _record_preview(self, event: StoryPreview) -> None:
        for op in event.ops:
            self._look(op, event.seq)
        shown = _filtered(event, _is_shown)
        if not isinstance(shown, StoryPreview):
            return
        index = self._open_preview()
        if index is not None:
            prev = self._screen[index]
            assert isinstance(prev, StoryPreview)
            self._screen[index] = StoryPreview(
                shown.session_id,
                shown.seq,
                (*prev.segments, *shown.segments),
            )
            self._count()
        else:
            self._add(shown)
        self._trim()

    def _close_preview(self, event: StoryPacket) -> None:
        for op in event.ops:
            self._look(op, event.seq)
        shown = _filtered(event, _is_shown)
        index = self._open_preview()
        if index is not None:
            if shown is not None:
                self._screen[index] = shown
            else:
                del self._screen[index]
            self._count()
        else:
            self._add(shown)
        self._trim()

    def _open_preview(self) -> int | None:
        for index in range(len(self._screen) - 1, -1, -1):
            if isinstance(self._screen[index], StoryPreview):
                return index
        return None

    def _record_chunk(self, chunk: RenderChunk) -> None:
        kept: list[RenderOp] = []
        for op in chunk.ops:
            match op:
                case StyleDefOp() | BgColorOp():
                    self._look(op, chunk.seq)
                case ClearButtonsOp():
                    self._add(_part(chunk, kept))
                    kept = []
                    self._drop_buttons(op.command_ids)
                case _:
                    kept.append(op)
        self._add(_part(chunk, kept))
        self._trim()

    def _look(self, op: RenderOp, seq: int) -> None:
        match op:
            case StyleDefOp():
                self._styles[op.name] = op
                self._looks_seq = seq
            case BgColorOp():
                self._background = op
                self._looks_seq = seq

    def _trim(self) -> None:
        if self._texts > 2 * RETAINED_TEXT_OPS:
            self._drop_oldest(_is_text, self._texts - RETAINED_TEXT_OPS)
        if self._controls > 2 * RETAINED_CONTROL_OPS:
            excess = self._controls - RETAINED_CONTROL_OPS
            self._drop_oldest(_is_control, excess)

    def _add(self, entry: Entry | None) -> None:
        if entry is not None:
            self._screen.append(entry)
            ops = entry.ops
            texts = sum(map(_is_text, ops))
            self._texts += texts
            self._controls += len(ops) - texts
            self._buttons.update(_button_ids(ops))

    def _drop_buttons(self, command_ids: tuple[str, ...] | None) -> None:
        stale = set(self._buttons if command_ids is None else command_ids)
        left = sum(self._buttons.pop(command, 0) for command in stale)
        index = len(self._screen)
        while left and index:
            index -= 1
            chunk = self._screen[index]
            if not isinstance(chunk, RenderChunk):
                continue
            ops = tuple(
                op
                for op in chunk.ops
                if not isinstance(op, ButtonOp | ImageButtonOp)
                or op.command_id not in stale
            )
            dropped = len(chunk.ops) - len(ops)
            left -= dropped
            self._controls -= dropped
            if not ops:
                del self._screen[index]
            elif dropped:
                self._screen[index] = dataclasses.replace(chunk, ops=ops)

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
        screen = [_filtered(entry, keep) for entry in self._screen]
        self._screen = [entry for entry in screen if entry is not None]
        self._count()

    def _count(self) -> None:
        ops = [op for entry in self._screen for op in entry.ops]
        self._texts = sum(map(_is_text, ops))
        self._controls = len(ops) - self._texts
        self._buttons = Counter(_button_ids(ops))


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
    return not isinstance(op, StyleDefOp | BgColorOp)


def _is_text(op: RenderOp) -> bool:
    return isinstance(op, TextOp)


def _is_control(op: RenderOp) -> bool:
    return not isinstance(op, TextOp)


def _button_ids(ops: Iterable[RenderOp]) -> list[str]:
    return [
        op.command_id for op in ops if isinstance(op, ButtonOp | ImageButtonOp)
    ]
