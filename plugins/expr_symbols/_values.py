"""
表达式符号名称、值校验、比较与字段解析辅助（_values）：
提供与 Rust expr_symbols 完全一致的符号/角色名校验、值归一化与类型兼容判定。
"""

from __future__ import annotations

from fractions import Fraction
import re
from typing import Any

from plugins.pure_expr import ScalarValue

from plugins.expr_symbols._types import (
    DEFAULT_ROLE,
    ActionField,
    AdjusterMode,
    ExprSymbolsError,
    SymbolKind,
    SymbolScope,
    SymbolValue,
)

_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*\Z", re.ASCII)
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9_.]+\Z", re.ASCII)

_ACTION_DEFAULT_KIND: dict[str, SymbolKind] = {
    "who": "scalar",
    "action_id": "scalar",
    "start": "rational",
    "duration": "rational",
    "status": "scalar",
    "interrupted_at": "scalar",
    "end_settled": "bool",
    "end_time": "rational",
    "elapsed": "rational",
}

_ACTION_COMPAT_KINDS: dict[str, frozenset[SymbolKind]] = {
    "who": frozenset(("scalar",)),
    "action_id": frozenset(("scalar",)),
    "status": frozenset(("scalar",)),
    "interrupted_at": frozenset(("scalar",)),
    "start": frozenset(("rational", "scalar")),
    "duration": frozenset(("rational", "scalar")),
    "end_time": frozenset(("rational", "scalar")),
    "elapsed": frozenset(("rational", "scalar")),
    "end_settled": frozenset(("bool", "scalar")),
}


def validate_symbol_name(name: Any) -> str:
    """校验符号或槽位名称符合 ASCII [a-zA-Z0-9_.] 且不含首尾点或连续点。"""
    if not isinstance(name, str):
        raise TypeError(f"symbol name must be str, got {type(name).__name__}")
    raw = str.__str__(name)
    if not raw:
        raise ExprSymbolsError("symbol name cannot be empty")
    if raw.startswith(".") or raw.endswith(".") or ".." in raw:
        raise ExprSymbolsError(
            f"invalid symbol name {raw!r}: cannot start/end with '.' or contain '..'"
        )
    if _SYMBOL_RE.match(raw) is None:
        raise ExprSymbolsError(
            f"invalid symbol name {raw!r}: allowed ASCII [a-zA-Z0-9_.]"
        )
    return raw


def validate_role_name(role: Any) -> str:
    """校验角色槽位名称符合 ASCII [a-z][a-z0-9_]*。"""
    if not isinstance(role, str):
        raise TypeError(f"role name must be str, got {type(role).__name__}")
    raw = str.__str__(role)
    if _ROLE_RE.match(raw) is None:
        raise ExprSymbolsError(
            f"invalid role name {raw!r}: must match [a-z][a-z0-9_]*"
        )
    return raw


def parse_symbol_ref(raw: Any) -> tuple[str | None, str]:
    """解析可选带 role: 前缀的符号引用，返回 (role_or_none, symbol_name)。"""
    if not isinstance(raw, str):
        raise TypeError(
            f"symbol reference must be str, got {type(raw).__name__}"
        )
    parts = str.__str__(raw).split(":")
    if len(parts) == 1:
        return (None, validate_symbol_name(parts[0]))
    if len(parts) == 2:
        return (validate_role_name(parts[0]), validate_symbol_name(parts[1]))
    raise ExprSymbolsError(
        f"invalid symbol reference {raw!r}: multiple ':' separators"
    )


def canonical_key(scope: SymbolScope, role: str | None, name: str) -> str:
    """按作用域与角色生成规范缓存与表达式键（默认 actor 不加前缀）。"""
    if scope == "global" or role is None or role == DEFAULT_ROLE:
        return name
    return f"{role}:{name}"


def normalize_field_path(path: Any) -> tuple[str, ...]:
    """校验并规范化非空字符串路径元组，允许单个字符串或字符串序列。"""
    if isinstance(path, str):
        seg = str.__str__(path)
        if not seg:
            raise ExprSymbolsError("field path segment cannot be empty")
        return (seg,)
    if not isinstance(path, (tuple, list)):
        raise TypeError("field path must be str or sequence of str")
    if not path:
        raise ExprSymbolsError("field path cannot be empty")
    out: list[str] = []
    for item in path:
        if not isinstance(item, str):
            raise TypeError("field path segments must be str")
        seg = str.__str__(item)
        if not seg:
            raise ExprSymbolsError("field path segment cannot be empty")
        out.append(seg)
    return tuple(out)


def check_scalar_strict(val: Any) -> ScalarValue:
    """严格校验容器内部标量元素，仅允许 None、bool、int、str。"""
    if val is None:
        return None
    if isinstance(val, bool):
        return bool(val)
    if isinstance(val, int):
        return int(val)
    if isinstance(val, str):
        return str.__str__(val)
    raise TypeError(
        f"expected scalar value (None, bool, int, or str), got {type(val).__name__}"
    )


def _scalar_sort_key(val: ScalarValue) -> tuple[int, Any]:
    if val is None:
        return (0, 0)
    if isinstance(val, bool):
        return (1, int(val))
    if isinstance(val, int):
        return (2, val)
    return (3, val)


