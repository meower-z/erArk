"""
符号构建器到 Rust / 纯 Python 后端的线格式编译组装辅助（_compile_wire）：
将 SymbolRegistryBuilder 收集的声明转换为 RustSymbolEngine 或 _PySymbolEngine 构造参数。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plugins.pure_expr import BoolExpr, FormulaExpr

from plugins.expr_symbols import _engine
from plugins.expr_symbols._eval_fallback import _PySymbolEngine
from plugins.expr_symbols._types import (
    DEFAULT_ROLE,
    AdjusterMode,
    ManifestSymbolInfo,
    RoleCallbackFn,
    SymbolCallbackFn,
    SymbolKind,
    SymbolScope,
    SymbolValue,
    TrackedCallbackInfo,
)


def compile_symbol_engine(
    *,
    manifest_decls: Mapping[str, ManifestSymbolInfo],
    roles: Mapping[str, tuple[tuple[Any, ...], bool]],
    symbols: Mapping[
        str,
        tuple[
            SymbolKind, SymbolScope, SymbolValue, tuple[Any, ...], str | None
        ],
    ],
    fallbacks: Mapping[str, SymbolValue],
    unions: Mapping[str, list[tuple[BoolExpr, int, str | None]]],
    adjuster_modes: Mapping[str, AdjusterMode | None],
    adjuster_terms: Mapping[
        str, list[tuple[FormulaExpr, AdjusterMode | None, int, str | None]]
    ],
    bool_callbacks: Mapping[str, SymbolCallbackFn],
    formula_callbacks: Mapping[str, SymbolCallbackFn],
    value_callbacks: Mapping[str, SymbolCallbackFn],
    role_callbacks: Mapping[str, RoleCallbackFn],
    tracked_callbacks: tuple[TrackedCallbackInfo, ...],
) -> _engine.SymbolEngine:
    """按当前原生后端可用性编译构建不可变 SymbolEngine。"""
    rust_mod = _engine._rust
    role_names = tuple(sorted((DEFAULT_ROLE, *roles.keys())))
    sym_names = tuple(sorted(symbols.keys()))
    roles_wire = [(r, spec, am) for r, (spec, am) in roles.items()]

    if rust_mod is not None:
        manifest_wire = [
            (d.name, d.plugin_id, d.enabled, d.absent_value, d.scope)
            for d in manifest_decls.values()
        ]
        symbols_wire = []
        for sname, (kind, scope, absent, src, owner) in symbols.items():
            if src[0] == "bool_sub_expr":
                wsrc: tuple[Any, ...] = (
                    "bool_sub_expr",
                    _engine.to_rust_bool(src[1], rust_mod),
                )
            elif src[0] == "formula_sub_expr":
                wsrc = (
                    "formula_sub_expr",
                    _engine.to_rust_formula(src[1], rust_mod),
                )
            else:
                wsrc = src
            symbols_wire.append((sname, kind, scope, absent, wsrc, owner))
        unions_wire = [
            (
                uname,
                [
                    (_engine.to_rust_bool(expr, rust_mod), prio, pid)
                    for expr, prio, pid in clauses
                ],
            )
            for uname, clauses in unions.items()
        ]
        adjusters_wire = [
            (
                aname,
                adjuster_modes.get(aname),
                [
                    (
                        _engine.to_rust_formula(expr, rust_mod),
                        tmode,
                        prio,
                        pid,
                    )
                    for expr, tmode, prio, pid in terms
                ],
            )
            for aname, terms in adjuster_terms.items()
        ]
        native_eng = _engine.call_rust(
            rust_mod.RustSymbolEngine,
            manifest_wire,
            roles_wire,
            symbols_wire,
            fallbacks,
            unions_wire,
            adjusters_wire,
            bool_callbacks,
            formula_callbacks,
            value_callbacks,
            role_callbacks,
        )
        return _engine.SymbolEngine(
            native=native_eng,
            rust_mod=rust_mod,
            tracked_callbacks=tracked_callbacks,
            roles=role_names,
            registered_symbols=sym_names,
            manifest_symbols=manifest_decls,
        )

    py_symbols = [
        (
            sname,
            kind,
            scope,
            absent,
            (
                (src[0], src[1].spec)
                if src[0] in ("bool_sub_expr", "formula_sub_expr")
                else src
            ),
            owner,
        )
        for sname, (kind, scope, absent, src, owner) in symbols.items()
    ]
    py_unions = [
        (uname, [(expr.spec, prio, pid) for expr, prio, pid in clauses])
        for uname, clauses in unions.items()
    ]
    py_adjusters = [
        (
            aname,
            adjuster_modes.get(aname),
            [(expr.spec, tm, prio, pid) for expr, tm, prio, pid in terms],
        )
        for aname, terms in adjuster_terms.items()
    ]
    py_eng = _PySymbolEngine(
        manifest_decls=manifest_decls.values(),
        roles=roles_wire,
        symbols=py_symbols,
        fallbacks=fallbacks,
        unions=py_unions,
        adjusters=py_adjusters,
        bool_callbacks=bool_callbacks,
        formula_callbacks=formula_callbacks,
        value_callbacks=value_callbacks,
        role_callbacks=role_callbacks,
    )
    return _engine.SymbolEngine(
        py_engine=py_eng,
        tracked_callbacks=tracked_callbacks,
        roles=role_names,
        registered_symbols=sym_names,
        manifest_symbols=manifest_decls,
    )
