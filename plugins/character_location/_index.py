"""
角色所在地点反向索引的纯函数构建与增量更新（_index）
==================================================
提供全量重建与按角色迁移差量增量计算反向在场索引更新表的纯函数实现，
原生扩展可用时委托给 Rust character_location crate，缺失时回退至等价纯 Python 实现。
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native

_rust: Any = load_native()
type _Transition = tuple[str, str | None, str | None]
type _DeltaMap = dict[str, core.JSON | kernel_state._DeleteSentinel]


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
        native_build = getattr(_rust, "character_location_build_index", None)
        if native_build is not None:
            return native_build(pairs)
    return _build_by_location_py(pairs)


def _apply_occupancy_delta_py(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_Transition],
) -> _DeltaMap:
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

    updates: _DeltaMap = {}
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
) -> _DeltaMap:
    """按单轮角色迁移差量增量计算反向在场索引更新表，空房间标记删除。"""
    if not transitions:
        return {}
    if _rust is not None and type(current) is _rust.PersistentMap:
        native_delta = getattr(_rust, "character_location_apply_delta", None)
        if native_delta is not None:
            return native_delta(current, transitions, core.DELETE)
    return _apply_occupancy_delta_py(current, transitions)
