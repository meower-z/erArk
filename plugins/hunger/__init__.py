from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plugins import (
    action_effect_registry,
    body_needs,
    character_lifecycle_registry,
    clock_beat_registry,
    premise_registry,
    status_tag_registry,
)
from Script.Kernel import contract

HUNGER_MIN: int = 0
""" 饥饿度定点下限（0） """
HUNGER_MAX: int = 240 * contract.NUM_SCALE
""" 饥饿度定点上限（240 × 10_000） """
DEFAULT_LEVEL: int = HUNGER_MAX
""" 角色未显式写入饥饿度时的默认定点值（满饥饿 240） """
HUNGER_PER_MINUTE: int = 7500
""" 体力与气力全满时每分钟的基础饥饿增长定点量（0.75/分） """
JITTER_TAG: str = "jitter"
""" 饥饿增长随机浮动在键控随机流中的派生标签 """
JITTER_LOW: int = 80
""" 饥饿增长随机浮动整百分比下限 """
JITTER_HIGH: int = 120
""" 饥饿增长随机浮动整百分比上限 """
GROWTH_BEAT_NAME: str = "hunger.growth"
""" 饥饿增长在 clock_beat_registry 中的节拍名称 """
FEED_EFFECT_ID: str = "hunger.feed"
""" 饥饿减少在 action_effect_registry 中的效果标识 """
SATE_EFFECT_ID: int = 34
TARGET_SATE_EFFECT_ID: int = 35
EAT_PHASE_IDLE: int = 0
EAT_PHASE_GET_FOOD: int = 1
EAT_PHASE_EAT: int = 2
EAT_PHASE_WEIGHT: int = 400
EAT_PHASE_TO_0_EFFECT_ID: int = 311
EAT_PHASE_TO_1_EFFECT_ID: int = 312
EAT_PHASE_TO_2_EFFECT_ID: int = 313
PREMISE_LE_20: str = "hunger.le_20"
PREMISE_LE_79: str = "hunger.le_79"
PREMISE_GE_80: str = "hunger.ge_80"
PREMISE_IS_GE_80: str = "hunger.is_ge_80"
PREMISE_IS_FULL: str = "hunger.is_full"
PREMISE_EAT_PHASE_1: str = "hunger.eat_phase_1"
PREMISE_EAT_PHASE_2: str = "hunger.eat_phase_2"
PREMISE_EAT_ACTIVE: str = "hunger.eat_active"
LEGACY_FLAGS_KEY: str = "chara.flags"
LEGACY_EAT_FOOD_FIELD: str = "eat_food"
LE_20_LIMIT: int = 240 * 2000
LE_79_LIMIT: int = 240 * 7900
GE_80_BASE: int = 240 * 8000
GE_80_WEIGHT: int = 5
STATUS_TAG_NAME: str = "hunger.hungry"
STATUS_TAG_ORDER: int = 40
STATUS_TAG_GROUP: str = "vitals"
""" 头部饥饿状态标识的显示分组名 """
_MEAL_HOURS: frozenset[int] = frozenset({6, 7, 8, 11, 12, 13, 16, 17, 18})
""" NPC 显示饥饿标识的用餐小时集合 """
ON_LINE_HOOK_NAME: str = "hunger.on_line"
""" 角色上线时归零饥饿度的生命周期钩子名 """
ON_LINE_PHASE: str = "on_line"
""" 角色上线生命周期阶段名 """

PLUGIN = contract.Plugin("hunger")
""" 饥饿插件契约声明对象 """

_LEVEL: contract.CharacterField = PLUGIN.character_field(
    "level",
    contract.ValueKind.NUM,
    DEFAULT_LEVEL,
    min_value=HUNGER_MIN,
    max_value=HUNGER_MAX,
    scale=contract.NUM_SCALE,
)
""" 角色饥饿度标量字段描述符（hunger.level） """

KEY: str = _LEVEL.key
""" 角色饥饿度在 World 中的表键名（hunger.level） """

_EAT_PHASE: contract.CharacterField = PLUGIN.character_field(
    "eat_phase",
    contract.ValueKind.INT,
    EAT_PHASE_IDLE,
    min_value=EAT_PHASE_IDLE,
    max_value=EAT_PHASE_EAT,
)
""" 角色进食阶段标量字段描述符（hunger.eat_phase：0 无、1 要取餐、2 要吃饭） """

EAT_PHASE_KEY: str = _EAT_PHASE.key
""" 角色进食阶段在 World 中的表键名（hunger.eat_phase） """


def _(text: str) -> str:
    """标记供翻译提取脚本收录的界面原文并原样返回，由展示层负责实际译文替换。"""
    return text


