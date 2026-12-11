"""
内核列式世界编码原语、枚举驻留表与布局元数据
============================================
提供零领域知识的单通道列值编码/解码（int64 标量、三态存在标记、溢出与枚举驻留）、
BufferLayout、VmBufferExport 与作用域日志标签。
"""

from __future__ import annotations

import hashlib
from array import array
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum as PyEnum
from typing import Any

from Script.Kernel.effects import Notice
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_CHAR_STRUCT_PRESENT,
    LANE_GLOBAL_CELL,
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
from Script.Kernel.schema import ColumnKind, SchemaLayout
from Script.Kernel.state import Action
from Script.Kernel.world_views import ColdValue, freeze_cold

I64_MIN = -(1 << 63)
""" 有符号 64 位整数下界（同时作为 row_int_keys 非整数/非活跃哨兵） """
I64_MAX = (1 << 63) - 1
""" 有符号 64 位整数上界 """
NUM_SCALE = 10_000
""" 四位定点缩放因子（用于声明 spec.scale == NUM_SCALE 的 NUM 列；spec.scale == 1 的 NUM 列内联存未缩放整数、浮点溢出） """
COL_ABSENT = 0
""" 列三态存在标记：未显式写入，读取回退列默认值 """
COL_INLINE = 1
""" 列三态存在标记：值内联存储于 cells[flat] """
COL_SPILLED = 2
""" 列三态存在标记：值溢出存储于 spill[flat]（缺失键时为 None） """
VM_ABI_VERSION = 1
""" 原生 VM 零拷贝列缓冲导出 ABI 版本号 """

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

    @property
    def version(self) -> int:
        """返回每新增驻留符号即单调递增的驻留表版本号"""
        return len(self._values)

    def code_of(self, value: int | str) -> int | None:
        """查询已驻留枚举符号的正整数编码，未驻留或类型不合法时返回 None"""
        sym = _normalize_enum_symbol(value)
        if sym is None:
            return None
        return self._to_code.get(sym)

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
class VmBufferExport:
    """供原生 VM 零拷贝借用的列式世界完整缓冲与布局描述符（num_scale = NUM_SCALE 仅适用于 spec.scale == NUM_SCALE 的定点列，spec.scale == 1 的列内联存未缩放整数、浮点溢出；用完需 release 或配合 with）"""

    abi_version: int
    layout_hash: int
    num_scale: int
    char_stride: int
    char_struct_count: int
    global_stride: int
    global_struct_count: int
    row_count: int
    row_limit: int
    capacity: int
    clock: int
    sub: int
    epoch: int
    roster_epoch: int
    feed_generation: int
    char_cells: memoryview
    char_col_present: memoryview
    char_struct_present: memoryview
    global_cells: memoryview
    global_col_present: memoryview
    global_struct_present: memoryview
    rank: memoryview
    row_int_keys: memoryview
    journal_feed: memoryview

    def release(self) -> None:
        """释放全部导出缓冲的 memoryview，解除底层数组扩容与变更流追加锁定"""
        self.char_cells.release()
        self.char_col_present.release()
        self.char_struct_present.release()
        self.global_cells.release()
        self.global_col_present.release()
        self.global_struct_present.release()
        self.rank.release()
        self.row_int_keys.release()
        self.journal_feed.release()

    def __enter__(self) -> VmBufferExport:
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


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
    col_present: bytes
    struct_present: bytes
    spills: tuple[tuple[int, ColdValue], ...]
    struct_extras: tuple[tuple[int, tuple[tuple[str, ColdValue], ...]], ...]
    struct_raw: tuple[tuple[int, ColdValue], ...]
    families: tuple[ColdValue | MissingType, ...]
    bags: tuple[ColdValue | MissingType, ...]
    extras: tuple[tuple[str, ColdValue], ...] | None


def _parse_row_int_key(key: str) -> int:
    """将规范 ASCII 十进制整数键解析为 i64，非整数、非规范或越界返回 I64_MIN"""
    if not key or len(key) > 20 or not key.isascii():
        return I64_MIN
    body = key[1:] if key[0] == "-" else key
    if not body or not body.isdigit():
        return I64_MIN
    if (len(body) > 1 and body[0] == "0") or key == "-0":
        return I64_MIN
    val = int(key)
    if val <= I64_MIN or val > I64_MAX:
        return I64_MIN
    return val


