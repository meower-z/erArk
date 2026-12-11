"""
通用运行态派生索引登记表
========================
维护存放在 World 运行态派生索引中的不落盘键到确定性重建回调的映射，
供领域插件在不导入 save_load 或界面模块的前提下登记索引键，
由存档解码（顺带剥离旧存档 data 里的同名残留）与 Reset 步骤按登记顺序直接就地重建。
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast, overload

from Script.Kernel import core, schema

type WorldDerivedRebuilder = Callable[[core.World], None]
""" 读档解码或 Reset 对齐后在 World 上就地重建派生索引的回调类型 """
type LegacyDerivedRebuilder = Callable[[core.GameState], core.GameState]
""" 兼容旧测试的不可变 GameState 派生重建回调类型 """
type DerivedRebuilder = WorldDerivedRebuilder | LegacyDerivedRebuilder
""" 派生索引重建回调类型（显式区分 World -> None 与兼容旧测试 GameState -> GameState） """


@dataclass(frozen=True, slots=True)
class _WorldEntry:
    fn: WorldDerivedRebuilder


_derived: dict[str, _WorldEntry | LegacyDerivedRebuilder | None] = {}
""" 仅在运行态保留的派生索引键到重建回调的有序映射 """


def register_derived(
    key: str,
    rebuild: DerivedRebuilder | None = None,
    *,
    world: bool = False,
) -> None:
    """
    登记运行态派生索引键：存档编码时因位于运行态派生索引天然不落盘，
    读档解码时剥离旧档 data 残留值并在提供 rebuild 时按登记顺序重建。同名键重复登记会覆盖先前的回调
    Keyword arguments:
    key -- 不落盘的派生索引键名
    rebuild -- 重建回调，为 None 时仅在读档时剥离旧 data 残留
    world -- 为 True 时将 rebuild 作为就地修改 World 的回调登记，否则按 GameState -> GameState 登记
    """
    if rebuild is None:
        _derived[key] = None
    elif world:
        _derived[key] = _WorldEntry(cast(WorldDerivedRebuilder, rebuild))
    else:
        _derived[key] = cast(LegacyDerivedRebuilder, rebuild)


def derived_keys() -> frozenset[str]:
    """返回当前已登记的全部运行态派生索引键名集合"""
    return frozenset(_derived)


def rebuild_world(world: core.World) -> None:
    """按登记顺序直接在 World 上就地执行全部非空派生重建回调"""
    for entry in _derived.values():
        if entry is None:
            continue
        if isinstance(entry, _WorldEntry):
            entry.fn(world)
            continue
        updated = entry(world.snapshot_with_index())
        for key in world.index_keys():
            if key not in updated.index:
                world.delete_index(key)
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
    for entry in _derived.values():
        if entry is None:
            continue
        if isinstance(entry, _WorldEntry):
            if world_buf is None:
                world_buf = core.World.from_game_state(
                    game, schema.default_schema()
                )
            entry.fn(world_buf)
        else:
            if world_buf is not None:
                game = world_buf.snapshot_with_index()
                world_buf = None
            game = entry(game)
    if world_buf is not None:
        return world_buf.snapshot_with_index()
    return cast(Any, game)
