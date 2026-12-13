"""
饥饿玩法插件（Extract 阶段常驻状态、节拍、前提、标识与效果）
============================================================
声明角色标量字段 hunger.level（四位定点整数，区间 [0, 240 × 10_000]，默认满饥饿 240），
经 clock_beat_registry、premise_registry、status_tag_registry 与 action_effect_registry
分别登记饥饿增长节拍、饥饿前提（ge_80/le_79/le_20）、<饿> 状态标识与 34/35 结算效果，
导出只读查询与 sate/feed/set_level 变更构造器，以及旧档 claim 与幂等 adopt。
"""

from __future__ import annotations

from collections.abc import Mapping

from plugins import (
    action_effect_registry,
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
NEEDS_LEGACY_KEY: str = "body.needs"
""" 过渡期经 manifest legacy_reads 只读访问的生理需求旧表键名 """
BEHAVIOR_LEGACY_KEY: str = "activity.behavior"
""" 过渡期经 manifest legacy_reads 只读访问的角色行为旧表键名 """
OFFSTAGE_LEGACY_KEY: str = "roster.offstage"
""" 过渡期经 manifest legacy_reads 只读访问的离场角色停放表键名 """
GROWTH_BEAT_NAME: str = "hunger.growth"
""" 饥饿增长在 clock_beat_registry 中的节拍名称 """
FEED_EFFECT_ID: str = "hunger.feed"
""" 经 action_effect_registry 登记的减饥饿效果标识 """
HUNGER_LE_20_THRESHOLD: int = 240 * 2000
""" 饥饿度 ≤ 20% 判定阈值（48 × 10_000） """
HUNGER_LE_79_THRESHOLD: int = 240 * 7900
""" 饥饿度 ≤ 79% 判定阈值（189.6 × 10_000） """
HUNGER_GE_80_BASE: int = 240 * 8000
""" 饥饿度 ≥ 80% 连续权重计算基准（192 × 10_000） """
PREMISE_LE_20: str = "hunger.le_20"
""" 饥饿度 ≤ 20% 前提标识 """
PREMISE_LE_79: str = "hunger.le_79"
""" 饥饿度 ≤ 79% 前提标识 """
PREMISE_GE_80: str = "hunger.ge_80"
""" 饥饿度 ≥ 80% 前提标识 """
MEAL_HOURS: frozenset[int] = frozenset({6, 7, 8, 11, 12, 13, 16, 17, 18})
""" 非玩家角色显示饥饿标识 <饿> 所需的行为开始小时集合 """
STATUS_TAG_NAME: str = "hunger.hungry"
""" 饥饿状态标识在 status_tag_registry 中的注册名 """
STATUS_TAG_ORDER: int = 40
""" 饥饿状态标识在角色头部状态栏中的展示排序位 """
PLAYER_HUNGER_DRAW_SETTING: int = 17
""" 玩家在主界面显示饥饿状态标识的绘制设置编号 """
EFFECT_HUNGER_ZERO: int = 34
""" 行为结算效果编号：将自身饥饿度归零 """
EFFECT_TARGET_HUNGER_ZERO: int = 35
""" 行为结算效果编号：将交互对象饥饿度归零 """

PLUGIN = contract.Plugin("hunger", schema_version=1)
""" 饥饿插件契约声明对象 """

LEVEL: contract.CharacterField = PLUGIN.character_field(
    "level",
    contract.ValueKind.NUM,
    DEFAULT_LEVEL,
    min_value=HUNGER_MIN,
    max_value=HUNGER_MAX,
    scale=contract.NUM_SCALE,
)
""" 角色饥饿度标量字段描述符（hunger.level） """

KEY: str = LEVEL.key
""" 角色饥饿度在 World 中的表键名（hunger.level） """


def _require_who(who: str) -> None:
    if type(who) is not str or not who:
        raise TypeError(f"who must be non-empty str, got {who!r}")


def clamp_level(value: object) -> int:
    """把原始饥饿度值归一化到定点合法区间 [HUNGER_MIN, HUNGER_MAX]，非精确整数归零"""
    if type(value) is not int:
        return HUNGER_MIN
    if value < HUNGER_MIN:
        return HUNGER_MIN
    if value > HUNGER_MAX:
        return HUNGER_MAX
    return value


def _offstage_entry(
    view: contract.BaseView, who: str
) -> Mapping[str, object] | None:
    try:
        raw_off = view.read_legacy(OFFSTAGE_LEGACY_KEY)
    except contract.UndeclaredLegacyReadError:
        return None
    if not isinstance(raw_off, Mapping):
        return None
    entry = raw_off.get(who)
    return entry if isinstance(entry, Mapping) else None


def level(view: contract.BaseView, who: str) -> int:
    """从只读契约视图读取角色饥饿度定点值（离场回退停放表，缺失返回 DEFAULT_LEVEL）"""
    if view.has(who):
        raw = view.get(LEVEL, who)
        return raw if type(raw) is int else DEFAULT_LEVEL
    entry = _offstage_entry(view, who)
    if entry is not None:
        raw = entry.get(KEY)
        if type(raw) is int:
            return raw
    return DEFAULT_LEVEL


def sate(who: str) -> contract.Changes:
    """构造将角色饥饿度归零的契约变更元组"""
    return (LEVEL.set(who, HUNGER_MIN),)


def feed(who: str, amount: int) -> contract.Changes:
    """构造按非负定点量降低角色饥饿度的契约变更元组（零量返回空元组）"""
    _require_who(who)
    if type(amount) is not int:
        raise TypeError(f"feed amount must be int, got {amount!r}")
    if amount < 0:
        raise ValueError(f"feed amount must be >= 0, got {amount}")
    if amount == 0:
        return ()
    return (LEVEL.add(who, -amount),)


def set_level(who: str, value: int) -> contract.Changes:
    """构造将角色饥饿度设为指定合法定点值的契约变更元组"""
    return (LEVEL.set(who, value),)


def _int_field(mapping: Mapping[str, object], key: str) -> int:
    val = mapping.get(key, 0)
    return val if type(val) is int else 0


def jitter_growth(
    base: int, view: contract.View | contract.SyntheticView, who: str
) -> int:
    """按插件键控随机流 view.rng('jitter', who) 对基础饥饿增量做整百分比随机浮动并向下取整"""
    pct = view.rng(JITTER_TAG, who).randint(JITTER_LOW, JITTER_HIGH)
    return (base * pct) // 100


def growth_beat(
    view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
) -> contract.Changes:
    """时间流逝饥饿增长节拍：按步前体力气力比例与键控随机浮动返回 hunger.level 增量变更"""
    if beat.active_minutes <= 0:
        return ()
    if not isinstance(view, contract.View | contract.SyntheticView):
        raise TypeError(
            "hunger growth beat requires View or SyntheticView, "
            f"got {type(view).__name__}"
        )
    raw_needs = view.read_legacy(NEEDS_LEGACY_KEY, beat.who)
    base = beat.active_minutes * HUNGER_PER_MINUTE
    jittered = jitter_growth(base, view, beat.who)
    delta = jittered
    if isinstance(raw_needs, Mapping):
        hit_max = _int_field(raw_needs, "hit_max")
        mana_max = _int_field(raw_needs, "mana_max")
        denom = hit_max * mana_max
        if denom > 0:
            hit_num = 2 * hit_max - (
                _int_field(raw_needs, "hit") // contract.NUM_SCALE
            )
            mana_num = 2 * mana_max - (
                _int_field(raw_needs, "mana") // contract.NUM_SCALE
            )
            delta = (jittered * hit_num * mana_num) // denom
    if delta == 0:
        return ()
    return (LEVEL.add(beat.who, delta),)


def premise_le_20(view: contract.BaseView, who: str) -> int:
    """前提 hunger.le_20：饥饿度不超过 20% 时返回 1，否则返回 0"""
    return 1 if level(view, who) <= HUNGER_LE_20_THRESHOLD else 0


def premise_le_79(view: contract.BaseView, who: str) -> int:
    """前提 hunger.le_79：饥饿度不超过 79% 时返回 1，否则返回 0"""
    return 1 if level(view, who) <= HUNGER_LE_79_THRESHOLD else 0


def premise_ge_80(view: contract.BaseView, who: str) -> float:
    """前提 hunger.ge_80：饥饿度高于 79% 时返回相对 80% 基准的连续权重，否则返回 0"""
    current = level(view, who)
    if current > HUNGER_LE_79_THRESHOLD:
        return ((current - HUNGER_GE_80_BASE) / contract.NUM_SCALE) * 5
    return 0


def hungry_status_tag(
    view: contract.BaseView, who: str
) -> status_tag_registry.StatusTag:
    """角色饥饿状态标识：玩家直接按饥饿度判定，非玩家另要求当前行为开始于饭点时段"""
    text = " <饿>" if premise_ge_80(view, who) else ""
    if who != "0" and text:
        if view.has(who):
            raw_behavior = view.read_legacy(BEHAVIOR_LEGACY_KEY, who)
        else:
            entry = _offstage_entry(view, who)
            raw_behavior = (
                entry.get(BEHAVIOR_LEGACY_KEY) if entry is not None else None
            )
        raw_start = (
            raw_behavior.get("start_time")
            if isinstance(raw_behavior, Mapping)
            else None
        )
        start_hour = (raw_start // 60) % 24 if type(raw_start) is int else 0
        if start_hour not in MEAL_HOURS:
            text = ""
    return status_tag_registry.StatusTag(
        text, "beige", "肚子饿了，想要吃点东西"
    )


def effect_hunger_zero(
    view: contract.BaseView,
    ctx: action_effect_registry.ActionEffectContext,
) -> contract.Changes:
    """行为结算效果 34：结算时长大于 0 且角色在编时将执行角色饥饿度归零"""
    if ctx.add_time <= 0 or not view.has(ctx.who):
        return ()
    return sate(ctx.who)


def effect_target_hunger_zero(
    view: contract.BaseView,
    ctx: action_effect_registry.ActionEffectContext,
) -> contract.Changes:
    """行为结算效果 35：结算时长大于 0 且交互目标在编时将目标饥饿度归零"""
    if ctx.add_time <= 0 or ctx.target is None or not view.has(ctx.target):
        return ()
    return sate(ctx.target)


def _claim_legacy_hunger(ctx: contract.ClaimContext) -> None:
    """将旧档 body.needs["hunger"] 迁移至 hunger.level（覆盖在编与离场角色）并清理旧子键"""
    for who in ctx.characters():
        raw_needs = ctx.get_legacy("body.needs", who)
        if isinstance(raw_needs, Mapping) and "hunger" in raw_needs:
            if not ctx.has_field(LEVEL, who):
                ctx.set_field(LEVEL, clamp_level(raw_needs["hunger"]), who)
            ctx.delete_legacy_field("body.needs", "hunger", who)
        if ctx.has_field(LEVEL, who):
            raw_level = ctx.get_legacy(KEY, who)
            clamped = clamp_level(raw_level)
            if type(raw_level) is not int or raw_level != clamped:
                ctx.set_field(LEVEL, clamped, who)


def _adopt_hunger(view: contract.BaseView) -> contract.Changes:
    """幂等接管在编角色的饥饿度值，将越界或损坏值拉回合法定点区间"""
    changes: list[contract.Change] = []
    for who in view.characters():
        raw_level = view.get(LEVEL, who)
        clamped = clamp_level(raw_level)
        if type(raw_level) is not int or raw_level != clamped:
            changes.append(LEVEL.set(who, clamped))
    return tuple(changes)


def _feed_effect(
    _view: contract.BaseView,
    context: action_effect_registry.ActionEffectContext,
) -> contract.Changes:
    if type(context.payload) is not int:
        raise TypeError(
            f"hunger.feed payload must be int, got {context.payload!r}"
        )
    return feed(context.who, context.payload)


PLUGIN.claim("body.needs", _claim_legacy_hunger)
PLUGIN.adopt(_adopt_hunger)
clock_beat_registry.register_beat(
    GROWTH_BEAT_NAME,
    growth_beat,
    owner=PLUGIN.id,
)
premise_registry.register_premise(
    PREMISE_LE_20,
    premise_le_20,
    owner=PLUGIN.id,
)
premise_registry.register_premise(
    PREMISE_LE_79,
    premise_le_79,
    owner=PLUGIN.id,
)
premise_registry.register_premise(
    PREMISE_GE_80,
    premise_ge_80,
    owner=PLUGIN.id,
)
status_tag_registry.register_tag(
    STATUS_TAG_NAME,
    hungry_status_tag,
    owner=PLUGIN.id,
    order=STATUS_TAG_ORDER,
    player_setting=PLAYER_HUNGER_DRAW_SETTING,
)
action_effect_registry.register_effect(
    FEED_EFFECT_ID,
    _feed_effect,
    owner=PLUGIN.id,
)
action_effect_registry.register_effect(
    EFFECT_HUNGER_ZERO,
    effect_hunger_zero,
    owner=PLUGIN.id,
)
action_effect_registry.register_effect(
    EFFECT_TARGET_HUNGER_ZERO,
    effect_target_hunger_zero,
    owner=PLUGIN.id,
)

__all__ = (
    "BEHAVIOR_LEGACY_KEY",
    "DEFAULT_LEVEL",
    "EFFECT_HUNGER_ZERO",
    "EFFECT_TARGET_HUNGER_ZERO",
    "FEED_EFFECT_ID",
    "GROWTH_BEAT_NAME",
    "HUNGER_GE_80_BASE",
    "HUNGER_LE_20_THRESHOLD",
    "HUNGER_LE_79_THRESHOLD",
    "HUNGER_MAX",
    "HUNGER_MIN",
    "HUNGER_PER_MINUTE",
    "JITTER_HIGH",
    "JITTER_LOW",
    "JITTER_TAG",
    "KEY",
    "LEVEL",
    "MEAL_HOURS",
    "NEEDS_LEGACY_KEY",
    "OFFSTAGE_LEGACY_KEY",
    "PLAYER_HUNGER_DRAW_SETTING",
    "PLUGIN",
    "PREMISE_GE_80",
    "PREMISE_LE_20",
    "PREMISE_LE_79",
    "STATUS_TAG_NAME",
    "STATUS_TAG_ORDER",
    "clamp_level",
    "effect_hunger_zero",
    "effect_target_hunger_zero",
    "feed",
    "growth_beat",
    "hungry_status_tag",
    "jitter_growth",
    "level",
    "premise_ge_80",
    "premise_le_20",
    "premise_le_79",
    "sate",
    "set_level",
)
