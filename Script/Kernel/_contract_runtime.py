from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

from Script.Kernel._contract_errors import (
    EMPTY_LEGACY_READS,
    normalize_legacy_reads,
)
from Script.Kernel._contract_fields import IndexDef
from Script.Kernel._contract_indexes import (
    order_indexes,
    refresh_index_list,
    verify_index_list,
)
from Script.Kernel._contract_plugin import (
    ActionDef,
    CommandDef,
    EventDef,
    Plugin,
)
from Script.Kernel._contract_view import TriggerView, WatchSet
from Script.Kernel._contract_write import WriteHandle
from Script.Kernel._world_boundary import Boundary
from Script.Kernel._world_draft import in_pick_draft
from Script.Kernel.schema import default_schema
from Script.Kernel.state import Action
from Script.Kernel.world import World
from Script.Kernel.world_views import ReadOnlyWorldView, Slot


def _claim_unique(name: str, seen: set[str], label: str) -> None:
    if name in seen:
        raise ValueError(f"duplicate {label} {name!r}")
    seen.add(name)


class ContractRuntime:
    def __init__(self) -> None:
        self._plugins: tuple[Plugin, ...] = ()
        self._by_id: dict[str, Plugin] = {}
        self._legacy_reads: dict[str, frozenset[str]] = {}
        self._commands: dict[str, CommandDef] = {}
        self._indexes: list[tuple[IndexDef, WatchSet]] = []
        self._mounted_actions: list[str] = []
        self._mounted_events: list[str] = []
        self._strict_watch: bool = False
        self._time_hook_installed: bool = False

    @property
    def strict_watch(self) -> bool:
        """返回触发器是否处于测试期严格 watch 拦截模式"""
        return self._strict_watch

    def set_strict_watch(self, enabled: bool) -> None:
        """开启或关闭触发器测试期严格 watch 拦截模式"""
        self._strict_watch = bool(enabled)

    def active_plugins(self) -> tuple[Plugin, ...]:
        """按拓扑序返回当前会话挂载的契约插件元组"""
        return self._plugins

    def plugin(self, plugin_id: str) -> Plugin | None:
        """按 plugin_id 查询当前会话挂载的契约插件"""
        return self._by_id.get(plugin_id)

    def legacy_reads_of(self, plugin_id: str) -> frozenset[str]:
        """返回当前会话挂载插件获准读取的过渡遗留表键集合"""
        return self._legacy_reads.get(plugin_id, EMPTY_LEGACY_READS)

    def index(self, key: str) -> IndexDef | None:
        return next((idx for idx, _ in self._indexes if idx.key == key), None)

    def has_indexes(self) -> bool:
        """当前会话是否存在已挂载的契约派生索引"""
        return bool(self._indexes)

    def _handle(self, core: Any, owner: str) -> WriteHandle:
        return WriteHandle(
            core.world(),
            core._context.boundary,
            plugin_id=owner,
            legacy_reads=self.legacy_reads_of(owner),
        )

    def _ensure_time_hook(self) -> None:
        if self._time_hook_installed:
            return
        from Script.Kernel import core

        def _on_time_elapse(start: int, end: int) -> tuple[int, int]:
            for plugin in self._plugins:
                for fn in plugin._time_elapse:
                    fn(self._handle(core, plugin.id), start, end)
            return (start, end)

        _on_time_elapse.__module__ = core.__name__
        core.input_hook(core.time_elapse)(_on_time_elapse)
        self._time_hook_installed = True

    def _clear_mounted(self, core: Any) -> None:
        for name in self._mounted_actions:
            core._remove_action(name)
        for name in self._mounted_events:
            core._event_table.remove(name)
            core._remove_body(name)
            core._remove_body(f"{name}.trigger")
        self._mounted_actions.clear()
        self._mounted_events.clear()
        self._plugins = ()
        self._by_id.clear()
        self._legacy_reads.clear()
        self._commands.clear()
        self._indexes.clear()

    def _validate_mount(
        self,
        core: Any,
        plugins: Sequence[Plugin],
        legacy_reads: Mapping[str, Iterable[str]] | None = None,
    ) -> tuple[list[tuple[IndexDef, WatchSet]], dict[str, frozenset[str]]]:
        seen_ids: set[str] = set()
        seen_actions: set[str] = set()
        seen_commands: set[str] = set()
        seen_events: set[str] = set()
        seen_indexes: set[str] = set()
        raw_indexes: list[IndexDef] = []
        prev_actions = set(self._mounted_actions)
        prev_events = set(self._mounted_events)
        for plugin in plugins:
            if not isinstance(plugin, Plugin):
                raise TypeError(f"expected Plugin, got {plugin!r}")
            _claim_unique(plugin.id, seen_ids, "plugin id")
            for act_name in plugin._actions:
                _claim_unique(act_name, seen_actions, "action")
                if act_name not in prev_actions and (
                    act_name in core._actions
                    or act_name in core._bodies
                    or f"{act_name}.end" in core._bodies
                ):
                    raise ValueError(
                        f"action {act_name!r} collides with existing registration"
                    )
            for cmd_name in plugin._commands:
                _claim_unique(cmd_name, seen_commands, "command")
            for ev_name in plugin._events:
                _claim_unique(ev_name, seen_events, "event")
                if ev_name not in prev_events and (
                    core._event_table.has(ev_name)
                    or ev_name in core._bodies
                    or f"{ev_name}.trigger" in core._bodies
                ):
                    raise ValueError(
                        f"event {ev_name!r} collides with existing registration"
                    )
            for idx_def in plugin._indexes.values():
                _claim_unique(idx_def.key, seen_indexes, "index")
                raw_indexes.append(idx_def)
        normalized_reads: dict[str, frozenset[str]] = {}
        if legacy_reads is not None:
            if not isinstance(legacy_reads, Mapping):
                raise TypeError(
                    f"legacy_reads must be a mapping, got {type(legacy_reads).__name__}"
                )
            for pid, keys in legacy_reads.items():
                if pid not in seen_ids:
                    raise ValueError(
                        f"legacy_reads references unmounted plugin {pid!r}"
                    )
                normalized = normalize_legacy_reads(keys)
                if normalized:
                    normalized_reads[pid] = normalized
        return order_indexes(raw_indexes), normalized_reads

    def mount_plugins(
        self,
        plugins: Sequence[Plugin],
        *,
        legacy_reads: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        """在空闲态按拓扑序原子挂载契约插件并重建 Schema 与内核登记表"""
        from Script.Kernel import core

        core._require_idle("mount_plugins")
        ordered_indexes, normalized_reads = self._validate_mount(
            core, plugins, legacy_reads
        )
        if in_pick_draft():
            raise RuntimeError("mount_plugins() inside a pick draft")
        specs_by_owner = {p.id: p.table_specs() for p in plugins}
        if default_schema().sync_owner_tables(specs_by_owner):
            core._detach_world()
        if plugins:
            self._ensure_time_hook()
        self._clear_mounted(core)
        self._plugins = tuple(plugins)
        self._by_id = {p.id: p for p in plugins}
        self._legacy_reads = normalized_reads
        self._indexes = ordered_indexes
        core_mod = core.__name__
        for plugin in plugins:
            for act_def in plugin._actions.values():
                self._register_action(core, act_def)
            for cmd_def in plugin._commands.values():
                self._commands[cmd_def.name] = cmd_def
            for ev_def in plugin._events.values():
                self._register_event(core, core_mod, ev_def)
        core._invalidate_runtime()

    def _register_action(self, core: Any, defn: ActionDef) -> None:
        def _start_wrap(act: Action) -> tuple[()]:
            defn.start(self._handle(core, defn.owner), act)
            return ()

        core._register_action(defn.name, _start_wrap)
        self._mounted_actions.append(defn.name)
        if defn.end is not None:
            end_fn = defn.end

            def _end_wrap(act: Action) -> tuple[()]:
                end_fn(self._handle(core, defn.owner), act)
                return ()

            core._register_end(defn.name, _end_wrap)

    def _register_event(self, core: Any, core_mod: str, defn: EventDef) -> None:
        def _trig_wrap(rw: ReadOnlyWorldView, *rest: str) -> Any:
            world = cast(World, rw._world)
            tv = TriggerView(
                world,
                Boundary(world),
                sub=world.sub,
                reads=rw._reads,
                watch=defn.watch,
                strict_watch=self._strict_watch,
                plugin_id=defn.owner,
                legacy_reads=self.legacy_reads_of(defn.owner),
            )
            return defn.trigger(tv, *rest)

        def _handler_wrap(data: Any) -> tuple[()]:
            defn.handler(self._handle(core, defn.owner), data)
            return ()

        _trig_wrap.__module__ = core_mod
        _handler_wrap.__module__ = core_mod
        spec = core.EventSpec(
            defn.name,
            defn.scope,
            defn.order_key,
            defn.priority,
            trigger=_trig_wrap,
            read_tables=tuple(sorted(defn.watch.tables)),
            read_clock=defn.watch.clock,
            read_actions=defn.watch.actions,
            read_roster=defn.watch.roster,
        )
        core._bodies[f"{defn.name}.trigger"] = _trig_wrap
        core._hook_only.add(f"{defn.name}.trigger")
        core._bodies[defn.name] = _handler_wrap
        core._hook_only.add(defn.name)
        core._event_table.add(defn.name, core_mod, spec)
        self._mounted_events.append(defn.name)

    def refresh_indexes(
        self,
        world: World,
        changed_slots: frozenset[Slot] | None = None,
        *,
        force_rebuild: bool = False,
    ) -> None:
        """按拓扑序刷新挂载插件声明的派生索引，并向依赖索引的下游传递索引变更槽"""
        refresh_index_list(
            self._indexes,
            world,
            changed_slots,
            force_rebuild=force_rebuild,
            legacy_reads=self._legacy_reads,
        )

    def verify_index_parity(self, world: World) -> None:
        """校验每个挂载插件的派生索引当前值与 build(view) 规范全量结果一致"""
        verify_index_list(self._indexes, world, legacy_reads=self._legacy_reads)

    def run_command(self, name: str, args: Any = None) -> None:
        from Script.Kernel import core

        core._require_idle("run_command")
        if core.in_pick_draft():
            raise RuntimeError("run_command() inside a pick draft")
        defn = self._commands.get(name)
        if defn is None:
            raise RuntimeError(f"command {name!r} is not active")
        core._world_rt.flush_if_idle(core._context, core._ends)
        handle = self._handle(core, defn.owner)
        defn.handler(handle, args)
        core._world_rt.flush_if_idle(core._context, core._ends)
        core.world().bump_epoch()


RUNTIME = ContractRuntime()
