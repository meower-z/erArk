"""
内核玩法契约强类型字段、映射表与索引描述符
==========================================
定义封闭六种 ValueKind（严禁 BAG）、边界校验与夹紧、
按 ScopeLayout 缓存槽位的 CharacterField / GlobalField / CharacterMap / GlobalMap
与 IndexDef / WatchTarget。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum as PyEnum
from fractions import Fraction
import math
from typing import TYPE_CHECKING, Any, Literal, cast

from Script.Kernel._contract_changes import (
    FieldAdd,
    FieldSet,
    MapDelete,
    MapPut,
    NumericBound,
)
from Script.Kernel._world_encoding import NUM_SCALE as NUM_SCALE
from Script.Kernel.schema import (
    Bool,
    ColumnKind,
    ColumnSpec,
    Enum,
    Int,
    Num,
    ScopeLayout,
    TableSpec,
    Time,
    Vec,
)
from Script.Kernel.state import EMPTY_DATA, JSON, frozen
from Script.Kernel.world_views import Slot

if TYPE_CHECKING:
    from Script.Kernel._contract_view import BaseView

type EventScope = Literal["global", "per-protagonist"]


class ValueKind(PyEnum):
    """契约允许的封闭六种列值类型（严格禁止 BAG）"""

    INT = "int"
    BOOL = "bool"
    TIME = "time"
    ENUM = "enum"
    NUM = "num"
    VEC = "vec"


_KIND_TO_SCHEMA: dict[ValueKind, ColumnKind] = {
    ValueKind.INT: ColumnKind.INT,
    ValueKind.BOOL: ColumnKind.BOOL,
    ValueKind.TIME: ColumnKind.TIME,
    ValueKind.ENUM: ColumnKind.ENUM,
    ValueKind.NUM: ColumnKind.NUM,
    ValueKind.VEC: ColumnKind.VEC,
}

_ADDABLE_KINDS: frozenset[ColumnKind] = frozenset(
    (ColumnKind.INT, ColumnKind.NUM, ColumnKind.TIME)
)

_VEC_ITEM_SPECS: dict[ColumnKind, ColumnSpec] = {
    ColumnKind.INT: Int(0),
    ColumnKind.BOOL: Bool(False),
    ColumnKind.TIME: Time(None),
    ColumnKind.ENUM: Enum(None),
    ColumnKind.NUM: Num(0),
}


def _require_finite_number(value: object, label: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{label} must be finite, got {value!r}")


def _validate_nested_vec_item(value: object) -> None:
    if isinstance(value, Mapping):
        raise TypeError(f"BAG mapping is forbidden inside VEC: {value!r}")
    if isinstance(value, tuple | list):
        for elem in value:
            _validate_nested_vec_item(elem)
        return
    if value is None or isinstance(value, bool | int | str | Fraction):
        return
    if isinstance(value, float):
        _require_finite_number(value, "VEC element")
        return
    raise TypeError(f"unsupported VEC element {value!r}")


class _WatchSentinel:
    __slots__ = ("kind",)

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def __repr__(self) -> str:
        return f"WATCH_{self.kind.upper()}"


WATCH_CLOCK = _WatchSentinel("clock")
WATCH_ROSTER = _WatchSentinel("roster")
WATCH_ACTIONS = _WatchSentinel("actions")


def build_column_spec(
    kind: ValueKind,
    default: JSON,
    *,
    scale: int = 1,
    enum_values: Sequence[int | str] | None = None,
    item_kind: ValueKind | None = None,
    max_len: int | None = None,
) -> ColumnSpec:
    """按契约 ValueKind 构造底层 Schema ColumnSpec，显式拒绝 BAG"""
    if not isinstance(kind, ValueKind):
        raise TypeError(f"kind must be ValueKind, got {kind!r}")
    if kind is ValueKind.INT:
        spec = Int(cast(Any, default))
    elif kind is ValueKind.BOOL:
        spec = Bool(cast(Any, default))
    elif kind is ValueKind.TIME:
        spec = Time(cast(Any, default))
    elif kind is ValueKind.ENUM:
        spec = Enum(cast(Any, default), table=enum_values)
    elif kind is ValueKind.NUM:
        spec = Num(cast(Any, default), scale=scale)
    else:
        if item_kind is None or not isinstance(item_kind, ValueKind):
            raise TypeError("VEC requires item_kind: ValueKind")
        if not isinstance(default, tuple | list):
            raise TypeError(f"VEC default must be a sequence, got {default!r}")
        spec = Vec(_KIND_TO_SCHEMA[item_kind], max_len=max_len, default=default)
    validate_column_value(spec, spec.default)
    return spec


def _check_num_value(column: ColumnSpec, value: object, label: str) -> None:
    if column.kind in (ColumnKind.INT, ColumnKind.TIME):
        if type(value) is not int:
            raise TypeError(f"{label} for {column.kind.name} must be int")
    elif column.scale > 1:
        if type(value) is not int:
            raise TypeError(f"scaled NUM {label} must be scaled int")
    elif type(value) is bool or not isinstance(value, int | float | Fraction):
        raise TypeError(f"NUM {label} must be numeric, got {value!r}")
    else:
        _require_finite_number(value, f"NUM {label}")


def _check_numeric_bound(
    column: ColumnSpec, bound: NumericBound | None, label: str
) -> None:
    if bound is None:
        return
    if column.kind not in _ADDABLE_KINDS:
        raise ValueError(f"{label} applies only to INT, NUM, or TIME columns")
    _check_num_value(column, bound, label)


def validate_column_value(
    column: ColumnSpec,
    value: JSON,
    *,
    min_value: NumericBound | None = None,
    max_value: NumericBound | None = None,
) -> JSON:
    """校验值是否匹配列类型与声明边界，返回冻结后的值"""
    kind = column.kind
    if kind is ColumnKind.INT:
        if type(value) is not int:
            raise TypeError(f"expected int, got {value!r}")
    elif kind is ColumnKind.BOOL:
        if type(value) is not bool:
            raise TypeError(f"expected bool, got {value!r}")
    elif kind is ColumnKind.TIME:
        if value is not None and type(value) is not int:
            raise TypeError(f"expected int or None for TIME, got {value!r}")
    elif kind is ColumnKind.ENUM:
        if value is not None and type(value) not in (int, str):
            raise TypeError(f"expected ENUM int/str/None, got {value!r}")
        if isinstance(column.table, tuple) and value is not None:
            if value not in column.table:
                raise ValueError(f"ENUM value {value!r} not in {column.table}")
    elif kind is ColumnKind.NUM:
        _check_num_value(column, value, "value")
    elif kind is ColumnKind.VEC:
        if not isinstance(value, tuple | list):
            raise TypeError(f"expected sequence for VEC, got {value!r}")
        if column.max_len is not None and len(value) > column.max_len:
            raise ValueError(
                f"VEC length {len(value)} exceeds max_len {column.max_len}"
            )
        item_spec = (
            None
            if column.item_kind is None
            else _VEC_ITEM_SPECS.get(column.item_kind)
        )
        if item_spec is not None:
            for item in value:
                validate_column_value(item_spec, item)
        elif column.item_kind is ColumnKind.VEC:
            for item in value:
                if not isinstance(item, tuple | list):
                    raise TypeError(
                        f"expected nested sequence for VEC, got {item!r}"
                    )
                _validate_nested_vec_item(item)
        else:
            raise TypeError(f"unsupported VEC item_kind {column.item_kind!r}")
    else:
        raise TypeError(f"unsupported contract column kind {kind!r}")
    if value is not None and isinstance(value, int | float | Fraction):
        if min_value is not None and value < min_value:
            raise ValueError(f"value {value!r} below min_value {min_value!r}")
        if max_value is not None and value > max_value:
            raise ValueError(f"value {value!r} above max_value {max_value!r}")
    return frozen(value)


def clamp_numeric(
    value: NumericBound,
    min_value: NumericBound | None,
    max_value: NumericBound | None,
) -> NumericBound:
    """将数值夹紧至声明的闭区间 [min_value, max_value]"""
    _require_finite_number(value, "numeric value")
    if min_value is not None and value < min_value:
        value = min_value
    if max_value is not None and value > max_value:
        value = max_value
    return value


def _validate_add_delta(column: ColumnSpec, delta: NumericBound) -> None:
    if column.kind not in _ADDABLE_KINDS:
        raise TypeError(f"add() is not supported on {column.kind.name} columns")
    _check_num_value(column, delta, "delta")


def _require_non_empty_str(value: str, label: str) -> None:
    if type(value) is not str or not value:
        raise TypeError(f"{label} must be non-empty str, got {value!r}")


class _FieldBase:
    __slots__ = (
        "owner",
        "key",
        "scope",
        "column",
        "min_value",
        "max_value",
        "_bound",
    )

    def __init__(
        self,
        owner: str,
        key: str,
        scope: Literal["character", "global"],
        column: ColumnSpec,
        min_value: NumericBound | None,
        max_value: NumericBound | None,
    ) -> None:
        _check_numeric_bound(column, min_value, "min_value")
        _check_numeric_bound(column, max_value, "max_value")
        if (
            min_value is not None
            and max_value is not None
            and min_value > max_value
        ):
            raise ValueError("min_value must not exceed max_value")
        validate_column_value(
            column,
            column.default,
            min_value=min_value,
            max_value=max_value,
        )
        self.owner = owner
        self.key = key
        self.scope = scope
        self.column = column
        self.min_value = min_value
        self.max_value = max_value
        self._bound: tuple[ScopeLayout | None, int | None] = (None, None)

    @property
    def default(self) -> JSON:
        """返回字段声明的冻结默认值"""
        return self.column.default

    def slot(self, layout: ScopeLayout) -> int | None:
        """按 ScopeLayout 身份缓存并返回标量列槽位号"""
        bound, slot_id = self._bound
        if bound is not layout:
            slot_id = layout.column_index.get((self.key, None))
            self._bound = (layout, slot_id)
        return slot_id

    def to_table_spec(self) -> TableSpec:
        """生成对应的内核 Schema 标量表规格"""
        return TableSpec(
            key=self.key,
            scope=self.scope,
            shape="scalar",
            default=self.column.default,
            column=self.column,
            sparse=True,
        )


class CharacterField(_FieldBase):
    """归属单个插件的角色作用域强类型标量字段描述符"""

    __slots__ = ()

    def __init__(
        self,
        owner: str,
        key: str,
        column: ColumnSpec,
        min_value: NumericBound | None = None,
        max_value: NumericBound | None = None,
    ) -> None:
        super().__init__(owner, key, "character", column, min_value, max_value)

    def set(self, who: str, value: JSON) -> FieldSet:
        """构造设置角色字段值的不可变变更"""
        _require_non_empty_str(who, "who")
        checked = validate_column_value(
            self.column,
            value,
            min_value=self.min_value,
            max_value=self.max_value,
        )
        return FieldSet(self.owner, self, who, checked)

    def add(self, who: str, delta: NumericBound) -> FieldAdd:
        """构造累加角色数值字段并按操作夹紧边界的不可变变更"""
        _require_non_empty_str(who, "who")
        _validate_add_delta(self.column, delta)
        return FieldAdd(self.owner, self, who, delta)


class GlobalField(_FieldBase):
    """归属单个插件的全局作用域强类型标量字段描述符"""

    __slots__ = ()

    def __init__(
        self,
        owner: str,
        key: str,
        column: ColumnSpec,
        min_value: NumericBound | None = None,
        max_value: NumericBound | None = None,
    ) -> None:
        super().__init__(owner, key, "global", column, min_value, max_value)

    def set(self, value: JSON) -> FieldSet:
        """构造设置全局字段值的不可变变更"""
        checked = validate_column_value(
            self.column,
            value,
            min_value=self.min_value,
            max_value=self.max_value,
        )
        return FieldSet(self.owner, self, None, checked)

    def add(self, delta: NumericBound) -> FieldAdd:
        """构造累加全局数值字段并按操作夹紧边界的不可变变更"""
        _validate_add_delta(self.column, delta)
        return FieldAdd(self.owner, self, None, delta)


class _MapBase:
    __slots__ = ("owner", "key", "scope", "value_column", "_bound")

    def __init__(
        self,
        owner: str,
        key: str,
        scope: Literal["character", "global"],
        value_column: ColumnSpec,
    ) -> None:
        self.owner = owner
        self.key = key
        self.scope = scope
        self.value_column = value_column
        self._bound: tuple[ScopeLayout | None, int | None] = (None, None)

    def slot(self, layout: ScopeLayout) -> int | None:
        """按 ScopeLayout 身份缓存并返回族表槽位号"""
        bound, slot_id = self._bound
        if bound is not layout:
            slot_id = layout.family_index.get(self.key)
            self._bound = (layout, slot_id)
        return slot_id

    def to_table_spec(self) -> TableSpec:
        """生成对应的内核 Schema 族表规格"""
        return TableSpec(
            key=self.key,
            scope=self.scope,
            shape="family",
            default=EMPTY_DATA,
            value=self.value_column,
            sparse=True,
        )


class CharacterMap(_MapBase):
    """归属单个插件的角色作用域强类型映射表描述符"""

    __slots__ = ()

    def __init__(self, owner: str, key: str, value_column: ColumnSpec) -> None:
        super().__init__(owner, key, "character", value_column)

    def put(self, who: str, subkey: str, value: JSON) -> MapPut:
        """构造写入角色映射表子键的不可变变更"""
        _require_non_empty_str(who, "who")
        _require_non_empty_str(subkey, "subkey")
        checked = validate_column_value(self.value_column, value)
        return MapPut(self.owner, self, who, subkey, checked)

    def delete(self, who: str, subkey: str) -> MapDelete:
        """构造删除角色映射表子键的不可变变更"""
        _require_non_empty_str(who, "who")
        _require_non_empty_str(subkey, "subkey")
        return MapDelete(self.owner, self, who, subkey)


class GlobalMap(_MapBase):
    """归属单个插件的全局作用域强类型映射表描述符"""

    __slots__ = ()

    def __init__(self, owner: str, key: str, value_column: ColumnSpec) -> None:
        super().__init__(owner, key, "global", value_column)

    def put(self, subkey: str, value: JSON) -> MapPut:
        """构造写入全局映射表子键的不可变变更"""
        _require_non_empty_str(subkey, "subkey")
        checked = validate_column_value(self.value_column, value)
        return MapPut(self.owner, self, None, subkey, checked)

    def delete(self, subkey: str) -> MapDelete:
        """构造删除全局映射表子键的不可变变更"""
        _require_non_empty_str(subkey, "subkey")
        return MapDelete(self.owner, self, None, subkey)


@dataclass(frozen=True, slots=True)
class IndexDef:
    """插件声明的派生索引规格：build 为规范真源，update 为可选增量维护"""

    owner: str
    key: str
    sources: tuple["WatchTarget", ...]
    build: Callable[["BaseView"], JSON]
    update: Callable[["BaseView", JSON, frozenset[Slot]], JSON] | None = None


type WatchTarget = (
    _WatchSentinel
    | CharacterField
    | GlobalField
    | CharacterMap
    | GlobalMap
    | IndexDef
    | str
)
type AnyField = CharacterField | GlobalField
type AnyMap = CharacterMap | GlobalMap