def _require_who(who: str) -> None:
    if type(who) is not str or not who:
        raise TypeError(f"who must be non-empty str, got {who!r}")


def level(view: contract.BaseView, who: str) -> int:
    """读取在场角色饥饿度定点值；未显式记录时返回默认值 DEFAULT_LEVEL。"""
    raw = view.get(_LEVEL, who)
    return raw if type(raw) is int else DEFAULT_LEVEL


def eat_phase(view: contract.BaseView, who: str) -> int:
    """读取在场角色进食阶段（0 无、1 要取餐、2 要吃饭）；未记录时返回 EAT_PHASE_IDLE。"""
    raw = view.get(_EAT_PHASE, who)
    return raw if type(raw) is int else EAT_PHASE_IDLE


def set_eat_phase(handle: contract.WriteHandle, who: str, value: int) -> None:
    if type(value) is not int or eat_phase(handle, who) != value:
        handle.set(_EAT_PHASE, value, who)


def _premise_level(view: contract.ReadView, who: str) -> int:
    return level(view, who) if view.has(who) else DEFAULT_LEVEL


def _premise_eat_phase(view: contract.ReadView, who: str) -> int:
    return eat_phase(view, who) if view.has(who) else EAT_PHASE_IDLE


def sate(handle: contract.WriteHandle, who: str) -> None:
    set_level(handle, who, HUNGER_MIN)


def feed(handle: contract.WriteHandle, who: str, amount: int) -> None:
    _require_who(who)
    if type(amount) is not int:
        raise TypeError(f"feed amount must be int, got {amount!r}")
    if amount < 0:
        raise ValueError(f"feed amount must be >= 0, got {amount}")
    if amount:
        handle.add(_LEVEL, -amount, who)


def set_level(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_LEVEL, value, who)


def jitter_growth(
    base: int, view: contract.ReadView | contract.SyntheticView, who: str
) -> int:
    """按插件键控随机流 view.rng('jitter', who) 对基础饥饿增量做整百分比随机浮动并向下取整"""
    pct = view.rng(JITTER_TAG, who).randint(JITTER_LOW, JITTER_HIGH)
    return (base * pct) // 100


def growth_beat(
    handle: contract.WriteHandle, beat: clock_beat_registry.CharacterBeat
) -> None:
    if beat.active_minutes <= 0:
        return
    base = beat.active_minutes * HUNGER_PER_MINUTE
    jittered = jitter_growth(base, handle, beat.who)
    delta = jittered
    hit_max = body_needs.hit_max(handle, beat.who)
    mana_max = body_needs.mana_max(handle, beat.who)
    denom = hit_max * mana_max
    if denom > 0:
        hit_num = 2 * hit_max - (
            body_needs.hit(handle, beat.who) // contract.NUM_SCALE
        )
        mana_num = 2 * mana_max - (
            body_needs.mana(handle, beat.who) // contract.NUM_SCALE
        )
        delta = (jittered * hit_num * mana_num) // denom
    if delta:
        handle.add(_LEVEL, delta, beat.who)


def premise_le_20(view: contract.ReadView, who: str) -> int:
    """判断角色饥饿度是否不超过 20%（满足返回 1，否则返回 0）。"""
    return int(_premise_level(view, who) <= LE_20_LIMIT)


def premise_le_79(view: contract.ReadView, who: str) -> int:
    """判断角色饥饿度是否不超过 79%（满足返回 1，否则返回 0）。"""
    return int(_premise_level(view, who) <= LE_79_LIMIT)


def premise_is_full(view: contract.ReadView, who: str) -> int:
    """判断角色是否因饥饿度不超过 79% 而处于饱腹阻断状态（满足返回 1，否则返回 0）。"""
    return int(_premise_level(view, who) <= LE_79_LIMIT)


def premise_ge_80(view: contract.ReadView, who: str) -> float:
    """计算饥饿度超过 79% 时的线性进食权重，未超过则返回 0。"""
    value = _premise_level(view, who)
    if value <= LE_79_LIMIT:
        return 0
    return (value - GE_80_BASE) / contract.NUM_SCALE * GE_80_WEIGHT


def premise_is_ge_80(view: contract.ReadView, who: str) -> int:
    """判断角色饥饿度是否超过 79%（满足返回 1，否则返回 0）。"""
    return int(_premise_level(view, who) > LE_79_LIMIT)


def premise_eat_phase_1(view: contract.ReadView, who: str) -> int:
    """判断角色是否处于要取餐阶段（满足返回 400，否则返回 0）。"""
    return (
        EAT_PHASE_WEIGHT
        if _premise_eat_phase(view, who) == EAT_PHASE_GET_FOOD
        else 0
    )


