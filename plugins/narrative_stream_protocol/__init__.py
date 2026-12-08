"""
叙事流协议插件公开入口
======================
行动与事件结算期间唯一的后端到前端结构化叙事协议，零硬依赖（不依赖内核与任何界面库）。
后端调用本包发出结构化载荷与模态提问，前端通过 flush_hook / ask_modal_hook 反向挂载。
"""

from __future__ import annotations

from contextlib import AbstractContextManager

from plugins.narrative_stream_protocol._hooks import (
    HookHandle,
    HookPhase,
    Intercept,
    OnionHookPoint,
)
from plugins.narrative_stream_protocol._modal import ModalOption, ModalPrompt
from plugins.narrative_stream_protocol._payloads import (
    PAYLOAD_TYPES,
    CustomPayload,
    DeltaItem,
    DeltaSummaryPayload,
    DeltaValue,
    MilestonePayload,
    NarrativeBatch,
    NarrativePayload,
    NoticePayload,
    StoryPayload,
    freeze_value,
    merge_batches,
    order_payloads,
)
from plugins.narrative_stream_protocol._stream import NarrativeStream

DEFAULT_STREAM = NarrativeStream()
""" 全局默认叙事流协议实例，供无状态调用方与前端插件共享挂载点。 """

flush_hook = DEFAULT_STREAM.flush_hook
""" 全局默认冲刷洋葱钩子点。 """

ask_modal_hook = DEFAULT_STREAM.ask_modal_hook
""" 全局默认模态提问洋葱钩子点。 """


def emit(payload: NarrativePayload) -> None:
    """向全局默认叙事流缓冲追加一条结构化叙事载荷。"""
    DEFAULT_STREAM.emit(payload)


def flush() -> NarrativeBatch:
    """冲刷全局默认叙事流缓冲区并返回交付批次。"""
    return DEFAULT_STREAM.flush()


def action_scope(
    scope_id: str | None = None,
) -> AbstractContextManager[NarrativeStream]:
    """在全局默认叙事流上开启同行动缓冲作用域。"""
    return DEFAULT_STREAM.action_scope(scope_id)


def ask_modal[T](prompt: ModalPrompt[T]) -> T:
    """在全局默认叙事流上先冲刷缓冲再发起带无头默认答案的模态提问。"""
    return DEFAULT_STREAM.ask_modal(prompt)


def pending() -> tuple[NarrativePayload, ...]:
    """返回全局默认叙事流当前缓冲区的排序预览元组。"""
    return DEFAULT_STREAM.pending()


def clear() -> tuple[NarrativePayload, ...]:
    """清空全局默认叙事流缓冲区并返回被丢弃的载荷元组。"""
    return DEFAULT_STREAM.clear()


def uninstall_owner(owner: str) -> int:
    """卸载指定归属标识在全局默认叙事流上挂载的全部前端钩子。"""
    return DEFAULT_STREAM.uninstall_owner(owner)


def reset_default_stream() -> None:
    """清空全局默认叙事流的缓冲、作用域与全部已挂载钩子。"""
    DEFAULT_STREAM.reset()


__all__ = [
    "CustomPayload",
    "DEFAULT_STREAM",
    "DeltaItem",
    "DeltaSummaryPayload",
    "DeltaValue",
    "HookHandle",
    "HookPhase",
    "Intercept",
    "MilestonePayload",
    "ModalOption",
    "ModalPrompt",
    "NarrativeBatch",
    "NarrativePayload",
    "NarrativeStream",
    "NoticePayload",
    "OnionHookPoint",
    "PAYLOAD_TYPES",
    "StoryPayload",
    "action_scope",
    "ask_modal",
    "ask_modal_hook",
    "clear",
    "emit",
    "flush",
    "flush_hook",
    "freeze_value",
    "merge_batches",
    "order_payloads",
    "pending",
    "reset_default_stream",
    "uninstall_owner",
]
