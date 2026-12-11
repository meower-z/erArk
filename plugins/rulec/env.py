"""领域无关的编译环境与访问器模式声明。"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from plugins.rulec._env_schema import (
    ColumnMeta,
    SchemaSnapshot,
    div_round,
)
from plugins.rulec.ir import (
    CalendarConfig,
    PyEscapeSpec,
    ReadSet,
    SinkSpec,
    ValType,
)

__all__ = [
    "AccessorKind",
    "AccessorPattern",
    "ColumnMeta",
    "CompileEnv",
    "SchemaSnapshot",
    "div_round",
]


class AccessorKind(StrEnum):
    """受支持的领域无关状态读写、时钟、查表、槽位与逃逸绑定种类。"""

    CHAR_COL = "char_col"
    CHAR_STRUCT = "char_struct"
    GLOBAL_COL = "global_col"
    GLOBAL_STRUCT = "global_struct"
    CHAR_FAMILY = "char_family"
    CLOCK = "clock"
    FIXED_OP = "fixed_op"
    IDENTITY_VIEW = "identity_view"
    CONST_TABLE = "const_table"
    SINK = "sink"
    RULE_TABLE = "rule_table"
    PY_ESCAPE = "py_escape"
    REF_ROW = "ref_row"
    ROOM_QUERY = "room_query"
    CHAR_WRITE = "char_write"
    GLOBAL_WRITE = "global_write"
    CHAR_DELETE = "char_delete"


_CHAR_ROW_ACCESSORS: frozenset[AccessorKind] = frozenset(
    (
        AccessorKind.CHAR_COL,
        AccessorKind.CHAR_STRUCT,
        AccessorKind.CHAR_FAMILY,
        AccessorKind.IDENTITY_VIEW,
        AccessorKind.REF_ROW,
        AccessorKind.CHAR_WRITE,
        AccessorKind.CHAR_DELETE,
    )
)


@dataclass(frozen=True, slots=True)
class AccessorPattern:
    """将 Python 调用路径声明式绑定到虚拟机原语的描述符。"""

    expr_path: str
    kind: AccessorKind
    table: str = ""
    field: str | None = None
    row_arg_index: int | None = None
    field_arg_index: int | None = None
    key_arg_index: int | None = 1
    value_arg_index: int | None = 1
    clock_op: str = ""
    fixed_op: str = ""
    const_table_id: int | None = None
    sink_id: int | None = None
    py_fn_id: int | None = None
    read_only: bool = True
    declared_read_set: ReadSet | None = None
    return_type: ValType = ValType.INT
    is_player_ref: bool = False
    is_target_ref: bool = False
    room_cols: frozenset[int] = frozenset()
    reject_kinds: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        """按访问器种类补齐默认行参数下标，避免与规则键冲突。"""
        if self.row_arg_index is None:
            if self.kind is AccessorKind.RULE_TABLE:
                object.__setattr__(self, "row_arg_index", 1)
            elif self.kind in _CHAR_ROW_ACCESSORS:
                object.__setattr__(self, "row_arg_index", 0)


@dataclass(slots=True)
class CompileEnv:
    """传入规则编译器的声明式编译期环境绑定。"""

    schema: SchemaSnapshot
    accessors: dict[str, AccessorPattern] = field(default_factory=dict)
    constants: dict[str, object] = field(default_factory=dict)
    const_tables: dict[int, tuple[int, ...]] = field(default_factory=dict)
    rule_names: dict[str, int] = field(default_factory=dict)
    rule_by_callable: dict[Callable[..., object], str] = field(
        default_factory=dict
    )
    premise_ids: dict[str, int] = field(default_factory=dict)
    rule_return_types: dict[int, ValType] = field(default_factory=dict)
    py_escapes: dict[int, PyEscapeSpec] = field(default_factory=dict)
    sinks: dict[int, SinkSpec] = field(default_factory=dict)
    enum_codes: dict[str, int] = field(default_factory=dict)
    pinned_player_cid: int = 0
    arg0_is_row: bool = True
    config_hash: int = 0
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    target_col_slot: int | None = None
    target_col_is_row_index: bool = False
    room_col_slot: int | None = None
    primary_int_key: int | None = None
    vec_read_py_fn_id: int | None = None

    def merged_enum_codes(self) -> dict[str, int]:
        """合并快照与环境中的枚举编码映射，环境绑定优先生效。"""
        out = dict(self.schema.enum_codes)
        out.update(self.enum_codes)
        return out

    def for_bundle(
        self,
        rule_names: Mapping[str, int],
        rule_by_callable: Mapping[Callable[..., object], str],
        premise_ids: Mapping[str, int],
    ) -> "CompileEnv":
        """构造单次打包隔离使用的浅拷贝环境，避免污染调用方表项。"""
        return CompileEnv(
            schema=self.schema,
            accessors=dict(self.accessors),
            constants=dict(self.constants),
            const_tables=dict(self.const_tables),
            rule_names=dict(rule_names),
            rule_by_callable=dict(rule_by_callable),
            premise_ids=dict(premise_ids),
            rule_return_types={},
            py_escapes=dict(self.py_escapes),
            sinks=dict(self.sinks),
            enum_codes=dict(self.enum_codes),
            pinned_player_cid=self.pinned_player_cid,
            arg0_is_row=self.arg0_is_row,
            config_hash=self.config_hash,
            calendar=self.calendar,
            target_col_slot=self.target_col_slot,
            target_col_is_row_index=self.target_col_is_row_index,
            room_col_slot=self.room_col_slot,
            primary_int_key=self.primary_int_key,
            vec_read_py_fn_id=self.vec_read_py_fn_id,
        )

    def bind_accessor(self, pattern: AccessorPattern) -> None:
        """按点分表达式路径注册访问器模式。"""
        self.accessors[pattern.expr_path] = pattern

    def bind_const(self, name: str, value: object) -> None:
        """注册编译期常量或常量分派映射。"""
        self.constants[name] = value

    def bind_const_table(self, table_id: int, values: Iterable[int]) -> None:
        """注册供常量查表指令使用的一维整数查找表。"""
        self.const_tables[table_id] = tuple(int(v) for v in values)

    def register_py_escape(
        self,
        qualname: str,
        *,
        read_only: bool = True,
        read_set: ReadSet | None = None,
    ) -> int:
        """登记一条只读宿主逃逸规范并返回分配编号，不自动绑定访问器路径。"""
        py_fn_id = len(self.py_escapes)
        self.py_escapes[py_fn_id] = PyEscapeSpec(
            py_fn_id=py_fn_id,
            qualname=qualname,
            read_only=read_only,
            read_set=read_set,
        )
        return py_fn_id

    def bind_py_escape(
        self,
        expr_path: str,
        qualname: str,
        *,
        read_only: bool = True,
        read_set: ReadSet | None = None,
        return_type: ValType = ValType.INT,
        table: str = "",
        field: str | None = None,
        row_arg_index: int | None = None,
    ) -> int:
        """注册只读宿主逃逸函数及其访问器绑定，返回分配的编号。"""
        py_fn_id = self.register_py_escape(
            qualname, read_only=read_only, read_set=read_set
        )
        self.bind_accessor(
            AccessorPattern(
                expr_path=expr_path,
                kind=AccessorKind.PY_ESCAPE,
                table=table,
                field=field,
                row_arg_index=row_arg_index,
                py_fn_id=py_fn_id,
                read_only=read_only,
                declared_read_set=read_set,
                return_type=return_type,
            )
        )
        return py_fn_id

    def bind_sink(self, expr_path: str, name: str, arg_count: int) -> int:
        """注册事件发射槽及其访问器绑定，返回分配的槽位编号。"""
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
