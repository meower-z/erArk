"""
工作集存值的冻结与结构相等比较
==============================
将可写入 GameState 的 JSON 值冻结为不可变视图，并提供区分键顺序与标量类型的结构相等比较。
"""

from collections.abc import Iterable, Mapping
from fractions import Fraction
from types import MappingProxyType
from typing import cast

from immutables import Map, MapMutation

from Script.Kernel import core

_ATOMS = frozenset((int, bool, float, str, Fraction, type(None)))
""" same 里不用再往下比的值的类型 """
_FROZEN_MAPS = (Map, MappingProxyType)
""" 冻结时原样沿用的不可变映射类型 """
EMPTY_OFFSTAGE: Map[str, core.StateData] = Map()
""" 空持久化离场表 """


def offstage_map(raw: core.JSON) -> Map[str, core.StateData]:
    """
    将原始离场表值转为持久化 Map[str, StateData]，已是 Map 时原样沿用
    Keyword arguments:
    raw -- 从 GameState.data 读取的离场表值
    Return arguments:
    Map[str, core.StateData] -- 持久化离场表
    """
    if raw is None:
        return EMPTY_OFFSTAGE
    if type(raw) is Map:
        return cast(Map[str, core.StateData], raw)
    table = cast(Mapping[str, Mapping[str, core.JSON]], raw)
    mut = EMPTY_OFFSTAGE.mutate()
    for who, entry in table.items():
        mut[who] = core.frozen_data(entry)
    return mut.finish()


def ensure_empty_offstage(
    game: core.GameState, key: str, stored: core.JSON
) -> core.GameState:
    """
    空离场表仍为非持久化映射时归一化为空 Map，已是 None 或 Map 时原样返回
    Keyword arguments:
    game -- 当前 GameState
    key -- 离场表在全局数据中的键名
    stored -- 当前存储的离场表值
    Return arguments:
    core.GameState -- 归一化后的 GameState
    """
    if stored is None or type(stored) is Map:
        return game
    return core.with_value(game, None, key, EMPTY_OFFSTAGE)


def merge_character_data(
    base: core.StateData, updates: Iterable[tuple[str, core.JSON]]
) -> core.StateData:
    """
    将单个角色的待提交写入按瞬态批量合并到其持久化数据表上
    Keyword arguments:
    base -- 角色原持久化数据表
    updates -- (键, 值) 更新序列
    Return arguments:
    core.StateData -- 合并后的持久化数据表
    """
    items = list(updates)
    if not items:
        return base
    mut = base.mutate()
    for key, val in items:
        mut[key] = val
    return mut.finish()


def park_pending(
    base: Map[str, core.StateData],
    items: Iterable[tuple[str, str, core.JSON]],
) -> dict[str, MapMutation[str, core.JSON]]:
    """
    为各离场角色的待提交写入懒创建瞬态 MapMutation 并写入对应键值
    Keyword arguments:
    base -- 原持久化离场表
    items -- (角色键, 数据键, 值) 三元组序列
    Return arguments:
    dict -- 角色键到其瞬态 MapMutation 的映射
    """
    parked: dict[str, MapMutation[str, core.JSON]] = {}
    for who, key, val in items:
        mut = parked.get(who)
        if mut is None:
            existing = base.get(who, core.EMPTY_DATA)
            mut = (
                existing.mutate()
                if type(existing) is Map
                else core.frozen_data(existing).mutate()
            )
            parked[who] = mut
        mut[key] = val
    return parked


def offstage_changed(
    before: Map[str, core.StateData],
    after: Map[str, core.StateData],
    touched: Iterable[str],
) -> bool:
    """
    只针对 touched 集合判断新旧离场表是否存在真实差异
    Keyword arguments:
    before -- 变更前持久化离场表
    after -- 变更后持久化离场表
    touched -- 本步触碰的角色键集合
    Return arguments:
    bool -- 存在差异时为 True
    """
    return any(
        (who in after) != (who in before)
        or (who in after and not same(after[who], before[who]))
        for who in touched
    )


def finish_offstage(
    base: Map[str, core.StateData],
    offstage_mut: MapMutation[str, core.StateData],
    parked: dict[str, MapMutation[str, core.JSON]],
    forgotten: Iterable[str],
    moved: Iterable[str],
) -> Map[str, core.StateData] | None:
    """
    收口本步离场表的瞬态写入与遗忘项；若本步触碰集合与原表无差异则返回 None
    Keyword arguments:
    base -- 原持久化离场表
    offstage_mut -- 当前瞬态离场表
    parked -- 离场角色待提交写入的瞬态映射
    forgotten -- 本步遗忘的角色键
    moved -- 本步进出花名册的角色键
    Return arguments:
    Map[str, core.StateData] | None -- 有变化时返回新持久化离场表，否则为 None
    """
    forgotten_set = set(forgotten)
    for who in forgotten_set:
        offstage_mut.pop(who, None)
        parked.pop(who, None)
    for who, char_mut in parked.items():
        offstage_mut[who] = char_mut.finish()
    new_offstage = offstage_mut.finish()
    touched = {*parked, *moved, *forgotten_set}
    return (
        new_offstage if offstage_changed(base, new_offstage, touched) else None
    )


def frozen(value: core.JSON) -> core.JSON:
    """
    将 JSON 值冻结为不可变表示，已冻结的持久化 Map 与只读视图原样沿用
    Keyword arguments:
    value -- 待冻结的 JSON 值
    Return arguments:
    core.JSON -- 冻结后的不可变 JSON 值
    """
    kind = type(value)
    if kind in _ATOMS or kind in _FROZEN_MAPS:
        return value
    if isinstance(value, Mapping):
        if set(map(type, value.values())) <= _ATOMS:
            return MappingProxyType(dict(value))
        return MappingProxyType({k: frozen(v) for k, v in value.items()})
    if isinstance(value, tuple | list):
        return tuple(v if type(v) in _ATOMS else frozen(v) for v in value)
    if isinstance(value, bool | int | float | Fraction | str):
        return value
    raise TypeError(f"{value!r} is not JSON")


def same(a: object, b: object) -> bool:
    """
    两个 JSON 值是否相同。持久化 Map 按键值无序比对，普通映射与只读视图要求键与顺序均相同。
    元组与列表要求长度与各项相同且两者不区分；其余值要求类型与值都相同
    Keyword arguments:
    a -- 值
    b -- 值
    Return arguments:
    bool -- 相同时为 True
    """
    if a is b:
        return True
    if type(a) is type(b) and type(a) in _ATOMS:
        return a == b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if isinstance(a, Map) or isinstance(b, Map):
            return len(a) == len(b) and all(
                k in b and same(a[k], b[k]) for k in a
            )
        return list(a) == list(b) and all(same(a[k], b[k]) for k in a)
    if isinstance(a, tuple | list) and isinstance(b, tuple | list):
        return len(a) == len(b) and all(map(same, a, b))
    return type(a) is type(b) and a == b
