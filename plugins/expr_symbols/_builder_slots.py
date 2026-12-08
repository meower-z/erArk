"""
符号构建器槽位与清单加载基类（_builder_slots）：
提供清单扩展加载、自定义角色槽位注册、回退值声明及开放联合条件与公式调节槽位注册。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Self

from Script.Modules.plugins import (
    MANIFESTS,
    SESSION,
    ManifestCatalog,
    ManifestExtensionEntry,
    PluginSelection,
    PluginSession,
    query_manifest_extensions,
)
from plugins.pure_expr import BoolExpr, FormulaExpr

from plugins.expr_symbols._manifest import parse_manifest_absent_values
from plugins.expr_symbols._types import (
    DEFAULT_ROLE,
    UNSET,
    VALID_KINDS,
    VALID_SCOPES,
    AdjusterMode,
    DuplicateSymbolError,
    ExprSymbolsError,
    ManifestSymbolInfo,
    MissingAbsentValueError,
    RoleCallbackFn,
    RoleResolver,
    SlotConflictError,
    SymbolCallbackFn,
    SymbolKind,
    SymbolScope,
    SymbolValue,
    TrackedCallbackInfo,
)
from plugins.expr_symbols._values import (
    normalize_symbol_value,
    parse_adjuster_mode,
    symbol_value_matches_kind,
    symbol_values_compatible_eq,
    validate_role_name,
    validate_symbol_name,
)


class _BuilderSlotsBase:
    """持有符号构建器状态并提供清单、角色、回退值与开放槽位注册方法。"""

    def __init__(self) -> None:
        """初始化空白符号注册构建器状态容器。"""
        self._manifest_decls: dict[str, ManifestSymbolInfo] = {}
        self._roles: dict[str, tuple[tuple[Any, ...], bool]] = {}
        self._symbols: dict[
            str,
            tuple[
                SymbolKind,
                SymbolScope,
                SymbolValue,
                tuple[Any, ...],
                str | None,
            ],
        ] = {}
        self._fallbacks: dict[str, SymbolValue] = {}
        self._unions: dict[str, list[tuple[BoolExpr, int, str | None]]] = {}
        self._adjuster_modes: dict[str, AdjusterMode | None] = {}
        self._adjuster_terms: dict[
            str, list[tuple[FormulaExpr, AdjusterMode | None, int, str | None]]
        ] = {}
        self._bool_callbacks: dict[str, SymbolCallbackFn] = {}
        self._formula_callbacks: dict[str, SymbolCallbackFn] = {}
        self._value_callbacks: dict[str, SymbolCallbackFn] = {}
        self._role_callbacks: dict[str, RoleCallbackFn] = {}
        self._tracked_callbacks: list[TrackedCallbackInfo] = []

    @classmethod
    def from_catalog(
        cls,
        catalog: ManifestCatalog = MANIFESTS,
        selection: PluginSelection | None = None,
    ) -> Self:
        """从清单目录零导入零磁盘加载 expr_symbols 扩展声明并构造构建器。"""
        entries = query_manifest_extensions(
            "expr_symbols", selection, catalog=catalog
        )
        return cls().load_manifest_extensions(entries)

    @classmethod
    def from_session(
        cls,
        session: PluginSession = SESSION,
        selection: PluginSelection | None = None,
    ) -> Self:
        """从插件会话当前选择加载 expr_symbols 扩展声明并构造构建器。"""
        return cls().load_manifest_extensions(
            session.query_extensions("expr_symbols", selection)
        )

    def load_manifest_extensions(
        self, entries: Iterable[ManifestExtensionEntry]
    ) -> Self:
        """批量载入来自 plugin.toml 的 [extensions.expr_symbols] 缺省值声明。"""
        for entry in entries:
            absent_map, scope_map = parse_manifest_absent_values(
                entry.section, plugin_id=entry.plugin_id
            )
            for sym_name, absent_val in absent_map.items():
                scope = scope_map.get(sym_name)
                if sym_name in self._manifest_decls:
                    raise DuplicateSymbolError(sym_name)
                existing = self._symbols.get(sym_name)
                if existing is not None:
                    if not entry.enabled:
                        raise DuplicateSymbolError(sym_name)
                    if not symbol_values_compatible_eq(existing[2], absent_val):
                        raise SlotConflictError(
                            f"symbol {sym_name!r} absent_value conflicts with manifest"
                        )
                    if scope is not None and scope != existing[1]:
                        raise SlotConflictError(
                            f"symbol {sym_name!r} scope conflicts with manifest"
                        )
                self._manifest_decls[sym_name] = ManifestSymbolInfo(
                    sym_name, entry.plugin_id, entry.enabled, absent_val, scope
                )
        return self

    def register_role(
        self,
        name: str,
        *,
        source: RoleResolver | None = None,
        allow_missing: bool = False,
        callback: RoleCallbackFn | None = None,
        callback_name: str | None = None,
        owner_plugin: str | None = None,
        reason: str = "",
    ) -> Self:
        """注册自定义角色槽位，支持显式绑定、状态字段读取或受追踪回调。"""
        role_name = validate_role_name(name)
        if not isinstance(allow_missing, bool):
            raise TypeError("allow_missing must be bool")
        if source is not None and callback is not None:
            raise ExprSymbolsError(
                "cannot pass both source and callback to register_role"
            )
        if callback is not None:
            resolver = RoleResolver.callback(
                callback,
                name=callback_name,
                owner_plugin=owner_plugin,
                reason=reason,
            )
        elif source is None:
            resolver = RoleResolver.explicit()
        elif isinstance(source, RoleResolver):
            resolver = source
        else:
            raise TypeError(
                f"source must be RoleResolver, got {type(source).__name__}"
            )
        if role_name == DEFAULT_ROLE or role_name in self._roles:
            raise SlotConflictError(f"role {role_name!r} is already registered")
        spec = resolver.source_spec
        if spec[0] == "callback":
            eff_cb = (
                callback_name
                if callback_name is not None
                else (
                    resolver.callback_name
                    if resolver.callback_name is not None
                    else f"role:{role_name}"
                )
            )
            if not isinstance(eff_cb, str) or not eff_cb:
                raise ExprSymbolsError(
                    "role callback_name must be non-empty str"
                )
            assert resolver.callback_fn is not None
            prev = self._role_callbacks.get(eff_cb)
            if prev is not None and prev is not resolver.callback_fn:
                raise SlotConflictError(
                    f"role callback {eff_cb!r} already bound to another function"
                )
            self._role_callbacks[eff_cb] = resolver.callback_fn
            spec = ("callback", eff_cb)
            eff_owner = (
                resolver.owner_plugin
                if resolver.owner_plugin is not None
                else owner_plugin
            )
            self._tracked_callbacks.append(
                TrackedCallbackInfo(
                    role_name,
                    eff_cb,
                    "role",
                    eff_owner,
                    None,
                    resolver.reason or reason,
                )
            )
        self._roles[role_name] = (spec, allow_missing)
        return self

    def declare_fallback(self, name: str, absent_value: Any) -> Self:
        """声明消费侧回退缺省值，仅在该符号未安装也未注册时生效。"""
        sname = validate_symbol_name(name)
        val = normalize_symbol_value(absent_value)
        if sname in self._fallbacks and not symbol_values_compatible_eq(
            self._fallbacks[sname], val
        ):
            raise SlotConflictError(
                f"conflicting fallback absent_value for symbol {sname!r}"
            )
        self._fallbacks[sname] = val
        return self

    def declare_union(self, name: str) -> Self:
        """声明开放联合条件槽位（无贡献者时折叠为恒假）。"""
        self._unions.setdefault(validate_symbol_name(name), [])
        return self

    def contribute_union(
        self,
        name: str,
        clause: BoolExpr,
        *,
        priority: int = 0,
        plugin_id: str | None = None,
    ) -> Self:
        """向开放联合条件槽位贡献一条带优先级的布尔子句。"""
        sname = validate_symbol_name(name)
        if not isinstance(clause, BoolExpr):
            raise TypeError(f"expected BoolExpr, got {type(clause).__name__}")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise TypeError("union priority must be int")
        self._unions.setdefault(sname, []).append((clause, priority, plugin_id))
        return self

    def declare_adjuster(self, name: str, mode: AdjusterMode) -> Self:
        """声明公式调节槽位及其合成模式（mul 或 add）。"""
        sname = validate_symbol_name(name)
        parsed = parse_adjuster_mode(mode)
        existing = self._adjuster_modes.get(sname)
        if existing is not None and existing != parsed:
            raise SlotConflictError(f"adjuster {sname!r} mode conflict")
        self._adjuster_modes[sname] = parsed
        self._adjuster_terms.setdefault(sname, [])
        return self

    def contribute_adjuster(
        self,
        name: str,
        term: FormulaExpr,
        *,
        mode: AdjusterMode | None = None,
        priority: int = 0,
        plugin_id: str | None = None,
    ) -> Self:
        """向公式调节槽位贡献一条带优先级与可选模式校验的公式项。"""
        sname = validate_symbol_name(name)
        if not isinstance(term, FormulaExpr):
            raise TypeError(f"expected FormulaExpr, got {type(term).__name__}")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise TypeError("adjuster priority must be int")
        parsed = None if mode is None else parse_adjuster_mode(mode)
        existing = self._adjuster_modes.get(sname)
        if parsed is not None:
            if existing is not None and existing != parsed:
                raise SlotConflictError(f"adjuster {sname!r} mode conflict")
            self._adjuster_modes[sname] = parsed
        self._adjuster_terms.setdefault(sname, []).append(
            (term, parsed, priority, plugin_id)
        )
        return self

    def _resolve_absent(self, name: str, absent_value: Any) -> SymbolValue:
        if absent_value is UNSET:
            decl = self._manifest_decls.get(name)
            if decl is not None and decl.enabled:
                return decl.absent_value
            raise MissingAbsentValueError(
                f"missing absent_value for symbol {name!r}"
            )
        return normalize_symbol_value(absent_value)

    def _add_symbol(
        self,
        name: str,
        kind: SymbolKind,
        scope: SymbolScope,
        absent_value: SymbolValue,
        source: tuple[Any, ...],
        owner_plugin: str | None,
    ) -> str:
        sname = validate_symbol_name(name)
        if kind not in VALID_KINDS:
            raise ExprSymbolsError(f"unknown symbol kind {kind!r}")
        if scope not in VALID_SCOPES:
            raise ExprSymbolsError(f"unknown symbol scope {scope!r}")
        if not symbol_value_matches_kind(absent_value, kind):
            raise TypeError(
                f"symbol {sname!r} absent_value does not match kind {kind!r}"
            )
        if sname in self._symbols:
            raise DuplicateSymbolError(sname)
        decl = self._manifest_decls.get(sname)
        if decl is not None:
            if not decl.enabled:
                raise DuplicateSymbolError(sname)
            if not symbol_values_compatible_eq(absent_value, decl.absent_value):
                raise SlotConflictError(
                    f"symbol {sname!r} absent_value conflicts with manifest"
                )
            if decl.scope is not None and decl.scope != scope:
                raise SlotConflictError(
                    f"symbol {sname!r} scope conflicts with manifest"
                )
        self._symbols[sname] = (kind, scope, absent_value, source, owner_plugin)
        return sname
