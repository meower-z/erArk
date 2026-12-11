"""
工作集解码视图缓存
==================
本模块按 (who, key, decode) 缓存解码后的只读视图。
实时 World 路径优先以 O(1) 表级写计数与名册代际命中缓存，跳过整表物化与结构比对；
跨写或离线 GameState 路径再按不可变原始值共享结构或严格类型相等复用已解码视图。
缓存项持有原始值引用，避免对象存活期内被回收；超过 LIMIT 时按 LRU 淘汰最久未用项。
decode 必须返回不可原地修改的视图对象。
"""

from collections.abc import Callable
from fractions import Fraction
from typing import cast
import weakref

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import _store

LIMIT = 4096
""" 视图缓存最多保留的槽位条目数 """

_SCALAR_TYPES = (int, str, float, bool, Fraction)
""" 可按同类型值相等复用缓存的不可变标量类型 """

type Slot = tuple[str | None, str, Callable[[core.JSON], object]]
""" 视图缓存的槽位键：(角色键或 None, 键名, 解码函数) """

_views: dict[
    Slot,
    tuple[
        weakref.ReferenceType[core.World] | None,
        tuple[int, ...],
        core.JSON,
        object,
    ],
] = {}


def _world_key(
    who: str | None, key: str, game: _store.StateView | None
) -> tuple[core.World, tuple[int, ...]] | None:
    if isinstance(game, core.World):
        world = game
    elif (
        game is None
        and not core.has_read_view()
        and core.world_read_view() is None
    ):
        world = core.world()
    else:
        return None
    if who is None:
        return (world, (world.table_rev(key),))
    if world.has_character(who):
        return (world, (world.roster_epoch, world.table_rev(key)))
    return (world, (world.roster_epoch, world.table_rev(_store.OFFSTAGE)))


def _same_raw(a: object, b: object) -> bool:
    """判断两次读取的不可变原始值是否共享同一结构或类型严格相等"""
    if a is b:
        return True
    if kernel_state.is_persistent_map(a):
        if kernel_state.same_map(a, b):
            return True
        if not kernel_state.is_persistent_map(b) or len(a) != len(b):
            return False
        return all(k in b and _same_raw(v, b[k]) for k, v in a.items())
    if type(a) is not type(b):
        return False
    if type(a) is tuple and type(b) is tuple:
        return len(a) == len(b) and all(
            _same_raw(x, y) for x, y in zip(a, b, strict=True)
        )
    if type(a) in _SCALAR_TYPES:
        return bool(a == b)
    return False


def view[V](
    who: str | None,
    key: str,
    decode: Callable[[core.JSON], V],
    game: _store.StateView | None = None,
) -> V:
    """
    读取并解码一项工作集数据，表修订或原始值未变时复用缓存中的只读视图
    Keyword arguments:
    who -- 角色键，None 表示全局数据
    key -- 工作集键名
    decode -- 把原始 JSON 值解码为不可变视图的函数
    game -- 给出时只读该状态或 World，为 None 时读当前实时 World 或缓冲区
    Return arguments:
    V -- 解码后的只读视图对象
    """
    slot: Slot = (who, key, decode)
    world_key = _world_key(who, key, game)
    hit = _views.pop(slot, None)
    if hit is not None and world_key is not None:
        hit_ref, hit_revs, _, hit_view = hit
        if (
            hit_ref is not None
            and hit_ref() is world_key[0]
            and hit_revs == world_key[1]
        ):
            _views[slot] = hit
            return cast(V, hit_view)
    raw = _store.get(who, key, game)
    world_ref = weakref.ref(world_key[0]) if world_key is not None else None
    revs = world_key[1] if world_key is not None else ()
    if hit is not None and _same_raw(hit[2], raw):
        entry = (world_ref, revs, raw, hit[3])
    else:
        entry = (world_ref, revs, raw, decode(raw))
    _views[slot] = entry
    if len(_views) > LIMIT:
        del _views[next(iter(_views))]
    return cast(V, entry[3])
