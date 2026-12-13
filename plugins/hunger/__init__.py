"""
饥饿玩法插件（Extract 阶段常驻状态归属）
=======================================
声明角色标量字段 hunger.level（四位定点整数，区间 [0, 240 × 10_000]，默认满饥饿 240），
并提供旧档 body.needs["hunger"] 认领迁移（claim，覆盖在编与离场角色）与幂等区间收敛（adopt）。
本插件仅依赖 Script.Kernel.contract 与标准库，导入时零全局副作用。
"""

from __future__ import annotations

from collections.abc import Mapping

from Script.Kernel import contract

HUNGER_MIN: int = 0
""" 饥饿度定点下限（0） """
HUNGER_MAX: int = 240 * contract.NUM_SCALE
""" 饥饿度定点上限（240 × 10_000） """
DEFAULT_LEVEL: int = HUNGER_MAX
""" 角色未显式写入饥饿度时的默认定点值（满饥饿 240） """
JITTER_TAG: str = "jitter"
""" 饥饿增长随机浮动在键控随机流中的派生标签 """
JITTER_LOW: int = 80
""" 饥饿增长随机浮动整百分比下限 """
JITTER_HIGH: int = 120
""" 饥饿增长随机浮动整百分比上限 """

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


def clamp_level(value: object) -> int:
    """把原始饥饿度值归一化到定点合法区间 [HUNGER_MIN, HUNGER_MAX]，非精确整数归零"""
    if type(value) is not int:
        return HUNGER_MIN
    if value < HUNGER_MIN:
        return HUNGER_MIN
    if value > HUNGER_MAX:
        return HUNGER_MAX
    return value


def jitter_growth(
    base: int, view: contract.View | contract.SyntheticView, who: str
) -> int:
    """按插件键控随机流 view.rng('jitter', who) 对基础饥饿增量做整百分比随机浮动并向下取整"""
    pct = view.rng(JITTER_TAG, who).randint(JITTER_LOW, JITTER_HIGH)
    return (base * pct) // 100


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


PLUGIN.claim("body.needs", _claim_legacy_hunger)
PLUGIN.adopt(_adopt_hunger)
