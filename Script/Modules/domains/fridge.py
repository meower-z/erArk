"""
冰箱的全局键 base.fridge
========================
值是 {种类: {角色id的字符串: 存量（ml）}}，种类见 KINDS。没有这个键或某个种类时，那个种类读空表。
本模块经 domains._store 直接读写列式 World 结构体字段；给表里已有的角色加 0、删不存在的角色或换成内容相同的表时短路跳过。
"""

from collections.abc import Collection, Mapping
from typing import Any, cast

from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store

KEY = "base.fridge"
""" 冰箱在全局数据里的键 """
MILK = "milk"
""" 母乳的种类名 """
URINE = "urine"
""" 尿液的种类名 """
KINDS = (MILK, URINE)
""" 全部种类 """
PICKLED = {"milk_in_fridge": MILK, "urine_in_fridge": URINE}
""" 版本 13 之前的存档里，罗德岛对象上的属性名到种类名 """

type Table = Mapping[str, int]
""" 一个种类存下的表：角色id的字符串到存量（ml） """


_DEFAULT_MAP = kernel_state.frozen_data(
    {MILK: kernel_state.EMPTY_DATA, URINE: kernel_state.EMPTY_DATA}
)
""" 冰箱全局键的持久化默认值 """

schema.declare_struct(
    KEY,
    "global",
    {
        MILK: schema.Bag(kernel_state.EMPTY_DATA),
        URINE: schema.Bag(kernel_state.EMPTY_DATA),
    },
    default=_DEFAULT_MAP,
    sparse=False,
    fold=True,
)


def _table(kind: str, game: _store.StateView | None) -> Table:
    if kind in KINDS:
        raw = _store.get_field(None, KEY, kind, kernel_state.EMPTY_DATA, game)
        return (
            cast(Table, raw)
            if isinstance(raw, Mapping)
            else cast(Table, kernel_state.EMPTY_DATA)
        )
    kinds = cast(Mapping[str, Table], _store.get(None, KEY, game))
    return kinds.get(kind, cast(Table, kernel_state.EMPTY_DATA))


def table(kind: str, game: _store.StateView | None = None) -> dict[int, int]:
    """
    一个种类的表，按角色id升序排列
    Keyword arguments:
    kind -- 种类
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    dict -- 角色id到存量，按角色id升序排列。改它不改冰箱
    """
    return dict(
        sorted((int(cid), amount) for cid, amount in _table(kind, game).items())
    )


def add(kind: str, character_id: int, by: int) -> None:
    """
    给一个种类里一名角色的存量加 by 并直接写入实时 World。表里已有这名角色且 by 为 0 时跳过
    Keyword arguments:
    kind -- 种类
    character_id -- 角色id
    by -- 加的量
    """
    inner = _table(kind, None)
    cid_str = str(character_id)
    new_inner = kernel_state.map_set(
        cast(Mapping[str, core.JSON], inner),
        cid_str,
        inner.get(cid_str, 0) + by,
    )
    _store.set_field(None, KEY, kind, new_inner)


def _set(kind: str, new: Mapping[int, int]) -> None:
    stored: core.JSON = (
        kernel_state.EMPTY_DATA
        if not new
        else kernel_state.frozen_data(
            {str(cid): amount for cid, amount in new.items()}
        )
    )
    _store.set_field(None, KEY, kind, stored)


def take(kind: str, character_id: int) -> int:
    """
    从一个种类的表里拿走一名角色的全部存量，这名角色离开表并直接更新实时 World。
    表里没有这名角色时报 KeyError
    Keyword arguments:
    kind -- 种类
    character_id -- 角色id
    Return arguments:
    int -- 拿走的存量
    """
    old = _table(kind, None)
    key = str(character_id)
    if key not in old:
        raise KeyError(character_id)
    amount = old[key]
    _store.set_field(
        None,
        KEY,
        kind,
        kernel_state.map_delete(cast(Mapping[str, core.JSON], old), key),
    )
    return amount


def clear(kind: str) -> None:
    """
    清空一个种类的表。表已经是空的时跳过
    Keyword arguments:
    kind -- 种类
    """
    _store.set_field(None, KEY, kind, kernel_state.EMPTY_DATA)


def remap(old_to_new: Mapping[int, int]) -> None:
    """
    角色换id时，把各种类的表里的旧id换成新id
    Keyword arguments:
    old_to_new -- 旧id到新id，这里没有的id不变
    """
    for kind in KINDS:
        new: dict[int, int] = {}
        for cid, amount in table(kind).items():
            new[old_to_new.get(cid, cid)] = amount
        _set(kind, new)


def drop(ids: Collection[int]) -> int:
    """
    从各种类的表里删掉给出的角色
    Keyword arguments:
    ids -- 角色id
    Return arguments:
    int -- 删掉的条数，各种类分开计
    """
    count = 0
    keys = tuple(str(cid) for cid in sorted(set(ids)))
    for kind in KINDS:
        old = _table(kind, None)
        batch: kernel_state.MapBatch | None = None
        for key in keys:
            if key in old:
                if batch is None:
                    batch = kernel_state.MapBatch(
                        cast(Mapping[str, core.JSON], old)
                    )
                batch.pop(key, None)
                count += 1
        if batch is not None:
            _store.set_field(None, KEY, kind, batch.finish())
    return count


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从罗德岛对象上删掉 PICKLED 里的属性，把不空的表按存档里的先后写进当前缓冲区
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 计入跨版本更新的条数：版本 13 之前的存档里缺一个属性记 1，属性不是 dict 时记 1，那个种类读空表
    """
    attrs = vars(loaded_dict["rhodes_island"])
    count = 0
    for old, kind in PICKLED.items():
        if old not in attrs:
            count += 1 if version < 13 else 0
            continue
        stored = attrs.pop(old)
        if type(stored) is not dict:
            count += 1
        elif stored:
            _set(kind, stored)
    return count
