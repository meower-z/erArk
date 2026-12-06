"""
通用运行态派生索引登记表
========================
维护存放在 GameState.index 中的不落盘派生索引键到确定性重建回调的映射，
供领域插件在不导入 save_load 或界面模块的前提下登记索引键，
由存档解码（顺带剥离旧存档 data 里的同名残留）与 Reset 步骤按登记顺序统一重建。
"""

from collections.abc import Callable

from Script.Kernel import core

type DerivedRebuilder = Callable[[core.GameState], core.GameState]
""" 读档解码或 Reset 对齐后重建 GameState.index 派生索引的函数类型别名 """

_derived: dict[str, DerivedRebuilder | None] = {}
""" 仅在运行态 GameState.index 中保留的派生索引键到重建回调的有序映射 """


def register_derived(key: str, rebuild: DerivedRebuilder | None = None) -> None:
    """
    登记运行态派生索引键：存档编码时因位于 GameState.index 天然不落盘，
    读档解码时剥离旧档 data 残留值并在提供 rebuild 时按登记顺序重建。同名键重复登记会覆盖先前的回调
    Keyword arguments:
    key -- 不落盘的派生索引键名
    rebuild -- 重建回调，为 None 时仅在读档时剥离旧 data 残留
    """
    _derived[key] = rebuild


def derived_keys() -> frozenset[str]:
    """返回当前已登记的全部运行态派生索引键名集合"""
    return frozenset(_derived)


def rebuild_derived(game: core.GameState) -> core.GameState:
    """按登记顺序依次执行已登记的非空派生重建回调并返回更新后的 GameState"""
    for rebuild in _derived.values():
        if rebuild is not None:
            game = rebuild(game)
    return game
