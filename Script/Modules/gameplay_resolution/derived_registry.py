"""
通用运行态派生状态登记表
========================
维护不落盘的派生全局键到确定性重建回调的映射，供领域插件在不导入 save_load 或界面模块的前提下
登记派生键，由存档编解码与 Reset 步骤共同读取与重建。
"""

from collections.abc import Callable

from Script.Kernel import core

type DerivedRebuilder = Callable[[core.GameState], core.GameState]
""" 读档解码或 Reset 对齐后重建派生全局键的函数类型别名 """

_derived: dict[str, DerivedRebuilder | None] = {}
""" 仅在运行态保留的派生全局键到重建回调的有序映射 """


def register_derived(key: str, rebuild: DerivedRebuilder | None = None) -> None:
    """
    登记运行态派生全局键：存档编码时跳过该键，读档解码时剥离磁盘残留值，
    并在提供 rebuild 时按登记顺序调用以重建派生状态。同名键重复登记会覆盖先前的回调
    Keyword arguments:
    key -- 不落盘的派生全局键名
    rebuild -- 重建回调，为 None 时仅剥离不重建
    """
    _derived[key] = rebuild


def derived_keys() -> frozenset[str]:
    """返回当前已登记的全部运行态派生全局键名集合"""
    return frozenset(_derived)


def rebuild_derived(game: core.GameState) -> core.GameState:
    """按登记顺序依次执行已登记的非空派生重建回调并返回更新后的 GameState"""
    for rebuild in _derived.values():
        if rebuild is not None:
            game = rebuild(game)
    return game
