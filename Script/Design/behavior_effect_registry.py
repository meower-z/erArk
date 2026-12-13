"""
行为结算效果会话登记桥（behavior_effect_registry）
================================================
将旧版行为结算效果与 plugins.action_effect_registry 衔接为按会话重建的统一映射，
并在每次活跃归属变更时就地同步 Script.Core.constant.settle_behavior_effect_data。
"""

from __future__ import annotations

import datetime
from functools import partial, wraps
from typing import Callable, ParamSpec, TypeVar, cast

from plugins import action_effect_registry
from Script.Core import constant, game_type
from Script.Kernel import contract
from Script.Modules.domains import activity

SettleParams = ParamSpec("SettleParams")
""" 结算函数的参数 """
SettleReturn = TypeVar("SettleReturn")
""" 结算函数的返回值 """

_legacy_behavior_effects: dict[
    action_effect_registry.EffectId, Callable[..., object]
] = {}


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
    action_effect_registry.run_effect(effect_id, ctx)


def _sync_behavior_effects() -> None:
    constant.settle_behavior_effect_data.clear()
    for entry in action_effect_registry.active_effects():
        legacy = _legacy_behavior_effects.get(entry.effect_id)
        if legacy is not None and entry.always_on:
            constant.settle_behavior_effect_data[entry.effect_id] = legacy
        else:
            constant.settle_behavior_effect_data[entry.effect_id] = partial(
                _dispatch_plugin_effect, entry.effect_id
            )


action_effect_registry.on_rebuild(_sync_behavior_effects)


def add_settle_behavior_effect(
    behavior_effect_id: action_effect_registry.EffectId,
    *,
    owner: str | None = None,
) -> Callable[
    [Callable[SettleParams, SettleReturn]], Callable[SettleParams, SettleReturn]
]:
    """添加行为结算处理并登记至 action_effect_registry，随会话活跃归属就地重建"""

    def decorator(
        func: Callable[SettleParams, SettleReturn],
    ) -> Callable[SettleParams, SettleReturn]:
        @wraps(func)
        def return_wrapper(
            *args: SettleParams.args, **kwargs: SettleParams.kwargs
        ) -> SettleReturn:
            return func(*args, **kwargs)

        def _adapter(
            _view: contract.BaseView,
            ctx: action_effect_registry.ActionEffectContext,
        ) -> contract.Changes:
            payload = ctx.payload
            if not isinstance(payload, tuple) or len(payload) != 2:
                raise TypeError(
                    f"legacy effect {behavior_effect_id!r} requires (change_data, now_time) payload"
                )
            cast(Callable[..., object], return_wrapper)(
                int(ctx.who), ctx.add_time, payload[0], payload[1]
            )
            return ()

        is_always_on = owner is None
        if is_always_on:
            _legacy_behavior_effects[behavior_effect_id] = return_wrapper
        action_effect_registry.register_effect(
            behavior_effect_id,
            _adapter,
            owner=func.__module__ if owner is None else owner,
            always_on=is_always_on,
        )
        return return_wrapper

    return decorator


def unregister_settle_behavior_effect(
    behavior_effect_id: action_effect_registry.EffectId,
    *,
    owner: str | None = None,
) -> None:
    """移除已登记的行为结算效果并同步重建 constant.settle_behavior_effect_data"""
    if owner is None:
        _legacy_behavior_effects.pop(behavior_effect_id, None)
    else:
        legacy = _legacy_behavior_effects.get(behavior_effect_id)
        if legacy is not None and legacy.__module__ == owner:
            _legacy_behavior_effects.pop(behavior_effect_id, None)
    action_effect_registry.unregister_effect(behavior_effect_id, owner=owner)
