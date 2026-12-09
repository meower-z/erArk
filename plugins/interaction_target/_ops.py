"""
交互对象与互动占位底层纯函数与双后端辅助（_ops）
==============================================
提供反向索引（targeted_by、holding）全量构建与增量差量计算、
多发起者占位集合规约、同地有效性判定与占位时长计算的纯函数实现，
原生扩展可用时委托 Rust interaction_target crate，缺失时回退至等价纯 Python。
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native

_rust = load_native()
type _TargetTransition = tuple[str, str | None, str | None]
type _HoldTransition = tuple[str, tuple[str, ...], tuple[str, ...]]


def normalize_id(raw: object) -> str | None:
    """将任意值归一化为非空精确 str 标识，空串或非字符串返回 None。"""
    if type(raw) is str:
        return raw if raw else None
    if isinstance(raw, str):
        text = str.__str__(raw)
        return text if text else None
    return None


def require_char_id(raw: object, label: str) -> str:
    """校验角色标识为非空字符串并返回精确 str。"""
    if not isinstance(raw, str):
        raise TypeError(f"{label} must be str, got {type(raw).__name__}")
    text = raw if type(raw) is str else str.__str__(raw)
    if not text:
        raise ValueError(f"{label} must be a non-empty string")
    return text


def normalize_optional_char_id(raw: object, label: str) -> str | None:
    """校验可选角色标识为 None 或非空字符串并返回精确 str 或 None。"""
    if raw is None:
        return None
    return require_char_id(raw, label)


def decode_holders_raw(raw: object) -> tuple[str, ...]:
    """将持久化占位列表归一化为去重升序的非空字符串元组。"""
    if not isinstance(raw, tuple):
        return ()
    items: list[str] = []
    for entry in raw:
        norm = normalize_id(entry)
        if norm is not None:
            items.append(norm)
    if any(items[i] >= items[i + 1] for i in range(len(items) - 1)):
        items = sorted(set(items))
    return tuple(items)


def _decode_bucket(current: Mapping[str, core.JSON], key: str) -> list[str]:
    return list(decode_holders_raw(current.get(key)))


def _insert_sorted(bucket: list[str], item: str) -> None:
    pos = bisect.bisect_left(bucket, item)
    if pos == len(bucket) or bucket[pos] != item:
        bucket.insert(pos, item)


def _remove_sorted(bucket: list[str], item: str) -> None:
    pos = bisect.bisect_left(bucket, item)
    if pos < len(bucket) and bucket[pos] == item:
        bucket.pop(pos)


def _finalize_bucket_updates(
    current: Mapping[str, core.JSON],
    touched_buckets: dict[str, list[str]],
) -> kernel_state.MapUpdate:
    updates: dict[str, Any] = {}
    for key, bucket in touched_buckets.items():
        if not bucket:
            if key in current:
                updates[key] = core.DELETE
        else:
            new_val: tuple[str, ...] = tuple(bucket)
            if current.get(key) != new_val:
                updates[key] = new_val
    return updates


def _build_targeted_by_py(
    pairs: Iterable[tuple[str, str]],
) -> core.StateData:
    grouped: dict[str, set[str]] = {}
    for who, target in pairs:
        if not who or not target:
            continue
        grouped.setdefault(target, set()).add(who)
    if not grouped:
        return kernel_state.EMPTY_DATA
    batch = kernel_state.MapBatch()
    for target, actors in grouped.items():
        batch[target] = tuple(sorted(actors))
    return batch.finish()


def build_targeted_by(pairs: Iterable[tuple[str, str]]) -> core.StateData:
    """将 (发起角色, 目标角色) 对全量构建为按角色键升序排列的反向索引映射。"""
    if _rust is not None:
        return cast(
            core.StateData, _rust.interaction_target_build_targeted_by(pairs)
        )
    return _build_targeted_by_py(pairs)


def _apply_targeted_by_delta_py(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_TargetTransition],
) -> kernel_state.MapUpdate:
    if not transitions:
        return {}
    touched_buckets: dict[str, list[str]] = {}
    for who, raw_old, raw_new in transitions:
        old_target = normalize_id(raw_old)
        new_target = normalize_id(raw_new)
        if old_target == new_target:
            if new_target is not None:
                existing = touched_buckets.get(new_target)
                if existing is not None:
                    _insert_sorted(existing, who)
                else:
                    raw = current.get(new_target)
                    if not isinstance(raw, tuple) or who not in raw:
                        bucket = _decode_bucket(current, new_target)
                        _insert_sorted(bucket, who)
                        touched_buckets[new_target] = bucket
            continue
        if old_target is not None:
            bucket = touched_buckets.get(old_target)
            if bucket is None:
                bucket = _decode_bucket(current, old_target)
                touched_buckets[old_target] = bucket
            _remove_sorted(bucket, who)
        if new_target is not None:
            bucket = touched_buckets.get(new_target)
            if bucket is None:
                bucket = _decode_bucket(current, new_target)
                touched_buckets[new_target] = bucket
            _insert_sorted(bucket, who)
    return _finalize_bucket_updates(current, touched_buckets)


def apply_targeted_by_delta(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_TargetTransition],
) -> kernel_state.MapUpdate:
    """按单轮目标变更差量增量计算 targeted_by 反向索引更新表。"""
    if not transitions:
        return {}
    if _rust is not None and type(current) is _rust.PersistentMap:
        return cast(
            kernel_state.MapUpdate,
            _rust.interaction_target_apply_targeted_by_delta(
                current, transitions, core.DELETE
            ),
        )
    return _apply_targeted_by_delta_py(current, transitions)


def _build_holding_py(
    pairs: Iterable[tuple[str, tuple[str, ...]]],
) -> core.StateData:
    grouped: dict[str, set[str]] = {}
    for target, holders in pairs:
        if not target:
            continue
        for holder in holders:
            if holder:
                grouped.setdefault(holder, set()).add(target)
    if not grouped:
        return kernel_state.EMPTY_DATA
    batch = kernel_state.MapBatch()
    for holder, targets in grouped.items():
        batch[holder] = tuple(sorted(targets))
    return batch.finish()


def build_holding(
    pairs: Iterable[tuple[str, tuple[str, ...]]],
) -> core.StateData:
    """将 (目标角色, 发起者集合) 对全量构建为 initiator -> targets 反向索引。"""
    if _rust is not None:
        return cast(
            core.StateData, _rust.interaction_target_build_holding(pairs)
        )
    return _build_holding_py(pairs)


def _apply_holding_delta_py(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_HoldTransition],
) -> kernel_state.MapUpdate:
    if not transitions:
        return {}
    touched_buckets: dict[str, list[str]] = {}
    for target, raw_old, raw_new in transitions:
        if not target:
            continue
        old_set = {h for h in raw_old if h}
        new_set = {h for h in raw_new if h}
        for removed in old_set - new_set:
            bucket = touched_buckets.get(removed)
            if bucket is None:
                bucket = _decode_bucket(current, removed)
                touched_buckets[removed] = bucket
            _remove_sorted(bucket, target)
        for added in new_set - old_set:
            bucket = touched_buckets.get(added)
            if bucket is None:
                bucket = _decode_bucket(current, added)
                touched_buckets[added] = bucket
            _insert_sorted(bucket, target)
        for kept in old_set & new_set:
            existing = touched_buckets.get(kept)
            if existing is not None:
                _insert_sorted(existing, target)
            else:
                raw = current.get(kept)
                if not isinstance(raw, tuple) or target not in raw:
                    bucket = _decode_bucket(current, kept)
                    _insert_sorted(bucket, target)
                    touched_buckets[kept] = bucket
    return _finalize_bucket_updates(current, touched_buckets)


def apply_holding_delta(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_HoldTransition],
) -> kernel_state.MapUpdate:
    """按单轮占位集合变更差量增量计算 holding 反向索引更新表。"""
    if not transitions:
        return {}
    if _rust is not None and type(current) is _rust.PersistentMap:
        return cast(
            kernel_state.MapUpdate,
            _rust.interaction_target_apply_holding_delta(
                current, transitions, core.DELETE
            ),
        )
    return _apply_holding_delta_py(current, transitions)


def _holders_add_py(
    current: tuple[str, ...], initiator: str
) -> tuple[str, ...]:
    items = list(decode_holders_raw(current))
    if initiator:
        _insert_sorted(items, initiator)
    return tuple(items)


def holders_add(current: tuple[str, ...], initiator: str) -> tuple[str, ...]:
    """向升序占位集合幂等插入发起者标识。"""
    if _rust is not None:
        return cast(
            tuple[str, ...],
            _rust.interaction_target_holders_add(current, initiator),
        )
    return _holders_add_py(current, initiator)


def _holders_remove_py(
    current: tuple[str, ...], initiator: str
) -> tuple[str, ...]:
    items = list(decode_holders_raw(current))
    if initiator:
        _remove_sorted(items, initiator)
    return tuple(items)


def holders_remove(current: tuple[str, ...], initiator: str) -> tuple[str, ...]:
    """从升序占位集合幂等移除单个发起者标识。"""
    if _rust is not None:
        return cast(
            tuple[str, ...],
            _rust.interaction_target_holders_remove(current, initiator),
        )
    return _holders_remove_py(current, initiator)


def _holders_remove_many_py(
    current: tuple[str, ...], initiators: Sequence[str]
) -> tuple[str, ...]:
    items = list(decode_holders_raw(current))
    for initiator in initiators:
        if initiator:
            _remove_sorted(items, initiator)
    return tuple(items)


def holders_remove_many(
    current: tuple[str, ...], initiators: Sequence[str]
) -> tuple[str, ...]:
    """从升序占位集合批量幂等移除多名发起者标识。"""
    if _rust is not None:
        return cast(
            tuple[str, ...],
            _rust.interaction_target_holders_remove_many(current, initiators),
        )
    return _holders_remove_many_py(current, initiators)


def _compute_hold_duration_py(
    clock: int, holder_end_times: Sequence[int]
) -> int:
    best = 1
    for end_time in holder_end_times:
        remaining = end_time - clock
        if remaining > best:
            best = remaining
    return best


def compute_hold_duration(clock: int, holder_end_times: Sequence[int]) -> int:
    """根据活跃占位者的预计结束时刻计算被动等待时长，至少为 1 分钟。"""
    if _rust is not None:
        return int(
            _rust.interaction_target_compute_hold_duration(
                clock, holder_end_times
            )
        )
    return _compute_hold_duration_py(clock, holder_end_times)
