"""
行动状态变动可选优先级解析与叙事流摘要适配
==========================================
以惰性局部导入对接可选外环插件 event_priority_tier_registry（#1）与 narrative_stream_protocol（#6），
保证导入本包零硬依赖，解析共享层级表时遵循其冻结契约，且空窗口或全不可见窗口在导入 #6 前立即短路。
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Callable, Mapping
from fractions import Fraction
from typing import Any

from Script.Kernel import core
from plugins.action_state_deltas._model import (
    FALLBACK_CLEANUP_PRIORITY,
    GLOBAL_TARGET,
    ActionDeltaWindow,
    AttributeSpec,
)

_PRIORITY_TIERS_MODULE = "plugins.event_priority_tier_registry"
_NARRATIVE_PROTOCOL_MODULE = "plugins.narrative_stream_protocol"
_SUMMARY_CLEANUP_TIER = "summary_cleanup"


def resolve_cleanup_priority(tiers: Any = None) -> int:
    """解析 summary_cleanup 优先级，存在 event_priority_tier_registry 时通过公开 resolve 冻结并返回，否则回退静态值。"""
    if tiers is not None:
        return int(tiers.resolve(_SUMMARY_CLEANUP_TIER))
    try:
        mod = importlib.import_module(_PRIORITY_TIERS_MODULE)
    except ImportError:
        return FALLBACK_CLEANUP_PRIORITY
    return int(mod.resolve(mod.SUMMARY_CLEANUP))


def coerce_delta_value(
    value: core.JSON,
) -> int | float | Fraction | str | bool | None:
    """将任意内核 JSON 值归一化为 DeltaItem 允许的前后值，非有限浮点与复合值转为字符串。"""
    if value is None or isinstance(value, (bool, int, Fraction, str)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return str(value)


def build_summary_payload(
    window: ActionDeltaWindow,
    *,
    char_specs: Mapping[str, AttributeSpec],
    global_specs: Mapping[str, AttributeSpec],
    title: str = "",
    state: core.GameState | None = None,
    visibility: Callable[[core.GameState, str | None], bool] | None = None,
) -> Any | None:
    """按可见性短路并构造确定性排序的 DeltaSummaryPayload，无可见项或缺少 #6 时返回 None。"""
    if window.is_empty:
        return None
    if visibility is not None and state is not None:
        visible_chars = [
            who
            for who in window.affected_characters()
            if visibility(state, who)
        ]
        include_globals = bool(window.globals) and visibility(state, None)
    else:
        visible_chars = list(window.affected_characters())
        include_globals = bool(window.globals)
    if not visible_chars and not include_globals:
        return None
    try:
        mod = importlib.import_module(_NARRATIVE_PROTOCOL_MODULE)
    except ImportError:
        return None
    items: list[Any] = []
    for who in visible_chars:
        attrs = window.char_deltas(who)
        for attr in sorted(attrs):
            pair = attrs[attr]
            spec = char_specs.get(attr)
            items.append(
                mod.DeltaItem(
                    target=who,
                    attribute=attr,
                    before=coerce_delta_value(pair.before),
                    after=coerce_delta_value(pair.after),
                    unit="" if spec is None else spec.unit,
                    label="" if spec is None else spec.label,
                )
            )
    if include_globals:
        for attr in sorted(window.globals):
            pair = window.globals[attr]
            spec = global_specs.get(attr)
            items.append(
                mod.DeltaItem(
                    target=GLOBAL_TARGET,
                    attribute=attr,
                    before=coerce_delta_value(pair.before),
                    after=coerce_delta_value(pair.after),
                    unit="" if spec is None else spec.unit,
                    label="" if spec is None else spec.label,
                )
            )
    if not items:
        return None
    return mod.DeltaSummaryPayload(entries=tuple(items), title=title)


def emit_summary_payload(
    payload: Any | None,
    *,
    stream: Any | None = None,
) -> bool:
    """将已构造的变动摘要载荷发送至指定或默认叙事流，空载荷或缺少 #6 时静默返回 False。"""
    if payload is None:
        return False
    if stream is not None:
        stream.emit(payload)
        return True
    try:
        mod = importlib.import_module(_NARRATIVE_PROTOCOL_MODULE)
    except ImportError:
        return False
    mod.emit(payload)
    return True
