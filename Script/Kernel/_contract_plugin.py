"""
零导入副作用的声明式契约插件对象（Plugin）
==========================================
在插件模块导入时仅向自身实例登记字段、映射、行动、命令、事件、索引与迁移声明，
不触碰任何全局内核表，消除 fn.__module__ 隐式绑定陷阱。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from Script.Kernel._contract_changes import (
    AdoptFn,
    Changes,
    ClaimFn,
    Emit,
    InterruptChange,
    NumericBound,
    emit as make_emit,
    interrupt as make_interrupt,
)
from Script.Kernel._contract_fields import (
    AnyField,
    AnyMap,
    CharacterField,
    CharacterMap,
    EventScope,
    GlobalField,
    GlobalMap,
    IndexDef,
    ValueKind,
    WatchTarget,
    build_column_spec,
)
from Script.Kernel._contract_view import View, WatchSet, compile_watch
from Script.Kernel.schema import TableSpec
from Script.Kernel.state import JSON, Action
from Script.Kernel.world_views import Slot


@dataclass(frozen=True, slots=True)
class ActionDef:
    """插件声明的行动定义"""

    owner: str
    name: str
    start: Callable[[View, Action], Changes]
    end: Callable[[View, Action], Changes] | None = None


@dataclass(frozen=True, slots=True)
class CommandDef:
    """插件声明的零耗时管理命令定义（仅在静止边界运行，绝非 0 分钟行动）"""

    owner: str
    name: str
    handler: Callable[[View, Any], Changes]


@dataclass(frozen=True, slots=True)
class EventDef:
    """插件声明的内核事件定义：静态数值优先级、必填 watch、无 rng 触发器"""

    owner: str
    name: str
    priority: int
    scope: EventScope
    watch: WatchSet
    trigger: Callable[..., Any]
    handler: Callable[[View, Any], Changes]
    order_key: Callable[[str], Any] | None = None


@dataclass(frozen=True, slots=True)
class ClaimDef:
    """插件声明的旧档键认领迁移定义"""

    owner: str
    legacy_key: str
    migrate: ClaimFn


@dataclass(frozen=True, slots=True)
class EmitSubDef:
    """插件声明的提交后 Emit 主题订阅定义"""

    owner: str
    topic: str
    handler: Callable[[Emit], None]


def _scoped_name(plugin_id: str, name: str) -> str:
    if type(name) is not str or not name or name != name.strip():
        raise ValueError(
            f"contract symbol name must be non-empty str: {name!r}"
        )
    prefix = f"{plugin_id}."
    return name if name.startswith(prefix) else f"{prefix}{name}"


def _map_value_column(
    kind: ValueKind,
    default: JSON,
    scale: int,
    enum_values: Sequence[int | str] | None,
    item_kind: ValueKind | None,
    max_len: int | None,
) -> Any:
    if default is None:
        if kind is ValueKind.INT:
            default = 0
        elif kind is ValueKind.BOOL:
            default = False
        elif kind is ValueKind.NUM:
            default = 0
        elif kind is ValueKind.VEC:
            default = ()
    return build_column_spec(
        kind,
        default,
        scale=scale,
        enum_values=enum_values,
        item_kind=item_kind,
        max_len=max_len,
    )


class Plugin:
    """零导入全局副作用的声明式插件对象：所有字段、行动、事件与索引均仅保存在实例内"""

    def __init__(self, plugin_id: str, *, schema_version: int = 1) -> None:
        if (
            type(plugin_id) is not str
            or not plugin_id
            or plugin_id != plugin_id.strip()
        ):
            raise ValueError(f"invalid plugin_id {plugin_id!r}")
        if type(schema_version) is not int or schema_version < 1:
            raise ValueError("schema_version must be an exact int >= 1")
        self.id = plugin_id
        self.schema_version = schema_version
        self._fields: dict[str, AnyField] = {}
        self._maps: dict[str, AnyMap] = {}
        self._actions: dict[str, ActionDef] = {}
        self._commands: dict[str, CommandDef] = {}
        self._events: dict[str, EventDef] = {}
        self._indexes: dict[str, IndexDef] = {}
        self._claims: list[ClaimDef] = []
        self._adopts: list[AdoptFn] = []
        self._emit_subs: list[EmitSubDef] = []
        self._time_elapse: list[Callable[[View, int, int], Changes]] = []

    def _claim_key(self, key: str) -> str:
        if key in self._fields or key in self._maps:
            raise ValueError(
                f"duplicate state key {key!r} in plugin {self.id!r}"
            )
        return key

    def character_field(
        self,
        name: str,
        kind: ValueKind,
        default: JSON,
        *,
        min_value: NumericBound | None = None,
        max_value: NumericBound | None = None,
        scale: int = 1,
        enum_values: Sequence[int | str] | None = None,
        item_kind: ValueKind | None = None,
        max_len: int | None = None,
    ) -> CharacterField:
        """在插件实例上声明角色作用域标量字段"""
        key = self._claim_key(_scoped_name(self.id, name))
        col = build_column_spec(
            kind,
            default,
            scale=scale,
            enum_values=enum_values,
            item_kind=item_kind,
            max_len=max_len,
        )
        fld = CharacterField(self.id, key, col, min_value, max_value)
        self._fields[key] = fld
        return fld

    def global_field(
        self,
        name: str,
        kind: ValueKind,
        default: JSON,
        *,
        min_value: NumericBound | None = None,
        max_value: NumericBound | None = None,
        scale: int = 1,
        enum_values: Sequence[int | str] | None = None,
        item_kind: ValueKind | None = None,
        max_len: int | None = None,
    ) -> GlobalField:
        """在插件实例上声明全局作用域标量字段"""
        key = self._claim_key(_scoped_name(self.id, name))
        col = build_column_spec(
            kind,
            default,
            scale=scale,
            enum_values=enum_values,
            item_kind=item_kind,
            max_len=max_len,
        )
        fld = GlobalField(self.id, key, col, min_value, max_value)
        self._fields[key] = fld
        return fld

    def character_map(
        self,
        name: str,
        value_kind: ValueKind,
        default_value: JSON = None,
        *,
        scale: int = 1,
        enum_values: Sequence[int | str] | None = None,
        item_kind: ValueKind | None = None,
        max_len: int | None = None,
    ) -> CharacterMap:
        """在插件实例上声明角色作用域强类型映射表"""
        key = self._claim_key(_scoped_name(self.id, name))
        col = _map_value_column(
            value_kind, default_value, scale, enum_values, item_kind, max_len
        )
        mp = CharacterMap(self.id, key, col)
        self._maps[key] = mp
        return mp

    def global_map(
        self,
        name: str,
        value_kind: ValueKind,
        default_value: JSON = None,
        *,
        scale: int = 1,
        enum_values: Sequence[int | str] | None = None,
        item_kind: ValueKind | None = None,
        max_len: int | None = None,
    ) -> GlobalMap:
        """在插件实例上声明全局作用域强类型映射表"""
        key = self._claim_key(_scoped_name(self.id, name))
        col = _map_value_column(
            value_kind, default_value, scale, enum_values, item_kind, max_len
        )
        mp = GlobalMap(self.id, key, col)
        self._maps[key] = mp
        return mp

    def interrupt(self, who: str) -> InterruptChange:
        """构造归属本插件的行动打断变更"""
        return make_interrupt(who, owner=self.id)

    def emit(self, topic: str, payload: JSON = None) -> Emit:
        """构造归属本插件的提交后派发事件"""
        return make_emit(topic, payload, owner=self.id)

    def action(
        self,
        name: str,
        *,
        start: Callable[[View, Action], Changes],
        end: Callable[[View, Action], Changes] | None = None,
    ) -> ActionDef:
        """在插件实例上声明由本插件独占的行动"""
        full = _scoped_name(self.id, name)
        if full in self._actions:
            raise ValueError(f"duplicate action {full!r} in plugin {self.id!r}")
        defn = ActionDef(self.id, full, start, end)
        self._actions[full] = defn
        return defn

    def command(
        self, name: str, handler: Callable[[View, Any], Changes]
    ) -> CommandDef:
        """在插件实例上声明零耗时管理命令"""
        full = _scoped_name(self.id, name)
        if full in self._commands:
            raise ValueError(
                f"duplicate command {full!r} in plugin {self.id!r}"
            )
        defn = CommandDef(self.id, full, handler)
        self._commands[full] = defn
        return defn

    def event(
        self,
        name: str,
        *,
        watch: Iterable[WatchTarget],
        trigger: Callable[..., Any],
        handler: Callable[[View, Any], Changes],
        priority: int = 0,
        scope: EventScope = "global",
        order_key: Callable[[str], Any] | None = None,
    ) -> EventDef:
        """在插件实例上声明内核事件（必填非空 watch 与静态数值优先级）"""
        full = _scoped_name(self.id, name)
        if full in self._events:
            raise ValueError(f"duplicate event {full!r} in plugin {self.id!r}")
        watch_set = compile_watch(watch)
        if not (
            watch_set.tables
            or watch_set.indexes
            or watch_set.clock
            or watch_set.roster
            or watch_set.actions
        ):
            raise ValueError(f"event {full!r} requires non-empty watch")
        defn = EventDef(
            self.id,
            full,
            priority,
            scope,
            watch_set,
            trigger,
            handler,
            order_key,
        )
        self._events[full] = defn
        return defn

    def index(
        self,
        name: str,
        *,
        sources: Iterable[WatchTarget],
        build: Callable[[Any], JSON],
        update: Callable[[Any, JSON, frozenset[Slot]], JSON] | None = None,
    ) -> IndexDef:
        """在插件实例上声明派生索引"""
        full = _scoped_name(self.id, name)
        if full in self._indexes:
            raise ValueError(f"duplicate index {full!r} in plugin {self.id!r}")
        defn = IndexDef(self.id, full, tuple(sources), build, update)
        self._indexes[full] = defn
        return defn

    def claim(self, legacy_key: str, migrate: ClaimFn) -> ClaimDef:
        """声明旧档键认领迁移回调"""
        defn = ClaimDef(self.id, legacy_key, migrate)
        self._claims.append(defn)
        return defn

    def adopt(self, fn: AdoptFn) -> AdoptFn:
        """声明幂等读档接管与归一化回调"""
        self._adopts.append(fn)
        return fn

    def on_emit(
        self, topic: str, handler: Callable[[Emit], None]
    ) -> EmitSubDef:
        """声明提交后 Emit 主题监听器"""
        defn = EmitSubDef(self.id, topic, handler)
        self._emit_subs.append(defn)
        return defn

    def on_time_elapse(
        self, fn: Callable[[View, int, int], Changes]
    ) -> Callable[[View, int, int], Changes]:
        """声明时间流逝演化处理器"""
        self._time_elapse.append(fn)
        return fn

    def table_specs(self) -> tuple[TableSpec, ...]:
        """导出本插件全部字段与映射对应的 Schema 表规格"""
        out: list[TableSpec] = []
        for fld in self._fields.values():
            out.append(fld.to_table_spec())
        for mp in self._maps.values():
            out.append(mp.to_table_spec())
        return tuple(out)

    def state_keys(self) -> frozenset[str]:
        """返回本插件拥有的全部全局与角色持久化表键集合"""
        return frozenset((*self._fields, *self._maps))

    def global_keys(self) -> tuple[str, ...]:
        """返回本插件拥有的全局持久化表键升序元组"""
        return tuple(
            sorted(
                k
                for k, v in (*self._fields.items(), *self._maps.items())
                if v.scope == "global"
            )
        )

    def character_keys(self) -> tuple[str, ...]:
        """返回本插件拥有的角色持久化表键升序元组"""
        return tuple(
            sorted(
                k
                for k, v in (*self._fields.items(), *self._maps.items())
                if v.scope == "character"
            )
        )

    def action_names(self) -> tuple[str, ...]:
        """返回本插件声明的全部行动名"""
        return tuple(self._actions)