def premise_eat_phase_2(view: contract.ReadView, who: str) -> int:
    """判断角色是否处于要进食阶段（满足返回 400，否则返回 0）。"""
    return (
        EAT_PHASE_WEIGHT
        if _premise_eat_phase(view, who) == EAT_PHASE_EAT
        else 0
    )


def premise_eat_active(view: contract.ReadView, who: str) -> int:
    """判断角色是否处于进食流程（取餐或进食，满足返回 1，否则返回 0）。"""
    return int(_premise_eat_phase(view, who) >= EAT_PHASE_GET_FOOD)


def _at_meal_hour(action_start: int | None) -> bool:
    """判断行动开始时间是否处于用餐小时内。"""
    return action_start is not None and action_start // 60 % 24 in _MEAL_HOURS


def hungry_status_tag(
    view: contract.ReadView, context: status_tag_registry.StatusTagContext
) -> status_tag_registry.StatusTag:
    """生成角色头部饥饿状态标识，玩家或用餐时段 NPC 达阈值时显示 <饿>，其余保留提示。"""
    hungry = premise_ge_80(view, context.who) and (
        context.is_player or _at_meal_hour(context.action_start)
    )
    text = _(" <饿>") if hungry else ""
    return status_tag_registry.StatusTag(
        text, "beige", _("肚子饿了，想要吃点东西")
    )


def migrate_legacy_save(ctx: Any) -> None:
    """迁移旧存档 body.needs['hunger'] 与 chara.flags['eat_food'] 至插件字段并夹紧越界值"""
    for who in ctx.characters():
        has_level = ctx.has_field(_LEVEL, who)
        needs = ctx.get_legacy(body_needs.LEGACY_TABLE_KEY, who)
        raw = ctx.get_field(_LEVEL, who) if has_level else None
        if isinstance(needs, Mapping) and "hunger" in needs:
            if not has_level:
                raw = needs["hunger"]
            ctx.delete_legacy_fields(
                body_needs.LEGACY_TABLE_KEY, ("hunger",), who
            )
            has_source = True
        else:
            has_source = has_level
        if has_source:
            level_val = (
                min(max(raw, HUNGER_MIN), HUNGER_MAX)
                if type(raw) is int
                else HUNGER_MIN
            )
            if not has_level or type(raw) is not int or level_val != raw:
                ctx.set_field(_LEVEL, level_val, who)

        has_phase = ctx.has_field(_EAT_PHASE, who)
        legacy_flags = ctx.get_legacy(LEGACY_FLAGS_KEY, who)
        raw_phase = ctx.get_field(_EAT_PHASE, who) if has_phase else None
        if (
            isinstance(legacy_flags, Mapping)
            and LEGACY_EAT_FOOD_FIELD in legacy_flags
        ):
            if not has_phase:
                raw_phase = legacy_flags[LEGACY_EAT_FOOD_FIELD]
            ctx.delete_legacy_fields(
                LEGACY_FLAGS_KEY, (LEGACY_EAT_FOOD_FIELD,), who
            )
            has_phase_source = True
        else:
            has_phase_source = has_phase
        if has_phase_source:
            phase_val = (
                min(max(raw_phase, EAT_PHASE_IDLE), EAT_PHASE_EAT)
                if type(raw_phase) is int
                else EAT_PHASE_IDLE
            )
            if has_phase:
                if type(raw_phase) is not int or phase_val != raw_phase:
                    ctx.set_field(_EAT_PHASE, phase_val, who)
            elif phase_val != EAT_PHASE_IDLE:
                ctx.set_field(_EAT_PHASE, phase_val, who)


def _feed_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    if type(context.payload) is not int:
        raise TypeError(
            f"hunger.feed payload must be int, got {context.payload!r}"
        )
    feed(handle, context.who, context.payload)


def _sate_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    if context.add_time:
        sate(handle, context.who)


def _target_sate_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    if not context.add_time:
        return
    if context.target is None:
        raise ValueError("hunger target sate effect requires a target")
    sate(handle, context.target)


def _set_eat_phase_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    if type(context.payload) is not int:
        raise TypeError(
            f"hunger.eat_phase payload must be int, got {context.payload!r}"
        )
    set_eat_phase(handle, context.who, context.payload)


def _make_eat_phase_effect(
    phase: int,
) -> action_effect_registry.EffectHandler:
    def _effect(
        handle: contract.WriteHandle,
        context: action_effect_registry.ActionEffectContext,
    ) -> None:
        if context.add_time:
            set_eat_phase(handle, context.who, phase)

    return _effect


