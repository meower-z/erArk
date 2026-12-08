"""
启动期角色可用性标记注册构建器（_registry）：
收集内置预设与下游扩展的开放联合标记子句及派生组合标记，
并绑定至 expr_symbols.SymbolRegistryBuilder 供启动期常量折叠与编译。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Self

from plugins.expr_symbols import SymbolRegistryBuilder
from plugins.pure_expr import BoolExpr

from plugins.character_availability_flags._compiled import (
    CompiledAvailabilityFlags,
)
from plugins.character_availability_flags._types import (
    FLAG_SYMBOL_PREFIX,
    PLUGIN_ID,
    PRESET_FLAGS,
    FlagConflictError,
    FlagContribution,
    FlagKind,
    FlagSpec,
    validate_flag_name,
    validate_plugin_id,
    validate_text_field,
)


@dataclass(slots=True)
class _MutableFlagEntry:
    """注册期内部可变槽位记录，编译或快照导出时转为不可变 FlagSpec。"""

    name: str
    kind: FlagKind
    display_name: str = ""
    description: str = ""
    preset: bool = False
    owners: list[str] = field(default_factory=list)
    contributions: list[FlagContribution] = field(default_factory=list)
    derived_expr: BoolExpr | None = None

    def add_owner(self, owner: str | None) -> None:
        """按首次出现顺序无重复追加来源插件标识。"""
        if owner is not None and owner not in self.owners:
            self.owners.append(owner)

    def merge_metadata(self, display_name: str, description: str) -> None:
        """仅在当前字段为空时填充展示名与说明，保持多插件共登零冲突。"""
        if not self.display_name and display_name:
            self.display_name = display_name
        if not self.description and description:
            self.description = description

    def to_spec(self) -> FlagSpec:
        """导出当前条目的不可变 FlagSpec 快照（开放子句按确定性优先级排序）。"""
        ordered = tuple(
            sorted(self.contributions, key=lambda c: (-c.priority, c.order))
        )
        return FlagSpec(
            name=self.name,
            symbol=f"{FLAG_SYMBOL_PREFIX}{self.name}",
            kind=self.kind,
            display_name=self.display_name,
            description=self.description,
            preset=self.preset,
            owners=tuple(self.owners),
            contributions=ordered,
            derived_expr=self.derived_expr,
        )


def _combine_open_clauses(
    contributions: tuple[FlagContribution, ...],
) -> BoolExpr:
    """将已按优先级排序的开放子句合并为逻辑析取 BoolExpr，空集返回恒假。"""
    if not contributions:
        return BoolExpr.const(False)
    if len(contributions) == 1:
        return contributions[0].clause
    return BoolExpr.or_(*(item.clause for item in contributions))


class AvailabilityFlagRegistry:
    """启动期角色可用性标记注册表，支持多插件无冲突共登、开放 OR 贡献与派生组合。"""

    __slots__ = ("_flags", "_next_order")

    def __init__(self, *, include_presets: bool = True) -> None:
        """初始化标记注册表；默认预置 7 个 erArk 标准开放可用性标记。"""
        if not isinstance(include_presets, bool):
            raise TypeError("include_presets must be bool")
        self._flags: dict[str, _MutableFlagEntry] = {}
        self._next_order = 0
        if include_presets:
            for spec in PRESET_FLAGS:
                self._flags[spec.name] = _MutableFlagEntry(
                    name=spec.name,
                    kind="open",
                    display_name=spec.display_name,
                    description=spec.description,
                    preset=True,
                    owners=list(spec.owners),
                )

    def declare_flag(
        self,
        name: str,
        *,
        display_name: str = "",
        description: str = "",
        owner_plugin: str | None = None,
    ) -> Self:
        """声明开放可用性标记；多插件重复声明同一开放标记时无冲突合并。"""
        valid_name = validate_flag_name(name)
        valid_display = validate_text_field(display_name, field="display_name")
        valid_desc = validate_text_field(description, field="description")
        valid_owner = validate_plugin_id(owner_plugin, field="owner_plugin")
        existing = self._flags.get(valid_name)
        if existing is not None:
            if existing.kind != "open":
                raise FlagConflictError(
                    f"flag {valid_name!r} is already declared as derived"
                )
            existing.merge_metadata(valid_display, valid_desc)
            existing.add_owner(valid_owner)
            return self
        entry = _MutableFlagEntry(
            name=valid_name,
            kind="open",
            display_name=valid_display,
            description=valid_desc,
        )
        entry.add_owner(valid_owner)
        self._flags[valid_name] = entry
        return self

    def contribute(
        self,
        name: str,
        clause: BoolExpr,
        *,
        priority: int = 0,
        plugin_id: str | None = None,
        description: str = "",
    ) -> Self:
        """向开放可用性标记贡献一条布尔子句（逻辑 OR 合并），未声明时自动创建开放标记。"""
        valid_name = validate_flag_name(name)
        contrib = FlagContribution(
            clause=clause,
            priority=priority,
            order=self._next_order,
            plugin_id=plugin_id,
            description=description,
        )
        existing = self._flags.get(valid_name)
        if existing is not None:
            if existing.kind != "open":
                raise FlagConflictError(
                    f"cannot contribute open clause to derived flag {valid_name!r}"
                )
        else:
            existing = _MutableFlagEntry(name=valid_name, kind="open")
            self._flags[valid_name] = existing
        self._next_order += 1
        existing.add_owner(contrib.plugin_id)
        existing.contributions.append(contrib)
        return self

    def declare_derived(
        self,
        name: str,
        expr: BoolExpr,
        *,
        display_name: str = "",
        description: str = "",
        owner_plugin: str | None = None,
    ) -> Self:
        """声明由其他标记或符号组合而成的派生布尔标记；相同表达式幂等，冲突时报错。"""
        valid_name = validate_flag_name(name)
        if not isinstance(expr, BoolExpr):
            raise TypeError(
                f"expected BoolExpr for derived flag {valid_name!r}, "
                f"got {type(expr).__name__}"
            )
        valid_display = validate_text_field(display_name, field="display_name")
        valid_desc = validate_text_field(description, field="description")
        valid_owner = validate_plugin_id(owner_plugin, field="owner_plugin")
        existing = self._flags.get(valid_name)
        if existing is not None:
            if existing.kind != "derived":
                raise FlagConflictError(
                    f"flag {valid_name!r} is already declared as open"
                )
            if existing.derived_expr != expr:
                raise FlagConflictError(
                    f"derived flag {valid_name!r} has conflicting expression"
                )
            existing.merge_metadata(valid_display, valid_desc)
            existing.add_owner(valid_owner)
            return self
        entry = _MutableFlagEntry(
            name=valid_name,
            kind="derived",
            display_name=valid_display,
            description=valid_desc,
            derived_expr=expr,
        )
        entry.add_owner(valid_owner)
        self._flags[valid_name] = entry
        return self

    def get(self, name: str) -> FlagSpec | None:
        """按标记短名查询只读 FlagSpec 快照，未登记返回 None。"""
        if not isinstance(name, str):
            return None
        entry = self._flags.get(name)
        return None if entry is None else entry.to_spec()

    def specs(self) -> tuple[FlagSpec, ...]:
        """按登记顺序返回全部标记的不可变 FlagSpec 元组。"""
        return tuple(entry.to_spec() for entry in self._flags.values())

    def flag_names(self) -> tuple[str, ...]:
        """按登记顺序返回全部已登记标记短名元组。"""
        return tuple(self._flags.keys())

    def open_flag_names(self) -> tuple[str, ...]:
        """按登记顺序返回全部开放联合型标记短名元组。"""
        return tuple(
            name for name, entry in self._flags.items() if entry.kind == "open"
        )

    def derived_flag_names(self) -> tuple[str, ...]:
        """按登记顺序返回全部派生组合型标记短名元组。"""
        return tuple(
            name
            for name, entry in self._flags.items()
            if entry.kind == "derived"
        )

    def __contains__(self, name: object) -> bool:
        """判定给定短名是否已登记在当前注册表中。"""
        return isinstance(name, str) and name in self._flags

    def __len__(self) -> int:
        """返回当前注册表中的标记总数。"""
        return len(self._flags)

    def __iter__(self) -> Iterator[str]:
        """按登记顺序迭代全部已登记标记短名。"""
        return iter(self._flags)

    def copy(self) -> AvailabilityFlagRegistry:
        """返回独立深拷贝副本，修改副本不影响原注册表。"""
        cloned = AvailabilityFlagRegistry(include_presets=False)
        cloned._next_order = self._next_order
        for name, entry in self._flags.items():
            cloned._flags[name] = _MutableFlagEntry(
                name=entry.name,
                kind=entry.kind,
                display_name=entry.display_name,
                description=entry.description,
                preset=entry.preset,
                owners=list(entry.owners),
                contributions=list(entry.contributions),
                derived_expr=entry.derived_expr,
            )
        return cloned

    def bind_to_builder(
        self, builder: SymbolRegistryBuilder
    ) -> SymbolRegistryBuilder:
        """将全部开放标记（联合槽位 + 角色布尔子表达式）与派生标记绑定到 SymbolRegistryBuilder。"""
        if not isinstance(builder, SymbolRegistryBuilder):
            raise TypeError(
                f"expected SymbolRegistryBuilder, got {type(builder).__name__}"
            )
        for spec in self.specs():
            owner = spec.owners[0] if spec.owners else PLUGIN_ID
            if spec.kind == "open":
                builder.declare_union(spec.symbol)
                for contrib in spec.contributions:
                    builder.contribute_union(
                        spec.symbol,
                        contrib.clause,
                        priority=contrib.priority,
                        plugin_id=contrib.plugin_id,
                    )
                builder.register_bool_expr(
                    spec.symbol,
                    _combine_open_clauses(spec.contributions),
                    scope="character",
                    absent_value=False,
                    owner_plugin=owner,
                )
            else:
                assert spec.derived_expr is not None
                builder.register_bool_expr(
                    spec.symbol,
                    spec.derived_expr,
                    scope="character",
                    absent_value=False,
                    owner_plugin=owner,
                )
        return builder

    def compile(
        self, builder: SymbolRegistryBuilder | None = None
    ) -> CompiledAvailabilityFlags:
        """绑定标记并编译折叠为不可变 CompiledAvailabilityFlags 门面。"""
        target = SymbolRegistryBuilder() if builder is None else builder
        self.bind_to_builder(target)
        engine = target.compile()
        return CompiledAvailabilityFlags.from_engine(self, engine)
