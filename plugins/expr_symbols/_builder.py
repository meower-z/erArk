"""
表达式符号注册构建器（_builder）：
继承槽位与清单加载基类，提供全部 11 类强制静态 absent_value 的符号注册方法与 compile() 编译入口。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, Self

from plugins.pure_expr import BoolExpr, FormulaExpr

from plugins.expr_symbols._builder_slots import _BuilderSlotsBase
from plugins.expr_symbols._compile_wire import compile_symbol_engine
from plugins.expr_symbols._engine import SymbolEngine
from plugins.expr_symbols._types import (
    UNSET,
    ActionField,
    ExprSymbolsError,
    SlotConflictError,
    SymbolCallbackFn,
    SymbolKind,
    SymbolScope,
    TrackedCallbackInfo,
)
from plugins.expr_symbols._values import (
    action_field_default_kind,
    infer_symbol_kind,
    normalize_field_path,
    normalize_symbol_value,
    parse_action_field,
    validate_symbol_name,
)


class SymbolRegistryBuilder(_BuilderSlotsBase):
    """启动期表达式符号注册构建器，收集声明与解析器后编译为不可变 SymbolEngine。"""

    def _register_field(
        self,
        tag: str,
        scope: SymbolScope,
        name: str,
        path: str | Sequence[str],
        kind: SymbolKind | None,
        default: Any,
        absent_value: Any,
        owner_plugin: str | None,
    ) -> Self:
        sname = validate_symbol_name(name)
        norm_path = normalize_field_path(path)
        absent = self._resolve_absent(sname, absent_value)
        eff_kind = infer_symbol_kind(absent) if kind is None else kind
        src: tuple[Any, ...] = (
            (tag, norm_path)
            if default is UNSET
            else (tag, norm_path, normalize_symbol_value(default))
        )
        self._add_symbol(sname, eff_kind, scope, absent, src, owner_plugin)
        return self

    def _register_callback(
        self,
        target_kind: Literal["bool", "formula", "value"],
        source_tag: str,
        store: dict[str, SymbolCallbackFn],
        name: str,
        fn: SymbolCallbackFn,
        kind: SymbolKind | None,
        scope: SymbolScope,
        absent_value: Any,
        callback_name: str | None,
        owner_plugin: str | None,
        reason: str,
    ) -> Self:
        if not callable(fn):
            raise TypeError(f"{target_kind} callback must be callable")
        sname = validate_symbol_name(name)
        cb_name = sname if callback_name is None else callback_name
        if not isinstance(cb_name, str) or not cb_name:
            raise ExprSymbolsError("callback_name must be non-empty str")
        prev = store.get(cb_name)
        if prev is not None and prev is not fn:
            raise SlotConflictError(
                f"callback {cb_name!r} already bound to another function"
            )
        absent = self._resolve_absent(sname, absent_value)
        eff_kind = infer_symbol_kind(absent) if kind is None else kind
        self._add_symbol(
            sname, eff_kind, scope, absent, (source_tag, cb_name), owner_plugin
        )
        store[cb_name] = fn
        self._tracked_callbacks.append(
            TrackedCallbackInfo(
                sname, cb_name, target_kind, owner_plugin, scope, reason
            )
        )
        return self

    def register_const(
        self,
        name: str,
        value: Any,
        *,
        kind: SymbolKind | None = None,
        scope: SymbolScope = "global",
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册静态常量符号（启动期直接折叠）。"""
        sname = validate_symbol_name(name)
        norm_val = normalize_symbol_value(value)
        absent = self._resolve_absent(sname, absent_value)
        eff_kind = infer_symbol_kind(norm_val) if kind is None else kind
        self._add_symbol(
            sname, eff_kind, scope, absent, ("const", norm_val), owner_plugin
        )
        return self

    def register_char_field(
        self,
        name: str,
        path: str | Sequence[str],
        *,
        kind: SymbolKind | None = None,
        default: Any = UNSET,
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册直接读取角色持久化数据路径的角色作用域符号。"""
        return self._register_field(
            "char_data",
            "character",
            name,
            path,
            kind,
            default,
            absent_value,
            owner_plugin,
        )

    def register_char_action(
        self,
        name: str,
        field: ActionField,
        *,
        kind: SymbolKind | None = None,
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册直接读取角色当前行动字段的角色作用域符号。"""
        sname = validate_symbol_name(name)
        parsed = parse_action_field(field)
        absent = self._resolve_absent(sname, absent_value)
        eff_kind = action_field_default_kind(parsed) if kind is None else kind
        self._add_symbol(
            sname,
            eff_kind,
            "character",
            absent,
            ("char_action", parsed),
            owner_plugin,
        )
        return self

    def register_global_field(
        self,
        name: str,
        path: str | Sequence[str],
        *,
        kind: SymbolKind | None = None,
        default: Any = UNSET,
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册直接读取全局状态 data 路径的全局作用域符号。"""
        return self._register_field(
            "global_data",
            "global",
            name,
            path,
            kind,
            default,
            absent_value,
            owner_plugin,
        )

    def register_index_field(
        self,
        name: str,
        path: str | Sequence[str],
        *,
        kind: SymbolKind | None = None,
        default: Any = UNSET,
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册直接读取派生索引 index 路径的全局作用域符号。"""
        return self._register_field(
            "index_data",
            "global",
            name,
            path,
            kind,
            default,
            absent_value,
            owner_plugin,
        )

    def register_clock(
        self,
        name: str,
        *,
        kind: SymbolKind = "rational",
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册读取全局游戏时钟 clock 的全局作用域符号。"""
        sname = validate_symbol_name(name)
        absent = self._resolve_absent(sname, absent_value)
        self._add_symbol(
            sname, kind, "global", absent, ("clock",), owner_plugin
        )
        return self

    def register_bool_expr(
        self,
        name: str,
        expr: BoolExpr,
        *,
        scope: SymbolScope = "character",
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册由 BoolExpr 组合定义的布尔子表达式符号（启动期自动折叠）。"""
        if not isinstance(expr, BoolExpr):
            raise TypeError(f"expected BoolExpr, got {type(expr).__name__}")
        sname = validate_symbol_name(name)
        absent = self._resolve_absent(sname, absent_value)
        self._add_symbol(
            sname, "bool", scope, absent, ("bool_sub_expr", expr), owner_plugin
        )
        return self

    def register_formula_expr(
        self,
        name: str,
        expr: FormulaExpr,
        *,
        scope: SymbolScope = "character",
        absent_value: Any = UNSET,
        owner_plugin: str | None = None,
    ) -> Self:
        """注册由 FormulaExpr 组合定义的有理数子表达式符号（启动期自动折叠）。"""
        if not isinstance(expr, FormulaExpr):
            raise TypeError(f"expected FormulaExpr, got {type(expr).__name__}")
        sname = validate_symbol_name(name)
        absent = self._resolve_absent(sname, absent_value)
        self._add_symbol(
            sname,
            "rational",
            scope,
            absent,
            ("formula_sub_expr", expr),
            owner_plugin,
        )
        return self

    def register_bool_callback(
        self,
        name: str,
        fn: SymbolCallbackFn,
        *,
        scope: SymbolScope = "character",
        absent_value: Any = UNSET,
        callback_name: str | None = None,
        owner_plugin: str | None = None,
        reason: str = "",
    ) -> Self:
        """注册受追踪的 Python 布尔逃生舱回调符号。"""
        return self._register_callback(
            "bool",
            "bool_callback",
            self._bool_callbacks,
            name,
            fn,
            "bool",
            scope,
            absent_value,
            callback_name,
            owner_plugin,
            reason,
        )

    def register_formula_callback(
        self,
        name: str,
        fn: SymbolCallbackFn,
        *,
        scope: SymbolScope = "character",
        absent_value: Any = UNSET,
        callback_name: str | None = None,
        owner_plugin: str | None = None,
        reason: str = "",
    ) -> Self:
        """注册受追踪的 Python 精确数值逃生舱回调符号。"""
        return self._register_callback(
            "formula",
            "formula_callback",
            self._formula_callbacks,
            name,
            fn,
            "rational",
            scope,
            absent_value,
            callback_name,
            owner_plugin,
            reason,
        )

    def register_value_callback(
        self,
        name: str,
        fn: SymbolCallbackFn,
        *,
        kind: SymbolKind | None = None,
        scope: SymbolScope = "character",
        absent_value: Any = UNSET,
        callback_name: str | None = None,
        owner_plugin: str | None = None,
        reason: str = "",
    ) -> Self:
        """注册受追踪的 Python 通用值逃生舱回调符号。"""
        return self._register_callback(
            "value",
            "value_callback",
            self._value_callbacks,
            name,
            fn,
            kind,
            scope,
            absent_value,
            callback_name,
            owner_plugin,
            reason,
        )

    def compile(self) -> SymbolEngine:
        """编译并启动期折叠全部子表达式与槽位，生成不可变 SymbolEngine。"""
        return compile_symbol_engine(
            manifest_decls=self._manifest_decls,
            roles=self._roles,
            symbols=self._symbols,
            fallbacks=self._fallbacks,
            unions=self._unions,
            adjuster_modes=self._adjuster_modes,
            adjuster_terms=self._adjuster_terms,
            bool_callbacks=self._bool_callbacks,
            formula_callbacks=self._formula_callbacks,
            value_callbacks=self._value_callbacks,
            role_callbacks=self._role_callbacks,
            tracked_callbacks=tuple(self._tracked_callbacks),
        )
