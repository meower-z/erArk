"""
角色所在地点插件（character_location）
======================================
维护活跃角色到地点标识的多对一空间映射（character_location.location），
以纯函数形式暴露标准内核洋葱钩子点 relocate 及 O(1) 显式快照空间查询接口，
并通过 @core.on_commit 与 core.reset 输出钩子在 GameState.index 中增量维护不落盘反向在场索引。
本插件仅依赖内核，不包含地图拓扑、路径移动、容量或门锁语义。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from Script.Kernel import core, state as kernel_state
from plugins.character_location._index import (
    apply_occupancy_delta,
    build_by_location,
)

LOCATION_KEY = "character_location.location"
""" 存放在活跃角色 data 中的所在地点标识键 """
INDEX_KEY = "character_location.by_location"
""" 存放在 GameState.index 中的非持久化反向在场索引键 """
RELOCATE_HOOK = "character_location.Relocate"
""" 原子地点迁移原语的标准内核洋葱钩子点名 """


def _norm_location(raw: object) -> str | None:
    if type(raw) is str:
        return raw if raw else None
    if isinstance(raw, str):
        text = str.__str__(raw)
        return text if text else None
    return None


def location_of(state: core.GameState, who: str) -> str | None:
    """在显式快照上以 O(1) 查询活跃角色所在地点标识，不在场或未定位时返回 None。"""
    if not isinstance(who, str):
        return None
    char = state.characters.get(who)
    if char is None:
        return None
    return _norm_location(char.data.get(LOCATION_KEY))


def occupants(state: core.GameState, location_id: str) -> tuple[str, ...]:
    """在显式快照上以 O(1) 查询指定地点的活跃角色升序元组，未建索引时自动扫描回退。"""
    if not isinstance(location_id, str) or not location_id:
        return ()
    by_loc = core.index_value(state, INDEX_KEY)
    if isinstance(by_loc, Mapping):
        bucket = by_loc.get(location_id)
        if isinstance(bucket, tuple):
            return cast(tuple[str, ...], bucket)
        return ()
    return tuple(
        sorted(
            who
            for who, char in state.characters.items()
            if _norm_location(char.data.get(LOCATION_KEY)) == location_id
        )
    )


def headcount(state: core.GameState, location_id: str) -> int:
    """在显式快照上以 O(1) 返回指定地点当前的活跃角色人数。"""
    return len(occupants(state, location_id))


def same_location(state: core.GameState, who_a: str, who_b: str) -> bool:
    """在显式快照上以 O(1) 判断两名活跃角色是否位于同一有效地点。"""
    loc_a = location_of(state, who_a)
    if loc_a is None:
        return False
    if who_a == who_b:
        return True
    loc_b = location_of(state, who_b)
    return loc_b is not None and loc_a == loc_b


def rebuild_index(state: core.GameState) -> core.GameState:
    """基于给定快照的活跃角色正向地点映射确定性重建反向在场索引并返回新快照。"""
    pairs: list[tuple[str, str]] = []
    for who, char in state.characters.items():
        loc = _norm_location(char.data.get(LOCATION_KEY))
        if loc is not None:
            pairs.append((who, loc))
    return core.with_index(state, INDEX_KEY, build_by_location(pairs))


@core.export(RELOCATE_HOOK)
def relocate(
    state: core.GameState,
    who: str,
    target_location: str | None,
) -> core.Effects:
    """
    原子地点迁移纯函数（标准内核洋葱钩子点）：将活跃角色迁至目标地点并返回不可变效果元组。
    Keyword arguments:
    state -- 显式不可变 GameState 快照
    who -- 活跃角色键
    target_location -- 目标地点非空字符串，或 None 表示清空定位
    Return arguments:
    core.Effects -- 地点未变时返回空元组，否则返回单条 StateChange 效果元组
    """
    if not isinstance(who, str):
        raise TypeError(f"who must be str, got {type(who).__name__}")
    who_key = who if type(who) is str else str.__str__(who)
    if target_location is None:
        normalized: str | None = None
    elif isinstance(target_location, str):
        normalized = (
            target_location
            if type(target_location) is str
            else str.__str__(target_location)
        )
        if not normalized:
            raise ValueError("target_location must be a non-empty string")
    else:
        raise TypeError(
            "target_location must be str or None, "
            f"got {type(target_location).__name__}"
        )
    char = state.characters.get(who_key)
    if char is None:
        raise KeyError(who_key)
    old_raw = char.data.get(LOCATION_KEY)
    if old_raw is None:
        old: str | None = None
    elif isinstance(old_raw, str) and old_raw:
        old = old_raw if type(old_raw) is str else str.__str__(old_raw)
    else:
        raise ValueError(
            f"stored location for {who_key!r} is invalid: {old_raw!r}"
        )
    if old == normalized:
        return ()
    return (core.StateChange(who_key, LOCATION_KEY, old, normalized),)


@core.on_commit(char_keys=(LOCATION_KEY,), roster=True)
def _maintain_by_location(
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    """提交期按地点键与名册差量增量维护 GameState.index[INDEX_KEY] 反向在场索引。"""
    touched = set(delta.char_keys.get(LOCATION_KEY, ())) | set(
        delta.roster_touched
    )
    if not touched:
        return after
    raw = after.index.get(INDEX_KEY)
    if not kernel_state.is_persistent_map(raw):
        return rebuild_index(after)
    transitions = [
        (who, location_of(before, who), location_of(after, who))
        for who in touched
    ]
    updates = apply_occupancy_delta(raw, transitions)
    if not updates:
        return after
    return core.with_index_updates(after, INDEX_KEY, updates)


@core.output_hook(core.reset)
def _rebuild_on_reset(game: core.GameState) -> core.GameState:
    """换入 GameState 后确定性重建非持久化反向在场索引。"""
    return rebuild_index(game)


__all__ = [
    "INDEX_KEY",
    "LOCATION_KEY",
    "RELOCATE_HOOK",
    "headcount",
    "location_of",
    "occupants",
    "rebuild_index",
    "relocate",
    "same_location",
]
