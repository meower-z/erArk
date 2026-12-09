"""
纯 Python 符号源校验与依赖图环路检测辅助（_eval_graph）：
负责校验符号来源、检测角色依赖图环路及子表达式符号拓扑排序。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from plugins.expr._fallback import (
    validate_bool_spec,
    validate_formula_spec,
)
from plugins.expr._types import (
    CyclicSymbolError,
    ExprSymbolsError,
    SymbolKind,
    SymbolScope,
    SymbolScopeError,
    SymbolValue,
    UnknownRoleError,
)
from plugins.expr._values import (
    action_field_compatible,
    normalize_field_path,
    normalize_symbol_value,
    parse_action_field,
    parse_symbol_ref,
    symbol_value_matches_kind,
    symbol_value_type_name,
)

MISSING_SENTINEL = object()
""" 映射查找缺失哨兵常量 """


def walk_mapping(root: Any, path: tuple[str, ...]) -> tuple[bool, SymbolValue]:
    """沿路径读取映射或持久化映射的值，命中返回 (True, value)，否则 (False, None)。"""
    cur = root
    for idx, seg in enumerate(path):
        get_fn = getattr(cur, "get", None)
        if not callable(get_fn):
            return (False, None)
        nxt = get_fn(seg, MISSING_SENTINEL)
        if nxt is MISSING_SENTINEL:
            return (False, None)
        if idx + 1 == len(path):
            return (True, normalize_symbol_value(nxt))
        cur = nxt
    return (False, None)


def has_character(gs: Any, who: str) -> bool:
    """兼容 RustGameState 与 Python GameState/TrackedGameState 的角色存在性判断。"""
    fn = getattr(gs, "contains_character", None)
    return bool(fn(who)) if callable(fn) else bool(who in gs.characters)


def get_character(gs: Any, who: str) -> Any:
    """兼容 RustGameState 与 Python GameState/TrackedGameState 的角色读取。"""
    fn = getattr(gs, "contains_character", None)
    if callable(fn):
        return gs.character(who) if fn(who) else MISSING_SENTINEL
    return gs.characters.get(who, MISSING_SENTINEL)


def extract_role_id(found: bool, val: SymbolValue, role: str) -> str | None:
    """将状态字段值校验并提取为角色 ID 字符串或 None。"""
    if not found or val is None:
        return None
    if isinstance(val, str):
        return val
    raise TypeError(
        f"role {role!r} field must resolve to str or null, "
        f"got {symbol_value_type_name(val)}"
    )


@dataclass(frozen=True, slots=True)
class RoleSlot:
    """已校验的角色槽位规格。"""

    name: str
    source: tuple[Any, ...]
    allow_missing: bool


@dataclass(slots=True)
class SymbolDef:
    """已校验的符号定义（编译期可将子表达式折叠为常量）。"""

    name: str
    kind: SymbolKind
    scope: SymbolScope
    absent_value: SymbolValue
    source: tuple[Any, ...]
    owner_plugin: str | None


@dataclass(frozen=True, slots=True)
class UnionClause:
    """开放联合条件单条贡献子句。"""

    spec: tuple[Any, ...]
    priority: int
    order: int
    plugin_id: str | None


@dataclass(frozen=True, slots=True)
class AdjusterTerm:
    """公式调节槽位单条贡献项。"""

    spec: tuple[Any, ...]
    priority: int
    order: int
    plugin_id: str | None


def validate_symbol_source(sym: SymbolDef) -> None:
    """校验符号来源与作用域、种类及默认值的一致性。"""
    src = sym.source
    tag = src[0]
    if tag == "const":
        if not symbol_value_matches_kind(src[1], sym.kind):
            raise TypeError(
                f"const symbol {sym.name!r} value "
                f"({symbol_value_type_name(src[1])}) does not match kind {sym.kind!r}"
            )
    elif tag == "char_data":
        if sym.scope != "character":
            raise SymbolScopeError(
                f"char_data symbol {sym.name!r} requires 'character' scope"
            )
        normalize_field_path(src[1])
        if len(src) == 3 and not symbol_value_matches_kind(src[2], sym.kind):
            raise TypeError(
                f"char_data symbol {sym.name!r} default does not match kind {sym.kind!r}"
            )
    elif tag == "char_action":
        if sym.scope != "character":
            raise SymbolScopeError(
                f"char_action symbol {sym.name!r} requires 'character' scope"
            )
        field = parse_action_field(src[1])
        if not action_field_compatible(field, sym.kind):
            raise TypeError(
                f"char_action field {field!r} incompatible with kind {sym.kind!r}"
            )
    elif tag in ("global_data", "index_data"):
        if sym.scope != "global":
            raise SymbolScopeError(
                f"global/index data symbol {sym.name!r} requires 'global' scope"
            )
        normalize_field_path(src[1])
        if len(src) == 3 and not symbol_value_matches_kind(src[2], sym.kind):
            raise TypeError(
                f"symbol {sym.name!r} default does not match kind {sym.kind!r}"
            )
    elif tag == "clock":
        if sym.scope != "global":
            raise SymbolScopeError(
                f"clock symbol {sym.name!r} requires 'global' scope"
            )
        if sym.kind not in ("rational", "scalar"):
            raise TypeError(
                f"clock symbol {sym.name!r} requires 'rational' or 'scalar' kind"
            )
    elif tag == "bool_sub_expr":
        if sym.kind != "bool":
            raise TypeError(f"bool_sub_expr {sym.name!r} requires 'bool' kind")
        validate_bool_spec(src[1], 1)
    elif tag == "formula_sub_expr":
        if sym.kind != "rational":
            raise TypeError(
                f"formula_sub_expr {sym.name!r} requires 'rational' kind"
            )
        validate_formula_spec(src[1], 1)
    elif tag in ("bool_callback", "formula_callback", "value_callback"):
        if tag == "bool_callback" and sym.kind != "bool":
            raise TypeError(f"bool_callback {sym.name!r} requires 'bool' kind")
        if tag == "formula_callback" and sym.kind != "rational":
            raise TypeError(
                f"formula_callback {sym.name!r} requires 'rational' kind"
            )
        if not isinstance(src[1], str) or not src[1]:
            raise ExprSymbolsError(
                f"{tag} symbol {sym.name!r} callback_name cannot be empty"
            )
    else:
        raise ExprSymbolsError(f"unknown symbol source tag {tag!r}")


def validate_role_graph(roles: Mapping[str, RoleSlot]) -> None:
    """校验角色依赖目标存在且角色依赖图无环。"""
    names = sorted(roles)
    for name in names:
        src = roles[name].source
        if src[0] == "char_field" and src[1] not in roles:
            raise UnknownRoleError(src[1])
    state: dict[str, int] = {}

    def _dfs(role: str) -> None:
        st = state.get(role, 0)
        if st == 2:
            return
        if st == 1:
            raise CyclicSymbolError(
                f"cyclic role dependency involving {role!r}"
            )
        state[role] = 1
        src = roles[role].source
        if src[0] == "char_field":
            _dfs(src[1])
        state[role] = 2

    for name in names:
        _dfs(name)


def _collect_bool_deps(spec: tuple[Any, ...], out: list[str]) -> None:
    tag = spec[0]
    if tag == "const":
        return
    if tag == "not":
        _collect_bool_deps(spec[1], out)
    elif tag in ("and", "or"):
        for item in spec[1]:
            _collect_bool_deps(item, out)
    elif tag == "cmp":
        _collect_formula_deps(spec[2], out)
        _collect_formula_deps(spec[3], out)
    elif tag in ("map_eq", "map_in", "map_present", "map_has_attr_key"):
        return
    else:
        out.append(parse_symbol_ref(spec[1])[1])


def _collect_formula_deps(spec: tuple[Any, ...], out: list[str]) -> None:
    tag = spec[0]
    if tag in ("const", "map_attr"):
        return
    if tag in ("attr", "callback"):
        out.append(parse_symbol_ref(spec[1])[1])
    elif tag in ("neg", "abs", "floor", "trunc", "jitter"):
        _collect_formula_deps(spec[1], out)
    elif tag in ("add", "mul", "min", "max"):
        for item in spec[1]:
            _collect_formula_deps(item, out)
    elif tag in ("sub", "div"):
        _collect_formula_deps(spec[1], out)
        _collect_formula_deps(spec[2], out)
    elif tag == "clamp":
        for idx in (1, 2, 3):
            _collect_formula_deps(spec[idx], out)
    else:
        _collect_bool_deps(spec[1], out)
        _collect_formula_deps(spec[2], out)
        _collect_formula_deps(spec[3], out)


def topo_sort_sub_exprs(symbols: Mapping[str, SymbolDef]) -> list[str]:
    """对子表达式符号做拓扑排序并检测循环依赖。"""
    sub_names = sorted(
        name
        for name, sym in symbols.items()
        if sym.source[0] in ("bool_sub_expr", "formula_sub_expr")
    )
    sub_set = set(sub_names)
    deps_map: dict[str, list[str]] = {}
    for name in sub_names:
        raw: list[str] = []
        src = symbols[name].source
        if src[0] == "bool_sub_expr":
            _collect_bool_deps(src[1], raw)
        else:
            _collect_formula_deps(src[1], raw)
        deps_map[name] = [d for d in raw if d in sub_set]

    state: dict[str, int] = {}
    order: list[str] = []

    def _dfs(name: str) -> None:
        st = state.get(name, 0)
        if st == 2:
            return
        if st == 1:
            raise CyclicSymbolError(
                f"cyclic sub-expression symbol dependency involving {name!r}"
            )
        state[name] = 1
        for dep in deps_map[name]:
            _dfs(dep)
        state[name] = 2
        order.append(name)

    for name in sub_names:
        _dfs(name)
    return order
