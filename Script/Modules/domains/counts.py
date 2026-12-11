"""
角色的数值表：{id的字符串: 数值} 形状的角色键共用的只读视图与操作
============================================================
body.status（status）、inventory.items（inventory）与 body.manage（body_manage）的值都是这个形状。
body.status 与 inventory.items 经 record 直接读写实时 World，body.manage 的写入整值替换这个键。
读出的 Table 是只读的 Mapping，键为 int。
"""

from collections.abc import Iterator, Mapping
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import _store


class Table[V: int](Mapping[int, V]):
    """存下的 {id的字符串: 数值} 的只读视图，键为 int"""

    __slots__ = ("_raw",)

    def __init__(self, raw: Mapping[str, V]) -> None:
        """
        Keyword arguments:
        raw -- 存下的表，{id的字符串: 数值}
        """
        self._raw = raw

    def __getitem__(self, key: int) -> V:
        """id 为 key 的值，没有时报 KeyError"""
        return self._raw[str(key)]

    def __iter__(self) -> Iterator[int]:
        """按存下的顺序给出 int 的 id"""
        return (int(key) for key in self._raw)

    def __len__(self) -> int:
        """项数"""
        return len(self._raw)

    def __contains__(self, key: object) -> bool:
        """表里有 id 为 key 的项时为 True"""
        return str(key) in self._raw


def add_operand[V: int](
    key: int, by: V, max: V | None, min: V | None
) -> dict[str, core.JSON]:
    """
    add 操作的操作数
    Keyword arguments:
    key -- 要加的那一项的 id
    by -- 加的量
    max -- 上限，None 时不夹
    min -- 下限，None 时不夹
    Return arguments:
    dict -- 操作数，为 None 的上下限不放进去
    """
    operand: dict[str, core.JSON] = {"id": str(key), "by": by}
    if max is not None:
        operand["max"] = max
    if min is not None:
        operand["min"] = min
    return operand


def stored(table: Mapping[int, int]) -> core.StateData:
    """
    把键为 int 的表换成持久化映射形状；若传入 Table 底层已是 Map 则 O(1) 复用
    Keyword arguments:
    table -- id 到数值
    Return arguments:
    core.StateData -- id的字符串到数值的已校验持久化映射
    """
    if isinstance(table, Table) and kernel_state.is_persistent_map(table._raw):
        return kernel_state.frozen_data(
            cast(Mapping[str, core.JSON], table._raw)
        )
    if not table:
        return kernel_state.EMPTY_DATA
    batch = kernel_state.MapBatch()
    for key, value in table.items():
        batch[str(key)] = value
    return batch.finish()


def record(who: str, key: str, op: str, operand: core.JSON) -> None:
    """
    直接对实时 World 的数值表执行一次局部更新；无实际变化时短路跳过
    Keyword arguments:
    who -- 角色键
    key -- 表的键名
    op -- 操作名："add"、"set"、"drop" 或 "replace"，别的名字报 ValueError
    operand -- 各操作对应的参数
    """
    _store.writable_world()
    if op == "add":
        args = cast(Mapping[str, Any], operand)
        subkey = str(args["id"])
        table = cast(Mapping[str, int], _store.get(who, key))
        value = table[subkey] + args["by"]
        if "max" in args:
            value = min(args["max"], value)
        if "min" in args:
            value = max(args["min"], value)
        _store.set_family_entry(who, key, subkey, value)
        return
    if op == "set":
        for subkey, val in cast(Mapping[str, int], operand).items():
            _store.set_family_entry(who, key, subkey, val)
        return
    if op == "drop":
        for subkey in cast(tuple[str, ...], operand):
            _store.delete_family_entry(who, key, subkey)
        return
    if op == "replace":
        _store.put(who, key, operand)
        return
    raise ValueError(f"no table op {op}")


def taken(loaded_dict: dict[str, Any], name: str) -> Iterator[tuple[int, Any]]:
    """
    读档时用。从存档里每个带着属性 name 的角色对象上删掉这个属性，按角色逐个交回删掉的值
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    name -- 属性名
    Return arguments:
    Iterator -- (角色id, 属性值)，角色id取 character_data 的键
    """
    for cid, character in loaded_dict["character_data"].items():
        attrs = vars(character)
        if name in attrs:
            yield cid, attrs.pop(name)
