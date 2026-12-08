"""
纯 Python 单次查询记忆化求值会话（_eval_fallback）：
支持 Python GameState、TrackedGameState、RustGameState、PersistentMap、immutables.Map 与普通 dict，
复用 pure_expr.BoolExpr.eval / FormulaExpr.eval，提供单查询缓存与角色/符号环路检测。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from plugins.pure_expr import BoolExpr, FormulaExpr
from plugins.pure_expr._fallback import to_fraction

from plugins.expr_symbols._eval_compile import _PySymbolEngine
from plugins.expr_symbols._eval_graph import (
    MISSING_SENTINEL,
    RoleSlot,
    SymbolDef,
    extract_role_id,
    get_character,
    has_character,
    walk_mapping,
)
from plugins.expr_symbols._types import (
    DEFAULT_ROLE,
    CyclicSymbolError,
    MissingRoleError,
    SymbolScopeError,
    SymbolValue,
    UnboundSymbolError,
    UnknownRoleError,
    UnknownSymbolError,
)
from plugins.expr_symbols._values import (
    as_bool_value,
    as_rational_value,
    canonical_key,
    normalize_symbol_value,
    parse_symbol_ref,
    symbol_value_matches_kind,
    symbol_value_type_name,
)

__all__ = ["_PySymbolEngine", "_PySymbolQuery"]


class _ScopedSnapshot:
    """向 pure_expr 暴露指定活跃角色上下文的无碰撞属性代理。"""

    __slots__ = ("_query", "_role")

    def __init__(self, query: _PySymbolQuery, role: str) -> None:
        object.__setattr__(self, "_query", query)
        object.__setattr__(self, "_role", role)

    def __getattribute__(self, name: str) -> Any:
        query = object.__getattribute__(self, "_query")
        role = object.__getattribute__(self, "_role")
        return query.resolve_in_role(name, role)


class _PySymbolQuery:
    """纯 Python 单次查询记忆化求值会话。"""

    __slots__ = (
        "_cache_hits",
        "_cache_misses",
        "_callback_calls",
        "_callback_counts",
        "_engine",
        "_explicit_roles",
        "_game_state",
        "_in_progress_roles",
        "_in_progress_symbols",
        "_role_resolutions",
        "_roles",
        "_values",
    )

    def __init__(
        self,
        engine: _PySymbolEngine,
        game_state: Any,
        explicit_roles: dict[str, str | None],
    ) -> None:
        self._engine = engine
        self._game_state = game_state
        self._explicit_roles = explicit_roles
        self._roles: dict[str, str | None] = {}
        self._values: dict[str, SymbolValue] = {}
        self._in_progress_roles: set[str] = set()
        self._in_progress_symbols: set[str] = set()
        self._cache_hits = 0
        self._cache_misses = 0
        self._callback_calls = 0
        self._role_resolutions = 0
        self._callback_counts: dict[str, int] = {}

    def eval_bool(self, expr: BoolExpr) -> bool:
        """在默认角色作用域下求值布尔表达式。"""
        return self._eval_bool_with_role(expr, DEFAULT_ROLE)

    def eval_formula(self, expr: FormulaExpr) -> Fraction:
        """在默认角色作用域下求值精确有理数公式。"""
        return self._eval_formula_with_role(expr, DEFAULT_ROLE)

    def _eval_bool_with_role(self, expr: BoolExpr, role: str) -> bool:
        return bool(
            expr.eval(
                _ScopedSnapshot(self, role),
                bool_eval=lambda _s, n: as_bool_value(
                    self.resolve_in_role(n, role)
                ),
                formula_eval=lambda _s, n: as_rational_value(
                    self.resolve_in_role(n, role)
                ),
            )
        )

    def _eval_formula_with_role(self, expr: FormulaExpr, role: str) -> Fraction:
        return expr.eval(
            _ScopedSnapshot(self, role),
            bool_eval=lambda _s, n: as_bool_value(
                self.resolve_in_role(n, role)
            ),
            formula_eval=lambda _s, n: as_rational_value(
                self.resolve_in_role(n, role)
            ),
        )

    def eval_union(self, name: str) -> bool:
        """求值已编译的开放联合条件。"""
        spec = self._engine._compiled_unions.get(name)
        if spec is None:
            raise UnknownSymbolError(f"unknown symbol {name!r}")
        return self.eval_bool(BoolExpr(spec, None))

    def eval_adjuster(self, name: str) -> Fraction:
        """求值已编译的公式调节槽位。"""
        entry = self._engine._compiled_adjusters.get(name)
        if entry is None:
            raise UnknownSymbolError(f"unknown symbol {name!r}")
        return self.eval_formula(FormulaExpr(entry[1], None))

    def resolve(self, symbol_ref: str) -> SymbolValue:
        """在默认角色上下文中解析符号引用并返回规范符号值。"""
        return self.resolve_in_role(symbol_ref, DEFAULT_ROLE)

    def resolve_bool(self, symbol_ref: str) -> bool:
        """解析布尔符号值。"""
        return as_bool_value(self.resolve(symbol_ref))

    def resolve_number(self, symbol_ref: str) -> Fraction:
        """解析精确数值符号值为 Fraction。"""
        return as_rational_value(self.resolve(symbol_ref))

    def resolve_role(self, role: str) -> str | None:
        """解析并缓存角色槽位对应的在场角色 ID，缺失时按 allow_missing 决定返回或报错。"""
        spec = self._engine.roles.get(role)
        if spec is None:
            raise UnknownRoleError(role)
        if role in self._roles:
            cached = self._roles[role]
            if cached is not None or spec.allow_missing:
                return cached
            raise MissingRoleError(role)
        if role in self._in_progress_roles:
            raise CyclicSymbolError(
                f"cyclic role resolution involving {role!r}"
            )
        self._in_progress_roles.add(role)
        try:
            resolved = self._compute_role(role, spec)
        finally:
            self._in_progress_roles.discard(role)
        validated = (
            resolved
            if resolved is not None
            and has_character(self._game_state, resolved)
            else None
        )
        self._role_resolutions += 1
        self._roles[role] = validated
        if validated is not None or spec.allow_missing:
            return validated
        raise MissingRoleError(role)

    def _compute_role(self, role: str, spec: RoleSlot) -> str | None:
        if role in self._explicit_roles:
            return self._explicit_roles[role]
        src = spec.source
        tag = src[0]
        if tag == "explicit":
            return None
        if tag == "global_field":
            return extract_role_id(
                *walk_mapping(self._game_state.data, src[1]), role
            )
        if tag == "index_field":
            return extract_role_id(
                *walk_mapping(self._game_state.index, src[1]), role
            )
        if tag == "char_field":
            parent = self.resolve_role(src[1])
            if parent is None:
                return None
            ch: Any = get_character(self._game_state, parent)
            if ch is MISSING_SENTINEL:
                return None
            return extract_role_id(*walk_mapping(ch.data, src[2]), role)
        cb_name = src[1]
        self._record_callback(cb_name)
        cb = self._engine._role_cbs.get(cb_name)
        if cb is None:
            raise TypeError(f"missing role callback {cb_name!r}")
        res = cb(self._game_state)
        if res is None:
            return None
        if isinstance(res, str):
            return str.__str__(res)
        raise TypeError(f"role callback {cb_name!r} must return str or None")

    def resolve_in_role(self, raw_ref: str, active_role: str) -> SymbolValue:
        """在指定活跃角色上下文中解析符号引用并维护单查询缓存。"""
        explicit_role, name = parse_symbol_ref(raw_ref)
        sym = self._engine.symbols.get(name)
        if sym is not None:
            if sym.scope == "global":
                if explicit_role is not None:
                    raise SymbolScopeError(
                        f"global symbol {name!r} cannot use role prefix {explicit_role!r}"
                    )
                eff_role: str | None = None
            else:
                eff_role = (
                    active_role if explicit_role is None else explicit_role
                )
                if eff_role not in self._engine.roles:
                    raise UnknownRoleError(eff_role)
            key = canonical_key(sym.scope, eff_role, name)
            if key in self._values:
                self._cache_hits += 1
                return self._values[key]
            if key in self._in_progress_symbols:
                raise CyclicSymbolError(
                    f"cyclic symbol evaluation involving {key!r}"
                )
            self._in_progress_symbols.add(key)
            self._cache_misses += 1
            try:
                val = self._compute_active_symbol(sym, eff_role)
            finally:
                self._in_progress_symbols.discard(key)
            self._values[key] = val
            return val

        decl = self._engine.manifest_decls.get(name)
        if decl is not None:
            if not decl.enabled:
                if decl.scope == "global" and explicit_role is not None:
                    raise SymbolScopeError(
                        f"global symbol {name!r} cannot use role prefix {explicit_role!r}"
                    )
                if (
                    explicit_role is not None
                    and explicit_role not in self._engine.roles
                ):
                    raise UnknownRoleError(explicit_role)
                return decl.absent_value
            raise UnboundSymbolError(
                f"enabled manifest symbol {name!r} has no registered resolver"
            )
        if name in self._engine.fallbacks:
            if (
                explicit_role is not None
                and explicit_role not in self._engine.roles
            ):
                raise UnknownRoleError(explicit_role)
            return self._engine.fallbacks[name]
        raise UnknownSymbolError(f"unknown symbol {name!r}")

    def _compute_active_symbol(
        self, sym: SymbolDef, eff_role: str | None
    ) -> SymbolValue:
        src = sym.source
        tag = src[0]
        if tag == "const":
            return src[1]
        who: str | None = None
        if sym.scope == "character":
            who = self.resolve_role(
                DEFAULT_ROLE if eff_role is None else eff_role
            )
            if who is None:
                return sym.absent_value
        fb = src[2] if len(src) == 3 else sym.absent_value
        if tag == "char_data":
            assert who is not None
            ch = get_character(self._game_state, who)
            found, raw = (
                (False, None)
                if ch is MISSING_SENTINEL
                else walk_mapping(ch.data, src[1])
            )
            val = raw if found else fb
        elif tag == "char_action":
            assert who is not None
            ch = get_character(self._game_state, who)
            if ch is MISSING_SENTINEL:
                raise MissingRoleError(who)
            val = normalize_symbol_value(getattr(ch.action, src[1]))
        elif tag == "global_data":
            found, raw = walk_mapping(self._game_state.data, src[1])
            val = raw if found else fb
        elif tag == "index_data":
            found, raw = walk_mapping(self._game_state.index, src[1])
            val = raw if found else fb
        elif tag == "clock":
            clk = self._game_state.clock
            if isinstance(clk, bool) or not isinstance(clk, int):
                raise TypeError("game_state.clock must be exact int")
            val = int(clk)
        elif tag == "bool_sub_expr":
            val = self._eval_bool_with_role(
                BoolExpr(src[1], None),
                DEFAULT_ROLE if eff_role is None else eff_role,
            )
        elif tag == "formula_sub_expr":
            val = self._eval_formula_with_role(
                FormulaExpr(src[1], None),
                DEFAULT_ROLE if eff_role is None else eff_role,
            )
        else:
            val = self._eval_symbol_callback(tag, src[1], who)

        if not symbol_value_matches_kind(val, sym.kind):
            raise TypeError(
                f"symbol {sym.name!r} resolved to {symbol_value_type_name(val)} "
                f"which does not match declared kind {sym.kind!r}"
            )
        return val

    def _eval_symbol_callback(
        self, tag: str, cb_name: str, who: str | None
    ) -> SymbolValue:
        self._record_callback(cb_name)
        if tag == "bool_callback":
            cb = self._engine._bool_cbs.get(cb_name)
            if cb is None:
                raise TypeError(f"missing bool callback {cb_name!r}")
            res = cb(self._game_state, who)
            if not isinstance(res, bool):
                raise TypeError(f"bool callback {cb_name!r} must return bool")
            return bool(res)
        if tag == "formula_callback":
            cb = self._engine._formula_cbs.get(cb_name)
            if cb is None:
                raise TypeError(f"missing formula callback {cb_name!r}")
            return to_fraction(cb(self._game_state, who))
        cb = self._engine._value_cbs.get(cb_name)
        if cb is None:
            raise TypeError(f"missing value callback {cb_name!r}")
        return normalize_symbol_value(cb(self._game_state, who))

    def _record_callback(self, cb_name: str) -> None:
        self._callback_calls += 1
        self._callback_counts[cb_name] = (
            self._callback_counts.get(cb_name, 0) + 1
        )

    def stats(self) -> tuple[int, int, int, int]:
        """返回与 RustSymbolQuery.stats 兼容的四元组计数。"""
        return (
            self._cache_hits,
            self._cache_misses,
            self._callback_calls,
            self._role_resolutions,
        )

    def callback_counts(self) -> dict[str, int]:
        """返回本查询内各命名回调的调用次数副本。"""
        return dict(self._callback_counts)
