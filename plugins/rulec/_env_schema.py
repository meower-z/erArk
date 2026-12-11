"""表结构快照、列槽位描述符与精确有理数舍入辅助函数。"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import struct
from typing import Protocol

from plugins.rulec.ir import NUM_SCALE, ValType


class _ColumnSlotProto(Protocol):
    """鸭子类型列槽位协议，解耦宿主 Schema 实现。"""

    @property
    def id(self) -> int: ...

    @property
    def table(self) -> str: ...

    @property
    def field(self) -> str | None: ...

    @property
    def spec(self) -> object: ...


class _TableSlotProto(Protocol):
    """鸭子类型表槽位协议。"""

    @property
    def id(self) -> int: ...

    @property
    def table(self) -> str: ...


class _ScopeLayoutProto(Protocol):
    """鸭子类型作用域布局协议。"""

    @property
    def columns(self) -> Iterable[_ColumnSlotProto]: ...

    @property
    def families(self) -> Iterable[_TableSlotProto]: ...

    @property
    def bags(self) -> Iterable[_TableSlotProto]: ...


class _SchemaLayoutProto(Protocol):
    """鸭子类型总表布局协议。"""

    @property
    def character(self) -> _ScopeLayoutProto: ...

    @property
    def global_(self) -> _ScopeLayoutProto: ...


def div_round(num: int, den: int) -> int:
    """对有理数 num/den 执行精确的纯整数四舍六入五成双取整。"""
    if den == 0:
        raise ZeroDivisionError("div_round denominator must be non-zero")
    if den < 0:
        num = -num
        den = -den
    quot, rem = divmod(num, den)
    twice = rem * 2
    if twice > den or (twice == den and (quot & 1)):
        return quot + 1
    return quot


@dataclass(frozen=True, slots=True)
class ColumnMeta:
    """与宿主 Schema 解耦的不可变列槽位描述符。"""

    slot_id: int
    scope: str
    table: str
    field: str | None
    kind: str
    default: int | bool | float | str | Fraction | None = None
    scale: int = 1

    def __post_init__(self) -> None:
        if type(self.scale) is not int or self.scale < 1:
            raise ValueError(
                f"column scale must be int >= 1, got {self.scale!r}"
            )

    def val_type(self) -> ValType:
        """将列类型与缩放比例映射为虚拟机寄存器值类型。"""
        kind = self.kind.lower()
        if kind == "num":
            if self.scale == NUM_SCALE:
                return ValType.INT
            if self.scale == 1:
                if self.default is None or type(self.default) is int:
                    return ValType.INT
                raise ValueError(
                    f"non-int default {self.default!r} on scale=1 num column"
                )
            raise ValueError(f"unsupported num column scale {self.scale!r}")
        mapping = {
            "int": ValType.INT,
            "bool": ValType.BOOL,
            "time": ValType.INT,
            "enum": ValType.ENUM,
        }
        val = mapping.get(kind)
        if val is None:
            raise ValueError(f"unsupported inline column kind {self.kind!r}")
        return val


def _hash_schema(
    char_cols: Iterable[ColumnMeta],
    global_cols: Iterable[ColumnMeta],
    char_fams: Mapping[str, int],
    global_fams: Mapping[str, int],
) -> int:
    """根据列与表族槽位计算确定性 64 位布局哈希。"""
    h = hashlib.sha256()
    for tag, cols in ((b"C", char_cols), (b"G", global_cols)):
        h.update(tag)
        for c in sorted(cols, key=lambda m: m.slot_id):
            h.update(struct.pack("<I", c.slot_id))
            h.update(c.table.encode("utf-8") + b"\x00")
            h.update((c.field or "").encode("utf-8") + b"\x00")
            h.update(c.kind.lower().encode("utf-8") + b"\x00")
            h.update(str(c.scale).encode("ascii") + b"\x00")
    for tag, fams in ((b"CF", char_fams), (b"GF", global_fams)):
        h.update(tag)
        for name, fid in sorted(fams.items()):
            h.update(struct.pack("<I", fid))
            h.update(name.encode("utf-8") + b"\x00")
    return int.from_bytes(h.digest()[:8], "little")


def _extract_kind(spec: object) -> str:
    """从列规格对象提取小写类型名称。"""
    kind = getattr(spec, "kind", "int")
    value = getattr(kind, "value", kind)
    return str(value).lower()


def _extract_default(
    spec: object,
) -> int | bool | float | str | Fraction | None:
    """从列规格对象提取标量或精确分数默认值。"""
    default = getattr(spec, "default", None)
    if (
        isinstance(default, (bool, int, float, str, Fraction))
        or default is None
    ):
        return default
    return None


def _extract_scale(spec: object) -> int:
    """从列规格对象提取整数缩放比例，未声明时默认为 1。"""
    scale = getattr(spec, "scale", 1)
    if type(scale) is not int or scale < 1:
        raise ValueError(f"column scale must be int >= 1, got {scale!r}")
    return scale


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    """从任意表结构布局构建的领域无关快照，支持外部枚举编码表。"""

    char_columns: Mapping[tuple[str, str | None], ColumnMeta]
    global_columns: Mapping[tuple[str, str | None], ColumnMeta]
    char_families: Mapping[str, int]
    global_families: Mapping[str, int]
    char_bags: frozenset[str]
    global_bags: frozenset[str]
    layout_hash: int
    enum_codes: Mapping[str, int] = field(default_factory=dict)

    @classmethod
    def from_layout(
        cls,
        layout: _SchemaLayoutProto,
        *,
        enum_codes: Mapping[str, int] | None = None,
    ) -> "SchemaSnapshot":
        """从鸭子类型 SchemaLayout 与可选枚举编码表构建表结构快照。"""
        char_scope = layout.character
        glob_scope = layout.global_
        char_cols: dict[tuple[str, str | None], ColumnMeta] = {}
        glob_cols: dict[tuple[str, str | None], ColumnMeta] = {}
        for scope_obj, scope_name, dst in (
            (char_scope, "character", char_cols),
            (glob_scope, "global", glob_cols),
        ):
            for slot in scope_obj.columns:
                meta = ColumnMeta(
                    slot_id=int(slot.id),
                    scope=scope_name,
                    table=str(slot.table),
                    field=slot.field,
                    kind=_extract_kind(slot.spec),
                    default=_extract_default(slot.spec),
                    scale=_extract_scale(slot.spec),
                )
                dst[(meta.table, meta.field)] = meta
        char_fams = {str(f.table): int(f.id) for f in char_scope.families}
        glob_fams = {str(f.table): int(f.id) for f in glob_scope.families}
        char_bags = frozenset(str(b.table) for b in char_scope.bags)
        glob_bags = frozenset(str(b.table) for b in glob_scope.bags)
        lhash = _hash_schema(
            char_cols.values(), glob_cols.values(), char_fams, glob_fams
        )
        return cls(
            char_columns=char_cols,
            global_columns=glob_cols,
            char_families=char_fams,
            global_families=glob_fams,
            char_bags=char_bags,
            global_bags=glob_bags,
            layout_hash=lhash,
            enum_codes=dict(enum_codes or {}),
        )

    @classmethod
    def from_columns(
        cls,
        char_cols: Iterable[ColumnMeta] = (),
        global_cols: Iterable[ColumnMeta] = (),
        char_families: Mapping[str, int] | None = None,
        global_families: Mapping[str, int] | None = None,
        char_bags: Iterable[str] = (),
        global_bags: Iterable[str] = (),
        enum_codes: Mapping[str, int] | None = None,
    ) -> "SchemaSnapshot":
        """直接由列描述符集合构建表结构快照。"""
        c_map = {(m.table, m.field): m for m in char_cols}
        g_map = {(m.table, m.field): m for m in global_cols}
        cf = dict(char_families or {})
        gf = dict(global_families or {})
        lhash = _hash_schema(c_map.values(), g_map.values(), cf, gf)
        return cls(
            char_columns=c_map,
            global_columns=g_map,
            char_families=cf,
            global_families=gf,
            char_bags=frozenset(char_bags),
            global_bags=frozenset(global_bags),
            layout_hash=lhash,
            enum_codes=dict(enum_codes or {}),
        )

    def char_slot(self, table: str, field: str | None = None) -> ColumnMeta:
        """按表名与字段名查询角色列槽位，不存在则抛出 KeyError。"""
        return self.char_columns[(table, field)]

    def global_slot(self, table: str, field: str | None = None) -> ColumnMeta:
        """按表名与字段名查询全局列槽位，不存在则抛出 KeyError。"""
        return self.global_columns[(table, field)]
