"""
不可变 GameState 快照只读视角缓存原语
====================================
按当前不可变 GameState 对象与 working 依赖键修订号缓存纯只读查询结果。
在事件触发器读追踪视图（TrackedGameState）下自动旁路缓存，保证读槽记录完整。
"""

from collections.abc import Callable
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from plugins import working_buffer as working

_MISSING = object()
_cached_sig: tuple[int, int, int, int] | None = None
_clean_cache: dict[tuple[object, ...], Any] = {}
_dirty_buffer: object | None = None
_dirty_cache: dict[tuple[object, ...], Any] = {}


def clear_cache() -> None:
    """清空只读视角快照缓存（用于测试隔离或显式重置）。"""
    global _cached_sig, _dirty_buffer
    _cached_sig = None
    _dirty_buffer = None
    _clean_cache.clear()
    _dirty_cache.clear()


def cached_query[T](
    deps: tuple[str, ...],
    query_key: tuple[object, ...],
    compute: Callable[[], T],
) -> T:
    """
    按不可变 GameState 标识与依赖键修订号缓存纯查询；触发器追踪视图下直接求值。
    Keyword arguments:
    deps -- 依赖的 working 键名元组
    query_key -- 作用域查询键
    compute -- 缓存未命中时的计算函数
    Return arguments:
    T -- 只读查询结果
    """
    global _cached_sig, _dirty_buffer
    buffer, game, revs = working.revision(*deps)
    if type(game) is not core.GameState or game is not core.read_state():
        return compute()
    sig = (
        core.state_epoch(),
        game.clock,
        kernel_state.map_identity(game.characters),
        kernel_state.map_identity(game.data),
    )
    if sig != _cached_sig:
        _cached_sig = sig
        _clean_cache.clear()
        _dirty_buffer = None
        _dirty_cache.clear()
    if not any(revs):
        hit = _clean_cache.get(query_key, _MISSING)
        if hit is not _MISSING:
            return cast(T, hit)
        value = compute()
        _clean_cache[query_key] = value
        return value
    if buffer is not _dirty_buffer:
        _dirty_buffer = buffer
        _dirty_cache.clear()
    dirty_key = (query_key, revs)
    hit = _dirty_cache.get(dirty_key, _MISSING)
    if hit is not _MISSING:
        return cast(T, hit)
    value = compute()
    _dirty_cache[dirty_key] = value
    return value