def normalize_symbol_value(value: Any) -> SymbolValue:
    """规范化符号值，严格拒绝 float 与嵌套非标量容器，无序集合按确定性顺序规整。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        raise TypeError(
            "float is not allowed in deterministic expression symbols"
        )
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, Fraction):
        return Fraction(value.numerator, value.denominator)
    if isinstance(value, (tuple, list)):
        return tuple(check_scalar_strict(item) for item in value)
    if isinstance(value, (set, frozenset)):
        items = [check_scalar_strict(item) for item in value]
        items.sort(key=_scalar_sort_key)
        return tuple(items)
    raise TypeError(f"unsupported symbol value type {type(value).__name__}")


def infer_symbol_kind(value: SymbolValue) -> SymbolKind:
    """根据已规范化的符号值推断默认 SymbolKind。"""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, Fraction)):
        return "rational"
    return "container" if isinstance(value, tuple) else "scalar"


def symbol_value_type_name(value: SymbolValue) -> str:
    """返回与 Rust SymbolValue::type_name 一致的类型名称。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, Fraction):
        return "rational"
    return "str" if isinstance(value, str) else "seq"


def symbol_value_matches_kind(value: SymbolValue, kind: SymbolKind) -> bool:
    """检查符号值是否满足声明的 SymbolKind 约束。"""
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "rational":
        return (
            isinstance(value, int) and not isinstance(value, bool)
        ) or isinstance(value, Fraction)
    if kind == "scalar":
        return value is None or isinstance(value, (bool, int, str))
    return isinstance(value, tuple) if kind == "container" else False


def symbol_values_compatible_eq(a: SymbolValue, b: SymbolValue) -> bool:
    """与 Rust numeric_compatible_eq 一致的符号值等价比较（区分 bool 与 int）。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, int) and isinstance(b, Fraction):
        return b.denominator == 1 and b.numerator == a
    if isinstance(a, Fraction) and isinstance(b, int):
        return a.denominator == 1 and a.numerator == b
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(
            type(x) is type(y) and x == y for x, y in zip(a, b, strict=True)
        )
    return type(a) is type(b) and a == b


def as_bool_value(value: SymbolValue) -> bool:
    """提取布尔符号值，非布尔时抛出 TypeError。"""
    if isinstance(value, bool):
        return value
    raise TypeError(
        f"expected bool symbol value, got {symbol_value_type_name(value)}"
    )


def as_rational_value(value: SymbolValue) -> Fraction:
    """提取有理数或整数符号值为精确 Fraction，非数值时抛出 TypeError。"""
    if isinstance(value, bool):
        raise TypeError("expected rational/int symbol value, got bool")
    if isinstance(value, int):
        return Fraction(value, 1)
    if isinstance(value, Fraction):
        return value
    raise TypeError(
        f"expected rational/int symbol value, got {symbol_value_type_name(value)}"
    )


def eq_scalar_value(value: SymbolValue, target: ScalarValue) -> bool:
    """与 Rust SymbolValue::eq_scalar 一致的标量等值判定。"""
    if isinstance(value, tuple):
        return False
    if isinstance(value, Fraction):
        return value.denominator == 1 and bool(value.numerator == target)
    return bool(value == target)


def contains_scalar_value(value: SymbolValue, target: ScalarValue) -> bool:
    """与 Rust SymbolValue::contains_scalar 一致的容器或子串包含判定。"""
    if isinstance(value, tuple):
        return any(bool(item == target) for item in value)
    if isinstance(value, str):
        if isinstance(target, str):
            return target in value
        raise TypeError("string containment requires a str needle")
    raise TypeError(
        f"cannot check containment on {symbol_value_type_name(value)} value"
    )


_ACTION_FIELD_MAP: dict[str, ActionField] = {
    "who": "who",
    "action_id": "action_id",
    "start": "start",
    "duration": "duration",
    "status": "status",
    "interrupted_at": "interrupted_at",
    "end_settled": "end_settled",
    "end_time": "end_time",
    "elapsed": "elapsed",
}


def parse_action_field(field: Any) -> ActionField:
    """校验角色行动字段名并返回标准字面量。"""
    if not isinstance(field, str):
        raise TypeError(f"action field must be str, got {type(field).__name__}")
    raw = str.__str__(field)
    parsed = _ACTION_FIELD_MAP.get(raw)
    if parsed is None:
        raise ExprSymbolsError(f"unknown action field {raw!r}")
    return parsed


def action_field_default_kind(field: ActionField) -> SymbolKind:
    """返回指定行动字段的默认 SymbolKind。"""
    return _ACTION_DEFAULT_KIND[field]


def action_field_compatible(field: ActionField, kind: SymbolKind) -> bool:
    """检查行动字段与声明的 SymbolKind 是否兼容。"""
    return kind in _ACTION_COMPAT_KINDS[field]


def parse_adjuster_mode(mode: Any) -> AdjusterMode:
    """解析调节槽位模式，兼容 mul/multiplicative 与 add/additive。"""
    if not isinstance(mode, str):
        raise TypeError(f"adjuster mode must be str, got {type(mode).__name__}")
    raw = str.__str__(mode)
    if raw in ("mul", "multiplicative"):
        return "mul"
    if raw in ("add", "additive"):
        return "add"
    raise ExprSymbolsError(f"unknown adjuster mode {raw!r}")
