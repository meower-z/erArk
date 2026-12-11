"""
基地仓库的全局键 base.stock 与 base.warehouse_modules
======================================================
base.stock 是 {资源id的字符串: 库存}，按记下的先后排列，没有这一项时读空表。
新游戏与新周目由 start 给每种配置资源记下库存。读档时 save_handle.install_save 给存档里缺的配置资源记下 0。
版本 7 之前的存档里的库存与扩展模块数由 adopt_old_save 写进这两个键。
本模块经 domains._store 直接读写实时 World 的族表与标量列。
base.warehouse_modules 是已用的仓储空间扩展模块数，没有这一项时读 0，写入整值替换。
仓库容量不存，capacity 读时取仓储区当前等级的效果值，再给每个已用的扩展模块加 200。
"""

from collections.abc import Mapping
from typing import Any, cast

from Script.Config import game_config
from Script.Core import get_text
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store, facility

KEY = "base.stock"
""" 资源库存在全局数据里的键 """
MODULES = "base.warehouse_modules"
""" 已用的仓储空间扩展模块数在全局数据里的键 """
PICKLED_STOCK = "materials_resouce"
""" 版本 7 之前的存档里，资源库存在罗德岛对象上的属性名 """
PICKLED_MODULES = "used_extra_warehouse_capacity_module"
""" 版本 7 之前的存档里，已用的仓储空间扩展模块数在罗德岛对象上的属性名 """


def fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    base.stock 的一次持久化局部更新；无实际变化时原样返回 old。
    add 给一种资源的库存加 by（表里没有时报 KeyError），set 换掉给出各资源的库存。
    Keyword arguments:
    old -- 当前的库存表
    op -- "add" 或 "set"，别的名字报 ValueError
    operand -- add 时为 {"id": 资源id的字符串, "by": 加的量}，set 时为 {资源id的字符串: 新库存}
    Return arguments:
    JSON -- 新的库存表或原表 old
    """
    table = cast(Mapping[str, int], old)
    if op == "set":
        updates = cast(Mapping[str, int], operand)
        if len(updates) == 1:
            ((rid, val),) = updates.items()
            if (
                rid in table
                and type(table[rid]) is type(val)
                and table[rid] == val
            ):
                return old
            return kernel_state.map_set(
                cast(Mapping[str, core.JSON], table), rid, val
            )
        batch: kernel_state.MapBatch | None = None
        for rid, val in updates.items():
            if (
                rid in table
                and type(table[rid]) is type(val)
                and table[rid] == val
            ):
                continue
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], table)
                )
            batch[rid] = val
        return old if batch is None else batch.finish()
    if op == "add":
        args = cast(Mapping[str, int], operand)
        rid = str(args["id"])
        prev = table[rid]
        by = args["by"]
        if by == 0 and type(by) is int and type(prev) is int:
            return old
        return kernel_state.map_set(
            cast(Mapping[str, core.JSON], table), rid, prev + by
        )
    raise ValueError(f"{KEY} has no op {op}")


def _require_writable() -> core.World:
    w = core.world()
    if w.read_only_depth > 0:
        raise core.ReadOnlyViolationError(
            "World is read-only inside read_only_guard"
        )
    if core.in_settlement() or core.in_pick_draft() or w.journal.mark_depth > 0:
        return w
    raise RuntimeError(
        "GameState data is written outside a step, a pick or a Reset"
    )


schema.declare_family(
    KEY,
    "global",
    schema.Int(0),
    default=kernel_state.EMPTY_DATA,
    sparse=True,
    fold=True,
)
schema.declare_scalar(MODULES, "global", schema.Int(0))


def _stored(game: _store.StateView | None) -> Mapping[str, int]:
    return cast(Mapping[str, int], _store.get(None, KEY, game))


def stock(game: _store.StateView | None = None) -> dict[int, int]:
    """
    库存表。返回的是新建的 dict，按键升序排列，改它不改库存
    Keyword arguments:
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    dict -- 资源id（int）到库存，按资源id升序排列，没有 base.stock 时为空表
    """
    return dict(
        sorted((int(rid), value) for rid, value in _stored(game).items())
    )


def amount(rid: int, game: _store.StateView | None = None) -> int:
    """
    一种资源的库存，表里没有这种资源时报 KeyError
    Keyword arguments:
    rid -- 资源id
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    int -- 库存
    """
    return _stored(game)[str(rid)]


def add(rid: int, by: int) -> None:
    """
    给一种资源的库存加 by 并直接写入实时 World。表里没有这种资源时报 KeyError
    Keyword arguments:
    rid -- 资源id
    by -- 加的量，可以为负
    """
    _require_writable()
    table = _stored(None)
    key = str(rid)
    prev = table[key]
    if by == 0 and type(by) is int and type(prev) is int:
        return
    _store.set_family_entry(None, KEY, key, prev + by)


def set_all(values: Mapping[int, int]) -> None:
    """
    把给出的各资源的库存换成新值并直接写入实时 World。表里没有的资源按给出的先后加在最后
    Keyword arguments:
    values -- 资源id到新库存
    """
    _require_writable()
    old = _store.get(None, KEY)
    operand = {str(rid): value for rid, value in values.items()}
    updated = fold(old, "set", cast(core.JSON, operand))
    if updated is not old:
        _store.put(None, KEY, updated)


def set(rid: int, value: int) -> None:
    """
    把一种资源的库存换成 value 并直接写入实时 World。表里没有这种资源时加在最后
    Keyword arguments:
    rid -- 资源id
    value -- 新库存
    """
    _require_writable()
    table = _stored(None)
    key = str(rid)
    if key in table and type(table[key]) is type(value) and table[key] == value:
        return
    _store.set_family_entry(None, KEY, key, value)


def ensure(rid: int) -> None:
    """
    表里没有这种资源时，把它的库存记为 0 并写入实时 World。表里已有时不写
    Keyword arguments:
    rid -- 资源id
    """
    if str(rid) not in _stored(None):
        set(rid, 0)


def start(initial: Mapping[int, int]) -> None:
    """
    新基地的库存：每种配置资源记为 0，再换上 initial 里的值并写入实时 World。
    表里没有的资源按配置的先后加在最后
    Keyword arguments:
    initial -- 资源id到开局库存
    """
    set_all({rid: 0 for rid in game_config.config_resouce} | dict(initial))


def extra_modules(game: _store.StateView | None = None) -> int:
    """
    已用的仓储空间扩展模块数
    Keyword arguments:
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    int -- 模块数，没有 base.warehouse_modules 时为 0
    """
    return cast(int, _store.get(None, MODULES, game))


def set_extra_modules(value: int) -> None:
    """
    把已用的仓储空间扩展模块数整值换成 value 并写入实时 World
    Keyword arguments:
    value -- 模块数
    """
    _require_writable()
    _store.put(None, MODULES, value)


def capacity(game: _store.StateView | None = None) -> int:
    """
    仓库容量：仓储区当前等级的效果值，再给每个已用的扩展模块加 200
    Keyword arguments:
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    int -- 每种资源的库存上限
    """
    return (
        facility.effect(get_text._("仓储区"), cast(core.GameState | None, game))
        + extra_modules(game) * 200
    )


def adopt_old_save(loaded_dict: dict[str, Any]) -> None:
    """
    读档时调用。罗德岛对象带着 PICKLED_STOCK 时（版本 0 到 6 的存档），按存档里的先后把库存写进当前缓冲区的 base.stock，
    把 PICKLED_MODULES 写进 base.warehouse_modules（对象上没有时写 0），再从对象上删掉这两个属性。
    对象上没有 PICKLED_STOCK 时什么也不写
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    """
    island = vars(loaded_dict["rhodes_island"])
    if PICKLED_STOCK not in island:
        return
    set_all(island.pop(PICKLED_STOCK))
    set_extra_modules(island.pop(PICKLED_MODULES, 0))
