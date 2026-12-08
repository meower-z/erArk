"""
不可变已编译角色可用性标记门面（_compiled）：
包装已编译的 expr_symbols.SymbolEngine，缓存启动期折叠后的展开 AST 与符号引用 AST，
提供纯只读 (GameState, character) -> bool 谓词、多角色 SymbolQuery 复用及 ConditionFilter 索引桥接。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from plugins.expr_symbols import (
    CompiledRuleIndex,
    SymbolEngine,
    SymbolQuery,
    SymbolRegistryBuilder,
    validate_role_name,
)
from plugins.pure_expr import BoolExpr

from plugins.character_availability_flags._types import (
    AvailabilityFlagError,
    FlagSpec,
    UnknownFlagError,
    flag_expr,
)

if TYPE_CHECKING:
    from plugins.character_availability_flags._registry import (
        AvailabilityFlagRegistry,
    )


def _coerce_flag_iterable(
    flags: Iterable[str], *, field_name: str
) -> tuple[str, ...]:
    """校验标记名称集合为非字符串的合法可迭代对象并转为元组。"""
    if isinstance(flags, (str, bytes, bytearray)):
        raise TypeError(
            f"{field_name} must be an iterable of flag names, "
            f"not {type(flags).__name__}"
        )
    return tuple(flags)


class CompiledAvailabilityFlags:
    """不可变已编译角色可用性标记门面，基于 expr_symbols.SymbolEngine 提供纯只读求值与索引。"""

    __slots__ = (
        "_compiled_exprs",
        "_derived_names",
        "_engine",
        "_open_names",
        "_specs",
        "_symbol_exprs",
    )

    def __init__(
        self,
        *,
        engine: SymbolEngine,
        specs: Mapping[str, FlagSpec],
        compiled_exprs: Mapping[str, BoolExpr],
        symbol_exprs: Mapping[str, BoolExpr],
        open_names: tuple[str, ...],
        derived_names: tuple[str, ...],
    ) -> None:
        """使用已编译符号引擎与预折叠表达式映射构造不可变可用性标记门面。"""
        self._engine = engine
        self._specs: Mapping[str, FlagSpec] = MappingProxyType(dict(specs))
        self._compiled_exprs: Mapping[str, BoolExpr] = MappingProxyType(
            dict(compiled_exprs)
        )
        self._symbol_exprs: Mapping[str, BoolExpr] = MappingProxyType(
            dict(symbol_exprs)
        )
        self._open_names = open_names
        self._derived_names = derived_names

    @classmethod
    def from_engine(
        cls,
        registry: AvailabilityFlagRegistry,
        engine: SymbolEngine,
    ) -> CompiledAvailabilityFlags:
        """从已绑定的共享 SymbolEngine 构建不可变可用性标记门面并预折叠全部标记 AST。"""
        from plugins.character_availability_flags._registry import (
            AvailabilityFlagRegistry as _Registry,
        )

        if not isinstance(registry, _Registry):
            raise TypeError(
                f"expected AvailabilityFlagRegistry, got {type(registry).__name__}"
            )
        if not isinstance(engine, SymbolEngine):
            raise TypeError(
                f"expected SymbolEngine, got {type(engine).__name__}"
            )
        registered = frozenset(engine.registered_symbols())
        specs: dict[str, FlagSpec] = {}
        compiled_exprs: dict[str, BoolExpr] = {}
        symbol_exprs: dict[str, BoolExpr] = {}
        open_names: list[str] = []
        derived_names: list[str] = []
        for spec in registry.specs():
            if spec.symbol not in registered:
                raise AvailabilityFlagError(
                    f"flag {spec.name!r} ({spec.symbol!r}) is not bound in SymbolEngine"
                )
            specs[spec.name] = spec
            if spec.kind == "open":
                open_names.append(spec.name)
                compiled_exprs[spec.name] = engine.compile_union(spec.symbol)
            else:
                assert spec.derived_expr is not None
                derived_names.append(spec.name)
                compiled_exprs[spec.name] = engine.fold_bool(spec.derived_expr)
            symbol_exprs[spec.name] = engine.fold_bool(flag_expr(spec.name))
        return cls(
            engine=engine,
            specs=specs,
            compiled_exprs=compiled_exprs,
            symbol_exprs=symbol_exprs,
            open_names=tuple(open_names),
            derived_names=tuple(derived_names),
        )

    @property
    def engine(self) -> SymbolEngine:
        """返回底层不可变 expr_symbols.SymbolEngine。"""
        return self._engine

    @property
    def specs(self) -> Mapping[str, FlagSpec]:
        """返回只读标记短名到 FlagSpec 的有序映射。"""
        return self._specs

    def _require_spec(self, name: str) -> FlagSpec:
        """校验标记名已登记并返回其 FlagSpec，未登记时抛 UnknownFlagError。"""
        if not isinstance(name, str):
            raise TypeError(f"flag name must be str, got {type(name).__name__}")
        spec = self._specs.get(name)
        if spec is None:
            raise UnknownFlagError(f"unknown availability flag: {name!r}")
        return spec

    def _resolve_target_names(
        self,
        flags: Iterable[str] | None,
        *,
        include_derived: bool,
    ) -> tuple[str, ...]:
        """解析并提前校验待求值的标记名列表，确保错字不会被短路掩盖。"""
        if not isinstance(include_derived, bool):
            raise TypeError("include_derived must be bool")
        if flags is None:
            return (
                tuple(self._specs.keys())
                if include_derived
                else self._open_names
            )
        raw_names = _coerce_flag_iterable(flags, field_name="flags")
        return tuple(self._require_spec(name).name for name in raw_names)

    def flag_names(self) -> tuple[str, ...]:
        """返回全部已编译标记短名元组。"""
        return tuple(self._specs.keys())

    def open_flag_names(self) -> tuple[str, ...]:
        """返回全部开放联合型标记短名元组。"""
        return self._open_names

    def derived_flag_names(self) -> tuple[str, ...]:
        """返回全部派生组合型标记短名元组。"""
        return self._derived_names

    def spec(self, name: str) -> FlagSpec:
        """获取指定标记的不可变规格，未登记时抛 UnknownFlagError。"""
        return self._require_spec(name)

    def compiled_expr(self, name: str) -> BoolExpr:
        """返回启动期折叠后的展开 BoolExpr AST（可直接交由 ConditionFilter 提取原子索引）。"""
        return self._compiled_exprs[self._require_spec(name).name]

    def symbol_expr(self, name: str, *, role: str | None = None) -> BoolExpr:
        """返回标记符号引用经启动期折叠后的 BoolExpr（支持可选角色前缀）。"""
        valid = self._require_spec(name).name
        if role is None:
            return self._symbol_exprs[valid]
        return self._engine.fold_bool(flag_expr(valid, role=role))

    def folded_const(self, name: str) -> bool | None:
        """若标记在启动期已折叠为布尔常量则返回该值，否则返回 None。"""
        expr = self._symbol_exprs[self._require_spec(name).name]
        return bool(expr.spec[1]) if expr.spec[0] == "const" else None

    def is_always_false(self, name: str) -> bool:
        """判定标记在当前插件配置下是否已在启动期折叠为恒假。"""
        return self.folded_const(name) is False

    def build_rule_index[T](
        self,
        rules: Iterable[tuple[BoolExpr, T]],
        *,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> CompiledRuleIndex[T]:
        """委托底层 SymbolEngine 对含可用性标记的规则执行启动期折叠与 ConditionFilter 建索引。"""
        return self._engine.build_rule_index(rules, fallbacks=fallbacks)

    def eval_flag(
        self,
        query: SymbolQuery,
        flag: str,
        *,
        role: str | None = None,
    ) -> bool:
        """在现有 SymbolQuery 会话上复用缓存求值单个可用性标记。"""
        if not isinstance(query, SymbolQuery):
            raise TypeError(f"expected SymbolQuery, got {type(query).__name__}")
        spec = self._require_spec(flag)
        ref = (
            spec.symbol
            if role is None
            else f"{validate_role_name(role)}:{spec.symbol}"
        )
        return query.resolve_bool(ref)

    def eval_active_flags(
        self,
        query: SymbolQuery,
        *,
        flags: Iterable[str] | None = None,
        role: str | None = None,
        include_derived: bool = False,
    ) -> frozenset[str]:
        """在现有 SymbolQuery 会话上求值并返回所有为真的标记短名集合。"""
        if not isinstance(query, SymbolQuery):
            raise TypeError(f"expected SymbolQuery, got {type(query).__name__}")
        eff_role = None if role is None else validate_role_name(role)
        names = self._resolve_target_names(
            flags, include_derived=include_derived
        )
        return frozenset(
            name
            for name in names
            if query.resolve_bool(
                self._specs[name].symbol
                if eff_role is None
                else f"{eff_role}:{self._specs[name].symbol}"
            )
        )

    def eval_all(
        self,
        query: SymbolQuery,
        *,
        flags: Iterable[str] | None = None,
        role: str | None = None,
        include_derived: bool = True,
    ) -> dict[str, bool]:
        """在现有 SymbolQuery 会话上求值并返回各标记的布尔结果字典。"""
        if not isinstance(query, SymbolQuery):
            raise TypeError(f"expected SymbolQuery, got {type(query).__name__}")
        eff_role = None if role is None else validate_role_name(role)
        names = self._resolve_target_names(
            flags, include_derived=include_derived
        )
        return {
            name: query.resolve_bool(
                self._specs[name].symbol
                if eff_role is None
                else f"{eff_role}:{self._specs[name].symbol}"
            )
            for name in names
        }

    def is_flagged(self, game_state: Any, character: str, flag: str) -> bool:
        """纯只读谓词 (GameState, character) -> bool，求值角色是否命中指定标记。"""
        spec = self._require_spec(flag)
        if not isinstance(character, str):
            raise TypeError(
                f"character must be str, got {type(character).__name__}"
            )
        return self._engine.query(game_state, actor=character).resolve_bool(
            spec.symbol
        )

    def active_flags(
        self,
        game_state: Any,
        character: str,
        *,
        flags: Iterable[str] | None = None,
        include_derived: bool = False,
    ) -> frozenset[str]:
        """单次查询求值角色当前命中的所有独立可用性标记集合。"""
        if not isinstance(character, str):
            raise TypeError(
                f"character must be str, got {type(character).__name__}"
            )
        names = self._resolve_target_names(
            flags, include_derived=include_derived
        )
        query = self._engine.query(game_state, actor=character)
        return frozenset(
            name
            for name in names
            if query.resolve_bool(self._specs[name].symbol)
        )

    def evaluate(
        self,
        game_state: Any,
        character: str,
        *,
        flags: Iterable[str] | None = None,
        include_derived: bool = True,
    ) -> dict[str, bool]:
        """单次查询求值角色在指定标记集上的全部独立布尔结果。"""
        if not isinstance(character, str):
            raise TypeError(
                f"character must be str, got {type(character).__name__}"
            )
        names = self._resolve_target_names(
            flags, include_derived=include_derived
        )
        query = self._engine.query(game_state, actor=character)
        return {
            name: query.resolve_bool(self._specs[name].symbol) for name in names
        }

    def any_flagged(
        self,
        game_state: Any,
        character: str,
        flags: Iterable[str],
    ) -> bool:
        """判定角色是否命中给定标记集合中的任意一个（先校验全名再短路求值）。"""
        if not isinstance(character, str):
            raise TypeError(
                f"character must be str, got {type(character).__name__}"
            )
        names = self._resolve_target_names(flags, include_derived=True)
        if not names:
            return False
        query = self._engine.query(game_state, actor=character)
        return any(
            query.resolve_bool(self._specs[name].symbol) for name in names
        )

    def all_flagged(
        self,
        game_state: Any,
        character: str,
        flags: Iterable[str],
    ) -> bool:
        """判定角色是否同时命中给定标记集合中的全部标记（先校验全名再短路求值）。"""
        if not isinstance(character, str):
            raise TypeError(
                f"character must be str, got {type(character).__name__}"
            )
        names = self._resolve_target_names(flags, include_derived=True)
        if not names:
            return True
        query = self._engine.query(game_state, actor=character)
        return all(
            query.resolve_bool(self._specs[name].symbol) for name in names
        )

    def __contains__(self, name: object) -> bool:
        """判定标记短名是否存在于已编译门面中。"""
        return isinstance(name, str) and name in self._specs

    def __len__(self) -> int:
        """返回已编译门面中的标记总数。"""
        return len(self._specs)

    def __iter__(self) -> Iterator[str]:
        """按登记顺序迭代全部已编译标记短名。"""
        return iter(self._specs)


def compile_availability_flags(
    registry: AvailabilityFlagRegistry,
    builder: SymbolRegistryBuilder | None = None,
) -> CompiledAvailabilityFlags:
    """将给定角色可用性标记注册表绑定并编译为不可变 CompiledAvailabilityFlags 门面。"""
    from plugins.character_availability_flags._registry import (
        AvailabilityFlagRegistry as _Registry,
    )

    if not isinstance(registry, _Registry):
        raise TypeError(
            f"expected AvailabilityFlagRegistry, got {type(registry).__name__}"
        )
    return registry.compile(builder)
