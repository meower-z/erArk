"""
饥饿玩法插件（Extract 阶段常驻状态与增长节拍）
=============================================
声明角色标量字段 hunger.level（四位定点整数，区间 [0, 240 × 10_000]，默认满饥饿 240），
通过 clock_beat_registry 登记时间流逝饥饿增长节拍（经 legacy_reads 读取步前 body.needs），
导出只读查询与 sate/feed/set_level 变更构造器，以及旧档 claim 与幂等 adopt。
"""

from __future__ import annotations

from collections.abc import Mapping

from plugins import (
    action_effect_registry,
    character_lifecycle_registry,
    clock_beat_registry,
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
GROWTH_BEAT_NAME: str = "hunger.growth"
""" 饥饿增长在 clock_beat_registry 中的节拍名称 """
FEED_EFFECT_ID: str = "hunger.feed"
""" 经 action_effect_registry 登记的减饥饿效果标识 """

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


def level(view: contract.BaseView, who: str) -> int:
    """从只读契约视图读取角色饥饿度定点值（缺失时返回 DEFAULT_LEVEL）"""
    raw = view.get(LEVEL, who)
    return raw if type(raw) is int else DEFAULT_LEVEL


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
character_lifecycle_registry.register_hook(
    "hunger.on_line",
    lambda _view, context: feed(context.who, HUNGER_MAX),
    phase="on_line",
    owner=PLUGIN.id,
    order=20,
)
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

__all__ = (
    "DEFAULT_LEVEL",
    "FEED_EFFECT_ID",
    "GROWTH_BEAT_NAME",
    "HUNGER_MAX",
    "HUNGER_MIN",
    "HUNGER_PER_MINUTE",
    "JITTER_HIGH",
    "JITTER_LOW",
    "JITTER_TAG",
    "KEY",
    "LEVEL",
    "NEEDS_LEGACY_KEY",
    "PLUGIN",
    "clamp_level",
    "feed",
    "growth_beat",
    "jitter_growth",
    "level",
    "sate",
    "set_level",
)
