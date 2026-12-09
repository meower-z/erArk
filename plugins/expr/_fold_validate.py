"""
常量折叠环境、死分支校验与全函数判定（_fold_validate）：
与 Rust plugins/expr/src/fold.rs 中的环境解析、死分支验证及全函数判定逻辑保持严格一致。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from plugins.expr._types import (
    DEFAULT_ROLE,
    ManifestSymbolInfo,
    SymbolKind,
    SymbolScopeError,
    SymbolValue,
    UnboundSymbolError,
    UnknownRoleError,
    UnknownSymbolError,
)
from plugins.expr._values import (
    as_bool_value,
    as_rational_value,
    canonical_key,
    contains_scalar_value,
    parse_symbol_ref,
)


@dataclass(frozen=True, slots=True)
class FoldEnv:
    """常量折叠只读环境，持有角色、符号、已折叠常量、清单声明与回退表。"""

    roles: Mapping[str, Any]
    symbols: Mapping[str, Any]
    folded_consts: Mapping[str, SymbolValue]
    manifest_decls: Mapping[str, ManifestSymbolInfo]
    base_fallbacks: Mapping[str, SymbolValue]
    call_fallbacks: Mapping[str, SymbolValue] | None = None
    preserve_explicit_default_role: bool = False


def exact_spec_key(obj: Any) -> Any:
    """生成区分 bool 与 int 的规格结构化键，防止去重误合并。"""
    if isinstance(obj, tuple):
        return tuple(exact_spec_key(x) for x in obj)
    return (type(obj), obj)


def exact_spec_eq(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    """按精确类型与值判定两个表达式规格元组是否严格相等。"""
    return bool(exact_spec_key(a) == exact_spec_key(b))


def resolve_ref(
    raw: str, env: FoldEnv
) -> (
    tuple[Literal["const"], SymbolValue]
    | tuple[Literal["active"], str, SymbolKind]
):
    """解析符号引用为静态常量或活跃符号的规范键与种类。"""
    role, name = parse_symbol_ref(raw)
    sym = env.symbols.get(name)
    if sym is not None:
        if sym.scope == "global":
            if role is not None:
                raise SymbolScopeError(
                    f"global symbol {name!r} cannot use role prefix {role!r}"
                )
        elif role is not None and role not in env.roles:
            raise UnknownRoleError(role)
        if sym.source[0] == "const":
            return ("const", sym.source[1])
        if name in env.folded_consts:
            return ("const", env.folded_consts[name])
        if (
            env.preserve_explicit_default_role
            and sym.scope == "character"
            and role == DEFAULT_ROLE
        ):
            key = f"{DEFAULT_ROLE}:{name}"
        else:
            key = canonical_key(sym.scope, role, name)
        return ("active", key, sym.kind)

    decl = env.manifest_decls.get(name)
    if decl is not None:
        if not decl.enabled:
            if decl.scope == "global" and role is not None:
                raise SymbolScopeError(
                    f"global symbol {name!r} cannot use role prefix {role!r}"
                )
            if role is not None and role not in env.roles:
                raise UnknownRoleError(role)
            return ("const", decl.absent_value)
        raise UnboundSymbolError(
            f"enabled manifest symbol {name!r} has no registered resolver"
        )

    if env.call_fallbacks is not None and name in env.call_fallbacks:
        val = env.call_fallbacks[name]
    elif name in env.base_fallbacks:
        val = env.base_fallbacks[name]
    else:
        raise UnknownSymbolError(f"unknown symbol {name!r}")

    if role is not None and role not in env.roles:
        raise UnknownRoleError(role)
    return ("const", val)


def _is_role_total(role: str, env: FoldEnv, depth: int = 0) -> bool:
    if depth > 64:
        return False
    spec = env.roles.get(role)
    if spec is None:
        return False
    src = spec.source
    if src[0] == "callback":
        return False
    if src[0] == "char_field":
        return _is_role_total(src[1], env, depth + 1)
    return True


def _is_symbol_ref_total(
    raw: str, env: FoldEnv, *, require_numeric: bool
) -> bool:
    try:
        role, name = parse_symbol_ref(raw)
    except (TypeError, ValueError):
        return False
    sym = env.symbols.get(name)
    if sym is None:
        return True
    if sym.scope == "character":
        eff_role = DEFAULT_ROLE if role is None else role
        if not _is_role_total(eff_role, env):
            return False
    if require_numeric and sym.kind != "rational":
        return False
    tag = sym.source[0]
    if tag in ("bool_callback", "formula_callback", "value_callback"):
        return False
    if tag == "bool_sub_expr":
        return is_total_bool(sym.source[1], env)
    if tag == "formula_sub_expr":
        return is_total_formula(sym.source[1], env)
    return True


def is_total_bool(spec: tuple[Any, ...], env: FoldEnv) -> bool:
    """判定布尔表达式在代数消去中是否为纯全函数。"""
    tag = spec[0]
    if tag == "const":
        return True
    if tag == "not":
        return is_total_bool(spec[1], env)
    if tag in ("and", "or"):
        return all(is_total_bool(item, env) for item in spec[1])
    if tag == "cmp":
        return is_total_formula(spec[2], env) and is_total_formula(spec[3], env)
    if tag in ("attr_eq", "attr_in"):
        return _is_symbol_ref_total(spec[1], env, require_numeric=False)
    return False


def is_total_formula(spec: tuple[Any, ...], env: FoldEnv) -> bool:
    """判定公式表达式在乘零或同分支消去中是否为纯全函数。"""
    tag = spec[0]
    if tag == "const":
        return True
    if tag == "attr":
        return _is_symbol_ref_total(spec[1], env, require_numeric=True)
    if tag in ("callback", "div", "clamp", "jitter", "map_attr"):
        return False
    if tag in ("neg", "abs", "floor", "trunc"):
        return is_total_formula(spec[1], env)
    if tag in ("add", "mul", "min", "max"):
        return all(is_total_formula(item, env) for item in spec[1])
    if tag == "sub":
        return is_total_formula(spec[1], env) and is_total_formula(spec[2], env)
    return (
        is_total_bool(spec[1], env)
        and is_total_formula(spec[2], env)
        and is_total_formula(spec[3], env)
    )


def validate_dead_bool(spec: tuple[Any, ...], env: FoldEnv) -> None:
    """对短路消去的布尔死分支执行符号存在性、角色、作用域与类型校验。"""
    tag = spec[0]
    if tag == "const":
        return
    if tag == "not":
        validate_dead_bool(spec[1], env)
    elif tag in ("and", "or"):
        for item in spec[1]:
            validate_dead_bool(item, env)
    elif tag == "cmp":
        validate_dead_formula(spec[2], env)
        validate_dead_formula(spec[3], env)
    elif tag in ("attr_eq", "attr_in"):
        resolve_ref(spec[1], env)
    elif tag == "attr_contains":
        res = resolve_ref(spec[1], env)
        if res[0] == "const":
            contains_scalar_value(res[1], spec[2])
        elif res[2] not in ("container", "scalar"):
            raise TypeError(
                f"symbol {spec[1]!r} of kind {res[2]!r} does not support contains"
            )
    elif tag in ("map_eq", "map_in", "map_present"):
        if not spec[2]:
            raise ValueError("map path must be non-empty")
    elif tag == "map_has_attr_key":
        return
    else:
        res = resolve_ref(spec[1], env)
        if res[0] == "const":
            as_bool_value(res[1])
        elif res[2] != "bool":
            raise TypeError(
                f"bool callback symbol {spec[1]!r} requires kind 'bool', got {res[2]!r}"
            )


def validate_dead_formula(spec: tuple[Any, ...], env: FoldEnv) -> None:
    """对短路消去的公式死分支执行符号与类型校验，不求值除法与边界。"""
    tag = spec[0]
    if tag == "const":
        return
    if tag in ("attr", "callback"):
        res = resolve_ref(spec[1], env)
        if res[0] == "const":
            as_rational_value(res[1])
        elif res[2] in ("bool", "container"):
            raise TypeError(
                f"formula symbol {spec[1]!r} cannot have kind {res[2]!r}"
            )
    elif tag in ("neg", "abs", "floor", "trunc"):
        validate_dead_formula(spec[1], env)
    elif tag == "jitter":
        if spec[2] > spec[3]:
            raise ValueError("clamp lower bound exceeds upper bound")
        validate_dead_formula(spec[1], env)
    elif tag == "map_attr":
        if not spec[2]:
            raise ValueError("map_attr path must be non-empty")
    elif tag in ("add", "mul"):
        for item in spec[1]:
            validate_dead_formula(item, env)
    elif tag in ("min", "max"):
        if not spec[1]:
            raise ValueError(f"variadic {tag!r} requires at least one operand")
        for item in spec[1]:
            validate_dead_formula(item, env)
    elif tag in ("sub", "div"):
        validate_dead_formula(spec[1], env)
        validate_dead_formula(spec[2], env)
    elif tag == "clamp":
        validate_dead_formula(spec[1], env)
        validate_dead_formula(spec[2], env)
        validate_dead_formula(spec[3], env)
    else:
        validate_dead_bool(spec[1], env)
        validate_dead_formula(spec[2], env)
        validate_dead_formula(spec[3], env)
