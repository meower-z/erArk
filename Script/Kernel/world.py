"""
内核列式可变世界（World）与无损 GameState 往返
==============================================
基于 Script/Kernel/schema.py 声明的列布局维护零领域知识的 Python 托管连续
array('q') 列缓冲（支持 S2 零拷贝 PyBuffer 借用与 lock_buffers 防重分配锁）、
SmallRat 有理数内联/溢出编码、确定性 EnumInterner、字典序 rank、事务日志回滚、
三条 Python 防呆护栏，以及与 GameState 位级一致的无损往返转换。
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType, TracebackType
from typing import Any

from Script.Kernel.effects import Notice
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_CHAR_COL_PRESENT,
    LANE_CHAR_STRUCT_PRESENT,
    LANE_CLOCK,
    LANE_GLOBAL_CELL,
    LANE_GLOBAL_COL_PRESENT,
    LANE_GLOBAL_STRUCT_PRESENT,
    LANE_SUB,
    MISSING,
    OBJ_ACTION,
    OBJ_ADD_CHAR,
    OBJ_CHAR_BAG,
    OBJ_CHAR_EXTRA,
    OBJ_CHAR_FAMILY,
    OBJ_CHAR_SPILL,
    OBJ_CHAR_STRUCT_EXTRA,
    OBJ_CHAR_STRUCT_RAW,
    OBJ_CLOCK_BIG,
    OBJ_GLOBAL_BAG,
    OBJ_GLOBAL_EXTRA,
    OBJ_GLOBAL_FAMILY,
    OBJ_GLOBAL_SPILL,
    OBJ_GLOBAL_STRUCT_EXTRA,
    OBJ_GLOBAL_STRUCT_RAW,
    OBJ_OUTBOX,
    OBJ_REMOVE_CHAR,
    OBJ_SUB_BIG,
    SCOPE_ACTION,
    SCOPE_CHARACTER,
    SCOPE_CLOCK,
    SCOPE_GLOBAL,
    SCOPE_ROSTER,
    Journal,
    MissingType,
)
from Script.Kernel.schema import (
    ColumnKind,
    ColumnSlot,
    Schema,
    SchemaLayout,
    ScopeLayout,
    TableSpec,
    default_schema,
)
from Script.Kernel.state import (
    EMPTY_CHARACTERS,
    EMPTY_DATA,
    JSON,
    Action,
    ActionStatus,
    Character,
    GameState,
    StateData,
    _frozen_key,
    frozen_action,
    frozen_data,
)
from Script.Kernel.world_views import (
    EMPTY_COLD_MAP,
    ColdValue,
    ReadOnlyViolationError,
    ReadOnlyWorldView,
    freeze_cold,
)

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


class _ScopeStore:
    """单作用域（character 或 global）的统一列式存储与日志读写内核"""

    __slots__ = (
        "tags",
        "layout",
        "cols",
        "stride",
        "col_defaults",
        "col_to_struct",
        "structs",
        "struct_index",
        "struct_count",
        "fams",
        "fam_count",
        "fam_defaults",
        "bags_meta",
        "bag_count",
        "bag_defaults",
        "scalar_tables",
        "cells",
        "dens",
        "col_present",
        "struct_present",
        "spill",
        "struct_extras",
        "struct_raw",
        "families",
        "bags",
        "extras",
        "_interner",
        "_journal",
    )

    def __init__(
        self,
        schema: Schema,
        scope_layout: ScopeLayout,
        specs: Iterable[TableSpec],
        tags: _ScopeTags,
        capacity: int,
        interner: EnumInterner,
        journal: Journal,
    ) -> None:
        self.tags = tags
        self.layout = scope_layout
        self._interner = interner
        self._journal = journal
        self.cols: tuple[ColumnSlot, ...] = scope_layout.columns
        self.stride: int = len(self.cols)
        self.col_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(slot.spec.default) for slot in self.cols
        )
        metas: list[_StructMeta] = []
        s_idx: dict[str, int] = {}
        c2s = [-1] * self.stride
        for spec in sorted(specs, key=lambda item: item.key):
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
        self.structs: tuple[_StructMeta, ...] = tuple(metas)
        self.struct_index: Mapping[str, int] = MappingProxyType(s_idx)
        self.struct_count: int = len(metas)
        self.col_to_struct: tuple[int, ...] = tuple(c2s)
        self.fams = scope_layout.families
        self.fam_count: int = len(self.fams)
        self.fam_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(schema.table(slot.table).default) for slot in self.fams
        )
        self.bags_meta = scope_layout.bags
        self.bag_count: int = len(self.bags_meta)
        self.bag_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(schema.table(slot.table).default)
            for slot in self.bags_meta
        )
        self.scalar_tables: Mapping[str, int] = MappingProxyType(
            {slot.table: slot.id for slot in self.cols if slot.field is None}
        )
        self.cells: array[int] = array("q", [0] * (capacity * self.stride))
        self.dens: array[int] = array("q", [0] * (capacity * self.stride))
        self.col_present: bytearray = bytearray(capacity * self.stride)
        self.struct_present: bytearray = bytearray(capacity * self.struct_count)
        self.spill: dict[int, ColdValue] = {}
        self.struct_extras: dict[int, dict[str, ColdValue]] = {}
        self.struct_raw: dict[int, ColdValue] = {}
        self.families: list[ColdValue | MissingType] = [MISSING] * (
            capacity * self.fam_count
        )
        self.bags: list[ColdValue | MissingType] = [MISSING] * (
            capacity * self.bag_count
        )
        self.extras: list[dict[str, ColdValue] | None] = [None] * capacity

    def grow(self, delta: int) -> None:
        """按 delta 行扩展连续列缓冲与冷槽列表"""
        if self.stride:
            zeros = array("q", [0] * (delta * self.stride))
            self.cells.extend(zeros)
            self.dens.extend(zeros)
            self.col_present.extend(bytearray(delta * self.stride))
        if self.struct_count:
            self.struct_present.extend(bytearray(delta * self.struct_count))
        if self.fam_count:
            self.families.extend([MISSING] * (delta * self.fam_count))
        if self.bag_count:
            self.bags.extend([MISSING] * (delta * self.bag_count))
        self.extras.extend([None] * delta)

    def _set_struct_present(self, row: int, sid: int, flag: int) -> None:
        flat_st = row * self.struct_count + sid
        old = self.struct_present[flat_st]
        if old != flag:
            if self._journal.mark_depth > 0:
                self._journal.record_scalar(
                    self.tags.lane_struct_present, flat_st, old, 0
                )
            self.struct_present[flat_st] = flag

    def write_cell_raw(
        self,
        row: int,
        slot_id: int,
        num: int,
        den: int,
        spill_val: ColdValue | MissingType,
        *,
        mark_struct: bool = True,
    ) -> None:
        """向 (row, slot_id) 写入编码后的 (num, den, spill) 并登记日志与变更流"""
        tags = self.tags
        journal = self._journal
        if mark_struct:
            sid = self.col_to_struct[slot_id]
            if sid >= 0:
                flat_st = row * self.struct_count + sid
                self._set_struct_present(row, sid, 1)
                if flat_st in self.struct_raw:
                    old_raw = self.struct_raw.pop(flat_st)
                    if journal.mark_depth > 0:
                        journal.record_object(
                            tags.obj_struct_raw, flat_st, 0, old_raw
                        )
        flat = row * self.stride + slot_id
        old_num = self.cells[flat]
        old_den = self.dens[flat]
        old_present = self.col_present[flat]
        if journal.mark_depth > 0:
            if old_num != num or old_den != den:
                journal.record_scalar(tags.lane_cell, flat, old_num, old_den)
            if old_present != 1:
                journal.record_scalar(
                    tags.lane_col_present, flat, old_present, 0
                )
        self.cells[flat] = num
        self.dens[flat] = den
        self.col_present[flat] = 1
        old_spill = self.spill.get(flat, MISSING)
        if isinstance(spill_val, MissingType):
            if not isinstance(old_spill, MissingType):
                if journal.mark_depth > 0:
                    journal.record_object(tags.obj_spill, flat, 0, old_spill)
                del self.spill[flat]
        else:
            if journal.mark_depth > 0:
                journal.record_object(tags.obj_spill, flat, 0, old_spill)
            self.spill[flat] = spill_val
        journal.record_change(tags.scope_code, row, slot_id)

    def has_col(self, row: int, slot_id: int) -> bool:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")
        return bool(self.col_present[row * self.stride + slot_id])

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")
        flat = row * self.stride + slot_id
        if not self.col_present[flat]:
            return self.col_defaults[slot_id]
        return _decode_cell(
            self.cols[slot_id].spec.kind,
            self.cells[flat],
            self.dens[flat],
            flat,
            self.spill,
            self._interner,
        )

    def set_col(self, row: int, slot_id: int, value: object) -> None:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")
        num, den, spill = _encode_cell(
            self.cols[slot_id].spec.kind, value, self._interner
        )
        self.write_cell_raw(row, slot_id, num, den, spill)

    def set_col_rat(self, row: int, slot_id: int, num: int, den: int) -> None:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")
        if self.cols[slot_id].spec.kind is not ColumnKind.NUM:
            raise TypeError("set_col_rat requires a NUM column")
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
                self.write_cell_raw(row, slot_id, num, 1, MISSING)
            else:
                self.write_cell_raw(row, slot_id, 0, 0, num)
        elif I64_MIN <= num <= I64_MAX and den <= I64_MAX:
            self.write_cell_raw(row, slot_id, num, den, MISSING)
        else:
            self.write_cell_raw(row, slot_id, 0, 0, Fraction(num, den))

    def delete_col(self, row: int, slot_id: int) -> None:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")
        flat = row * self.stride + slot_id
        old_present = self.col_present[flat]
        old_num = self.cells[flat]
        old_den = self.dens[flat]
        old_spill = self.spill.get(flat, MISSING)
        if (
            not old_present
            and old_num == 0
            and old_den == 0
            and isinstance(old_spill, MissingType)
        ):
            return
        tags = self.tags
        journal = self._journal
        if journal.mark_depth > 0:
            if old_num != 0 or old_den != 0:
                journal.record_scalar(tags.lane_cell, flat, old_num, old_den)
            if old_present:
                journal.record_scalar(
                    tags.lane_col_present, flat, old_present, 0
                )
            if not isinstance(old_spill, MissingType):
                journal.record_object(tags.obj_spill, flat, 0, old_spill)
        self.cells[flat] = 0
        self.dens[flat] = 0
        self.col_present[flat] = 0
        self.spill.pop(flat, None)
        journal.record_change(tags.scope_code, row, slot_id)

    def get_struct_field(self, row: int, table: str, field: str) -> ColdValue:
        slot_id = self.layout.column_index.get((table, field))
        if slot_id is not None:
            return self.get_col(row, slot_id)
        sid = self.struct_index.get(table)
        if sid is not None:
            extras = self.struct_extras.get(row * self.struct_count + sid)
            if extras is not None and field in extras:
                return extras[field]
        raise KeyError((table, field))

    def set_struct_field(
        self, row: int, table: str, field: str, value: object
    ) -> None:
        slot_id = self.layout.column_index.get((table, field))
        if slot_id is not None:
            self.set_col(row, slot_id, value)
            return
        sid = self.struct_index.get(table)
        if sid is None:
            raise KeyError((table, field))
        self._set_struct_present(row, sid, 1)
        flat_st = row * self.struct_count + sid
        extras = self.struct_extras.get(flat_st)
        old = MISSING if extras is None else extras.get(field, MISSING)
        if self._journal.mark_depth > 0:
            self._journal.record_object(
                self.tags.obj_struct_extra, flat_st, field, old
            )
        if extras is None:
            extras = {}
            self.struct_extras[flat_st] = extras
        extras[field] = freeze_cold(value)
        self._journal.record_change(self.tags.scope_code, row, -1)

    def delete_struct_field(self, row: int, table: str, field: str) -> None:
        slot_id = self.layout.column_index.get((table, field))
        if slot_id is not None:
            self.delete_col(row, slot_id)
            return
        sid = self.struct_index.get(table)
        if sid is None:
            raise KeyError((table, field))
        flat_st = row * self.struct_count + sid
        extras = self.struct_extras.get(flat_st)
        if extras is not None and field in extras:
            old = extras.pop(field)
            if not extras:
                del self.struct_extras[flat_st]
            if self._journal.mark_depth > 0:
                self._journal.record_object(
                    self.tags.obj_struct_extra, flat_st, field, old
                )
            self._journal.record_change(self.tags.scope_code, row, -1)

    def get_struct_view(self, row: int, sid: int) -> ColdValue:
        flat_st = row * self.struct_count + sid
        meta = self.structs[sid]
        if not self.struct_present[flat_st]:
            return meta.default_frozen
        if flat_st in self.struct_raw:
            return self.struct_raw[flat_st]
        base = row * self.stride
        out: dict[ColdValue, ColdValue] = {}
        for fname, slot_id in meta.field_slots:
            flat = base + slot_id
            if self.col_present[flat]:
                out[fname] = _decode_cell(
                    self.cols[slot_id].spec.kind,
                    self.cells[flat],
                    self.dens[flat],
                    flat,
                    self.spill,
                    self._interner,
                )
        extras = self.struct_extras.get(flat_st)
        if extras is not None:
            for k, v in extras.items():
                out[k] = v
        return MappingProxyType(out) if out else EMPTY_COLD_MAP

    def set_struct_table(self, row: int, sid: int, value: object) -> None:
        meta = self.structs[sid]
        flat_st = row * self.struct_count + sid
        self._set_struct_present(row, sid, 1)
        tags = self.tags
        journal = self._journal
        if isinstance(value, Mapping):
            if flat_st in self.struct_raw:
                old_raw = self.struct_raw.pop(flat_st)
                if journal.mark_depth > 0:
                    journal.record_object(
                        tags.obj_struct_raw, flat_st, 0, old_raw
                    )
            for fname, slot_id in meta.field_slots:
                if fname in value:
                    num, den, spill = _encode_cell(
                        self.cols[slot_id].spec.kind,
                        value[fname],
                        self._interner,
                    )
                    self.write_cell_raw(
                        row, slot_id, num, den, spill, mark_struct=False
                    )
                else:
                    self.delete_col(row, slot_id)
            old_extras = self.struct_extras.get(flat_st)
            if old_extras is not None:
                for ek in tuple(old_extras):
                    if ek not in value:
                        old_v = old_extras.pop(ek)
                        if journal.mark_depth > 0:
                            journal.record_object(
                                tags.obj_struct_extra, flat_st, ek, old_v
                            )
                if not old_extras:
                    self.struct_extras.pop(flat_st, None)
            for k, v in value.items():
                sk = k if type(k) is str else _frozen_key(k)
                if sk not in meta.field_to_slot:
                    cur = self.struct_extras.get(flat_st)
                    old_v = MISSING if cur is None else cur.get(sk, MISSING)
                    if journal.mark_depth > 0:
                        journal.record_object(
                            tags.obj_struct_extra, flat_st, sk, old_v
                        )
                    if cur is None:
                        cur = {}
                        self.struct_extras[flat_st] = cur
                    cur[sk] = freeze_cold(v)
        else:
            for _, slot_id in meta.field_slots:
                self.delete_col(row, slot_id)
            old_extras = self.struct_extras.pop(flat_st, None)
            if old_extras is not None and journal.mark_depth > 0:
                for ek, ev in old_extras.items():
                    journal.record_object(
                        tags.obj_struct_extra, flat_st, ek, ev
                    )
            old_raw = self.struct_raw.get(flat_st, MISSING)
            if journal.mark_depth > 0:
                journal.record_object(tags.obj_struct_raw, flat_st, 0, old_raw)
            self.struct_raw[flat_st] = freeze_cold(value)
            journal.record_change(tags.scope_code, row, -1)

    def get_family(self, row: int, key: str) -> ColdValue:
        fid = self.layout.family_index[key]
        val = self.families[row * self.fam_count + fid]
        if isinstance(val, MissingType):
            return self.fam_defaults[fid]
        return val

    def set_family(self, row: int, key: str, value: object) -> None:
        fid = self.layout.family_index[key]
        flat = row * self.fam_count + fid
        old = self.families[flat]
        if self._journal.mark_depth > 0:
            self._journal.record_object(self.tags.obj_family, flat, 0, old)
        self.families[flat] = freeze_cold(value)
        self._journal.record_change(
            self.tags.scope_code, row, self.stride + fid
        )

    def get_bag(self, row: int, key: str) -> ColdValue:
        bid = self.layout.bag_index[key]
        val = self.bags[row * self.bag_count + bid]
        if isinstance(val, MissingType):
            return self.bag_defaults[bid]
        return val

    def set_bag(self, row: int, key: str, value: object) -> None:
        bid = self.layout.bag_index[key]
        flat = row * self.bag_count + bid
        old = self.bags[flat]
        if self._journal.mark_depth > 0:
            self._journal.record_object(self.tags.obj_bag, flat, 0, old)
        self.bags[flat] = freeze_cold(value)
        self._journal.record_change(
            self.tags.scope_code, row, self.stride + self.fam_count + bid
        )

    def get_table(self, row: int, key: str) -> ColdValue:
        slot_id = self.scalar_tables.get(key)
        if slot_id is not None:
            return self.get_col(row, slot_id)
        sid = self.struct_index.get(key)
        if sid is not None:
            return self.get_struct_view(row, sid)
        if key in self.layout.family_index:
            return self.get_family(row, key)
        if key in self.layout.bag_index:
            return self.get_bag(row, key)
        extras = self.extras[row]
        return None if extras is None else extras.get(key, None)

    def set_table(self, row: int, key: str, value: object) -> None:
        slot_id = self.scalar_tables.get(key)
        if slot_id is not None:
            self.set_col(row, slot_id, value)
            return
        sid = self.struct_index.get(key)
        if sid is not None:
            self.set_struct_table(row, sid, value)
            return
        if key in self.layout.family_index:
            self.set_family(row, key, value)
            return
        if key in self.layout.bag_index:
            self.set_bag(row, key, value)
            return
        extras = self.extras[row]
        old = MISSING if extras is None else extras.get(key, MISSING)
        if self._journal.mark_depth > 0:
            self._journal.record_object(self.tags.obj_extra, row, key, old)
        if extras is None:
            extras = {}
            self.extras[row] = extras
        extras[key] = freeze_cold(value)
        self._journal.record_change(self.tags.scope_code, row, -1)

    def delete_table(self, row: int, key: str) -> None:
        tags = self.tags
        journal = self._journal
        slot_id = self.scalar_tables.get(key)
        if slot_id is not None:
            self.delete_col(row, slot_id)
            return
        sid = self.struct_index.get(key)
        if sid is not None:
            flat_st = row * self.struct_count + sid
            for _, col_id in self.structs[sid].field_slots:
                self.delete_col(row, col_id)
            old_extras = self.struct_extras.pop(flat_st, None)
            if old_extras is not None and journal.mark_depth > 0:
                for ek, ev in old_extras.items():
                    journal.record_object(
                        tags.obj_struct_extra, flat_st, ek, ev
                    )
            if flat_st in self.struct_raw:
                old_raw = self.struct_raw.pop(flat_st)
                if journal.mark_depth > 0:
                    journal.record_object(
                        tags.obj_struct_raw, flat_st, 0, old_raw
                    )
            self._set_struct_present(row, sid, 0)
            journal.record_change(tags.scope_code, row, -1)
            return
        fid = self.layout.family_index.get(key)
        if fid is not None:
            flat = row * self.fam_count + fid
            old = self.families[flat]
            if not isinstance(old, MissingType):
                if journal.mark_depth > 0:
                    journal.record_object(tags.obj_family, flat, 0, old)
                self.families[flat] = MISSING
                journal.record_change(tags.scope_code, row, self.stride + fid)
            return
        bid = self.layout.bag_index.get(key)
        if bid is not None:
            flat = row * self.bag_count + bid
            old = self.bags[flat]
            if not isinstance(old, MissingType):
                if journal.mark_depth > 0:
                    journal.record_object(tags.obj_bag, flat, 0, old)
                self.bags[flat] = MISSING
                journal.record_change(
                    tags.scope_code, row, self.stride + self.fam_count + bid
                )
            return
        extras = self.extras[row]
        if extras is not None and key in extras:
            old = extras.pop(key)
            if not extras:
                self.extras[row] = None
            if journal.mark_depth > 0:
                journal.record_object(tags.obj_extra, row, key, old)
            journal.record_change(tags.scope_code, row, -1)

    def build_row_data(self, row: int) -> StateData:
        """将单行全部非派生且显式存在的表与扩展键物化为不可变 StateData"""
        out: dict[str, JSON] = {}
        base = row * self.stride
        for key, slot_id in self.scalar_tables.items():
            if self.cols[slot_id].derived:
                continue
            flat = base + slot_id
            if self.col_present[flat]:
                val = _decode_cell(
                    self.cols[slot_id].spec.kind,
                    self.cells[flat],
                    self.dens[flat],
                    flat,
                    self.spill,
                    self._interner,
                )
                out[key] = _cold_to_json(val)
        st_base = row * self.struct_count
        for meta in self.structs:
            if meta.derived:
                continue
            flat_st = st_base + meta.id
            if not self.struct_present[flat_st]:
                continue
            if flat_st in self.struct_raw:
                out[meta.key] = _cold_to_json(self.struct_raw[flat_st])
                continue
            fields_out: dict[str, JSON] = {}
            for fname, slot_id in meta.field_slots:
                flat = base + slot_id
                if self.col_present[flat]:
                    val = _decode_cell(
                        self.cols[slot_id].spec.kind,
                        self.cells[flat],
                        self.dens[flat],
                        flat,
                        self.spill,
                        self._interner,
                    )
                    fields_out[fname] = _cold_to_json(val)
            st_extras = self.struct_extras.get(flat_st)
            if st_extras is not None:
                for ek, ev in st_extras.items():
                    fields_out[ek] = _cold_to_json(ev)
            out[meta.key] = (
                frozen_data(fields_out) if fields_out else EMPTY_DATA
            )
        fam_base = row * self.fam_count
        for fslot in self.fams:
            if fslot.derived:
                continue
            fval = self.families[fam_base + fslot.id]
            if not isinstance(fval, MissingType):
                out[fslot.table] = _cold_to_json(fval)
        bag_base = row * self.bag_count
        for bslot in self.bags_meta:
            if bslot.derived:
                continue
            bval = self.bags[bag_base + bslot.id]
            if not isinstance(bval, MissingType):
                out[bslot.table] = _cold_to_json(bval)
        extras = self.extras[row]
        if extras is not None:
            for ek, ev in extras.items():
                out[ek] = _cold_to_json(ev)
        return frozen_data(out) if out else EMPTY_DATA

    def apply_object_undo(
        self, op_tag: int, index: int, aux: object, old_value: object
    ) -> bool:
        """若 op_tag 属于本作用域则恢复旧值并返回 True，否则返回 False"""
        tags = self.tags
        if op_tag == tags.obj_spill:
            if isinstance(old_value, MissingType):
                self.spill.pop(index, None)
            else:
                self.spill[index] = freeze_cold(old_value)
            return True
        if op_tag == tags.obj_family:
            self.families[index] = (
                MISSING
                if isinstance(old_value, MissingType)
                else freeze_cold(old_value)
            )
            return True
        if op_tag == tags.obj_bag:
            self.bags[index] = (
                MISSING
                if isinstance(old_value, MissingType)
                else freeze_cold(old_value)
            )
            return True
        if op_tag == tags.obj_extra:
            assert isinstance(aux, str)
            extras = self.extras[index]
            if isinstance(old_value, MissingType):
                if extras is not None:
                    extras.pop(aux, None)
                    if not extras:
                        self.extras[index] = None
            else:
                if extras is None:
                    extras = {}
                    self.extras[index] = extras
                extras[aux] = freeze_cold(old_value)
            return True
        if op_tag == tags.obj_struct_extra:
            assert isinstance(aux, str)
            extras = self.struct_extras.get(index)
            if isinstance(old_value, MissingType):
                if extras is not None:
                    extras.pop(aux, None)
                    if not extras:
                        del self.struct_extras[index]
            else:
                if extras is None:
                    extras = {}
                    self.struct_extras[index] = extras
                extras[aux] = freeze_cold(old_value)
            return True
        if op_tag == tags.obj_struct_raw:
            if isinstance(old_value, MissingType):
                self.struct_raw.pop(index, None)
            else:
                self.struct_raw[index] = freeze_cold(old_value)
            return True
        return False


class World:
    """由 Schema 驱动的零领域知识列式可变世界，支持事务回滚、投机执行与零拷贝缓冲"""

    __slots__ = (
        "_schema",
        "_layout",
        "_interner",
        "_clock",
        "_sub",
        "_epoch",
        "_read_only_depth",
        "_buffer_lock_depth",
        "_journal",
        "_outbox",
        "_capacity",
        "_next_row",
        "_free_rows",
        "_key_to_row",
        "_row_to_key",
        "_cached_keys",
        "_rank",
        "_actions",
        "_char_store",
        "_global_store",
    )

    def __init__(
        self,
        schema: Schema | None = None,
        *,
        clock: int = 0,
        sub: int = 0,
        initial_capacity: int = 16,
    ) -> None:
        """依据给定 Schema（默认全局模式）初始化列式存储与事务日志"""
        if type(clock) is not int:
            raise TypeError("clock must be exact int")
        if type(sub) is not int:
            raise TypeError("sub must be exact int")
        if type(initial_capacity) is not int or initial_capacity < 0:
            raise ValueError("initial_capacity must be a non-negative int")
        resolved = default_schema() if schema is None else schema
        layout = resolved.column_layout()
        self._schema: Schema = resolved
        self._layout: SchemaLayout = layout
        self._interner: EnumInterner = EnumInterner()
        self._clock: int = clock
        self._sub: int = sub
        self._epoch: int = 0
        self._read_only_depth: int = 0
        self._buffer_lock_depth: int = 0
        self._journal: Journal = Journal()
        self._outbox: list[AnyNotice] = []

        for slot in (*layout.character.columns, *layout.global_.columns):
            if slot.spec.kind is ColumnKind.ENUM and isinstance(
                slot.spec.table, tuple
            ):
                self._interner.seed(slot.spec.table)

        cap = max(initial_capacity, 1)
        self._capacity: int = cap
        self._next_row: int = 0
        self._free_rows: list[int] = []
        self._key_to_row: dict[str, int] = {}
        self._row_to_key: list[str | None] = [None] * cap
        self._cached_keys: tuple[str, ...] | None = ()
        self._rank: array[int] = array("q", [-1] * cap)
        self._actions: list[Action | None] = [None] * cap
        self._char_store = _ScopeStore(
            resolved,
            layout.character,
            resolved.tables_by_scope("character"),
            _CHAR_TAGS,
            cap,
            self._interner,
            self._journal,
        )
        self._global_store = _ScopeStore(
            resolved,
            layout.global_,
            resolved.tables_by_scope("global"),
            _GLOBAL_TAGS,
            1,
            self._interner,
            self._journal,
        )

    @property
    def schema(self) -> Schema:
        """返回本世界绑定的状态模式"""
        return self._schema

    @property
    def layout(self) -> SchemaLayout:
        """返回本世界绑定的确定性双作用域列布局"""
        return self._layout

    @property
    def journal(self) -> Journal:
        """返回本世界的事务日志与变更订阅流"""
        return self._journal

    @property
    def epoch(self) -> int:
        """返回当前只读视图代际号"""
        return self._epoch

    @property
    def read_only_depth(self) -> int:
        """返回当前活跃只读保护锁的嵌套深度"""
        return self._read_only_depth

    @property
    def capacity(self) -> int:
        """返回当前角色行缓冲容量"""
        return self._capacity

    @property
    def rank(self) -> array[int]:
        """返回各角色行在当前活跃名册中的字典序排名（非活跃行为 -1）"""
        return self._rank

    @property
    def clock(self) -> int:
        """读取当前全局时钟分钟数"""
        return self._clock

    @clock.setter
    def clock(self, value: int) -> None:
        self.set_clock(value)

    @property
    def sub(self) -> int:
        """读取当前子步计数"""
        return self._sub

    @sub.setter
    def sub(self, value: int) -> None:
        self.set_sub(value)

    @property
    def actions(self) -> list[Action]:
        """返回当前全部活跃角色的不可变行动列表"""
        return [
            act for act in self._actions[: self._next_row] if act is not None
        ]

    @property
    def outbox(self) -> list[AnyNotice]:
        """返回当前待派发通知发件箱的浅副本"""
        return list(self._outbox)

    def _require_writable(self) -> None:
        if self._read_only_depth > 0:
            raise ReadOnlyViolationError(
                "World is locked read-only: mutation is forbidden"
            )

    def _recompute_rank(self) -> None:
        keys = tuple(sorted(self._key_to_row))
        self._cached_keys = keys
        rank = self._rank
        for row in range(self._next_row):
            rank[row] = -1
        for idx, key in enumerate(keys):
            rank[self._key_to_row[key]] = idx

    def _grow_capacity(self, min_capacity: int) -> None:
        if self._buffer_lock_depth > 0:
            raise RuntimeError(
                "cannot resize World buffers while buffers are locked"
            )
        new_cap = self._capacity
        while new_cap < min_capacity:
            new_cap *= 2
        delta = new_cap - self._capacity
        self._char_store.grow(delta)
        self._rank.extend(array("q", [-1] * delta))
        self._row_to_key.extend([None] * delta)
        self._actions.extend([None] * delta)
        self._capacity = new_cap

    def reserve(self, capacity: int) -> None:
        """提前预留至少 capacity 行的连续列缓冲，避免在 lock_buffers 期间触发扩容"""
        self._require_writable()
        if type(capacity) is not int or capacity < 0:
            raise ValueError("capacity must be a non-negative int")
        if capacity > self._capacity:
            self._grow_capacity(capacity)

    def buffer_views(
        self,
    ) -> tuple[memoryview, memoryview, memoryview, memoryview, BufferLayout]:
        """导出四条连续 array('q') 列缓冲的零拷贝 memoryview 及布局元数据"""
        cs = self._char_store
        gs = self._global_store
        meta = BufferLayout(
            char_stride=cs.stride,
            global_stride=gs.stride,
            row_count=len(self._key_to_row),
            row_limit=self._next_row,
            capacity=self._capacity,
            itemsize=cs.cells.itemsize,
            char_col_offsets=self._layout.character.column_index,
            global_col_offsets=self._layout.global_.column_index,
        )
        return (
            memoryview(cs.cells),
            memoryview(cs.dens),
            memoryview(gs.cells),
            memoryview(gs.dens),
            meta,
        )

    def lock_buffers(self) -> _BufferLock:
        """锁定行缓冲容量，在退出前禁止一切触发底层数组重分配的操作"""
        return _BufferLock(self)

    def bump_epoch(self) -> int:
        """递增世界代际号，使此前创建的所有 ReadOnlyWorldView 立即过期"""
        self._epoch += 1
        return self._epoch

    def read_only_view(self) -> ReadOnlyWorldView:
        """创建绑定当前 epoch 的只读世界视图"""
        return ReadOnlyWorldView(self)

    def read_only_guard(self) -> _ReadOnlyGuard:
        """进入只读保护锁并产出 ReadOnlyWorldView，期间任何写操作均抛 ReadOnlyViolationError"""
        return _ReadOnlyGuard(self)

    def speculate(self) -> _SpeculateGuard:
        """压入投机标记；无论正常退出或异常退出，一律完整回滚并递增 epoch"""
        return _SpeculateGuard(self)

    def transaction(self) -> _TransactionGuard:
        """压入事务标记；正常退出提交并递增 epoch，异常退出完整回滚并递增 epoch"""
        return _TransactionGuard(self)

    def set_clock(self, value: int) -> None:
        """更新全局时钟并记录撤销与变更流"""
        self._require_writable()
        if type(value) is not int:
            raise TypeError("clock must be exact int")
        old = self._clock
        if old == value:
            return
        if self._journal.mark_depth > 0:
            if I64_MIN <= old <= I64_MAX:
                self._journal.record_scalar(LANE_CLOCK, 0, old, 0)
            else:
                self._journal.record_object(OBJ_CLOCK_BIG, 0, 0, old)
        self._clock = value
        self._journal.record_change(SCOPE_CLOCK, 0, 0)

    def set_sub(self, value: int) -> None:
        """更新子步计数并记录撤销与变更流"""
        self._require_writable()
        if type(value) is not int:
            raise TypeError("sub must be exact int")
        old = self._sub
        if old == value:
            return
        if self._journal.mark_depth > 0:
            if I64_MIN <= old <= I64_MAX:
                self._journal.record_scalar(LANE_SUB, 0, old, 0)
            else:
                self._journal.record_object(OBJ_SUB_BIG, 0, 0, old)
        self._sub = value
        self._journal.record_change(SCOPE_CLOCK, 0, 1)

    def emit_notice(self, notice: AnyNotice) -> None:
        """向通知发件箱追加一条通知并支持事务/投机回滚"""
        self._require_writable()
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_OUTBOX, 0, 0, tuple(self._outbox))
        self._outbox.append(notice)

    def drain_outbox(self) -> tuple[AnyNotice, ...]:
        """排空并返回当前全部待派发通知，支持事务/投机回滚"""
        self._require_writable()
        if not self._outbox:
            return ()
        snapshot = tuple(self._outbox)
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_OUTBOX, 0, 0, snapshot)
        self._outbox.clear()
        return snapshot

    def character_keys(self) -> tuple[str, ...]:
        """按确定性字典序返回全部活跃角色键元组"""
        cached = self._cached_keys
        if cached is not None:
            return cached
        keys = tuple(sorted(self._key_to_row))
        self._cached_keys = keys
        return keys

    def has_character(self, key: str) -> bool:
        """判断指定角色键是否活跃"""
        return key in self._key_to_row

    def row_of(self, key: str) -> int:
        """返回活跃角色键对应的行号，不存在时抛 KeyError"""
        return self._key_to_row[key]

    def key_of(self, row: int) -> str:
        """返回活跃行号对应的角色键，越界抛 IndexError，空槽抛 KeyError"""
        if row < 0 or row >= self._next_row:
            raise IndexError(f"row {row} out of range")
        key = self._row_to_key[row]
        if key is None:
            raise KeyError(f"row {row} is inactive")
        return key

    def _resolve_row(self, who_or_row: str | int) -> int:
        if type(who_or_row) is str:
            assert isinstance(who_or_row, str)
            return self._key_to_row[who_or_row]
        if type(who_or_row) is int:
            assert isinstance(who_or_row, int)
            self.key_of(who_or_row)
            return who_or_row
        raise TypeError(f"expected str key or int row, got {who_or_row!r}")

    def _check_active_row(self, row: int) -> None:
        if row < 0 or row >= self._next_row:
            raise IndexError(f"row {row} out of range")
        if self._row_to_key[row] is None:
            raise KeyError(f"row {row} is inactive")

    def _scope_target(self, who: str | None) -> tuple[_ScopeStore, int]:
        if who is None:
            return self._global_store, 0
        return self._char_store, self._key_to_row[who]

    def action(self, who_or_row: str | int) -> Action:
        """读取角色键或行号对应的当前不可变 Action"""
        row = self._resolve_row(who_or_row)
        act = self._actions[row]
        assert act is not None
        return act

    def set_action(self, who_or_row: str | int, action: Action) -> None:
        """更新角色当前行动，校验 who 一致并记录撤销与变更流"""
        self._require_writable()
        row = self._resolve_row(who_or_row)
        key = self._row_to_key[row]
        assert key is not None
        if not isinstance(action, Action):
            raise TypeError(f"expected Action, got {action!r}")
        if action.who != key:
            raise ValueError(
                f"action.who {action.who!r} does not match character {key!r}"
            )
        frozen_act = frozen_action(action)
        old_act = self._actions[row]
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_ACTION, row, 0, old_act)
        self._actions[row] = frozen_act
        self._journal.record_change(SCOPE_ACTION, row, 0)

    def add_character(self, key: str, action: Action | None = None) -> int:
        """新增活跃角色并分配列式行号，维护字典序 rank 与事务日志"""
        self._require_writable()
        if type(key) is not str:
            raise TypeError(f"character key must be str, got {key!r}")
        if key in self._key_to_row:
            raise ValueError(f"character {key!r} already exists")
        if action is None:
            act = Action(
                key,
                "",
                None,
                self._clock,
                0,
                ActionStatus.FINISHED,
                None,
                True,
            )
        else:
            if not isinstance(action, Action):
                raise TypeError(f"expected Action, got {action!r}")
            if action.who != key:
                raise ValueError(
                    f"action.who {action.who!r} does not match {key!r}"
                )
            act = frozen_action(action)
        if self._free_rows:
            row = self._free_rows.pop()
            from_free = True
        else:
            row = self._next_row
            if row >= self._capacity:
                self._grow_capacity(row + 1)
            self._next_row = row + 1
            from_free = False
        self._key_to_row[key] = row
        self._row_to_key[row] = key
        self._actions[row] = act
        self._recompute_rank()
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_ADD_CHAR, row, key, from_free)
        self._journal.record_change(SCOPE_ROSTER, row, 0)
        return row

    def remove_character(self, key: str) -> None:
        """移除活跃角色并回收行槽，必要时记录完整行快照以供回滚复原"""
        self._require_writable()
        row = self._key_to_row[key]
        cs = self._char_store
        c_start = row * cs.stride
        c_end = c_start + cs.stride
        s_start = row * cs.struct_count
        s_end = s_start + cs.struct_count
        f_start = row * cs.fam_count
        f_end = f_start + cs.fam_count
        b_start = row * cs.bag_count
        b_end = b_start + cs.bag_count
        if self._journal.mark_depth > 0:
            act = self._actions[row]
            assert act is not None
            row_extras = cs.extras[row]
            record = _RemovedCharRecord(
                action=act,
                cells=cs.cells[c_start:c_end],
                dens=cs.dens[c_start:c_end],
                col_present=bytes(cs.col_present[c_start:c_end]),
                struct_present=bytes(cs.struct_present[s_start:s_end]),
                spills=tuple(
                    (idx, cs.spill[idx])
                    for idx in range(c_start, c_end)
                    if idx in cs.spill
                ),
                struct_extras=tuple(
                    (idx, tuple(cs.struct_extras[idx].items()))
                    for idx in range(s_start, s_end)
                    if idx in cs.struct_extras
                ),
                struct_raw=tuple(
                    (idx, cs.struct_raw[idx])
                    for idx in range(s_start, s_end)
                    if idx in cs.struct_raw
                ),
                families=tuple(cs.families[f_start:f_end]),
                bags=tuple(cs.bags[b_start:b_end]),
                extras=(
                    None if row_extras is None else tuple(row_extras.items())
                ),
            )
            self._journal.record_object(OBJ_REMOVE_CHAR, row, key, record)
        for idx in range(c_start, c_end):
            cs.cells[idx] = 0
            cs.dens[idx] = 0
            cs.col_present[idx] = 0
            cs.spill.pop(idx, None)
        for idx in range(s_start, s_end):
            cs.struct_present[idx] = 0
            cs.struct_extras.pop(idx, None)
            cs.struct_raw.pop(idx, None)
        for idx in range(f_start, f_end):
            cs.families[idx] = MISSING
        for idx in range(b_start, b_end):
            cs.bags[idx] = MISSING
        cs.extras[row] = None
        del self._key_to_row[key]
        self._row_to_key[row] = None
        self._actions[row] = None
        self._free_rows.append(row)
        self._recompute_rank()
        self._journal.record_change(SCOPE_ROSTER, row, 0)

    def has_col(self, row: int, slot_id: int) -> bool:
        """判断指定角色列槽位当前是否显式存在"""
        self._check_active_row(row)
        return self._char_store.has_col(row, slot_id)

    def has_global_col(self, slot_id: int) -> bool:
        """判断指定全局列槽位当前是否显式存在"""
        return self._global_store.has_col(0, slot_id)

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        """按 (row, slot_id) 读取角色列值，缺失时返回深冻结列默认值"""
        self._check_active_row(row)
        return self._char_store.get_col(row, slot_id)

    def set_col(self, row: int, slot_id: int, value: object) -> None:
        """按 (row, slot_id) 写入角色列值并记录撤销与变更流"""
        self._require_writable()
        self._check_active_row(row)
        self._char_store.set_col(row, slot_id, value)

    def set_col_rat(self, row: int, slot_id: int, num: int, den: int) -> None:
        """以零 Fraction 分配的方式向角色 NUM 列写入约分有理数 num/den"""
        self._require_writable()
        self._check_active_row(row)
        self._char_store.set_col_rat(row, slot_id, num, den)

    def delete_col(self, row: int, slot_id: int) -> None:
        """清除角色列的显式存在标记与存储值并记录撤销与变更流"""
        self._require_writable()
        self._check_active_row(row)
        self._char_store.delete_col(row, slot_id)

    def get_global_col(self, slot_id: int) -> ColdValue:
        """按 slot_id 读取全局列值，缺失时返回深冻结列默认值"""
        return self._global_store.get_col(0, slot_id)

    def set_global_col(self, slot_id: int, value: object) -> None:
        """按 slot_id 写入全局列值并记录撤销与变更流"""
        self._require_writable()
        self._global_store.set_col(0, slot_id, value)

    def set_global_col_rat(self, slot_id: int, num: int, den: int) -> None:
        """以零 Fraction 分配的方式向全局 NUM 列写入约分有理数 num/den"""
        self._require_writable()
        self._global_store.set_col_rat(0, slot_id, num, den)

    def delete_global_col(self, slot_id: int) -> None:
        """清除全局列的显式存在标记与存储值并记录撤销与变更流"""
        self._require_writable()
        self._global_store.delete_col(0, slot_id)

    def get_struct_field(
        self, who: str | None, table: str, field: str
    ) -> ColdValue:
        """读取角色或全局结构体表的单个字段值"""
        store, row = self._scope_target(who)
        return store.get_struct_field(row, table, field)

    def set_struct_field(
        self, who: str | None, table: str, field: str, value: object
    ) -> None:
        """写入角色或全局结构体表的单个字段并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_struct_field(row, table, field, value)

    def delete_struct_field(
        self, who: str | None, table: str, field: str
    ) -> None:
        """清除角色或全局结构体表的单个字段"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.delete_struct_field(row, table, field)

    def get_family(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局族表的深冻结不可变视图"""
        store, row = self._scope_target(who)
        return store.get_family(row, key)

    def set_family(self, who: str | None, key: str, value: object) -> None:
        """整体写入角色或全局族表（自动深冻结）并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_family(row, key, value)

    def set_family_entry(
        self, who: str | None, key: str, subkey: str, value: object
    ) -> None:
        """更新角色或全局族表的单个子键并维持不可变 MappingProxyType 视图"""
        self._require_writable()
        store, row = self._scope_target(who)
        current = store.get_family(row, key)
        updated: dict[ColdValue, ColdValue] = {}
        if isinstance(current, Mapping):
            for k, v in current.items():
                updated[k] = v
        updated[freeze_cold(subkey)] = freeze_cold(value)
        store.set_family(row, key, MappingProxyType(updated))

    def delete_family_entry(
        self, who: str | None, key: str, subkey: str
    ) -> None:
        """删除角色或全局族表的单个子键"""
        self._require_writable()
        store, row = self._scope_target(who)
        current = store.get_family(row, key)
        if not isinstance(current, Mapping) or subkey not in current:
            return
        updated: dict[ColdValue, ColdValue] = {
            k: v for k, v in current.items() if k != subkey
        }
        store.set_family(
            row, key, MappingProxyType(updated) if updated else EMPTY_COLD_MAP
        )

    def get_bag(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局兜底表的深冻结值"""
        store, row = self._scope_target(who)
        return store.get_bag(row, key)

    def set_bag(self, who: str | None, key: str, value: object) -> None:
        """写入角色或全局兜底表（自动深冻结）并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_bag(row, key, value)

    def get_table(self, who: str | None, key: str) -> ColdValue:
        """统一读取角色或全局任意表（标量、结构体、族表、兜底表或未声明扩展键）"""
        store, row = self._scope_target(who)
        return store.get_table(row, key)

    def set_table(self, who: str | None, key: str, value: object) -> None:
        """统一写入角色或全局任意表（含标量、结构体、族表、兜底表及未声明扩展键）"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_table(row, key, value)

    def delete_table(self, who: str | None, key: str) -> None:
        """移除角色或全局任意表（置为缺失态），支持事务与投机回滚"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.delete_table(row, key)

    def apply_scalar_undo(
        self, lane_tag: int, flat_index: int, old_num: int, old_den: int
    ) -> None:
        """Journal 回滚回调：应用一条 int64 标量撤销记录"""
        if lane_tag == LANE_CHAR_CELL:
            self._char_store.cells[flat_index] = old_num
            self._char_store.dens[flat_index] = old_den
        elif lane_tag == LANE_GLOBAL_CELL:
            self._global_store.cells[flat_index] = old_num
            self._global_store.dens[flat_index] = old_den
        elif lane_tag == LANE_CHAR_COL_PRESENT:
            self._char_store.col_present[flat_index] = old_num
        elif lane_tag == LANE_GLOBAL_COL_PRESENT:
            self._global_store.col_present[flat_index] = old_num
        elif lane_tag == LANE_CHAR_STRUCT_PRESENT:
            self._char_store.struct_present[flat_index] = old_num
        elif lane_tag == LANE_GLOBAL_STRUCT_PRESENT:
            self._global_store.struct_present[flat_index] = old_num
        elif lane_tag == LANE_CLOCK:
            self._clock = old_num
        elif lane_tag == LANE_SUB:
            self._sub = old_num
        else:
            raise RuntimeError(f"unknown scalar undo lane_tag {lane_tag}")

    def apply_object_undo(
        self, op_tag: int, index: int, aux: object, old_value: object
    ) -> None:
        """Journal 回滚回调：应用一条对象撤销记录"""
        if self._char_store.apply_object_undo(op_tag, index, aux, old_value):
            return
        if self._global_store.apply_object_undo(op_tag, index, aux, old_value):
            return
        if op_tag == OBJ_ACTION:
            assert isinstance(old_value, Action)
            self._actions[index] = old_value
        elif op_tag == OBJ_ADD_CHAR:
            assert isinstance(aux, str)
            assert isinstance(old_value, bool)
            del self._key_to_row[aux]
            self._row_to_key[index] = None
            self._actions[index] = None
            self._rank[index] = -1
            if old_value:
                self._free_rows.append(index)
            elif index == self._next_row - 1:
                self._next_row -= 1
            else:
                self._free_rows.append(index)
            self._recompute_rank()
        elif op_tag == OBJ_REMOVE_CHAR:
            assert isinstance(aux, str)
            assert isinstance(old_value, _RemovedCharRecord)
            if self._free_rows and self._free_rows[-1] == index:
                self._free_rows.pop()
            elif index in self._free_rows:
                self._free_rows.remove(index)
            cs = self._char_store
            c_start = index * cs.stride
            c_end = c_start + cs.stride
            cs.cells[c_start:c_end] = old_value.cells
            cs.dens[c_start:c_end] = old_value.dens
            cs.col_present[c_start:c_end] = old_value.col_present
            for idx, sval in old_value.spills:
                cs.spill[idx] = sval
            s_start = index * cs.struct_count
            s_end = s_start + cs.struct_count
            cs.struct_present[s_start:s_end] = old_value.struct_present
            for idx, pairs in old_value.struct_extras:
                cs.struct_extras[idx] = {k: v for k, v in pairs}
            for idx, rval in old_value.struct_raw:
                cs.struct_raw[idx] = rval
            f_start = index * cs.fam_count
            cs.families[f_start : f_start + cs.fam_count] = list(
                old_value.families
            )
            b_start = index * cs.bag_count
            cs.bags[b_start : b_start + cs.bag_count] = list(old_value.bags)
            cs.extras[index] = (
                None
                if old_value.extras is None
                else {k: v for k, v in old_value.extras}
            )
            self._actions[index] = old_value.action
            self._key_to_row[aux] = index
            self._row_to_key[index] = aux
            self._recompute_rank()
        elif op_tag == OBJ_OUTBOX:
            assert isinstance(old_value, tuple)
            self._outbox = [
                item for item in old_value if isinstance(item, Notice)
            ]
        elif op_tag == OBJ_CLOCK_BIG:
            assert isinstance(old_value, int)
            self._clock = old_value
        elif op_tag == OBJ_SUB_BIG:
            assert isinstance(old_value, int)
            self._sub = old_value
        else:
            raise RuntimeError(f"unknown object undo op_tag {op_tag}")

    @classmethod
    def from_game_state(
        cls, game: GameState, schema: Schema | None = None
    ) -> World:
        """从不可变 GameState 无损构建列式 World（保留全部键存在性、精确标量与扩展键）"""
        resolved = default_schema() if schema is None else schema
        world = cls(
            resolved,
            clock=game.clock,
            sub=0,
            initial_capacity=max(len(game.characters), 16),
        )
        for who in sorted(game.characters):
            ch = game.characters[who]
            world.add_character(who, ch.action)
            for key, val in ch.data.items():
                world.set_table(who, key, val)
        for key, val in game.data.items():
            world.set_table(None, key, val)
        world._journal.clear()
        return world

    def to_game_state(self) -> GameState:
        """将当前列式世界物化为语义位级一致的不可变 GameState（不含派生索引 index）"""
        chars_mut = EMPTY_CHARACTERS.mutate()
        for who in self.character_keys():
            row = self._key_to_row[who]
            act = self._actions[row]
            assert act is not None
            chars_mut[who] = Character(
                act, self._char_store.build_row_data(row)
            )
        return GameState(
            self._clock,
            chars_mut.finish(),
            self._global_store.build_row_data(0),
            EMPTY_DATA,
        )

    def snapshot(self) -> GameState:
        """物化一份不可变 GameState 快照（to_game_state 的语义别名）"""
        return self.to_game_state()


class _BufferLock:
    """World.lock_buffers 的零生成器开销上下文管理器"""

    __slots__ = ("_world",)

    def __init__(self, world: World) -> None:
        self._world = world

    def __enter__(self) -> None:
        self._world._buffer_lock_depth += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._world._buffer_lock_depth -= 1


class _ReadOnlyGuard:
    """World.read_only_guard 的零生成器开销上下文管理器"""

    __slots__ = ("_world",)

    def __init__(self, world: World) -> None:
        self._world = world

    def __enter__(self) -> ReadOnlyWorldView:
        self._world._read_only_depth += 1
        return ReadOnlyWorldView(self._world)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._world._read_only_depth -= 1


class _SpeculateGuard:
    """World.speculate 的零生成器开销上下文管理器"""

    __slots__ = ("_world", "_mark_id")

    def __init__(self, world: World) -> None:
        self._world = world
        self._mark_id = 0

    def __enter__(self) -> World:
        self._world._require_writable()
        self._mark_id = self._world._journal.mark()
        return self._world

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            self._world._journal.rollback_to(self._mark_id, self._world)
        finally:
            self._world._epoch += 1


class _TransactionGuard:
    """World.transaction 的零生成器开销上下文管理器"""

    __slots__ = ("_world", "_mark_id")

    def __init__(self, world: World) -> None:
        self._world = world
        self._mark_id = 0

    def __enter__(self) -> World:
        self._world._require_writable()
        self._mark_id = self._world._journal.mark()
        return self._world

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None:
                self._world._journal.commit_mark(self._mark_id)
            else:
                self._world._journal.rollback_to(self._mark_id, self._world)
        finally:
            self._world._epoch += 1
