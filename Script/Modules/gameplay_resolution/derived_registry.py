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
""" 当前会话已载入插件的运行态派生索引键到重建回调的有序映射 """
_by_module: dict[str, dict[str, DerivedRebuilder | None]] = {}
""" 按归属模块分组的已登记派生索引键到重建回调的映射 """
_owners: dict[str, str] = {}
""" 已登记派生索引键到归属模块名的映射 """
_plugins: tuple[str, ...] = ()


def _rebuild_active(plugins: tuple[str, ...]) -> None:
    global _plugins
    _plugins = plugins
    _derived.clear()
    for mod in plugins:
        bucket = _by_module.get(mod)
        if bucket is not None:
            _derived.update(bucket)


core.on_activate(_rebuild_active)


def register_derived(
    key: str,
    rebuild: DerivedRebuilder | None = None,
    *,
    owner: str | None = None,
) -> None:
    """
    登记运行态派生索引键：存档编码时因位于运行态派生索引天然不落盘，
    读档解码时剥离旧档 data 残留值并在提供 rebuild 时按加载顺序在 World 上就地重建。
    同名键重复登记会覆盖先前的归属与回调，仅当归属模块已载入时进入当前会话活跃表
    Keyword arguments:
    key -- 不落盘的派生索引键名
    rebuild -- 就地修改 World 的重建回调，为 None 时仅在读档时剥离旧 data 残留
    owner -- 可选归属模块名，缺省取 rebuild.__module__，rebuild 为 None 时必须显式传入
    """
    if owner is None:
        if rebuild is None:
            raise ValueError("owner is required when rebuild is None")
        mod = rebuild.__module__
    else:
        mod = owner
    prev = _owners.get(key)
    if prev is not None and prev != mod:
        _by_module[prev].pop(key, None)
    _owners[key] = mod
    _by_module.setdefault(mod, {})[key] = rebuild
    if mod in _plugins or (prev is not None and prev in _plugins):
        _rebuild_active(_plugins)


def derived_keys() -> frozenset[str]:
    """返回当前会话已载入插件对应的运行态派生索引键名集合"""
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