def _on_line_sate(
    handle: contract.WriteHandle,
    context: character_lifecycle_registry.CharacterLifecycleContext,
) -> None:
    """角色上线时将目标角色的饥饿度与进食阶段归零。"""
    sate(handle, context.who)
    set_eat_phase(handle, context.who, EAT_PHASE_IDLE)


clock_beat_registry.register_beat(
    GROWTH_BEAT_NAME,
    growth_beat,
    owner=PLUGIN.id,
)
action_effect_registry.register_effect(
    FEED_EFFECT_ID,
    _feed_effect,
    owner=PLUGIN.id,
)
action_effect_registry.register_effect(
    SATE_EFFECT_ID,
    _sate_effect,
    owner=PLUGIN.id,
)
action_effect_registry.register_effect(
    TARGET_SATE_EFFECT_ID,
    _target_sate_effect,
    owner=PLUGIN.id,
)
action_effect_registry.register_effect(
    EAT_PHASE_KEY,
    _set_eat_phase_effect,
    owner=PLUGIN.id,
)
for _eat_effect_id, _eat_phase_target in (
    (EAT_PHASE_TO_0_EFFECT_ID, EAT_PHASE_IDLE),
    (EAT_PHASE_TO_1_EFFECT_ID, EAT_PHASE_GET_FOOD),
    (EAT_PHASE_TO_2_EFFECT_ID, EAT_PHASE_EAT),
):
    action_effect_registry.register_effect(
        _eat_effect_id,
        _make_eat_phase_effect(_eat_phase_target),
        owner=PLUGIN.id,
    )
for _premise_name, _premise_handler in (
    (PREMISE_LE_20, premise_le_20),
    (PREMISE_LE_79, premise_le_79),
    (PREMISE_IS_FULL, premise_is_full),
    (PREMISE_GE_80, premise_ge_80),
    (PREMISE_IS_GE_80, premise_is_ge_80),
    (PREMISE_EAT_PHASE_1, premise_eat_phase_1),
    (PREMISE_EAT_PHASE_2, premise_eat_phase_2),
    (PREMISE_EAT_ACTIVE, premise_eat_active),
):
    premise_registry.register_premise(
        _premise_name,
        _premise_handler,
        owner=PLUGIN.id,
    )
character_lifecycle_registry.register_hook(
    ON_LINE_HOOK_NAME,
    _on_line_sate,
    phase=ON_LINE_PHASE,
    owner=PLUGIN.id,
)
status_tag_registry.register_tag(
    STATUS_TAG_NAME,
    hungry_status_tag,
    owner=PLUGIN.id,
    order=STATUS_TAG_ORDER,
    display_group=STATUS_TAG_GROUP,
)

__all__ = (
    "DEFAULT_LEVEL",
    "EAT_PHASE_EAT",
    "EAT_PHASE_GET_FOOD",
    "EAT_PHASE_IDLE",
    "EAT_PHASE_KEY",
    "EAT_PHASE_TO_0_EFFECT_ID",
    "EAT_PHASE_TO_1_EFFECT_ID",
    "EAT_PHASE_TO_2_EFFECT_ID",
    "EAT_PHASE_WEIGHT",
    "FEED_EFFECT_ID",
    "GE_80_BASE",
    "GE_80_WEIGHT",
    "GROWTH_BEAT_NAME",
    "HUNGER_MAX",
    "HUNGER_MIN",
    "HUNGER_PER_MINUTE",
    "JITTER_HIGH",
    "JITTER_LOW",
    "JITTER_TAG",
    "KEY",
    "LEGACY_EAT_FOOD_FIELD",
    "LEGACY_FLAGS_KEY",
    "LE_20_LIMIT",
    "LE_79_LIMIT",
    "ON_LINE_HOOK_NAME",
    "ON_LINE_PHASE",
    "PLUGIN",
    "PREMISE_EAT_ACTIVE",
    "PREMISE_EAT_PHASE_1",
    "PREMISE_EAT_PHASE_2",
    "PREMISE_GE_80",
    "PREMISE_IS_FULL",
    "PREMISE_IS_GE_80",
    "PREMISE_LE_20",
    "PREMISE_LE_79",
    "SATE_EFFECT_ID",
    "STATUS_TAG_GROUP",
    "STATUS_TAG_NAME",
    "STATUS_TAG_ORDER",
    "TARGET_SATE_EFFECT_ID",
    "eat_phase",
    "feed",
    "growth_beat",
    "hungry_status_tag",
    "jitter_growth",
    "level",
    "migrate_legacy_save",
    "premise_eat_active",
    "premise_eat_phase_1",
    "premise_eat_phase_2",
    "premise_ge_80",
    "premise_is_full",
    "premise_is_ge_80",
    "premise_le_20",
    "premise_le_79",
    "sate",
    "set_eat_phase",
    "set_level",
)
