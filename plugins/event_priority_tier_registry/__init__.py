"""
事件优先级层级插件
==================
为内核静态整数事件优先级提供启动与登记期的共享命名层级表、偏序拓扑求解与等间距确定性整数映射，
并零包装桥接至 @core.event，不产生任何运行时额外开销且不依赖任何业务模块。
"""

from collections.abc import Callable, Iterable
from typing import Any, Literal, overload

from Script.Kernel import core
from plugins.event_priority_tier_registry._tiers import (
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
    _bind_event,
    compile_tiers,
)

DEFAULT_TABLE: PriorityTierTable = PriorityTierTable()
""" 进程级共享事件优先级层级表；同内核插件应在首条事件登记前向此表声明自定义层级。 """


def register(
    name: str,
    *,
    display_name: str = "",
    before: Iterable[str] = (),
    after: Iterable[str] = (),
    before_optional: Iterable[str] = (),
    after_optional: Iterable[str] = (),
) -> TierSpec:
    """向全局共享 DEFAULT_TABLE 构造并登记命名层级规格。"""
    return DEFAULT_TABLE.register(
        name,
        display_name=display_name,
        before=before,
        after=after,
        before_optional=before_optional,
        after_optional=after_optional,
    )


def register_spec(spec: TierSpec) -> TierSpec:
    """向全局共享 DEFAULT_TABLE 登记已构造的层级规格。"""
    return DEFAULT_TABLE.register_spec(spec)


def resolve(
    tier: str,
    *,
    tiers: CompiledPriorityTiers | PriorityTierTable | None = None,
) -> int:
    """将命名优先级层级解析为内核静态整数优先级，缺省使用共享 DEFAULT_TABLE。"""
    target = DEFAULT_TABLE if tiers is None else tiers
    return target.resolve(tier)


@overload
def event[D](
    name: str,
    trigger: core.Trigger[D],
    *,
    tier: str,
    scope: Literal["global"] = "global",
    tiers: CompiledPriorityTiers | PriorityTierTable | None = None,
) -> Callable[[Callable[[D], core.Effects]], core.Event[D]]: ...


@overload
def event[D](
    name: str,
    trigger: core.ProtagonistTrigger[D],
    *,
    tier: str,
    scope: Literal["per-protagonist"],
    order_key: Callable[[str], Any] | None = None,
    tiers: CompiledPriorityTiers | PriorityTierTable | None = None,
) -> Callable[[Callable[[D], core.Effects]], core.Event[D]]: ...


def event[D](
    name: str,
    trigger: core.Trigger[D] | core.ProtagonistTrigger[D],
    *,
    tier: str,
    scope: core.EventScope = "global",
    order_key: Callable[[str], Any] | None = None,
    tiers: CompiledPriorityTiers | PriorityTierTable | None = None,
) -> Callable[[Callable[[D], core.Effects]], core.Event[D]]:
    """按命名层级解析静态整数优先级并直接返回内核 @core.event 装饰器，缺省使用共享 DEFAULT_TABLE。"""
    target = DEFAULT_TABLE if tiers is None else tiers
    return _bind_event(
        target, name, trigger, tier=tier, scope=scope, order_key=order_key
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
    "DEFAULT_TABLE",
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
    "register",
    "register_spec",
    "resolve",
    "event",
)
