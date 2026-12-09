"""
角色所在地点插件（character_location）
======================================
维护活跃角色到地点标识的多对一空间映射（character_location.location），
提供标准内核洋葱钩子点 relocate、O(1) 显式快照空间查询与不落盘反向在场索引，
并内置零图拓扑依赖的静态地点目录子模块（LocationSpec / LocationCatalog）
及完全可选的 expr 查询符号绑定。
"""

from __future__ import annotations

from Script.Kernel import core, state as kernel_state
from plugins.character_location._catalog import EMPTY_CATALOG, LocationCatalog
from plugins.character_location._spec import (
    CatalogFrozenError,
    DuplicateLocationError,
    LocationCatalogError,
    LocationMeta,
    LocationSpec,
)
from plugins.character_location._expr_symbols import (
    LOCATION_SYMBOL_NAMES,
    SYM_CAPACITY,
    SYM_HEADCOUNT,
    SYM_IS_FULL,
    SYM_LOCATION,
    SYM_REGION,
    SYM_REMAINING_CAPACITY,
    SYM_TAGS,
    SYMBOL_PREFIX,
    bind_expr_symbols,
    location_symbol_name,
)
from plugins.character_location._index import (
    INDEX_KEY,
    LOCATION_KEY,
    apply_occupancy_delta,
    build_by_location,
    headcount,
    location_of,
    norm_location,
    occupants,
    same_location,
)

RELOCATE_HOOK = "character_location.Relocate"
""" 原子地点迁移原语的标准内核洋葱钩子点名 """


def rebuild_index(state: core.GameState) -> core.GameState:
    """基于给定快照的活跃角色正向地点映射确定性重建反向在场索引并返回新快照。"""
    pairs: list[tuple[str, str]] = []
    for who, char in state.characters.items():
        loc = norm_location(char.data.get(LOCATION_KEY))
        if loc is not None:
            pairs.append((who, loc))
    return core.with_index(state, INDEX_KEY, build_by_location(pairs))


@core.export(RELOCATE_HOOK, native_id="character_location.relocate")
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


@core.on_commit(
    char_keys=(LOCATION_KEY,),
    roster=True,
    native_id="character_location.maintain_by_location",
)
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


@core.output_hook(core.reset, native_id="character_location.rebuild_on_reset")
def _rebuild_on_reset(game: core.GameState) -> core.GameState:
    """换入 GameState 后确定性重建非持久化反向在场索引。"""
    return rebuild_index(game)


__all__ = [
    "CatalogFrozenError",
    "DuplicateLocationError",
    "EMPTY_CATALOG",
    "INDEX_KEY",
    "LOCATION_KEY",
    "LOCATION_SYMBOL_NAMES",
    "LocationCatalog",
    "LocationCatalogError",
    "LocationMeta",
    "LocationSpec",
    "RELOCATE_HOOK",
    "SYMBOL_PREFIX",
    "SYM_CAPACITY",
    "SYM_HEADCOUNT",
    "SYM_IS_FULL",
    "SYM_LOCATION",
    "SYM_REGION",
    "SYM_REMAINING_CAPACITY",
    "SYM_TAGS",
    "bind_expr_symbols",
    "headcount",
    "location_of",
    "location_symbol_name",
    "occupants",
    "rebuild_index",
    "relocate",
    "same_location",
]
