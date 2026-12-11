"""
列式世界只读视角缓存原语
========================
按当前 World（含 epoch、名册代际、时钟与表级单调写计数）缓存纯只读查询结果；
离线覆盖缓冲（working.based_on / open_pick）下按缓冲区与依赖键修订号缓存。
在事件触发器读追踪视图（TrackedGameState / ReadOnlyWorldView）下自动旁路缓存，保证读槽记录完整。
"""

from collections.abc import Callable
from typing import Any, cast

from Script.Kernel import core
from plugins import working_buffer as working

_cached_scope: object = None
_cache: dict[tuple[object, ...], tuple[tuple[int, ...], Any]] = {}


def clear_cache() -> None:
    """清空只读视角快照缓存（用于测试隔离或显式重置）。"""
    global _cached_scope
    _cached_scope = None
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
    global _cached_scope
    if working.is_live_path():
        world = core.world()
        scope: object = (
            world,
            world.epoch,
            world.roster_epoch,
            world.clock,
        )
        revs = world.table_revisions(deps)
    else:
        if core.has_read_view() or core.world_read_view() is not None:
            return compute()
        buffer, game, revs = working.revision(*deps, working.ROSTER_REVISION)
        if isinstance(game, core.World):
            scope = (
                buffer,
                game,
                game.epoch,
                game.roster_epoch,
                game.clock,
            )
            revs = (*revs, *game.table_revisions(deps))
        elif type(game) is core.GameState:
            scope = (buffer, game)
        else:
            return compute()
    if scope != _cached_scope:
        _cached_scope = scope
        _cache.clear()
    hit = _cache.get(query_key)
    if hit is not None and hit[0] == revs:
        return cast(T, hit[1])
    value = compute()
    _cache[query_key] = (revs, value)
    return value
