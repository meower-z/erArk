"""
角色所在地点反向索引的纯函数构建与增量更新（_index）
==================================================
提供全量重建与按角色迁移差量增量计算反向在场索引更新表的纯函数实现，
原生扩展可用时委托给 Rust character_location crate，缺失时回退至等价纯 Python 实现。
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native

_rust = load_native()
_RUST_GAME_STATE = _rust.GameState if _rust is not None else None
_RUST_PERSISTENT_MAP = _rust.PersistentMap if _rust is not None else None
type _Transition = tuple[str, str | None, str | None]

LOCATION_KEY = "character_location.location"
""" 存放在活跃角色 data 中的所在地点标识键 """
INDEX_KEY = "character_location.by_location"
""" 存放在 GameState.index 中的非持久化反向在场索引键 """


def norm_location(raw: object) -> str | None:
    """将原始地点字段归一化为非空精确字符串，非法或空串返回 None。"""
    if type(raw) is str:
        return raw if raw else None
    if isinstance(raw, str):
        text = str.__str__(raw)
        return text if text else None
    return None


def read_location_of(state: Any, who: str) -> str | None:
    """在 GameState、TrackedGameState 或 RustGameState 快照上 O(1) 查询角色地点。"""
    if _RUST_GAME_STATE is not None and type(state) is _RUST_GAME_STATE:
        if type(who) is str:
            raw = state.char_value(who, LOCATION_KEY)
            return raw if type(raw) is str and raw else norm_location(raw)
        if not isinstance(who, str):
            return None
        return norm_location(state.char_value(str.__str__(who), LOCATION_KEY))
    if not isinstance(who, str):
        return None
    chars = getattr(state, "characters", None)
    if chars is not None:
        char = chars.get(who)
        if char is None:
            return None
        return norm_location(char.data.get(LOCATION_KEY))
    contains = getattr(state, "contains_character", None)
    if callable(contains) and contains(who):
        return norm_location(state.value(who, LOCATION_KEY))
    return None


def read_occupants(state: Any, location_id: str) -> tuple[str, ...]:
    """在任意支持快照载体上 O(1) 查询地点在场活跃角色升序元组，未建索引时回退扫描。"""
    if _RUST_GAME_STATE is not None and type(state) is _RUST_GAME_STATE:
        if type(location_id) is str:
            if not location_id:
                return ()
            bucket = state.index_subvalue(INDEX_KEY, location_id)
            if type(bucket) is tuple:
                return bucket
            idx = state.index_value(INDEX_KEY)
            if (
                _RUST_PERSISTENT_MAP is not None
                and type(idx) is _RUST_PERSISTENT_MAP
            ) or isinstance(idx, Mapping):
                return ()
    if not isinstance(location_id, str) or not location_id:
        return ()
    index_fn = getattr(state, "index_value", None)
    by_loc = (
        index_fn(INDEX_KEY)
        if callable(index_fn)
        else core.index_value(state, INDEX_KEY)
    )
    if kernel_state.is_persistent_map(by_loc) or isinstance(by_loc, Mapping):
        bucket = by_loc.get(location_id)
        if isinstance(bucket, tuple):
            return cast(tuple[str, ...], bucket)
        return ()
    chars = getattr(state, "characters", None)
    if chars is not None:
        return tuple(
            sorted(
                who
                for who, char in chars.items()
                if norm_location(char.data.get(LOCATION_KEY)) == location_id
            )
        )
    char_ids = getattr(state, "character_ids", None)
    if char_ids is not None:
        return tuple(
            sorted(
                who
                for who in char_ids
                if norm_location(state.value(who, LOCATION_KEY)) == location_id
            )
        )
    return ()


def read_headcount(state: Any, location_id: str) -> int:
    """在任意支持快照载体上 O(1) 返回指定地点当前的活跃角色人数。"""
    return len(read_occupants(state, location_id))


def location_of(state: core.GameState, who: str) -> str | None:
    """在显式快照上以 O(1) 查询活跃角色所在地点标识，不在场或未定位时返回 None。"""
    return read_location_of(state, who)


def occupants(state: core.GameState, location_id: str) -> tuple[str, ...]:
    """在显式快照上以 O(1) 查询指定地点的活跃角色升序元组，未建索引时自动扫描回退。"""
    return read_occupants(state, location_id)


def headcount(state: core.GameState, location_id: str) -> int:
    """在显式快照上以 O(1) 返回指定地点当前的活跃角色人数。"""
    return read_headcount(state, location_id)


def same_location(state: core.GameState, who_a: str, who_b: str) -> bool:
    """在显式快照上以 O(1) 判断两名活跃角色是否位于同一有效地点。"""
    loc_a = read_location_of(state, who_a)
    if loc_a is None:
        return False
    if who_a == who_b:
        return True
    loc_b = read_location_of(state, who_b)
    return loc_b is not None and loc_a == loc_b


def _normalize_loc(loc: str | None) -> str | None:
    if loc is None or not loc:
        return None
    return loc


def _decode_bucket(
    current: Mapping[str, core.JSON], location_id: str
) -> list[str]:
    raw = current.get(location_id)
    if not isinstance(raw, tuple):
        return []
    members = [item for item in raw if isinstance(item, str)]
    if any(members[i] >= members[i + 1] for i in range(len(members) - 1)):
        members = sorted(set(members))
    return members


def _insert_sorted(bucket: list[str], who: str) -> None:
    pos = bisect.bisect_left(bucket, who)
    if pos == len(bucket) or bucket[pos] != who:
        bucket.insert(pos, who)


def _remove_sorted(bucket: list[str], who: str) -> None:
    pos = bisect.bisect_left(bucket, who)
    if pos < len(bucket) and bucket[pos] == who:
        bucket.pop(pos)


def _build_by_location_py(
    pairs: Iterable[tuple[str, str]],
) -> core.StateData:
    grouped: dict[str, set[str]] = {}
    for who, loc in pairs:
        if not loc:
            continue
        grouped.setdefault(loc, set()).add(who)
    if not grouped:
        return kernel_state.EMPTY_DATA
    batch = kernel_state.MapBatch()
    for loc, members in grouped.items():
        batch[loc] = tuple(sorted(members))
    return batch.finish()


def build_by_location(pairs: Iterable[tuple[str, str]]) -> core.StateData:
    """将 (角色键, 地点标识) 对全量构建为按角色键升序排列的持久化反向在场索引映射。"""
    if _rust is not None:
        return _rust.character_location_build_index(pairs)
    return _build_by_location_py(pairs)


def _apply_occupancy_delta_py(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_Transition],
) -> kernel_state.MapUpdate:
    if not transitions:
        return {}
    touched_buckets: dict[str, list[str]] = {}
    for who, raw_old, raw_new in transitions:
        old_loc = _normalize_loc(raw_old)
        new_loc = _normalize_loc(raw_new)
        if old_loc == new_loc:
            if new_loc is not None:
                existing_bucket = touched_buckets.get(new_loc)
                if existing_bucket is not None:
                    _insert_sorted(existing_bucket, who)
                else:
                    raw = current.get(new_loc)
                    if not isinstance(raw, tuple) or who not in raw:
                        bucket = _decode_bucket(current, new_loc)
                        _insert_sorted(bucket, who)
                        touched_buckets[new_loc] = bucket
            continue
        if old_loc is not None:
            bucket = touched_buckets.get(old_loc)
            if bucket is None:
                bucket = _decode_bucket(current, old_loc)
                touched_buckets[old_loc] = bucket
            _remove_sorted(bucket, who)
        if new_loc is not None:
            bucket = touched_buckets.get(new_loc)
            if bucket is None:
                bucket = _decode_bucket(current, new_loc)
                touched_buckets[new_loc] = bucket
            _insert_sorted(bucket, who)

    updates: dict[str, Any] = {}
    for loc, bucket in touched_buckets.items():
        if not bucket:
            if loc in current:
                updates[loc] = core.DELETE
        else:
            new_val: tuple[str, ...] = tuple(bucket)
            if current.get(loc) != new_val:
                updates[loc] = new_val
    return updates


def apply_occupancy_delta(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_Transition],
) -> kernel_state.MapUpdate:
    """按单轮角色迁移差量增量计算反向在场索引更新表，空房间标记删除。"""
    if not transitions:
        return {}
    if _rust is not None and type(current) is _rust.PersistentMap:
        return _rust.character_location_apply_delta(
            current, transitions, core.DELETE
        )
    return _apply_occupancy_delta_py(current, transitions)
