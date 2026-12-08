"""
表达式符号核心类型、异常层级与角色解析器声明（_types）：
定义符号种类、作用域、异常层级、Rust 错误码映射与冻结元数据数据类。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from plugins.pure_expr import ScalarValue

DEFAULT_ROLE = "actor"
""" 默认角色槽位名称 """

type SymbolKind = Literal["bool", "rational", "scalar", "container"]
type SymbolScope = Literal["character", "global"]
type AdjusterMode = Literal["mul", "add"]
type ActionField = Literal[
    "who",
    "action_id",
    "start",
    "duration",
    "status",
    "interrupted_at",
    "end_settled",
    "end_time",
    "elapsed",
]
type SymbolValue = (
    None | bool | int | Fraction | str | tuple[ScalarValue, ...]
)
type SymbolCallbackFn = Callable[[Any, str | None], Any]
type RoleCallbackFn = Callable[[Any], str | None]


class _UnsetSentinel:
    """表示可选参数未显式传入的内部哨兵类型。"""

    __slots__ = ()

    def __repr__(self) -> str:
        """返回可读的哨兵表示。"""
        return "<UNSET>"


UNSET = _UnsetSentinel()
""" 表示缺省值或默认值参数未显式指定的哨兵常量 """

ACTION_FIELDS: frozenset[str] = frozenset(
    (
        "who",
        "action_id",
        "start",
        "duration",
        "status",
        "interrupted_at",
        "end_settled",
        "end_time",
        "elapsed",
    )
)
""" 支持的角色行动字段名集合 """

VALID_KINDS: frozenset[str] = frozenset(
    ("bool", "rational", "scalar", "container")
)
VALID_SCOPES: frozenset[str] = frozenset(("character", "global"))


class ExprSymbolsError(ValueError):
    """表达式符号系统基础异常。"""


class UnknownSymbolError(ExprSymbolsError):
    """引用了未注册且无清单或回退声明的符号或槽位。"""


class UnboundSymbolError(ExprSymbolsError):
    """清单已启用该符号所属插件，但未注册对应运行时解析器。"""


class DuplicateSymbolError(ExprSymbolsError):
    """重复注册同名符号或与禁用清单声明冲突。"""


class MissingAbsentValueError(ExprSymbolsError):
    """注册符号时未提供静态 absent_value 且无已启用清单缺省值可继承。"""


class UnknownRoleError(ExprSymbolsError):
    """引用或绑定了未注册的角色槽位名称。"""


class MissingRoleError(ExprSymbolsError):
    """求值时必需的角色槽位未能解析出有效在场角色。"""


class SymbolScopeError(ExprSymbolsError):
    """符号作用域与角色前缀或数据源不匹配。"""


class CyclicSymbolError(ExprSymbolsError):
    """角色依赖图或子表达式符号依赖图存在环路。"""


class SlotConflictError(ExprSymbolsError):
    """角色、调节槽位模式、回退值或清单声明发生冲突。"""


_RUST_ERROR_MAP: dict[str, type[ExprSymbolsError]] = {
    "unknown_symbol": UnknownSymbolError,
    "unbound_symbol": UnboundSymbolError,
    "duplicate_symbol": DuplicateSymbolError,
    "missing_absent_value": MissingAbsentValueError,
    "unknown_role": UnknownRoleError,
    "missing_role": MissingRoleError,
    "symbol_scope": SymbolScopeError,
    "cyclic_symbol": CyclicSymbolError,
    "slot_conflict": SlotConflictError,
    "invalid_spec": ExprSymbolsError,
}


def translate_rust_error(exc: ValueError) -> ExprSymbolsError | None:
    """将 Rust 桥接层抛出的 (code, message) ValueError 映射为对应领域异常。"""
    args = exc.args
    if len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], str):
        cls = _RUST_ERROR_MAP.get(args[0])
        if cls is not None:
            return cls(args[1])
    return None


@dataclass(frozen=True, slots=True)
class TrackedCallbackInfo:
    """已登记的受追踪 Python 逃生舱回调元数据。"""

    symbol_or_role: str
    callback_name: str
    target_kind: Literal["bool", "formula", "value", "role"]
    owner_plugin: str | None
    scope: SymbolScope | None
    reason: str


@dataclass(frozen=True, slots=True)
class QueryStats:
    """单次符号查询会话的缓存与回调统计计数。"""

    cache_hits: int
    cache_misses: int
    callback_calls: int
    role_resolutions: int


@dataclass(frozen=True, slots=True)
class ManifestSymbolInfo:
    """来自插件清单 [extensions.expr_symbols] 的符号缺省值声明。"""

    name: str
    plugin_id: str
    enabled: bool
    absent_value: SymbolValue
    scope: SymbolScope | None = None


@dataclass(frozen=True, slots=True)
class RoleResolver:
    """角色槽位解析来源声明，支持显式绑定、状态字段读取与受追踪回调。"""

    source_spec: tuple[Any, ...]
    callback_fn: RoleCallbackFn | None = None
    callback_name: str | None = None
    owner_plugin: str | None = None
    reason: str = ""

    @classmethod
    def explicit(cls) -> RoleResolver:
        """构造仅由查询入参显式绑定的角色来源。"""
        return cls(source_spec=("explicit",))

    @classmethod
    def global_field(cls, *path: str) -> RoleResolver:
        """构造从全局状态 data 指定路径读取角色 ID 的角色来源。"""
        from plugins.expr_symbols._values import normalize_field_path

        return cls(source_spec=("global_field", normalize_field_path(path)))

    @classmethod
    def index_field(cls, *path: str) -> RoleResolver:
        """构造从派生索引 index 指定路径读取角色 ID 的角色来源。"""
        from plugins.expr_symbols._values import normalize_field_path

        return cls(source_spec=("index_field", normalize_field_path(path)))

    @classmethod
    def char_field(cls, from_role: str, *path: str) -> RoleResolver:
        """构造从另一角色数据指定路径级联读取角色 ID 的角色来源。"""
        from plugins.expr_symbols._values import (
            normalize_field_path,
            validate_role_name,
        )

        return cls(
            source_spec=(
                "char_field",
                validate_role_name(from_role),
                normalize_field_path(path),
            )
        )

    @classmethod
    def callback(
        cls,
        fn: RoleCallbackFn,
        *,
        name: str | None = None,
        owner_plugin: str | None = None,
        reason: str = "",
    ) -> RoleResolver:
        """构造受追踪的 Python 角色解析回调来源。"""
        if not callable(fn):
            raise TypeError("role callback must be callable")
        if name is not None:
            if not isinstance(name, str) or not name:
                raise ExprSymbolsError(
                    "role callback name must be non-empty str"
                )
            cb_name: str | None = str.__str__(name)
        else:
            cb_name = None
        return cls(
            source_spec=("callback", cb_name),
            callback_fn=fn,
            callback_name=cb_name,
            owner_plugin=owner_plugin,
            reason=reason,
        )
