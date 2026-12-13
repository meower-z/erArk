"""
内核声明式状态模式列布局
========================
定义双作用域确定性列槽位、族表/兜底表槽位与 SchemaLayout 构建函数，
由 Script.Kernel.schema 复用并对外导出。
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from Script.Kernel.schema import ColumnSpec, TableSpec

type Scope = Literal["character", "global"]

_SCOPES: frozenset[str] = frozenset(("character", "global"))


@dataclass(frozen=True, slots=True)
class ColumnSlot:
    """确定性列布局中单个标量列或结构体字段列的槽位"""

    id: int
    scope: Scope
    table: str
    field: str | None
    spec: "ColumnSpec"
    sparse: bool
    fold: bool
    derived: bool


@dataclass(frozen=True, slots=True)
class TableSlot:
    """确定性列布局中单个族表或兜底表的槽位"""

    id: int
    scope: Scope
    table: str
    spec: "ColumnSpec"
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


def build_scope_layout(
    scope: Scope, specs: Iterable["TableSpec"]
) -> ScopeLayout:
    """按表键升序构造单个作用域的确定性列、族表与兜底表布局"""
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
