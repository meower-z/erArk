"""
内核契约插件会话挂载运行时（ContractRuntime）
=============================================
管理当前对局会话挂载的契约插件、动态 Schema 同步、待提交变更缓冲、
提交后 Emit 派发、提交与回滚派生索引刷新、零耗时命令执行以及旧档认领/接管。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from Script.Kernel._contract_changes import (
    Change,
    Changes,
    ClaimContext,
    Emit,
    is_change,
)
from Script.Kernel._contract_commit import (
    clear_pending_targets,
    commit_changes,
    mark_pending_changes,
)
from Script.Kernel._contract_fields import IndexDef, WatchTarget
from Script.Kernel._contract_plugin import (
    ActionDef,
    CommandDef,
    EventDef,
    Plugin,
)
from Script.Kernel._contract_view import TriggerView, View, compile_watch
from Script.Kernel._world_boundary import Boundary
from Script.Kernel.schema import default_schema
from Script.Kernel.state import Action, frozen
from Script.Kernel.world import World
from Script.Kernel.world_views import CLOCK, ROSTER, ReadOnlyWorldView, Slot


def _check_changes(result: object, origin: str) -> Changes:
    if not isinstance(result, tuple) or not all(is_change(c) for c in result):
        raise TypeError(
            f"{origin} must return tuple[Change, ...], got {result!r}"
        )
    return cast(Changes, result)


def _slots_match_sources(
    slots: frozenset[Slot], sources: tuple[WatchTarget, ...]
) -> bool:
    watch = compile_watch(sources)
    for slot in slots:
        tag = slot[0]
        if slot == CLOCK and watch.clock:
            return True
        if slot == ROSTER and watch.roster:
            return True
        if tag == "a" and watch.actions:
            return True
        if tag in ("g", "gf") and len(slot) >= 2 and slot[1] in watch.tables:
            return True
        if tag in ("c", "cf") and len(slot) >= 3 and slot[2] in watch.tables:
            return True
        if (
            tag in ("i", "is", "ip")
            and len(slot) >= 2
            and slot[1] in watch.indexes
        ):
            return True
    return False


class ContractRuntime:
    """管理当前对局会话挂载的契约插件、待提交变更缓冲、索引维护与提交后 Emit"""

    def __init__(self) -> None:
        self._plugins: tuple[Plugin, ...] = ()
        self._by_id: dict[str, Plugin] = {}
        self._order: dict[str, int] = {}
        self._commands: dict[str, CommandDef] = {}
        self._indexes: list[IndexDef] = []
        self._emit_subs: dict[str, list[Callable[[Emit], None]]] = {}
        self._mounted_actions: list[str] = []
        self._mounted_events: list[str] = []
        self._pending_changes: list[Change] = []
        self._pending_emits: list[Emit] = []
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

    def plugin_order(self) -> Mapping[str, int]:
        """返回当前会话插件 id 到拓扑序位置的映射"""
        return self._order

    def submit(self, changes: Sequence[Change]) -> None:
        """提交一批契约变更到当前步待提交缓冲并登记过期读目标"""
        checked = _check_changes(tuple(changes), "submit")
        if not checked:
            return
        self._pending_changes.extend(checked)
        mark_pending_changes(checked)

    def has_pending(self) -> bool:
        """当前步是否存在尚未提交的契约变更"""
        return bool(self._pending_changes)

    def _make_view(self, plugin_id: str) -> View:
        from Script.Kernel import core

        ctx = core._context
        w = core._world_rt.ensure_world(ctx.state, sub=ctx.sub)
        return View(w, ctx.boundary, sub=ctx.sub, plugin_id=plugin_id)

    def _ensure_time_hook(self) -> None:
        if self._time_hook_installed:
            return
        from Script.Kernel import core

        def _on_time_elapse(start: int, end: int) -> tuple[int, int]:
            for plugin in self._plugins:
                for fn in plugin._time_elapse:
                    view = self._make_view(plugin.id)
                    changes = _check_changes(
                        fn(view, start, end), f"{plugin.id}.time_elapse"
                    )
                    self.submit(changes)
            return (start, end)

        _on_time_elapse.__module__ = core.__name__
        core.input_hook(core.time_elapse)(_on_time_elapse)
        self._time_hook_installed = True

    def unmount_plugins(self) -> None:
        """卸载全部当前挂载的契约插件并清理其 Schema、行动、事件、命令与索引"""
        from Script.Kernel import core

        if core._context.phase != "idle":
            raise RuntimeError("unmount_plugins() inside a step")
        for name in self._mounted_actions:
            core._action_table.remove(name)
        for name in self._mounted_events:
            core._event_table.remove(name)
            core._body_table.remove(name)
            core._body_table.remove(f"{name}.trigger")
        self._mounted_actions.clear()
        self._mounted_events.clear()
        self._plugins = ()
        self._by_id.clear()
        self._order.clear()
        self._commands.clear()
        self._indexes.clear()
        self._emit_subs.clear()
        self._pending_changes.clear()
        self._pending_emits.clear()
        clear_pending_targets()
        default_schema().sync_owner_tables({})
        core._invalidate_runtime()

    def mount_plugins(self, plugins: Sequence[Plugin]) -> None:
        """在空闲态按拓扑序原子挂载会话契约插件并重建 Schema 与内核登记表"""
        from Script.Kernel import core

        if core._context.phase != "idle":
            raise RuntimeError("mount_plugins() inside a step")
        seen: set[str] = set()
        for plugin in plugins:
            if not isinstance(plugin, Plugin):
                raise TypeError(f"expected Plugin, got {plugin!r}")
            if plugin.id in seen:
                raise ValueError(f"duplicate plugin id {plugin.id!r}")
            seen.add(plugin.id)

        self.unmount_plugins()
        if not plugins:
            return
        self._ensure_time_hook()
        specs_by_owner = {p.id: p.table_specs() for p in plugins}
        default_schema().sync_owner_tables(specs_by_owner)

        self._plugins = tuple(plugins)
        self._by_id = {p.id: p for p in plugins}
        self._order = {p.id: idx for idx, p in enumerate(plugins)}
        core_mod = core.__name__
        try:
            for plugin in plugins:
                for act_def in plugin._actions.values():
                    self._register_action(core, core_mod, act_def)
                for cmd_def in plugin._commands.values():
                    if cmd_def.name in self._commands:
                        raise ValueError(f"duplicate command {cmd_def.name!r}")
                    self._commands[cmd_def.name] = cmd_def
                for ev_def in plugin._events.values():
                    self._register_event(core, core_mod, ev_def)
                for idx_def in plugin._indexes.values():
                    self._indexes.append(idx_def)
                for sub_def in plugin._emit_subs:
                    self._emit_subs.setdefault(sub_def.topic, []).append(
                        sub_def.handler
                    )
        except BaseException:
            self.unmount_plugins()
            raise
        core._invalidate_runtime()

    def _register_action(
        self, core: Any, core_mod: str, defn: ActionDef
    ) -> None:
        def _start_wrap(act: Action) -> tuple[()]:
            view = self._make_view(defn.owner)
            changes = _check_changes(defn.start(view, act), defn.name)
            self.submit(changes)
            return ()

        core._action_table.register_action(
            defn.name, _start_wrap, owner=core_mod
        )
        self._mounted_actions.append(defn.name)
        if defn.end is not None:
            end_fn = defn.end

            def _end_wrap(act: Action) -> tuple[()]:
                view = self._make_view(defn.owner)
                changes = _check_changes(end_fn(view, act), f"{defn.name}.end")
                self.submit(changes)
                return ()

            core._action_table.register_end(
                defn.name, _end_wrap, owner=core_mod
            )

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
            )
            return defn.trigger(tv, *rest)

        def _handler_wrap(data: Any) -> tuple[()]:
            view = self._make_view(defn.owner)
            changes = _check_changes(defn.handler(view, data), defn.name)
            self.submit(changes)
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
        core._body_table.add(
            f"{defn.name}.trigger", core_mod, _trig_wrap, hook_only=True
        )
        core._body_table.add(defn.name, core_mod, _handler_wrap, hook_only=True)
        core._event_table.add(defn.name, core_mod, spec)
        self._mounted_events.append(defn.name)

    def commit_pending(self, world: World, *, in_step: bool) -> bool:
        """原子提交待提交变更、刷新派生索引；步内缓冲 Emit，步外立即派发"""
        if not self._pending_changes:
            return False
        batch = tuple(self._pending_changes)
        self._pending_changes.clear()
        clear_pending_targets()
        sink = self._pending_emits if in_step else None
        emits, changed = commit_changes(
            world, batch, self._order, emit_sink=sink
        )
        self.refresh_indexes(world, changed)
        if not in_step and emits:
            self._deliver(emits)
        return True

    def after_step_commit(self) -> None:
        """步事务提交成功后派发本步积累的全部 Emit 负载"""
        if not self._pending_emits:
            return
        emits = tuple(self._pending_emits)
        self._pending_emits.clear()
        self._deliver(emits)

    def clear_pending(self) -> None:
        """丢弃本步未提交变更、过期读目标与未派发 Emit"""
        self._pending_changes.clear()
        self._pending_emits.clear()
        clear_pending_targets()

    def after_step_rollback(self, world: World) -> None:
        """步回滚后丢弃未提交变更与未派发 Emit，并在世界未脱离时刷新派生索引"""
        self.clear_pending()
        if not world._detached and world._read_only_depth == 0:
            self.refresh_indexes(world, force_rebuild=True)

    def _deliver(self, emits: Sequence[Emit]) -> None:
        for item in emits:
            for cb in self._emit_subs.get(item.topic, ()):
                cb(item)

    def refresh_indexes(
        self,
        world: World,
        changed_slots: frozenset[Slot] | None = None,
        *,
        force_rebuild: bool = False,
    ) -> None:
        """在提交或撤销后刷新全部挂载插件声明的派生索引"""
        if not self._indexes:
            return
        for idx in self._indexes:
            if (
                not force_rebuild
                and changed_slots is not None
                and idx.key in world._index
                and not _slots_match_sources(changed_slots, idx.sources)
            ):
                continue
            view = View(
                world, Boundary(world), sub=world.sub, plugin_id=idx.owner
            )
            if (
                not force_rebuild
                and idx.update is not None
                and idx.key in world._index
                and changed_slots is not None
            ):
                value = idx.update(
                    view, world.get_index(idx.key), changed_slots
                )
            else:
                value = idx.build(view)
            world.set_index(idx.key, frozen(value))

    def verify_index_parity(self, world: World) -> None:
        """校验每个挂载插件的派生索引当前值与 build(view) 规范全量结果一致"""
        from Script.Kernel._world_draft import same_json

        for idx in self._indexes:
            view = View(
                world, Boundary(world), sub=world.sub, plugin_id=idx.owner
            )
            expected = frozen(idx.build(view))
            actual = world.get_index(idx.key)
            if not same_json(actual, expected):
                raise AssertionError(
                    f"derived index {idx.key!r} mismatch: {actual!r} != {expected!r}"
                )

    def run_command(self, name: str, args: Any = None) -> tuple[Emit, ...]:
        """在静止边界执行零耗时管理命令并原子提交变更与提交后 Emit"""
        from Script.Kernel import core

        if core._context.phase == "settle":
            raise RuntimeError("run_command() is forbidden during settlement")
        defn = self._commands.get(name)
        if defn is None:
            raise RuntimeError(f"command {name!r} is not active")
        w = core.world()
        view = View(
            w,
            Boundary(w),
            sub=core._context.sub,
            plugin_id=defn.owner,
        )
        changes = _check_changes(defn.handler(view, args), name)
        emits, changed = commit_changes(w, changes, self._order)
        self.refresh_indexes(w, changed)
        core._world_rt.flush_if_idle(core._context, core._ends)
        if emits:
            self._deliver(emits)
        return emits

    def run_claim_and_adopt(
        self, world: World, *, offstage_key: str | None = None
    ) -> None:
        """按拓扑序执行挂载插件的旧档键认领迁移（含离场停放表）与幂等 adopt"""
        claim_ctx = ClaimContext(world, offstage_key=offstage_key)
        for plugin in self._plugins:
            for claim_def in plugin._claims:
                claim_def.migrate(claim_ctx)
            for adopt_fn in plugin._adopts:
                view = View(
                    world, Boundary(world), sub=world.sub, plugin_id=plugin.id
                )
                changes = _check_changes(adopt_fn(view), f"{plugin.id}.adopt")
                if changes:
                    commit_changes(world, changes, self._order)

    def owned_state_keys(self) -> frozenset[str]:
        """返回当前所有挂载契约插件拥有的持久化表键并集"""
        keys: set[str] = set()
        for plugin in self._plugins:
            keys.update(plugin.state_keys())
        return frozenset(keys)


RUNTIME = ContractRuntime()
