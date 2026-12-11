"""
内核声明式状态模式（Schema）
============================
提供零领域知识的列类型、表结构声明与确定性列布局分配，
供各领域模块在导入时登记角色/全局数据表结构，并供列式世界存储与编译规则消费。
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum as PyEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Literal

from Script.Kernel.state import EMPTY_DATA, JSON, frozen, frozen_data

type Scope = Literal["character", "global"]
type Shape = Literal["scalar", "struct", "family", "bag"]

_SCOPES: frozenset[str] = frozenset(("character", "global"))
_SHAPES: frozenset[str] = frozenset(("scalar", "struct", "family", "bag"))


class _UnsetType:
    __slots__ = ()


_UNSET = _UnsetType()


class ColumnKind(PyEnum):
    """封闭的七种声明式列类型"""

    INT = "int"
    BOOL = "bool"
    TIME = "time"
    ENUM = "enum"
    NUM = "num"
    VEC = "vec"
    BAG = "bag"


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """单个标量列、向量列、枚举列或自由结构列的不可变描述"""

    kind: ColumnKind
    default: JSON
    table: str | tuple[int | str, ...] | None = None
    item_kind: ColumnKind | None = None
    max_len: int | None = None
    scale: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ColumnKind):
            raise TypeError(f"kind must be ColumnKind, got {self.kind!r}")
        if self.kind is ColumnKind.VEC:
            if not isinstance(self.item_kind, ColumnKind):
                raise TypeError("VEC column requires item_kind: ColumnKind")
            if self.max_len is not None and (
                type(self.max_len) is not int or self.max_len < 0
            ):
                raise ValueError("VEC max_len must be a non-negative int")
            if not isinstance(self.default, tuple):
                raise TypeError("VEC default must be a tuple")
        elif self.item_kind is not None or self.max_len is not None:
            raise ValueError("item_kind and max_len apply only to VEC")
        if self.kind is not ColumnKind.ENUM and self.table is not None:
            raise ValueError("table applies only to ENUM")
        if self.table is not None and not isinstance(self.table, str | tuple):
            raise TypeError("ENUM table must be str, tuple, or None")
        if type(self.scale) is not int or self.scale < 1:
            raise ValueError("scale must be an exact int >= 1")
        if self.kind is not ColumnKind.NUM and self.scale != 1:
            raise ValueError("scale applies only to NUM")
        if self.scale > 1 and type(self.default) is not int:
            raise TypeError(
                f"scaled NUM default must be exact int, got {self.default!r}"
            )


def Int(default: int = 0) -> ColumnSpec:
    """构造精确整数列规格"""
    if type(default) is not int:
        raise TypeError(f"Int default must be exact int, got {default!r}")
    return ColumnSpec(ColumnKind.INT, default)


def Bool(default: bool = False) -> ColumnSpec:
    """构造布尔列规格"""
    if type(default) is not bool:
        raise TypeError(f"Bool default must be bool, got {default!r}")
    return ColumnSpec(ColumnKind.BOOL, default)


def Time(default: int | None = 0) -> ColumnSpec:
    """构造时钟分钟列规格（允许 None 表示未设置时刻）"""
    if default is not None and type(default) is not int:
        raise TypeError(f"Time default must be int or None, got {default!r}")
    return ColumnSpec(ColumnKind.TIME, default)


def Enum(
    default: int | str | None = 0,
    table: str | Sequence[int | str] | None = None,
) -> ColumnSpec:
    """构造枚举/驻留符号列规格"""
    if default is not None and type(default) not in (int, str):
        raise TypeError(f"Enum default must be int/str/None, got {default!r}")
    ft = table if table is None or isinstance(table, str) else tuple(table)
    return ColumnSpec(ColumnKind.ENUM, default, table=ft)


def Num(default: int | float | Fraction = 0, *, scale: int = 1) -> ColumnSpec:
    """构造数值列规格（scale == 1 支持 int / Fraction / float；scale > 1 须传入已缩放精确 int）"""
    if type(default) is bool or not isinstance(default, int | float | Fraction):
        raise TypeError(f"Num default must be numeric, got {default!r}")
    if type(scale) is not int or scale < 1:
        raise ValueError("Num scale must be an exact int >= 1")
    if scale > 1 and type(default) is not int:
        raise TypeError(
            f"scaled Num default must be exact int, got {default!r}"
        )
    return ColumnSpec(ColumnKind.NUM, default, scale=scale)


def Vec(
    item_kind: ColumnKind,
    max_len: int | None = None,
    default: Sequence[JSON] = (),
) -> ColumnSpec:
    """构造同质定长或变长元组列规格"""
    if not isinstance(item_kind, ColumnKind):
        raise TypeError(f"item_kind must be ColumnKind, got {item_kind!r}")
    return ColumnSpec(
        ColumnKind.VEC,
        tuple(frozen(item) for item in default),
        item_kind=item_kind,
        max_len=max_len,
    )


def Bag(default: JSON = None) -> ColumnSpec:
    """构造未拆平嵌套 JSON 兜底列规格"""
    return ColumnSpec(ColumnKind.BAG, frozen(default))


_EMPTY_FIELDS: Mapping[str, ColumnSpec] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class TableSpec:
    """单张状态表的不可变模式声明"""

    key: str
    scope: Scope
    shape: Shape
    default: JSON
    column: ColumnSpec | None = None
    fields: Mapping[str, ColumnSpec] = _EMPTY_FIELDS
    value: ColumnSpec | None = None
    sparse: bool = True
    fold: bool = False
    derived: bool = False

    def __post_init__(self) -> None:
        if type(self.key) is not str or not self.key:
            raise ValueError("TableSpec key must be a non-empty str")
        if self.scope not in _SCOPES or self.shape not in _SHAPES:
            raise ValueError(f"invalid scope/shape: {self.scope}/{self.shape}")
        if not all(
            type(flag) is bool
            for flag in (self.sparse, self.fold, self.derived)
        ):
            raise TypeError("sparse, fold, and derived must be bool")
        col, flds, val = self.column, self.fields, self.value
        if self.shape == "scalar":
            if col is None or col.kind is ColumnKind.BAG or flds or val:
                raise ValueError(f"scalar {self.key!r} needs non-BAG column")
        elif self.shape == "bag":
            if col is None or col.kind is not ColumnKind.BAG or flds or val:
                raise ValueError(f"bag {self.key!r} needs BAG column")
        elif self.shape == "struct":
            if col or not flds or val:
                raise ValueError(f"struct {self.key!r} needs non-empty fields")
            if not isinstance(flds, MappingProxyType):
                raise TypeError("struct fields must be MappingProxyType")
            for name, spec in flds.items():
                if type(name) is not str or not name:
                    raise ValueError("struct field name must be non-empty str")
                if not isinstance(spec, ColumnSpec):
                    raise TypeError("struct field value must be ColumnSpec")
        elif col or flds or not isinstance(val, ColumnSpec):
            raise ValueError(f"family {self.key!r} needs a value ColumnSpec")


@dataclass(frozen=True, slots=True)
class ColumnSlot:
    """确定性列布局中单个标量列或结构体字段列的槽位"""

    id: int
    scope: Scope
    table: str
    field: str | None
    spec: ColumnSpec
    sparse: bool
    fold: bool
    derived: bool


@dataclass(frozen=True, slots=True)
class TableSlot:
    """确定性列布局中单个族表或兜底表的槽位"""

    id: int
    scope: Scope
    table: str
    spec: ColumnSpec
    sparse: bool
    fold: bool
    derived: bool


@dataclass(frozen=True, slots=True)
class ScopeLayout:
    """单个作用域（character 或 global）的确定性列、族表与兜底表布局"""

    scope: Scope
    columns: tuple[ColumnSlot, ...]
    column_index: Mapping[tuple[str, str | None], int]
    families: tuple[TableSlot, ...]
    family_index: Mapping[str, int]
    bags: tuple[TableSlot, ...]
    bag_index: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class SchemaLayout:
    """完整模式的双作用域确定性布局"""

    character: ScopeLayout
    global_: ScopeLayout

    def for_scope(self, scope: Scope) -> ScopeLayout:
        """按作用域名称返回对应 ScopeLayout"""
        if scope not in _SCOPES:
            raise ValueError(f"invalid scope {scope!r}")
        return self.character if scope == "character" else self.global_


def _build_scope_layout(
    scope: Scope, specs: Iterable[TableSpec]
) -> ScopeLayout:
    cols: list[ColumnSlot] = []
    col_idx: dict[tuple[str, str | None], int] = {}
    fams: list[TableSlot] = []
    fam_idx: dict[str, int] = {}
    bags: list[TableSlot] = []
    bag_idx: dict[str, int] = {}
    for s in sorted(specs, key=lambda item: item.key):
        flags = (s.sparse, s.fold, s.derived)
        if s.shape == "scalar" and s.column is not None:
            col_idx[(s.key, None)] = len(cols)
            cols.append(
                ColumnSlot(len(cols), scope, s.key, None, s.column, *flags)
            )
        elif s.shape == "struct":
            for fname in sorted(s.fields):
                col_idx[(s.key, fname)] = len(cols)
                cols.append(
                    ColumnSlot(
                        len(cols), scope, s.key, fname, s.fields[fname], *flags
                    )
                )
        elif s.shape == "family" and s.value is not None:
            fam_idx[s.key] = len(fams)
            fams.append(TableSlot(len(fams), scope, s.key, s.value, *flags))
        elif s.shape == "bag" and s.column is not None:
            bag_idx[s.key] = len(bags)
            bags.append(TableSlot(len(bags), scope, s.key, s.column, *flags))
    return ScopeLayout(
        scope,
        tuple(cols),
        MappingProxyType(col_idx),
        tuple(fams),
        MappingProxyType(fam_idx),
        tuple(bags),
        MappingProxyType(bag_idx),
    )


class Schema:
    """状态表模式注册表：拒绝重复键，提供查询、键完备性校验与确定性列布局"""

    __slots__ = ("_tables", "_view")

    def __init__(self) -> None:
        """初始化空模式注册表"""
        self._tables: dict[str, TableSpec] = {}
        self._view: Mapping[str, TableSpec] = MappingProxyType(self._tables)

    def register(self, spec: TableSpec) -> TableSpec:
        """登记一张表规格，键已存在时抛出 RuntimeError"""
        if spec.key in self._tables:
            raise RuntimeError(f"schema key {spec.key!r} is declared twice")
        self._tables[spec.key] = spec
        return spec

    def declare_scalar(
        self,
        key: str,
        scope: Scope,
        column: ColumnSpec,
        *,
        default: JSON | _UnsetType = _UNSET,
        sparse: bool = True,
        fold: bool = False,
        derived: bool = False,
    ) -> TableSpec:
        """声明并登记一张标量/向量表"""
        res = (
            column.default
            if isinstance(default, _UnsetType)
            else frozen(default)
        )
        return self.register(
            TableSpec(
                key,
                scope,
                "scalar",
                res,
                column=column,
                sparse=sparse,
                fold=fold,
                derived=derived,
            )
        )

    def declare_struct(
        self,
        key: str,
        scope: Scope,
        fields: Mapping[str, ColumnSpec],
        *,
        default: JSON | _UnsetType = _UNSET,
        sparse: bool = True,
        fold: bool = False,
        derived: bool = False,
    ) -> TableSpec:
        """声明并登记一张固定字段结构体表"""
        flds = MappingProxyType({k: v for k, v in fields.items()})
        if isinstance(default, _UnsetType):
            res: JSON = (
                EMPTY_DATA
                if sparse
                else frozen_data({k: c.default for k, c in flds.items()})
            )
        else:
            res = frozen(default)
        return self.register(
            TableSpec(
                key,
                scope,
                "struct",
                res,
                fields=flds,
                sparse=sparse,
                fold=fold,
                derived=derived,
            )
        )

    def declare_family(
        self,
        key: str,
        scope: Scope,
        value: ColumnSpec,
        *,
        default: JSON | _UnsetType = _UNSET,
        sparse: bool = True,
        fold: bool = False,
        derived: bool = False,
    ) -> TableSpec:
        """声明并登记一张稀疏键值族表"""
        res: JSON = (
            EMPTY_DATA if isinstance(default, _UnsetType) else frozen(default)
        )
        return self.register(
            TableSpec(
                key,
                scope,
                "family",
                res,
                value=value,
                sparse=sparse,
                fold=fold,
                derived=derived,
            )
        )

    def declare_bag(
        self,
        key: str,
        scope: Scope,
        *,
        default: JSON = None,
        sparse: bool = True,
        fold: bool = False,
        derived: bool = False,
    ) -> TableSpec:
        """声明并登记一张未拆平嵌套 JSON 兜底表"""
        col = Bag(default)
        return self.register(
            TableSpec(
                key,
                scope,
                "bag",
                col.default,
                column=col,
                sparse=sparse,
                fold=fold,
                derived=derived,
            )
        )

    def table(self, key: str) -> TableSpec:
        """按表键查询规格，缺失时报 KeyError"""
        return self._tables[key]

    def has(self, key: str) -> bool:
        """判断表键是否已声明"""
        return key in self._tables

    def tables(self) -> Mapping[str, TableSpec]:
        """返回全部已声明表规格的只读视图"""
        return self._view

    def tables_by_scope(self, scope: Scope) -> tuple[TableSpec, ...]:
        """按表键升序返回指定作用域的全部表规格"""
        if scope not in _SCOPES:
            raise ValueError(f"invalid scope {scope!r}")
        return tuple(
            self._tables[k]
            for k in sorted(self._tables)
            if self._tables[k].scope == scope
        )

    def column_layout(self) -> SchemaLayout:
        """为角色与全局两个作用域计算确定性列、族表与兜底表整数编号布局"""
        chars = [s for s in self._tables.values() if s.scope == "character"]
        globs = [s for s in self._tables.values() if s.scope == "global"]
        return SchemaLayout(
            character=_build_scope_layout("character", chars),
            global_=_build_scope_layout("global", globs),
        )

    def verify_keys(
        self, expected_keys: Iterable[str]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """比对已声明键与期望键集合，返回 (缺失键升序元组, 多余键升序元组)"""
        expected = set(expected_keys)
        declared = set(self._tables)
        return (
            tuple(sorted(expected - declared)),
            tuple(sorted(declared - expected)),
        )


_DEFAULT_SCHEMA = Schema()


def default_schema() -> Schema:
    """返回全局默认状态模式注册表"""
    return _DEFAULT_SCHEMA


declare_scalar = _DEFAULT_SCHEMA.declare_scalar
declare_struct = _DEFAULT_SCHEMA.declare_struct
declare_family = _DEFAULT_SCHEMA.declare_family
declare_bag = _DEFAULT_SCHEMA.declare_bag
