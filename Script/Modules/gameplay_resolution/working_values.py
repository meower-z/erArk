"""
工作集存值的冻结与结构相等比较
==============================
将可写入 GameState 的 JSON 值冻结为不可变视图，并提供区分键顺序与标量类型的结构相等比较。
"""

from collections.abc import Mapping
from fractions import Fraction
from types import MappingProxyType

from Script.Kernel import core

_ATOMS = frozenset((int, bool, float, str, Fraction, type(None)))
""" same 里不用再往下比的值的类型 """


def frozen(value: core.JSON) -> core.JSON:
    """
    将 JSON 值冻结为不可变表示，平坦原子映射直接浅拷贝并包装为只读视图
    Keyword arguments:
    value -- 待冻结的 JSON 值
    Return arguments:
    core.JSON -- 冻结后的不可变 JSON 值
    """
    if type(value) in _ATOMS or type(value) is MappingProxyType:
        return value
    if isinstance(value, Mapping):
        if set(map(type, value.values())) <= _ATOMS:
            return MappingProxyType(dict(value))
        return MappingProxyType({k: frozen(v) for k, v in value.items()})
    if isinstance(value, tuple | list):
        return tuple(v if type(v) in _ATOMS else frozen(v) for v in value)
    raise TypeError(f"{value!r} is not JSON")


def same(a: object, b: object) -> bool:
    """
    两个 JSON 值是否相同。映射要键、键的顺序与各项都相同。元组与列表要长度与各项都相同，元组和列表之间不区分。
    其余值要类型与值都相同
    Keyword arguments:
    a -- 值
    b -- 值
    Return arguments:
    bool -- 相同时为 True
    """
    if a is b:
        return True
    if type(a) is type(b) and type(a) in _ATOMS:
        return a == b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return list(a) == list(b) and all(same(a[k], b[k]) for k in a)
    if isinstance(a, tuple | list) and isinstance(b, tuple | list):
        return len(a) == len(b) and all(map(same, a, b))
    return type(a) is type(b) and a == b
