"""Domain-free compile environment, accessor patterns, and schema snapshot."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import struct
from typing import Protocol

from plugins.rulec.ir import (
    CalendarConfig,
    PyEscapeSpec,
    ReadSet,
    SinkSpec,
    ValType,
)


class _ColumnSlotProto(Protocol):
    @property
    def id(self) -> int: ...

    @property
    def table(self) -> str: ...

    @property
    def field(self) -> str | None: ...

    @property
    def spec(self) -> object: ...


class _TableSlotProto(Protocol):
    @property
    def id(self) -> int: ...

    @property
    def table(self) -> str: ...


class _ScopeLayoutProto(Protocol):
    @property
    def columns(self) -> Iterable[_ColumnSlotProto]: ...

    @property
    def families(self) -> Iterable[_TableSlotProto]: ...

    @property
    def bags(self) -> Iterable[_TableSlotProto]: ...


class _SchemaLayoutProto(Protocol):
    @property
    def character(self) -> _ScopeLayoutProto: ...

    @property
    def global_(self) -> _ScopeLayoutProto: ...


class AccessorKind(StrEnum):
    """Supported domain-free state, table, clock, sink, and escape bindings."""

    CHAR_COL = "char_col"
    CHAR_STRUCT = "char_struct"
    GLOBAL_COL = "global_col"
    GLOBAL_STRUCT = "global_struct"
    CHAR_FAMILY = "char_family"
    CLOCK = "clock"
    CONST_TABLE = "const_table"
    SINK = "sink"
    RULE_TABLE = "rule_table"
    PY_ESCAPE = "py_escape"
    REF_ROW = "ref_row"
    ROOM_QUERY = "room_query"
    CHAR_WRITE = "char_write"
    GLOBAL_WRITE = "global_write"
    CHAR_DELETE = "char_delete"


@dataclass(frozen=True, slots=True)
class ColumnMeta:
    """Immutable column slot descriptor detached from host schema types."""

    slot_id: int
    scope: str
    table: str
    field: str | None
    kind: str
    default: int | bool | float | str | None = None

    def val_type(self) -> ValType:
        """Map schema column kind string to VM ValType."""
        mapping = {
            "int": ValType.INT,
            "bool": ValType.BOOL,
            "time": ValType.INT,
            "num": ValType.NUM,
            "enum": ValType.ENUM,
        }
        val = mapping.get(self.kind.lower())
        if val is None:
            raise ValueError(f"unsupported inline column kind {self.kind!r}")
        return val


def _hash_schema(
    char_cols: Iterable[ColumnMeta],
    global_cols: Iterable[ColumnMeta],
    char_fams: Mapping[str, int],
    global_fams: Mapping[str, int],
) -> int:
    h = hashlib.sha256()
    for tag, cols in ((b"C", char_cols), (b"G", global_cols)):
        h.update(tag)
        for c in sorted(cols, key=lambda m: m.slot_id):
            h.update(struct.pack("<I", c.slot_id))
            h.update(c.table.encode("utf-8") + b"\x00")
            h.update((c.field or "").encode("utf-8") + b"\x00")
            h.update(c.kind.lower().encode("utf-8") + b"\x00")
    for tag, fams in ((b"CF", char_fams), (b"GF", global_fams)):
        h.update(tag)
        for name, fid in sorted(fams.items()):
            h.update(struct.pack("<I", fid))
            h.update(name.encode("utf-8") + b"\x00")
    return int.from_bytes(h.digest()[:8], "little")


def _extract_kind(spec: object) -> str:
    kind = getattr(spec, "kind", "int")
    value = getattr(kind, "value", kind)
    return str(value).lower()


def _extract_default(spec: object) -> int | bool | float | str | None:
    default = getattr(spec, "default", None)
    if isinstance(default, bool | int | float | str) or default is None:
        return default
    return None


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    """Domain-free schema descriptor constructed from any SchemaLayout."""

    char_columns: Mapping[tuple[str, str | None], ColumnMeta]
    global_columns: Mapping[tuple[str, str | None], ColumnMeta]
    char_families: Mapping[str, int]
    global_families: Mapping[str, int]
    char_bags: frozenset[str]
    global_bags: frozenset[str]
    layout_hash: int

    @classmethod
    def from_layout(cls, layout: _SchemaLayoutProto) -> "SchemaSnapshot":
        """Build a snapshot from any duck-typed SchemaLayout instance."""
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
    ) -> "SchemaSnapshot":
        """Construct a snapshot directly from column descriptors."""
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
        )

    def char_slot(self, table: str, field: str | None = None) -> ColumnMeta:
        """Look up a character column slot or raise KeyError."""
        return self.char_columns[(table, field)]

    def global_slot(self, table: str, field: str | None = None) -> ColumnMeta:
        """Look up a global column slot or raise KeyError."""
        return self.global_columns[(table, field)]


@dataclass(frozen=True, slots=True)
class AccessorPattern:
    """Declarative binding from a Python AST call path to a VM primitive."""

    expr_path: str
    kind: AccessorKind
    table: str = ""
    field: str | None = None
    row_arg_index: int | None = 0
    field_arg_index: int | None = None
    key_arg_index: int | None = 1
    value_arg_index: int | None = 1
    clock_op: str = ""
    const_table_id: int | None = None
    sink_id: int | None = None
    py_fn_id: int | None = None
    read_only: bool = True
    declared_read_set: ReadSet | None = None
    return_type: ValType = ValType.INT
    is_player_ref: bool = False
    is_target_ref: bool = False
    room_cols: frozenset[int] = frozenset()


@dataclass(slots=True)
class CompileEnv:
    """Declarative compile-time bindings passed into rulec."""

    schema: SchemaSnapshot
    accessors: dict[str, AccessorPattern] = field(default_factory=dict)
    constants: dict[str, object] = field(default_factory=dict)
    const_tables: dict[int, tuple[int, ...]] = field(default_factory=dict)
    rule_names: dict[str, int] = field(default_factory=dict)
    rule_by_callable: dict[Callable[..., object], str] = field(
        default_factory=dict
    )
    premise_ids: dict[str, int] = field(default_factory=dict)
    py_escapes: dict[int, PyEscapeSpec] = field(default_factory=dict)
    sinks: dict[int, SinkSpec] = field(default_factory=dict)
    pinned_player_cid: int = 0
    arg0_is_row: bool = True
    config_hash: int = 0
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    target_col_slot: int | None = None
    target_col_is_row_index: bool = False
    room_col_slot: int | None = None
    primary_int_key: int | None = None

    def bind_accessor(self, pattern: AccessorPattern) -> None:
        """Register an AccessorPattern by its dotted expression path."""
        self.accessors[pattern.expr_path] = pattern

    def bind_const(self, name: str, value: object) -> None:
        """Register a compile-time constant or constant dispatch mapping."""
        self.constants[name] = value

    def bind_const_table(self, table_id: int, values: Iterable[int]) -> None:
        """Register a 1D integer lookup table for LD_CONST_TBL."""
        self.const_tables[table_id] = tuple(int(v) for v in values)

    def bind_py_escape(
        self,
        expr_path: str,
        qualname: str,
        *,
        read_only: bool = True,
        read_set: ReadSet | None = None,
        return_type: ValType = ValType.INT,
    ) -> int:
        """Register a read-only Python escape callable and its accessor."""
        py_fn_id = len(self.py_escapes)
        self.py_escapes[py_fn_id] = PyEscapeSpec(
            py_fn_id=py_fn_id,
            qualname=qualname,
            read_only=read_only,
            read_set=read_set,
        )
        self.bind_accessor(
            AccessorPattern(
                expr_path=expr_path,
                kind=AccessorKind.PY_ESCAPE,
                py_fn_id=py_fn_id,
                read_only=read_only,
                declared_read_set=read_set,
                return_type=return_type,
            )
        )
        return py_fn_id

    def bind_sink(self, expr_path: str, name: str, arg_count: int) -> int:
        """Register an outbox sink for EMIT lowering."""
        sink_id = len(self.sinks)
        self.sinks[sink_id] = SinkSpec(
            sink_id=sink_id, name=name, arg_count=arg_count
        )
        self.bind_accessor(
            AccessorPattern(
                expr_path=expr_path,
                kind=AccessorKind.SINK,
                sink_id=sink_id,
                return_type=ValType.INT,
            )
        )
        return sink_id
