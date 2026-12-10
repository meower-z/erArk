"""
内核列式世界编码原语、枚举驻留表与布局元数据
============================================
提供零领域知识的列值编码/解码（int64 标量、SmallRat 有理数内联与溢出、枚举驻留）、
BufferLayout、作用域日志标签与冷区值到 GameState JSON 的无损还原。
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from Script.Kernel.effects import Notice
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_CHAR_COL_PRESENT,
    LANE_CHAR_STRUCT_PRESENT,
    LANE_GLOBAL_CELL,
    LANE_GLOBAL_COL_PRESENT,
    LANE_GLOBAL_STRUCT_PRESENT,
    MISSING,
    OBJ_CHAR_BAG,
    OBJ_CHAR_EXTRA,
    OBJ_CHAR_FAMILY,
    OBJ_CHAR_SPILL,
    OBJ_CHAR_STRUCT_EXTRA,
    OBJ_CHAR_STRUCT_RAW,
    OBJ_GLOBAL_BAG,
    OBJ_GLOBAL_EXTRA,
    OBJ_GLOBAL_FAMILY,
    OBJ_GLOBAL_SPILL,
    OBJ_GLOBAL_STRUCT_EXTRA,
    OBJ_GLOBAL_STRUCT_RAW,
    SCOPE_CHARACTER,
    SCOPE_GLOBAL,
    MissingType,
)
from Script.Kernel.schema import ColumnKind
from Script.Kernel.state import (
    EMPTY_DATA,
    JSON,
    Action,
    _frozen_key,
    frozen_data,
)
from Script.Kernel.world_views import ColdValue, freeze_cold

I64_MIN = -(1 << 63)
""" 有符号 64 位整数下界 """
I64_MAX = (1 << 63) - 1
""" 有符号 64 位整数上界 """
_SCALAR_ATOMS: frozenset[type[object]] = frozenset(
    (type(None), bool, int, float, Fraction, str)
)

type AnyNotice = Notice[*tuple[Any, ...]]


class EnumInterner:
    """确定性每世界枚举符号驻留表，严格区分 int 与 str 标量类型"""

    __slots__ = ("_int_to_code", "_str_to_code", "_values")

    def __init__(self) -> None:
        """初始化空符号驻留表（编码从 1 起分配，0 保留给未设置/溢出）"""
        self._int_to_code: dict[int, int] = {}
        self._str_to_code: dict[str, int] = {}
        self._values: list[int | str] = []

    def intern(self, value: int | str) -> int:
        """将精确 int 或 str 驻留为确定性正整数编码"""
        kind = type(value)
        if kind is str:
            assert isinstance(value, str)
            code = self._str_to_code.get(value)
            if code is not None:
                return code
            self._values.append(value)
            code = len(self._values)
            self._str_to_code[value] = code
            return code
        if kind is int:
            assert isinstance(value, int)
            code = self._int_to_code.get(value)
            if code is not None:
                return code
            self._values.append(value)
            code = len(self._values)
            self._int_to_code[value] = code
            return code
        raise TypeError(
            f"EnumInterner requires exact int or str, got {value!r}"
        )

    def decode(self, code: int) -> int | str:
        """按驻留正整数编码还原精确原始 int 或 str"""
        if code <= 0 or code > len(self._values):
            raise KeyError(f"invalid enum code {code}")
        return self._values[code - 1]

    def seed(self, values: Iterable[int | str]) -> None:
        """按确定性顺序预驻留一组静态枚举符号"""
        for item in values:
            self.intern(item)

    def __len__(self) -> int:
        return len(self._values)


@dataclass(frozen=True, slots=True)
class BufferLayout:
    """连续 array('q') 列缓冲的步长、偏移、行容量与活跃行数元数据"""

    char_stride: int
    global_stride: int
    row_count: int
    row_limit: int
    capacity: int
    itemsize: int
    char_col_offsets: Mapping[tuple[str, str | None], int]
    global_col_offsets: Mapping[tuple[str, str | None], int]


@dataclass(frozen=True, slots=True)
class _StructMeta:
    """单个结构体表的编译期字段索引与默认视图元数据"""

    id: int
    key: str
    field_slots: tuple[tuple[str, int], ...]
    field_to_slot: Mapping[str, int]
    default_frozen: ColdValue
    derived: bool


@dataclass(frozen=True, slots=True)
class _ScopeTags:
    """单个作用域绑定到 Journal 的标量/对象撤销标签与变更流作用域码"""

    scope_code: int
    lane_cell: int
    lane_col_present: int
    lane_struct_present: int
    obj_spill: int
    obj_family: int
    obj_bag: int
    obj_extra: int
    obj_struct_extra: int
    obj_struct_raw: int


_CHAR_TAGS = _ScopeTags(
    scope_code=SCOPE_CHARACTER,
    lane_cell=LANE_CHAR_CELL,
    lane_col_present=LANE_CHAR_COL_PRESENT,
    lane_struct_present=LANE_CHAR_STRUCT_PRESENT,
    obj_spill=OBJ_CHAR_SPILL,
    obj_family=OBJ_CHAR_FAMILY,
    obj_bag=OBJ_CHAR_BAG,
    obj_extra=OBJ_CHAR_EXTRA,
    obj_struct_extra=OBJ_CHAR_STRUCT_EXTRA,
    obj_struct_raw=OBJ_CHAR_STRUCT_RAW,
)
_GLOBAL_TAGS = _ScopeTags(
    scope_code=SCOPE_GLOBAL,
    lane_cell=LANE_GLOBAL_CELL,
    lane_col_present=LANE_GLOBAL_COL_PRESENT,
    lane_struct_present=LANE_GLOBAL_STRUCT_PRESENT,
    obj_spill=OBJ_GLOBAL_SPILL,
    obj_family=OBJ_GLOBAL_FAMILY,
    obj_bag=OBJ_GLOBAL_BAG,
    obj_extra=OBJ_GLOBAL_EXTRA,
    obj_struct_extra=OBJ_GLOBAL_STRUCT_EXTRA,
    obj_struct_raw=OBJ_GLOBAL_STRUCT_RAW,
)


@dataclass(frozen=True, slots=True)
class _RemovedCharRecord:
    """移除角色时供撤销日志完整复原该行状态的快照记录"""

    action: Action
    cells: array[int]
    dens: array[int]
    col_present: bytes
    struct_present: bytes
    spills: tuple[tuple[int, ColdValue], ...]
    struct_extras: tuple[tuple[int, tuple[tuple[str, ColdValue], ...]], ...]
    struct_raw: tuple[tuple[int, ColdValue], ...]
    families: tuple[ColdValue | MissingType, ...]
    bags: tuple[ColdValue | MissingType, ...]
    extras: tuple[tuple[str, ColdValue], ...] | None


def _cold_to_json(val: object) -> JSON:
    """将深冻结冷区值还原为持久化 GameState 使用的严格 JSON 值"""
    if val is None:
        return None
    if type(val) in _SCALAR_ATOMS and isinstance(
        val, bool | int | float | Fraction | str
    ):
        return val
    if isinstance(val, tuple):
        return tuple(_cold_to_json(item) for item in val)
    if isinstance(val, Mapping):
        if not val:
            return EMPTY_DATA
        out: dict[str, JSON] = {}
        for k, v in val.items():
            out[k if type(k) is str else _frozen_key(k)] = _cold_to_json(v)
        return frozen_data(out)
    raise TypeError(f"cannot convert {type(val).__name__} to GameState JSON")


def _encode_cell(
    kind: ColumnKind, value: object, interner: EnumInterner
) -> tuple[int, int, ColdValue | MissingType]:
    """将值按列类型编码为 (cell_i64, den_i64, spill_or_MISSING)"""
    vtype = type(value)
    if kind is ColumnKind.INT or kind is ColumnKind.TIME:
        if vtype is int:
            assert isinstance(value, int)
            if I64_MIN <= value <= I64_MAX:
                return value, 1, MISSING
            return 0, 0, value
        return 0, 0, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.BOOL:
        if vtype is bool:
            assert isinstance(value, bool)
            return (1 if value else 0), 1, MISSING
        return 0, 0, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.ENUM:
        if vtype is str or vtype is int:
            assert isinstance(value, int | str)
            return interner.intern(value), 1, MISSING
        return 0, 0, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.NUM:
        if vtype is int:
            assert isinstance(value, int)
            if I64_MIN <= value <= I64_MAX:
                return value, 1, MISSING
            return 0, 0, value
        if vtype is Fraction:
            assert isinstance(value, Fraction)
            num = value.numerator
            den = value.denominator
            g = math.gcd(num, den)
            if g > 1:
                num //= g
                den //= g
            if den > 1 and I64_MIN <= num <= I64_MAX and den <= I64_MAX:
                return num, den, MISSING
            return 0, 0, value
        return 0, 0, MISSING if value is None else freeze_cold(value)
    return 0, 0, MISSING if value is None else freeze_cold(value)


def _decode_cell(
    kind: ColumnKind,
    num: int,
    den: int,
    flat_index: int,
    spill: Mapping[int, ColdValue],
    interner: EnumInterner,
) -> ColdValue:
    """按列类型从 (num, den) 或溢出表解码精确值"""
    if den == 0:
        return spill.get(flat_index, None)
    if kind is ColumnKind.NUM:
        return num if den == 1 else Fraction(num, den)
    if kind is ColumnKind.INT or kind is ColumnKind.TIME:
        return num
    if kind is ColumnKind.BOOL:
        return bool(num)
    if kind is ColumnKind.ENUM:
        return interner.decode(num)
    return spill.get(flat_index, None)
