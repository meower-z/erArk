"""
行为结算效果登记桥（behavior_effect_registry）
==============================================
将旧版行为结算效果与 plugins.action_effect_registry 衔接为统一映射，
并同步更新 Script.Core.constant.settle_behavior_effect_data。
"""

from __future__ import annotations

import datetime
from functools import partial, wraps
from typing import Callable, ParamSpec, TypeVar, cast

from plugins import action_effect_registry
from Script.Core import constant, game_type
from Script.Kernel import contract, core
from Script.Modules.domains import activity

SettleParams = ParamSpec("SettleParams")
""" 结算函数的参数 """
SettleReturn = TypeVar("SettleReturn")
""" 结算函数的返回值 """


class _LegacyEffectAdapter:
    """包装旧版行为结算函数以便统一登记至 action_effect_registry 并保留原始可调用对象"""

    __slots__ = ("effect_id", "func")

    def __init__(
        self,
        effect_id: action_effect_registry.EffectId,
        func: Callable[..., object],
    ) -> None:
        self.effect_id = effect_id
        self.func = func

    def __call__(
        self,
        _handle: contract.WriteHandle,
        ctx: action_effect_registry.ActionEffectContext,
    ) -> None:
        payload = ctx.payload
        if not isinstance(payload, tuple) or len(payload) != 2:
            raise TypeError(
                f"legacy effect {self.effect_id!r} requires (change_data, now_time) payload"
            )
        self.func(int(ctx.who), ctx.add_time, payload[0], payload[1])


def _dispatch_plugin_effect(
    effect_id: action_effect_registry.EffectId,
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    ctx = action_effect_registry.ActionEffectContext(
        who=str(character_id),
        add_time=add_time,
        target=str(activity.target(character_id)),
        payload=(change_data, now_time),
    )
    action_effect_registry.run_effect(
        effect_id, contract.WriteHandle(core.world()), ctx
    )


def _sync_one_behavior_effect(
    entry: action_effect_registry.EffectEntry,
) -> None:
    if isinstance(entry.handler, _LegacyEffectAdapter):
        constant.settle_behavior_effect_data[entry.effect_id] = (
            entry.handler.func
        )
    else:
        constant.settle_behavior_effect_data[entry.effect_id] = partial(
            _dispatch_plugin_effect, entry.effect_id
        )


def _sync_behavior_effects() -> None:
    constant.settle_behavior_effect_data.clear()
    for entry in action_effect_registry.active_effects():
        _sync_one_behavior_effect(entry)


action_effect_registry.on_change(
    _sync_behavior_effects, on_put=_sync_one_behavior_effect
)


def add_settle_behavior_effect(
    behavior_effect_id: action_effect_registry.EffectId,
    *,
    owner: str | None = None,
) -> Callable[
    [Callable[SettleParams, SettleReturn]], Callable[SettleParams, SettleReturn]
]:
    """添加行为结算处理并登记至 action_effect_registry"""

    def decorator(
        func: Callable[SettleParams, SettleReturn],
    ) -> Callable[SettleParams, SettleReturn]:
        @wraps(func)
        def return_wrapper(
            *args: SettleParams.args, **kwargs: SettleParams.kwargs
        ) -> SettleReturn:
            return func(*args, **kwargs)

        adapter = _LegacyEffectAdapter(
            behavior_effect_id, cast(Callable[..., object], return_wrapper)
        )
        action_effect_registry.register_effect(
            behavior_effect_id,
            adapter,
            owner=func.__module__ if owner is None else owner,
        )
        return return_wrapper

    return decorator


def unregister_settle_behavior_effect(
    behavior_effect_id: action_effect_registry.EffectId,
    *,
    owner: str | None = None,
) -> None:
    """移除已登记的行为结算效果并同步更新 constant.settle_behavior_effect_data"""
    action_effect_registry.unregister_effect(behavior_effect_id, owner=owner)


def run_behavior_effect(
    effect_id: action_effect_registry.EffectId,
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
    now_time: datetime.datetime,
) -> bool:
    """派发已登记的行为结算效果；未登记时静默跳过并返回 False"""
    handler = constant.settle_behavior_effect_data.get(effect_id)
    if handler is None:
        return False
    handler(character_id, add_time, change_data, now_time)
    return True
