"""
内核列式世界编码原语、枚举驻留表与布局元数据
============================================
提供零领域知识的列值编码/解码（int64 标量、SmallRat 有理数内联与溢出、枚举驻留）、
BufferLayout 与作用域日志标签。
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum as PyEnum
from fractions import Fraction
from types import MappingProxyType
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
from Script.Kernel.schema import ColumnKind, ScopeLayout, TableSpec
from Script.Kernel.state import Action
from Script.Kernel.world_views import ColdValue, freeze_cold

I64_MIN = -(1 << 63)
""" 有符号 64 位整数下界 """
I64_MAX = (1 << 63) - 1
""" 有符号 64 位整数上界 """

type AnyNotice = Notice[*tuple[Any, ...]]


def _normalize_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if type(value) is int:
            return value
        if isinstance(value, PyEnum):
            return int.__int__(value)
    return None


def _normalize_enum_symbol(value: object) -> int | str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if type(value) is str:
            return value
        if isinstance(value, PyEnum):
            return str.__str__(value)
        return None
    if isinstance(value, int):
        if type(value) is int:
            return value
        if isinstance(value, PyEnum):
            return int.__int__(value)
        return None
    return None


class EnumInterner:
    """确定性每世界枚举符号驻留表，严格区分 int 与 str 标量类型"""

    __slots__ = ("_to_code", "_values")

    def __init__(self) -> None:
        """初始化空符号驻留表（编码从 1 起分配，0 保留给未设置/溢出）"""
        self._to_code: dict[int | str, int] = {}
        self._values: list[int | str] = []

    def intern(self, value: int | str) -> int:
        """将 int/IntEnum 或 str/StrEnum 驻留为确定性正整数编码"""
        sym = _normalize_enum_symbol(value)
        if sym is None:
            raise TypeError(
                f"EnumInterner requires int or str (not bool), got {value!r}"
            )
        code = self._to_code.get(sym)
        if code is not None:
            return code
        self._values.append(sym)
        code = len(self._values)
        self._to_code[sym] = code
        return code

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


TBL_SCALAR = 0
TBL_STRUCT = 1
TBL_FAMILY = 2
TBL_BAG = 3


def build_scope_indices(
    specs: Iterable[TableSpec], scope_layout: ScopeLayout
) -> tuple[
    tuple[_StructMeta, ...],
    Mapping[str, int],
    tuple[int, ...],
    Mapping[str, int],
    dict[str, tuple[int, int]],
    frozenset[str],
]:
    """构建单作用域结构体元数据、标量表索引、统一表分发映射与派生表集合"""
    spec_list = sorted(specs, key=lambda item: item.key)
    metas: list[_StructMeta] = []
    s_idx: dict[str, int] = {}
    c2s = [-1] * len(scope_layout.columns)
    for spec in spec_list:
        if spec.shape != "struct":
            continue
        sid = len(metas)
        s_idx[spec.key] = sid
        pairs: list[tuple[str, int]] = []
        fmap: dict[str, int] = {}
        for fname in sorted(spec.fields):
            slot_id = scope_layout.column_index[(spec.key, fname)]
            pairs.append((fname, slot_id))
            fmap[fname] = slot_id
            c2s[slot_id] = sid
        metas.append(
            _StructMeta(
                sid,
                spec.key,
                tuple(pairs),
                MappingProxyType(fmap),
                freeze_cold(spec.default),
                spec.derived,
            )
        )
    scalar_tables = MappingProxyType(
        {
            slot.table: slot.id
            for slot in scope_layout.columns
            if slot.field is None
        }
    )
    tslots: dict[str, tuple[int, int]] = {
        k: (TBL_SCALAR, v) for k, v in scalar_tables.items()
    }
    tslots.update({k: (TBL_STRUCT, v) for k, v in s_idx.items()})
    tslots.update(
        {k: (TBL_FAMILY, v) for k, v in scope_layout.family_index.items()}
    )
    tslots.update({k: (TBL_BAG, v) for k, v in scope_layout.bag_index.items()})
    derived = frozenset(spec.key for spec in spec_list if spec.derived)
    return (
        tuple(metas),
        MappingProxyType(s_idx),
        tuple(c2s),
        scalar_tables,
        tslots,
        derived,
    )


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


def _encode_cell(
    kind: ColumnKind, value: object, interner: EnumInterner
) -> tuple[int, int, ColdValue | MissingType]:
    """将值按列类型编码为 (cell_i64, den_i64, spill_or_MISSING)"""
    if kind is ColumnKind.INT or kind is ColumnKind.TIME:
        iv = _normalize_int(value)
        if iv is not None:
            if I64_MIN <= iv <= I64_MAX:
                return iv, 1, MISSING
            return 0, 0, iv
        return 0, 0, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.BOOL:
        if isinstance(value, bool):
            return (1 if value else 0), 1, MISSING
        return 0, 0, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.ENUM:
        sym = _normalize_enum_symbol(value)
        if sym is not None:
            return interner.intern(sym), 1, MISSING
        return 0, 0, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.NUM:
        iv = _normalize_int(value)
        if iv is not None:
            if I64_MIN <= iv <= I64_MAX:
                return iv, 1, MISSING
            return 0, 0, iv
        if type(value) is Fraction and isinstance(value, Fraction):
            num = value.numerator
            den = value.denominator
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


def encode_rat_cell(
    num: int, den: int
) -> tuple[int, int, ColdValue | MissingType]:
    """将精确有理数 num/den 约分并编码为 (cell_i64, den_i64, spill_or_MISSING)"""
    if type(num) is not int or type(den) is not int:
        raise TypeError("num and den must be exact int")
    if den == 0:
        raise ZeroDivisionError("denominator cannot be zero")
    if den < 0:
        num = -num
        den = -den
    g = math.gcd(num, den)
    if g > 1:
        num //= g
        den //= g
    if den == 1:
        if I64_MIN <= num <= I64_MAX:
            return num, 1, MISSING
        return 0, 0, num
    if I64_MIN <= num <= I64_MAX and den <= I64_MAX:
        return num, den, MISSING
    return 0, 0, Fraction(num, den)
