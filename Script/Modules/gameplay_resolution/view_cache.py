"""
列式世界只读视角缓存原语
========================
按当前 World（含 epoch、名册代际、时钟与表级单调写计数）缓存纯只读查询结果。
在事件触发器读追踪视图（TrackedGameState / ReadOnlyWorldView）下自动旁路缓存，保证读槽记录完整。
"""

from collections.abc import Callable
from typing import Any, cast
import weakref

from Script.Kernel import core
from Script.Modules.domains import _store

_cached_world: weakref.ReferenceType[core.World] | None = None
_cached_meta: tuple[int, ...] = ()
_cache: dict[tuple[object, ...], tuple[tuple[int, ...], Any]] = {}


def clear_cache() -> None:
    """清空只读视角快照缓存（用于测试隔离或显式重置）。"""
    global _cached_world, _cached_meta
    _cached_world = None
    _cached_meta = ()
    _cache.clear()


def cached_query[T](
    deps: tuple[str, ...],
    query_key: tuple[object, ...],
    compute: Callable[[], T],
) -> T:
    """
    按当前 World 与依赖表写计数缓存纯查询；触发器读追踪视图下直接求值。
    Keyword arguments:
    deps -- 依赖的表名元组
    query_key -- 作用域查询键
    compute -- 缓存未命中时的计算函数
    Return arguments:
    T -- 只读查询结果
    """
    global _cached_world, _cached_meta
    if core.has_read_view() or core.world_read_view() is not None:
        return compute()
    world = core.world()
    meta = (world.epoch, world.roster_epoch, world.clock)
    revs = (
        *world.table_revisions(deps),
        world.table_rev(_store.OFFSTAGE),
    )
    same_scope = (
        _cached_world is not None
        and _cached_world() is world
        and _cached_meta == meta
    )
    if not same_scope:
        _cached_world = weakref.ref(world)
        _cached_meta = meta
        _cache.clear()
    hit = _cache.get(query_key)
    if hit is not None and hit[0] == revs:
        return cast(T, hit[1])
    value = compute()
    _cache[query_key] = (revs, value)
    return value