def _lp(text: str) -> str:
    return f"{len(text)}:{text}"


def _compute_layout_hash(
    layout: SchemaLayout,
    char_structs: tuple[_StructMeta, ...],
    global_structs: tuple[_StructMeta, ...],
) -> int:
    """计算 SchemaLayout、列类型与结构体表的无碰撞确定性 64 位布局哈希"""
    hasher = hashlib.sha256()
    for scope_tag, scope_layout, structs in (
        ("c", layout.character, char_structs),
        ("g", layout.global_, global_structs),
    ):
        hasher.update(scope_tag.encode("ascii"))
        hasher.update(b"\x00")
        for slot in scope_layout.columns:
            ik = (
                "" if slot.spec.item_kind is None else slot.spec.item_kind.value
            )
            ml = "" if slot.spec.max_len is None else str(slot.spec.max_len)
            fld = "-" if slot.field is None else _lp(slot.field)
            line = (
                f"col:{slot.id}:{_lp(slot.table)}:{fld}:{slot.spec.kind.value}:"
                f"{ik}:{ml}:{slot.spec.scale}:{int(slot.sparse)}:"
                f"{int(slot.fold)}:{int(slot.derived)}\n"
            )
            hasher.update(line.encode("utf-8"))
        for meta in structs:
            flds = ",".join(f"{_lp(k)}={sid}" for k, sid in meta.field_slots)
            line = (
                f"st:{meta.id}:{_lp(meta.key)}:{len(meta.field_slots)}:"
                f"{flds}:{int(meta.derived)}\n"
            )
            hasher.update(line.encode("utf-8"))
        for fslot in scope_layout.families:
            line = (
                f"fam:{fslot.id}:{_lp(fslot.table)}:{fslot.spec.kind.value}:"
                f"{fslot.spec.scale}\n"
            )
            hasher.update(line.encode("utf-8"))
        for bslot in scope_layout.bags:
            line = f"bag:{bslot.id}:{_lp(bslot.table)}\n"
            hasher.update(line.encode("utf-8"))
    return int.from_bytes(hasher.digest()[:8], "little")


def _encode_cell(
    kind: ColumnKind, value: object, interner: EnumInterner
) -> tuple[int, int, ColdValue | MissingType]:
    """将值按列类型编码为 (cell_i64, present_tag, spill_or_MISSING)"""
    if (
        kind is ColumnKind.INT
        or kind is ColumnKind.TIME
        or kind is ColumnKind.NUM
    ):
        iv = _normalize_int(value)
        if iv is not None:
            if I64_MIN <= iv <= I64_MAX:
                return iv, COL_INLINE, MISSING
            return 0, COL_SPILLED, iv
        return 0, COL_SPILLED, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.BOOL:
        if isinstance(value, bool):
            return (1 if value else 0), COL_INLINE, MISSING
        return 0, COL_SPILLED, MISSING if value is None else freeze_cold(value)
    if kind is ColumnKind.ENUM:
        sym = _normalize_enum_symbol(value)
        if sym is not None:
            return interner.intern(sym), COL_INLINE, MISSING
        return 0, COL_SPILLED, MISSING if value is None else freeze_cold(value)
    return 0, COL_SPILLED, MISSING if value is None else freeze_cold(value)


def _decode_cell(
    kind: ColumnKind,
    cell: int,
    present: int,
    flat_index: int,
    spill: Mapping[int, ColdValue],
    interner: EnumInterner,
) -> ColdValue:
    """按列类型与三态存在标记从 cell 或溢出表解码精确值"""
    if present == COL_SPILLED:
        return spill.get(flat_index, None)
    if (
        kind is ColumnKind.INT
        or kind is ColumnKind.TIME
        or kind is ColumnKind.NUM
    ):
        return cell
    if kind is ColumnKind.BOOL:
        return bool(cell)
    if kind is ColumnKind.ENUM:
        return interner.decode(cell)
    return spill.get(flat_index, None)
