"""
事件优先级层级插件
==================
为内核静态整数事件优先级提供启动与登记期的命名层级表、偏序拓扑求解与等间距确定性整数映射，
并零包装桥接至 @core.event，不产生任何运行时额外开销且不依赖任何业务模块。
"""

from collections.abc import Callable
from typing import Any, Literal, cast, overload

from Script.Kernel import core
from plugins.event_priority_tiers._tiers import (
    ACTION_CHAIN,
    DAY_ROLLOVER,
    DEFAULT_PRIORITY_STEP,
    GENERAL_REACTIONS,
    PRESET_TIERS,
    STATE_CALIBRATION,
    SUMMARY_CLEANUP,
    TIME_SYNC,
    CompiledPriorityTiers,
    DuplicateTierError,
    MissingTierAnchorError,
    PriorityTierError,
    PriorityTierTable,
    TierConstraintError,
    TierCycleError,
    TierSpec,
    TierTableFrozenError,
    UnknownTierError,
    compile_tiers,
)

DEFAULT_TIERS: CompiledPriorityTiers = compile_tiers(PRESET_TIERS)


def resolve(
    tier: str,
    *,
    tiers: CompiledPriorityTiers | PriorityTierTable = DEFAULT_TIERS,
) -> int:
    """将命名优先级层级解析为内核静态整数优先级，传入可变层级表时自动冻结。"""
    return tiers.resolve(tier)


@overload
def event[D](
    name: str,
    trigger: core.Trigger[D],
    *,
    tier: str,
    scope: Literal["global"] = "global",
    tiers: CompiledPriorityTiers | PriorityTierTable = DEFAULT_TIERS,
) -> Callable[[Callable[[D], core.Effects]], core.Event[D]]: ...


@overload
def event[D](
    name: str,
    trigger: core.ProtagonistTrigger[D],
    *,
    tier: str,
    scope: Literal["per-protagonist"],
    order_key: Callable[[str], Any] | None = None,
    tiers: CompiledPriorityTiers | PriorityTierTable = DEFAULT_TIERS,
) -> Callable[[Callable[[D], core.Effects]], core.Event[D]]: ...


def event[D](
    name: str,
    trigger: core.Trigger[D] | core.ProtagonistTrigger[D],
    *,
    tier: str,
    scope: core.EventScope = "global",
    order_key: Callable[[str], Any] | None = None,
    tiers: CompiledPriorityTiers | PriorityTierTable = DEFAULT_TIERS,
) -> Callable[[Callable[[D], core.Effects]], core.Event[D]]:
    """按命名层级解析静态整数优先级并直接返回内核 @core.event 装饰器，不包装处理函数。"""
    if scope not in ("global", "per-protagonist"):
        raise ValueError(f"unknown event scope {scope!r}")
    if scope == "global":
        if order_key is not None:
            raise ValueError(
                "order_key is only valid for per-protagonist events"
            )
        return tiers.event(
            name, cast(core.Trigger[D], trigger), tier=tier, scope="global"
        )
    return tiers.event(
        name,
        cast(core.ProtagonistTrigger[D], trigger),
        tier=tier,
        scope="per-protagonist",
        order_key=order_key,
    )


__all__ = (
    "TIME_SYNC",
    "DAY_ROLLOVER",
    "STATE_CALIBRATION",
    "ACTION_CHAIN",
    "SUMMARY_CLEANUP",
    "GENERAL_REACTIONS",
    "DEFAULT_PRIORITY_STEP",
    "PRESET_TIERS",
    "DEFAULT_TIERS",
    "PriorityTierError",
    "DuplicateTierError",
    "TierConstraintError",
    "MissingTierAnchorError",
    "TierCycleError",
    "UnknownTierError",
    "TierTableFrozenError",
    "TierSpec",
    "CompiledPriorityTiers",
    "PriorityTierTable",
    "compile_tiers",
    "resolve",
    "event",
)
