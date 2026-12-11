"""
通用运行态派生索引登记表
========================
维护存放在 World 运行态派生索引中的不落盘键到确定性重建回调的映射，
供领域插件在不导入 save_load 或界面模块的前提下登记索引键，
由存档解码（顺带剥离旧存档 data 里的同名残留）与 Reset 步骤按登记顺序直接就地重建。
"""

from collections.abc import Callable
from typing import Any, cast, overload

from Script.Kernel import core, schema

type WorldDerivedRebuilder = Callable[[core.World], None]
""" 读档解码或 Reset 对齐后在 World 上就地重建派生索引的回调类型 """
type LegacyDerivedRebuilder = Callable[[core.GameState], core.GameState]
""" 兼容旧测试的不可变 GameState 派生重建回调类型 """
type DerivedRebuilder = WorldDerivedRebuilder | LegacyDerivedRebuilder
""" 派生索引重建回调类型（优先 World -> None，兼容旧测试 GameState -> GameState） """

_derived: dict[str, DerivedRebuilder | None] = {}
""" 仅在运行态保留的派生索引键到重建回调的有序映射 """


def _is_legacy_rebuilder(fn: DerivedRebuilder) -> bool:
    anns = getattr(fn, "__annotations__", None)
    if not isinstance(anns, dict):
        return False
    for val in anns.values():
        if val is core.GameState or (
            isinstance(val, str) and "GameState" in val
        ):
            return True
    return False


def register_derived(key: str, rebuild: DerivedRebuilder | None = None) -> None:
    """
    登记运行态派生索引键：存档编码时因位于运行态派生索引天然不落盘，
    读档解码时剥离旧档 data 残留值并在提供 rebuild 时按登记顺序重建。同名键重复登记会覆盖先前的回调
    Keyword arguments:
    key -- 不落盘的派生索引键名
    rebuild -- 重建回调，为 None 时仅在读档时剥离旧 data 残留
    """
    _derived[key] = rebuild


def derived_keys() -> frozenset[str]:
    """返回当前已登记的全部运行态派生索引键名集合"""
    return frozenset(_derived)


def rebuild_world(world: core.World) -> None:
    """按登记顺序直接在 World 上就地执行全部非空派生重建回调"""
    for rebuild in _derived.values():
        if rebuild is None:
            continue
        if not _is_legacy_rebuilder(rebuild):
            cast(WorldDerivedRebuilder, rebuild)(world)
            continue
        base_snap = world.to_game_state()
        snap = (
            core.GameState(
                base_snap.clock,
                base_snap.characters,
                base_snap.data,
                world._index,
            )
            if world._index_written or world._index
            else base_snap
        )
        updated = cast(LegacyDerivedRebuilder, rebuild)(snap)
        for key, val in updated.index.items():
            world.set_index(key, val)


@overload
def rebuild_derived(target: core.World) -> core.World: ...


@overload
def rebuild_derived(target: core.GameState) -> core.GameState: ...


def rebuild_derived(
    target: core.World | core.GameState,
) -> core.World | core.GameState:
    """按登记顺序依次执行已登记的非空派生重建回调，直接支持 World 与冷快照 GameState"""
    if isinstance(target, core.World):
        rebuild_world(target)
        return target
    game = target
    world_buf: core.World | None = None
    for rebuild in _derived.values():
        if rebuild is None:
            continue
        if _is_legacy_rebuilder(rebuild):
            if world_buf is not None:
                game = core.GameState(
                    game.clock, game.characters, game.data, world_buf._index
                )
                world_buf = None
            game = cast(LegacyDerivedRebuilder, rebuild)(game)
        else:
            if world_buf is None:
                world_buf = core.World.from_game_state(
                    game, schema.default_schema()
                )
            cast(WorldDerivedRebuilder, rebuild)(world_buf)
    if world_buf is not None:
        return core.GameState(
            game.clock, game.characters, game.data, world_buf._index
        )
    return cast(Any, game)
