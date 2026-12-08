"""
纯 Python 已编译符号引擎（_eval_compile）：
执行启动期子表达式常量折叠、开放联合条件与公式调节槽位编译，并开启纯 Python 查询会话。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from fractions import Fraction
from typing import Any

from plugins.pure_expr._fallback import (
    validate_bool_spec,
    validate_formula_spec,
)

from plugins.expr_symbols._eval_graph import (
    AdjusterTerm,
    RoleSlot,
    SymbolDef,
    UnionClause,
    topo_sort_sub_exprs,
    validate_role_graph,
    validate_symbol_source,
)
from plugins.expr_symbols._fold_fallback import (
    FoldEnv,
    fold_bool_spec,
    fold_formula_spec,
)
from plugins.expr_symbols._types import (
    DEFAULT_ROLE,
    AdjusterMode,
    DuplicateSymbolError,
    ExprSymbolsError,
    ManifestSymbolInfo,
    SlotConflictError,
    SymbolKind,
    SymbolScope,
    SymbolValue,
    UnknownRoleError,
    UnknownSymbolError,
)
from plugins.expr_symbols._values import (
    normalize_symbol_value,
    parse_adjuster_mode,
    symbol_value_matches_kind,
    symbol_values_compatible_eq,
    validate_role_name,
    validate_symbol_name,
)


class _PySymbolEngine:
    """纯 Python 符号编译与查询引擎，与 RustSymbolEngine 接口和语义一致。"""

    def __init__(
        self,
        manifest_decls: Iterable[ManifestSymbolInfo] = (),
        roles: Iterable[tuple[str, tuple[Any, ...], bool]] = (),
        symbols: Iterable[
            tuple[
                str,
                SymbolKind,
                SymbolScope,
                SymbolValue,
                tuple[Any, ...],
                str | None,
            ]
        ] = (),
        fallbacks: Mapping[str, SymbolValue] | None = None,
        unions: Iterable[
            tuple[str, Iterable[tuple[tuple[Any, ...], int, str | None]]]
        ] = (),
        adjusters: Iterable[
            tuple[
                str,
                AdjusterMode | None,
                Iterable[
                    tuple[tuple[Any, ...], AdjusterMode | None, int, str | None]
                ],
            ]
        ] = (),
        bool_callbacks: (
            Mapping[str, Callable[[Any, str | None], Any]] | None
        ) = None,
        formula_callbacks: (
            Mapping[str, Callable[[Any, str | None], Any]] | None
        ) = None,
        value_callbacks: (
            Mapping[str, Callable[[Any, str | None], Any]] | None
        ) = None,
        role_callbacks: Mapping[str, Callable[[Any], str | None]] | None = None,
    ) -> None:
        """校验声明并完成子表达式、联合条件与公式调节槽位的启动期折叠。"""
        self.manifest_decls: dict[str, ManifestSymbolInfo] = {}
        self.roles: dict[str, RoleSlot] = {
            DEFAULT_ROLE: RoleSlot(DEFAULT_ROLE, ("explicit",), False)
        }
        self.symbols: dict[str, SymbolDef] = {}
        self.fallbacks: dict[str, SymbolValue] = {}
        self._bool_cbs = dict(bool_callbacks or {})
        self._formula_cbs = dict(formula_callbacks or {})
        self._value_cbs = dict(value_callbacks or {})
        self._role_cbs = dict(role_callbacks or {})

        for decl in manifest_decls:
            name = validate_symbol_name(decl.name)
            if name in self.manifest_decls:
                raise DuplicateSymbolError(name)
            self.manifest_decls[name] = decl

        for role_name, src, allow_missing in roles:
            rname = validate_role_name(role_name)
            if rname in self.roles:
                raise SlotConflictError(f"role {rname!r} is already registered")
            self.roles[rname] = RoleSlot(rname, src, bool(allow_missing))

        for name, kind, scope, absent_val, source, owner in symbols:
            sname = validate_symbol_name(name)
            if not symbol_value_matches_kind(absent_val, kind):
                raise TypeError(
                    f"symbol {sname!r} absent_value does not match kind {kind!r}"
                )
            sym = SymbolDef(sname, kind, scope, absent_val, source, owner)
            validate_symbol_source(sym)
            if sname in self.symbols:
                raise DuplicateSymbolError(sname)
            decl = self.manifest_decls.get(sname)
            if decl is not None:
                if not decl.enabled:
                    raise DuplicateSymbolError(sname)
                if not symbol_values_compatible_eq(
                    absent_val, decl.absent_value
                ):
                    raise SlotConflictError(
                        f"symbol {sname!r} absent_value conflicts with manifest"
                    )
                if decl.scope is not None and decl.scope != scope:
                    raise SlotConflictError(
                        f"symbol {sname!r} scope conflicts with manifest"
                    )
            self.symbols[sname] = sym

        for raw_name, raw_val in (fallbacks or {}).items():
            fname = validate_symbol_name(raw_name)
            fval = normalize_symbol_value(raw_val)
            if fname in self.fallbacks and not symbol_values_compatible_eq(
                self.fallbacks[fname], fval
            ):
                raise SlotConflictError(
                    f"conflicting fallback absent_value for symbol {fname!r}"
                )
            self.fallbacks[fname] = fval

        validate_role_graph(self.roles)
        self.folded_consts: dict[str, SymbolValue] = {}
        self._fold_sub_exprs()
        self._raw_unions: dict[str, list[UnionClause]] = {}
        self._compiled_unions: dict[str, tuple[Any, ...]] = {}
        self._raw_adjusters: dict[
            str, tuple[AdjusterMode, list[AdjusterTerm]]
        ] = {}
        self._compiled_adjusters: dict[
            str, tuple[AdjusterMode, tuple[Any, ...]]
        ] = {}
        self._compile_slots(unions, adjusters)

    def _fold_sub_exprs(self) -> None:
        for sub_name in topo_sort_sub_exprs(self.symbols):
            sym = self.symbols[sub_name]
            env = self._fold_env(
                None, preserve_explicit_default_role=(sym.scope == "character")
            )
            if sym.source[0] == "bool_sub_expr":
                folded = fold_bool_spec(sym.source[1], env)
                if folded[0] == "const":
                    val: SymbolValue = bool(folded[1])
                    self.folded_consts[sub_name] = val
                    sym.source = ("const", val)
                else:
                    sym.source = ("bool_sub_expr", folded)
            elif sym.source[0] == "formula_sub_expr":
                folded = fold_formula_spec(sym.source[1], env)
                if folded[0] == "const":
                    val = Fraction(folded[1], folded[2])
                    self.folded_consts[sub_name] = val
                    sym.source = ("const", val)
                else:
                    sym.source = ("formula_sub_expr", folded)

    def _compile_slots(
        self,
        unions: Iterable[
            tuple[str, Iterable[tuple[tuple[Any, ...], int, str | None]]]
        ],
        adjusters: Iterable[
            tuple[
                str,
                AdjusterMode | None,
                Iterable[
                    tuple[tuple[Any, ...], AdjusterMode | None, int, str | None]
                ],
            ]
        ],
    ) -> None:
        env = self._fold_env(None)
        order_idx = 0
        for uname, raw_clauses in unions:
            valid_u = validate_symbol_name(uname)
            clauses: list[UnionClause] = []
            for spec, prio, pid in raw_clauses:
                validate_bool_spec(spec, 1)
                clauses.append(UnionClause(spec, prio, order_idx, pid))
                order_idx += 1
            clauses.sort(key=lambda c: (-c.priority, c.order))
            combined: tuple[Any, ...] = ("or", tuple(c.spec for c in clauses))
            self._compiled_unions[valid_u] = fold_bool_spec(combined, env)
            self._raw_unions[valid_u] = clauses

        for aname, decl_mode, raw_terms in adjusters:
            valid_a = validate_symbol_name(aname)
            eff_mode: AdjusterMode | None = decl_mode
            terms: list[AdjusterTerm] = []
            for spec, tmode, prio, pid in raw_terms:
                validate_formula_spec(spec, 1)
                if tmode is not None:
                    if eff_mode is not None and eff_mode != tmode:
                        raise SlotConflictError(
                            f"adjuster {valid_a!r} mode conflict"
                        )
                    eff_mode = tmode
                terms.append(AdjusterTerm(spec, prio, order_idx, pid))
                order_idx += 1
            if eff_mode is None:
                raise ExprSymbolsError(
                    f"adjuster {valid_a!r} has contributors but no declared mode"
                )
            terms.sort(key=lambda t: (-t.priority, t.order))
            op = "mul" if eff_mode == "mul" else "add"
            combined = (op, tuple(t.spec for t in terms))
            self._compiled_adjusters[valid_a] = (
                eff_mode,
                fold_formula_spec(combined, env),
            )
            self._raw_adjusters[valid_a] = (eff_mode, terms)

    def _fold_env(
        self,
        call_fallbacks: Mapping[str, SymbolValue] | None,
        *,
        preserve_explicit_default_role: bool = False,
    ) -> FoldEnv:
        return FoldEnv(
            roles=self.roles,
            symbols=self.symbols,
            folded_consts=self.folded_consts,
            manifest_decls=self.manifest_decls,
            base_fallbacks=self.fallbacks,
            call_fallbacks=call_fallbacks,
            preserve_explicit_default_role=preserve_explicit_default_role,
        )

    def fold_bool(
        self,
        spec: tuple[Any, ...],
        fallbacks: Mapping[str, SymbolValue] | None = None,
    ) -> tuple[Any, ...]:
        """常量折叠布尔表达式规格元组。"""
        return fold_bool_spec(spec, self._fold_env(fallbacks))

    def fold_formula(
        self,
        spec: tuple[Any, ...],
        fallbacks: Mapping[str, SymbolValue] | None = None,
    ) -> tuple[Any, ...]:
        """常量折叠公式表达式规格元组。"""
        return fold_formula_spec(spec, self._fold_env(fallbacks))

    def compile_union(
        self,
        name: str,
        fallbacks: Mapping[str, SymbolValue] | None = None,
    ) -> tuple[Any, ...]:
        """编译并折叠指定名称的开放联合条件。"""
        valid = validate_symbol_name(name)
        clauses = self._raw_unions.get(valid)
        if clauses is None:
            raise UnknownSymbolError(f"unknown symbol {valid!r}")
        if not fallbacks:
            return self._compiled_unions[valid]
        return self.fold_bool(("or", tuple(c.spec for c in clauses)), fallbacks)

    def compile_adjuster(
        self,
        name: str,
        mode: AdjusterMode | None = None,
        fallbacks: Mapping[str, SymbolValue] | None = None,
    ) -> tuple[Any, ...]:
        """编译并折叠指定名称的公式调节槽位。"""
        valid = validate_symbol_name(name)
        parsed = None if mode is None else parse_adjuster_mode(mode)
        entry = self._raw_adjusters.get(valid)
        if entry is None:
            if parsed == "mul":
                return ("const", 1, 1)
            if parsed == "add":
                return ("const", 0, 1)
            raise UnknownSymbolError(f"unknown symbol {valid!r}")
        declared_mode, terms = entry
        if parsed is not None and parsed != declared_mode:
            raise SlotConflictError(f"adjuster {valid!r} mode conflict")
        if not fallbacks:
            return self._compiled_adjusters[valid][1]
        op = "mul" if declared_mode == "mul" else "add"
        return self.fold_formula((op, tuple(t.spec for t in terms)), fallbacks)

    def query(
        self,
        game_state: Any,
        roles: Mapping[str, str | None] | None = None,
    ) -> Any:
        """创建绑定只读状态快照与显式角色的纯 Python 查询会话。"""
        from plugins.expr_symbols._eval_fallback import _PySymbolQuery

        explicit: dict[str, str | None] = {}
        for rname, who in (roles or {}).items():
            if rname not in self.roles:
                raise UnknownRoleError(rname)
            if who is not None and not isinstance(who, str):
                raise TypeError(f"role {rname!r} binding must be str or None")
            explicit[rname] = None if who is None else str.__str__(who)
        return _PySymbolQuery(self, game_state, explicit)
