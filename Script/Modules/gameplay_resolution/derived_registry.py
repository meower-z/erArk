"""
通用运行态派生索引登记表
========================
维护存放在 World 运行态派生索引中的不落盘键到确定性重建回调的映射，
供领域插件在不导入 save_load 或界面模块的前提下登记索引键，
由存档解码（顺带剥离旧存档 data 里的同名残留）与 Reset 步骤按登记顺序直接就地重建。
"""

from collections.abc import Callable

from Script.Kernel import core

type DerivedRebuilder = Callable[[core.World], None]
""" 读档解码或 Reset 对齐后在 World 上就地重建派生索引的回调类型 """

_derived: dict[str, DerivedRebuilder | None] = {}
""" 仅在运行态保留的派生索引键到重建回调的有序映射 """


def register_derived(
    key: str,
    rebuild: DerivedRebuilder | None = None,
) -> None:
    """
    登记运行态派生索引键：存档编码时因位于运行态派生索引天然不落盘，
    读档解码时剥离旧档 data 残留值并在提供 rebuild 时按登记顺序在 World 上就地重建。
    同名键重复登记会覆盖先前的回调
    Keyword arguments:
    key -- 不落盘的派生索引键名
    rebuild -- 就地修改 World 的重建回调，为 None 时仅在读档时剥离旧 data 残留
    """
    _derived[key] = rebuild


def derived_keys() -> frozenset[str]:
    """返回当前已登记的全部运行态派生索引键名集合"""
    return frozenset(_derived)


def rebuild_world(world: core.World) -> None:
    """按登记顺序直接在 World 上就地执行全部非空派生重建回调"""
    for fn in _derived.values():
        if fn is not None:
            fn(world)


def rebuild_derived(world: core.World) -> core.World:
    """按登记顺序直接在 World 上就地执行全部非空派生重建回调并返回该 World"""
    rebuild_world(world)
    return world
