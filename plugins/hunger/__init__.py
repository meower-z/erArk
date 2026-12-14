from __future__ import annotations

from collections.abc import Mapping

from plugins import action_effect_registry, clock_beat_registry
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
""" 饥饿减少在 action_effect_registry 中的效果标识 """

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


def _require_who(who: str) -> None:
    if type(who) is not str or not who:
        raise TypeError(f"who must be non-empty str, got {who!r}")


def level(view: contract.BaseView, who: str) -> int:
    """从只读契约视图读取角色饥饿度定点值（缺失时返回 DEFAULT_LEVEL）"""
    raw = view.get(_LEVEL, who)
    return raw if type(raw) is int else DEFAULT_LEVEL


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


def _int_field(mapping: Mapping[str, object], key: str) -> int:
    val = mapping.get(key, 0)
    return val if type(val) is int else 0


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
    raw_needs = handle.read_legacy(NEEDS_LEGACY_KEY, beat.who)
    base = beat.active_minutes * HUNGER_PER_MINUTE
    jittered = jitter_growth(base, handle, beat.who)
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
    if delta:
        handle.add(_LEVEL, delta, beat.who)


def _feed_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    if type(context.payload) is not int:
        raise TypeError(
            f"hunger.feed payload must be int, got {context.payload!r}"
        )
    feed(handle, context.who, context.payload)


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
    "NEEDS_LEGACY_KEY",
    "PLUGIN",
    "feed",
    "growth_beat",
    "jitter_growth",
    "level",
    "sate",
    "set_level",
)
