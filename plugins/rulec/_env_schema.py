"""表结构快照、列槽位描述符与精确有理数舍入辅助函数。"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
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
    item_kind: str = ""
    max_len: int | None = None
    sparse: bool = True
    fold: bool = False
    derived: bool = False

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


def _lp(text: str) -> str:
    """将文本编码为长度前缀字符串以避免分隔符碰撞。"""
    return f"{len(text)}:{text}"


def _hash_schema(
    char_cols: Iterable[ColumnMeta],
    global_cols: Iterable[ColumnMeta],
    char_fams: Iterable[tuple[int, str, str, int]],
    global_fams: Iterable[tuple[int, str, str, int]],
    char_bags: Iterable[tuple[int, str]] = (),
    global_bags: Iterable[tuple[int, str]] = (),
) -> int:
    """按内核列式世界规范长度前缀格式计算无碰撞确定性 64 位布局哈希。"""
    h = hashlib.sha256()
    for tag, cols, fams, bags in (
        ("c", char_cols, char_fams, char_bags),
        ("g", global_cols, global_fams, global_bags),
    ):
        h.update(tag.encode("ascii"))
        h.update(b"\x00")
        ordered_cols = sorted(cols, key=lambda m: m.slot_id)
        struct_fields: dict[str, list[tuple[str, int]]] = {}
        struct_derived: dict[str, bool] = {}
        for c in ordered_cols:
            ik = c.item_kind.lower()
            ml = "" if c.max_len is None else str(c.max_len)
            fld = "-" if c.field is None else _lp(c.field)
            line = (
                f"col:{c.slot_id}:{_lp(c.table)}:{fld}:{c.kind.lower()}:"
                f"{ik}:{ml}:{c.scale}:{int(c.sparse)}:"
                f"{int(c.fold)}:{int(c.derived)}\n"
            )
            h.update(line.encode("utf-8"))
            if c.field is not None:
                struct_fields.setdefault(c.table, []).append(
                    (c.field, c.slot_id)
                )
                struct_derived.setdefault(c.table, c.derived)
        for sid, tkey in enumerate(sorted(struct_fields)):
            pairs = sorted(struct_fields[tkey], key=lambda item: item[0])
            flds = ",".join(f"{_lp(k)}={cid}" for k, cid in pairs)
            line = (
                f"st:{sid}:{_lp(tkey)}:{len(pairs)}:"
                f"{flds}:{int(struct_derived[tkey])}\n"
            )
            h.update(line.encode("utf-8"))
        for fid, ftable, fkind, fscale in sorted(fams, key=lambda x: x[0]):
            line = f"fam:{fid}:{_lp(ftable)}:{fkind.lower()}:{fscale}\n"
            h.update(line.encode("utf-8"))
        for bid, btable in sorted(bags, key=lambda x: x[0]):
            line = f"bag:{bid}:{_lp(btable)}\n"
            h.update(line.encode("utf-8"))
    return int.from_bytes(h.digest()[:8], "little")


def _extract_kind(spec: object) -> str:
    """从列规格对象提取小写类型名称。"""
    kind = getattr(spec, "kind", "int")
    value = getattr(kind, "value", kind)
    return str(value).lower()


def _extract_item_kind(spec: object) -> str:
    """从向量列规格对象提取元素小写类型名称，非向量列返回空串。"""
    ik = getattr(spec, "item_kind", None)
    if ik is None:
        return ""
    value = getattr(ik, "value", ik)
    return str(value).lower()


def _extract_max_len(spec: object) -> int | None:
    """从向量列规格对象提取最大长度上限，未声明返回 None。"""
    ml = getattr(spec, "max_len", None)
    return ml if type(ml) is int else None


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


def _extract_family_entries(
    slots: Iterable[_TableSlotProto],
) -> tuple[dict[str, int], list[tuple[int, str, str, int]]]:
    """从族表槽位提取表名索引与用于布局哈希的完整元数据元组。"""
    mapping: dict[str, int] = {}
    entries: list[tuple[int, str, str, int]] = []
    for f in slots:
        fid = int(f.id)
        table = str(f.table)
        spec = getattr(f, "spec", None)
        fkind = _extract_kind(spec) if spec is not None else "int"
        fscale = _extract_scale(spec) if spec is not None else 1
        mapping[table] = fid
        entries.append((fid, table, fkind, fscale))
    return mapping, entries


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
                    item_kind=_extract_item_kind(slot.spec),
                    max_len=_extract_max_len(slot.spec),
                    sparse=bool(getattr(slot, "sparse", True)),
                    fold=bool(getattr(slot, "fold", False)),
                    derived=bool(getattr(slot, "derived", False)),
                )
                dst[(meta.table, meta.field)] = meta
        char_fams, char_fam_entries = _extract_family_entries(
            char_scope.families
        )
        glob_fams, glob_fam_entries = _extract_family_entries(
            glob_scope.families
        )
        char_bag_entries = [(int(b.id), str(b.table)) for b in char_scope.bags]
        glob_bag_entries = [(int(b.id), str(b.table)) for b in glob_scope.bags]
        char_bags = frozenset(t for _, t in char_bag_entries)
        glob_bags = frozenset(t for _, t in glob_bag_entries)
        lhash = _hash_schema(
            char_cols.values(),
            glob_cols.values(),
            char_fam_entries,
            glob_fam_entries,
            char_bag_entries,
            glob_bag_entries,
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
        cb = frozenset(char_bags)
        gb = frozenset(global_bags)
        cf_entries = [(fid, tbl, "int", 1) for tbl, fid in cf.items()]
        gf_entries = [(fid, tbl, "int", 1) for tbl, fid in gf.items()]
        cb_entries = [(i, tbl) for i, tbl in enumerate(sorted(cb))]
        gb_entries = [(i, tbl) for i, tbl in enumerate(sorted(gb))]
        lhash = _hash_schema(
            c_map.values(),
            g_map.values(),
            cf_entries,
            gf_entries,
            cb_entries,
            gb_entries,
        )
        return cls(
            char_columns=c_map,
            global_columns=g_map,
            char_families=cf,
            global_families=gf,
            char_bags=cb,
            global_bags=gb,
            layout_hash=lhash,
            enum_codes=dict(enum_codes or {}),
        )

    def char_slot(self, table: str, field: str | None = None) -> ColumnMeta:
        """按表名与字段名查询角色列槽位，不存在则抛出 KeyError。"""
        return self.char_columns[(table, field)]

    def global_slot(self, table: str, field: str | None = None) -> ColumnMeta:
        """按表名与字段名查询全局列槽位，不存在则抛出 KeyError。"""
        return self.global_columns[(table, field)]
