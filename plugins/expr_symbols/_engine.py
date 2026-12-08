"""
表达式符号已编译引擎门面（_engine）：
提供 SymbolEngine，原生扩展可用时委托给 RustSymbolEngine，否则回退至纯 Python 引擎。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from Script.Kernel._native import load_native
from plugins.condition_filter import Condition, ConditionFilter
from plugins.pure_expr import BoolExpr, FormulaExpr

from plugins.expr_symbols._eval_fallback import _PySymbolEngine
from plugins.expr_symbols._query import (
    CompiledRuleIndex,
    SymbolQuery,
    _QuerySnapshotView,
    call_rust,
    to_rust_bool,
    to_rust_formula,
)
from plugins.expr_symbols._types import (
    DEFAULT_ROLE,
    AdjusterMode,
    ManifestSymbolInfo,
    SlotConflictError,
    SymbolValue,
    TrackedCallbackInfo,
)
from plugins.expr_symbols._values import (
    normalize_symbol_value,
    parse_adjuster_mode,
    validate_symbol_name,
)

__all__ = [
    "CompiledRuleIndex",
    "SymbolEngine",
    "SymbolQuery",
    "_QuerySnapshotView",
    "call_rust",
    "to_rust_bool",
    "to_rust_formula",
]

_rust: Any = load_native()


def _normalize_fallbacks(
    fallbacks: Mapping[str, Any] | None,
) -> dict[str, SymbolValue] | None:
    if fallbacks is None:
        return None
    return {
        validate_symbol_name(k): normalize_symbol_value(v)
        for k, v in fallbacks.items()
    }


class SymbolEngine:
    """不可变已编译表达式符号引擎，支持启动期折叠、规则建索引与只读状态查询。"""

    __slots__ = (
        "_known_symbols",
        "_manifest_symbols",
        "_native",
        "_py",
        "_registered_symbols",
        "_roles",
        "_rust_mod",
        "_tracked_callbacks",
    )

    def __init__(
        self,
        *,
        native: Any = None,
        py_engine: _PySymbolEngine | None = None,
        rust_mod: Any = None,
        tracked_callbacks: tuple[TrackedCallbackInfo, ...] = (),
        roles: tuple[str, ...] = (DEFAULT_ROLE,),
        registered_symbols: tuple[str, ...] = (),
        manifest_symbols: Mapping[str, ManifestSymbolInfo] | None = None,
    ) -> None:
        """使用已编译后端及元数据快照构造不可变符号引擎。"""
        self._native = native
        self._py = py_engine
        self._rust_mod = rust_mod
        self._tracked_callbacks = tracked_callbacks
        self._roles = roles
        self._registered_symbols = registered_symbols
        self._manifest_symbols: Mapping[str, ManifestSymbolInfo] = (
            MappingProxyType(dict(manifest_symbols or {}))
        )
        self._known_symbols: frozenset[str] = frozenset(registered_symbols) | (
            frozenset(self._manifest_symbols.keys())
        )

    def fold_bool(
        self,
        expr: BoolExpr,
        *,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> BoolExpr:
        """对布尔表达式执行启动期常量折叠、死分支校验与代数化简。"""
        if not isinstance(expr, BoolExpr):
            raise TypeError(f"expected BoolExpr, got {type(expr).__name__}")
        norm_fb = _normalize_fallbacks(fallbacks)
        if self._native is not None:
            spec, rust_expr = call_rust(
                self._native.fold_bool,
                to_rust_bool(expr, self._rust_mod),
                norm_fb,
            )
            return BoolExpr(spec, rust_expr)
        assert self._py is not None
        return BoolExpr(self._py.fold_bool(expr.spec, norm_fb), None)

    def fold_formula(
        self,
        expr: FormulaExpr,
        *,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> FormulaExpr:
        """对精确有理数公式执行启动期常量折叠、死分支校验与代数化简。"""
        if not isinstance(expr, FormulaExpr):
            raise TypeError(f"expected FormulaExpr, got {type(expr).__name__}")
        norm_fb = _normalize_fallbacks(fallbacks)
        if self._native is not None:
            spec, rust_expr = call_rust(
                self._native.fold_formula,
                to_rust_formula(expr, self._rust_mod),
                norm_fb,
            )
            return FormulaExpr(spec, rust_expr)
        assert self._py is not None
        return FormulaExpr(self._py.fold_formula(expr.spec, norm_fb), None)

    def compile_union(
        self,
        name: str,
        *,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> BoolExpr:
        """编译并折叠指定名称的开放联合条件槽位。"""
        norm_fb = _normalize_fallbacks(fallbacks)
        if self._native is not None:
            spec, rust_expr = call_rust(
                self._native.compile_union, name, norm_fb
            )
            return BoolExpr(spec, rust_expr)
        assert self._py is not None
        return BoolExpr(self._py.compile_union(name, norm_fb), None)

    def compile_adjuster(
        self,
        name: str,
        *,
        mode: AdjusterMode | None = None,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> FormulaExpr:
        """编译并折叠指定名称的公式调节槽位，未声明时按 mode 返回单位元常量。"""
        parsed = None if mode is None else parse_adjuster_mode(mode)
        norm_fb = _normalize_fallbacks(fallbacks)
        if self._native is not None:
            spec, rust_expr = call_rust(
                self._native.compile_adjuster, name, parsed, norm_fb
            )
            return FormulaExpr(spec, rust_expr)
        assert self._py is not None
        return FormulaExpr(
            self._py.compile_adjuster(name, parsed, norm_fb), None
        )

    def build_rule_index[T](
        self,
        rules: Iterable[tuple[BoolExpr, T]],
        *,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> CompiledRuleIndex[T]:
        """折叠规则条件、裁剪恒假规则并构建基于 ConditionFilter 的复合规则索引。"""
        norm_fb = _normalize_fallbacks(fallbacks)
        items: list[tuple[tuple[Condition, ...], tuple[T, BoolExpr | None]]] = (
            []
        )
        folded_false = 0
        for expr, payload in rules:
            folded = self.fold_bool(expr, fallbacks=norm_fb)
            if folded.spec == ("const", False):
                folded_false += 1
                continue
            conditions, residual = folded.extract_conditions()
            items.append((conditions, (payload, residual)))
        cf: ConditionFilter[tuple[T, BoolExpr | None]] = ConditionFilter.build(
            items
        )
        return CompiledRuleIndex(cf, len(items), folded_false)

    def query(
        self,
        game_state: Any,
        *,
        actor: str | None = None,
        roles: Mapping[str, str | None] | None = None,
    ) -> SymbolQuery:
        """在指定只读游戏状态与角色绑定上开启单次记忆化查询会话。"""
        if actor is not None and not isinstance(actor, str):
            raise TypeError(
                f"actor must be str or None, got {type(actor).__name__}"
            )
        eff_roles: dict[str, str | None] | None = (
            None if roles is None else dict(roles)
        )
        if actor is not None:
            if eff_roles is not None and DEFAULT_ROLE in eff_roles:
                raise SlotConflictError(
                    "cannot specify both actor and roles['actor']"
                )
            eff_roles = {} if eff_roles is None else eff_roles
            eff_roles[DEFAULT_ROLE] = str.__str__(actor)

        if self._native is not None:
            native_q = call_rust(self._native.query, game_state, eff_roles)
            return SymbolQuery(
                native=native_q,
                rust_mod=self._rust_mod,
                known_symbols=self._known_symbols,
            )
        assert self._py is not None
        return SymbolQuery(
            py_query=self._py.query(game_state, eff_roles),
            known_symbols=self._known_symbols,
        )

    def tracked_callbacks(self) -> tuple[TrackedCallbackInfo, ...]:
        """返回全部已登记的受追踪 Python 回调元数据元组。"""
        return self._tracked_callbacks

    def roles(self) -> tuple[str, ...]:
        """返回已注册的角色槽位名称有序元组。"""
        return self._roles

    def registered_symbols(self) -> tuple[str, ...]:
        """返回已注册运行时解析器的符号名称有序元组。"""
        return self._registered_symbols

    def manifest_symbols(self) -> Mapping[str, ManifestSymbolInfo]:
        """返回来自插件清单的全部只读符号缺省值声明映射。"""
        return self._manifest_symbols
