"""
按不可变 GameState 快照与 working 修订号缓存只读视角查询
======================================================
提供底层的 cached_query 缓存原语、缓存重置接口，以及与角色无关的全局级视角查询。
处于事件触发器读追踪视图（TrackedGameState）时自动旁路缓存，保证读槽记录完整。
"""

import os
from collections.abc import Callable
from typing import Any, cast

from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import abilities, activity, roster
from Script.Modules.gameplay_resolution import working

_MISSING = object()
_DEPS_GLOBAL_FALL = (working.ROSTER_REVISION, abilities.TALENT)
_DEPS_GLOBAL_WORK_TODAY = (activity.BEHAVIOR,)

_cached_game: core.GameState | None = None
_clean_cache: dict[tuple[object, ...], Any] = {}
_dirty_buffer: object | None = None
_dirty_cache: dict[tuple[object, ...], Any] = {}


def clear_cache() -> None:
    """清空只读视角快照缓存（用于测试隔离或显式重置）。"""
    global _cached_game, _dirty_buffer
    _cached_game = None
    _dirty_buffer = None
    _clean_cache.clear()
    _dirty_cache.clear()


def cached_query[T](
    deps: tuple[str, ...],
    query_key: tuple[object, ...],
    compute: Callable[[], T],
) -> T:
    """
    按不可变 GameState 与依赖键修订号缓存纯查询；触发器追踪视图下直接求值。
    Keyword arguments:
    deps -- 依赖的 working 键名元组
    query_key -- 作用域查询键
    compute -- 缓存未命中时的计算函数
    Return arguments:
    T -- 只读查询结果
    """
    global _cached_game, _dirty_buffer
    buffer, game, revs = working.revision(*deps)
    if type(game) is not core.GameState:
        return compute()
    if game is not _cached_game:
        _cached_game = game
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


def room_of(character_id: int) -> str:
    """返回角色当前所在房间的路径键字符串。"""
    return os.sep.join(activity.position_tuple(character_id))


def global_lover_and_pet_witnesses() -> tuple[tuple[int, ...], tuple[int, ...]]:
    """汇总全在编干员中 3~4 级恋人系与宠物系干员见证者（各项最多 2 人）。"""

    def compute() -> tuple[tuple[int, ...], tuple[int, ...]]:
        lovers: list[int] = []
        pets: list[int] = []
        for cid in roster.active_sorted():
            if cid == 0:
                continue
            talent = abilities.talent(cid)
            if not (talent[203] or talent[204] or talent[213] or talent[214]):
                continue
            if len(lovers) < 2 and (
                talent[201] or talent[202] or talent[203] or talent[204]
            ):
                lovers.append(cid)
            if len(pets) < 2 and (
                talent[211] or talent[212] or talent[213] or talent[214]
            ):
                pets.append(cid)
            if len(lovers) == 2 and len(pets) == 2:
                break
        return (tuple(lovers), tuple(pets))

    return cached_query(_DEPS_GLOBAL_FALL, ("global_lover_pet",), compute)


def global_work_today_0() -> bool:
    """缓存玩家（角色 0）今日是否为工作日的全局查询结果。"""
    return cached_query(
        _DEPS_GLOBAL_WORK_TODAY,
        ("global_work_today_0",),
        lambda: bool(game_time.judge_work_today(0)),
    )
