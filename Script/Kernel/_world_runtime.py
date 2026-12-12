"""
内核实时 World 与 Journal 运行时协调器
====================================
管理内核上下文中实时列式 World 的生命周期、只读阶段保护锁、步事务回滚、
增量效果同步、直接 World 写入回流与 World 原生触发器求值，全模块零领域知识。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from Script.Kernel import _world_draft as _wd, _world_legacy
from Script.Kernel._world_boundary import Boundary, State, freeze
from Script.Kernel._world_commit import (
    WorldCommitListener as WorldCommitListener,
    WorldCommitTable as WorldCommitTable,
)
from Script.Kernel._world_undo import clear_pending_flush
from Script.Kernel.commit_hooks import CommitCause, CommitHookTable
from Script.Kernel.read_track import Slot, with_action
from Script.Kernel.schema import Schema
from Script.Kernel.state import Action, GameState
from Script.Kernel.triggers import EventSpec
from Script.Kernel.world import World
from Script.Kernel.world_views import ReadOnlyWorldView

if TYPE_CHECKING:
    from Script.Kernel.plugins import EventTable

type _WorldHandle = tuple[World | None, State | None, int, int, int, int]


class WorldRuntime:
    """内核实时 World 运行时宿主：协调同步、只读锁、事务回滚、提交监听与原生触发器"""

    __slots__ = (
        "_schema",
        "_commit_table",
        "_commit_hooks",
        "_world",
        "_synced_state",
        "_synced_epoch",
        "_synced_feed_len",
        "_derived_sync_cursor",
        "_derived_feed_gen",
        "_derived_roster_synced",
        "_active_world_view",
        "_schema_table_count",
        "_read_only_depth",
        "_legacy_rolled_back",
        "_legacy_reset_world",
    )

    def __init__(
        self,
        schema: Schema,
        commit_table: WorldCommitTable,
        commit_hooks: CommitHookTable | None = None,
    ) -> None:
        """以给定模式、World 提交监听表与快照维护钩子表初始化实时 World 运行时宿主"""
        self._schema = schema
        self._commit_table = commit_table
        self._commit_hooks = commit_hooks
        self._world: World | None = None
        self._synced_state: State | None = None
        self._synced_epoch: int = 0
        self._synced_feed_len: int = 0
        self._derived_sync_cursor: int = 0
        self._derived_feed_gen: int = 0
        self._derived_roster_synced: set[str] = set()
        self._active_world_view: ReadOnlyWorldView | None = None
        self._schema_table_count: int = -1
        self._read_only_depth: int = 0
        self._legacy_rolled_back: bool = False
        self._legacy_reset_world: bool = False

    def active_world_view(self) -> ReadOnlyWorldView | None:
        return self._active_world_view

    def live_state(self, context: Any) -> GameState:
        """同步派生索引并返回反映实时 World 尚未回流写入的当前不可变 GameState"""
        if context.read_view is not None:
            context.read_view.mark_untracked()
            return freeze(context.boundary)
        w = self._world
        if w is None or not self._has_pending_flush():
            return freeze(context.state)
        self.sync_derived_live()
        return w.incremental_snapshot(*w._last_snapshot)

    def _reset_derived_tracking(self, w: World | None = None) -> None:
        self._derived_sync_cursor = 0
        self._derived_feed_gen = 0 if w is None else w.journal.feed_generation
        self._derived_roster_synced.clear()

    def has_world(self) -> bool:
        """判断当前是否存在已构造的实时 World 实例"""
        return self._world is not None

    def should_sync(self, engine: Any) -> bool:
        """判断 apply_effects 是否需要将增量效果同步至实时 World"""
        return (
            engine is None
            or self._world is not None
            or self._commit_table.has_loaded()
        )

    def needs_world_step(
        self,
        event_table: EventTable,
        events: Sequence[str],
    ) -> bool:
        """判断当前是否启用了需要持久 World 步循环的特性（O(1) 检查活跃监听与触发器）"""
        return (
            self._commit_table.has_loaded()
            or event_table.has_world_triggers_for(events)
        )

    def try_legacy_step(
        self,
        engine: Any,
        context: Any,
        event_table: EventTable,
        events: Sequence[str],
    ) -> bool:
        """未启用持久 World 特性时执行 Rust 快速路径步循环，并在步内触达 World 时收尾"""
        return _world_legacy.try_legacy_step(
            self, engine, context, event_table, events
        )

    def sync_legacy_before_effects(
        self, context: Any, ends: set[str], cause: CommitCause
    ) -> None:
        if self._world is not None:
            self.flush_direct_writes(context, ends, cause)

    def sync_legacy_after_effects(
        self,
        context: Any,
        before: GameState,
        after: GameState,
        cause: CommitCause,
        ends: set[str],
    ) -> None:
        _world_legacy.sync_legacy_after_effects(
            self, context, before, after, cause, ends
        )

    def sync_legacy_after_notices(self, context: Any, ends: set[str]) -> None:
        if self._world is not None:
            self.flush_direct_writes(context, ends, "direct")

    def sync_legacy_step_rollback(self, before: State) -> None:
        _wd.discard_active_draft(self)
        self._legacy_rolled_back = True
        if self._world is not None:
            self.commit_reset(freeze(before), None, lazy=True)

    def ensure_world(self, state: State, *, sub: int = 0) -> World:
        """确保返回与给定 state 及最新 Schema 同步的实时 World 实例"""
        return _world_legacy.ensure_world(self, state, sub=sub)

    def enter_read_only(self) -> tuple[int, World | None]:
        """进入不预先构造 World 的只读保护锁，返回退出时使用的令牌"""
        prev_depth = self._read_only_depth
        w = self._world
        self._read_only_depth = prev_depth + 1
        if w is not None:
            w._read_only_depth += 1
        return (prev_depth, w)

    def exit_read_only(self, token: tuple[int, World | None]) -> None:
        """按 enter_read_only 令牌退出只读保护锁，兼容惰性建世、reset_state 与未闭合草稿"""
        prev_depth, w_before = token
        was_active = self._read_only_depth > prev_depth
        if was_active:
            self._read_only_depth = prev_depth
        w_after = self._world
        if was_active and w_after is not None and w_after._read_only_depth > 0:
            w_after._read_only_depth -= 1
        if (
            w_before is not None
            and w_before is not w_after
            and w_before._read_only_depth > 0
        ):
            w_before._read_only_depth -= 1
        if not was_active:
            _wd.discard_draft_for_read_only_exit(self, prev_depth)

    def call_read_only[R](
        self, state: State, sub: int, fn: Any, *args: object
    ) -> R:
        """在当前同步 World 只读保护锁下执行回调，兼容 pick 内 reset_state 换入新世界"""
        self.ensure_world(state, sub=sub)
        token = self.enter_read_only()
        try:
            return fn(*args)
        finally:
            self.exit_read_only(token)

    def call_trigger_read_only[R](self, fn: Any, *args: object) -> R:
        """在不预先构造 World 的前提下对触发器求值施加只读锁，惰性构造时自动继承锁深度"""
        token = self.enter_read_only()
        try:
            return fn(*args)
        finally:
            self.exit_read_only(token)

    def snapshot_handle(self) -> _WorldHandle:
        """保存当前运行时句柄以便 reset_state 失败时原样恢复"""
        return (
            self._world,
            self._synced_state,
            self._synced_epoch,
            self._synced_feed_len,
            self._schema_table_count,
            self._read_only_depth,
        )

    def _clear_empty_state(self) -> None:
        self._world = None
        self._synced_state = None
        self._synced_epoch = 0
        self._synced_feed_len = 0
        self._reset_derived_tracking()

    def restore_handle(
        self, handle: _WorldHandle, *, detach_current: bool = True
    ) -> None:
        """在 reset 失败时恢复先前句柄，按需将临时 World 标记为已脱离"""
        if self._world is not None and self._world is not handle[0]:
            self._world.bump_epoch()
            if detach_current:
                self._world.mark_detached()
        (
            self._world,
            self._synced_state,
            self._synced_epoch,
            self._synced_feed_len,
            self._schema_table_count,
            self._read_only_depth,
        ) = handle

    def commit_reset(
        self,
        game: GameState,
        old_handle: _WorldHandle | None,
        *,
        lazy: bool = False,
    ) -> World | None:
        """提交 reset_state：令旧 World 视图过期并重建全新实时 World（Rust 路径按需惰性构建）"""
        old_w = None if old_handle is None else old_handle[0]
        if old_w is not None:
            old_w.bump_epoch()
            old_w.mark_detached()
        if self._world is not None and self._world is not old_w:
            self._world.bump_epoch()
            self._world.mark_detached()
        self._read_only_depth = 0
        if lazy:
            self._clear_empty_state()
            self._schema_table_count = -1
            return None
        fresh = World.from_game_state(game, self._schema)
        self._world = fresh
        self._mark_synced(game, fresh)
        self._schema_table_count = len(self._schema.tables())
        return fresh

    def _activate(self, context: Any, w: World) -> None:
        before = context.state
        if isinstance(before, Boundary):
            return
        w.journal.retain_undo = True
        context.state = self._synced_state = Boundary(w, before)
        w._last_snapshot = before, self._synced_epoch
        for cache in (context.scheduler, context.triggers):
            if cache._synced_state is before:
                cache._synced_state = context.state

    def begin_step(self, context: Any) -> tuple[Boundary, int]:
        """在步开始时同步实时 World、清空残留变更流与待回流标记并压入步事务标记"""
        w = self.ensure_world(context.state, sub=context.sub)
        self._activate(context, w)
        context.boundary = context.state
        w.journal.clear_feed()
        clear_pending_flush(w)
        self._mark_synced(context.state, w)
        return context.state, w.journal.mark()

    def set_action(
        self, context: Any, who: str, act: Action, ends: set[str]
    ) -> None:
        before = context.state
        w = self.ensure_world(before, sub=context.sub)
        if isinstance(before, GameState):
            after = with_action(before, who, act)
            self.sync_legacy_action_change(
                before, after, who, act, sub=context.sub
            )
        else:
            pending = self._has_pending_flush()
            w.set_action(who, act)
            after = Boundary(w)
            if pending:
                after.position = before.position
                after.pending_action = act
            else:
                w.journal.clear_feed()
        context.state = self._synced_state = after
        context.scheduler.on_action_change(before, after, who, act, ends)
        context.triggers.on_action_change(before, after, who)

    def advance_clock(self, context: Any, end: int, ends: set[str]) -> None:
        before = context.state
        w = before.world
        w.set_clock(end)
        after, expired = context.scheduler.on_clock_change(
            before, Boundary(w), ends
        )
        w.journal.clear_feed()
        w.bump_epoch()
        self._mark_synced(after, w)
        context.triggers.on_clock_change(before, after)
        for who in expired:
            context.triggers.on_action_change(after, after, who)
        context.boundary = context.state = after

    def _mark_synced(self, state: State, w: World) -> None:
        self._synced_state = state
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0
        self._reset_derived_tracking(w)

    def commit_step(
        self, w: World, mark: int, after: State, new_sub: int
    ) -> None:
        """步成功结束时写入子步、提交步事务标记、排空变更流并递增 epoch"""
        if self._world is not w:
            return
        w.set_sub(new_sub)
        w.journal.commit_mark(mark)
        w.journal.discard_undo()
        if isinstance(after, Boundary):
            after.rebase()
            if after.snapshot is not None and not w.journal.has_active_marks:
                w._last_snapshot = after.snapshot, w.epoch
        w.journal.clear_feed()
        clear_pending_flush(w)
        w.bump_epoch()
        self._mark_synced(after, w)

    def rollback_step(self, w: World, mark: int, before: State) -> None:
        """步异常失败时经 Journal 精确回滚实时 World 并递增 epoch"""
        if self._world is w:
            w.journal.rollback_to(mark, w)
            w.journal.clear_feed()
            clear_pending_flush(w)
            w.bump_epoch()
            self._mark_synced(before, w)
        else:
            self.commit_reset(freeze(before), None)

    def _has_pending_flush(self) -> bool:
        w = self._world
        return (
            w is not None
            and self._synced_state is not None
            and (
                w.journal.pending_feed_count != self._synced_feed_len
                or self._synced_epoch < w._dirty_base_epoch
                or bool(w._dirty_index_slots)
            )
        )

    def sync_legacy_action_change(
        self,
        before: GameState,
        after: GameState,
        who: str,
        act: Action,
        sub: int = 0,
    ) -> None:
        """同步单角色行动变更到实时 World，保留尚未回流的直接写入变更流"""
        if self._world is None:
            return
        w = self.ensure_world(before, sub=sub)
        if not w.has_character(who):
            self._synced_state = after
            return
        has_direct = w.journal.pending_feed_count != self._synced_feed_len
        w.set_action(who, act)
        if not has_direct:
            w.journal.clear_feed()
            self._synced_feed_len = 0
        self._synced_state = after

    def sync_legacy_clock_advance(
        self,
        before: GameState,
        after: GameState,
        expired: list[str],
        sub: int = 0,
    ) -> None:
        """时间流逝推进时钟与批量过期无结束函数行动，并递增 epoch 令夹紧期视图过期"""
        if self._world is None:
            return
        w = self.ensure_world(before, sub=sub)
        w.set_clock(after.clock)
        for who in expired:
            w.set_action(who, after.characters[who].action)
        w.journal.clear_feed()
        clear_pending_flush(w)
        w.bump_epoch()
        self._mark_synced(after, w)

    def flush_direct_writes(
        self, context: Any, ends: set[str], cause: CommitCause
    ) -> None:
        """若结算期存在对 core.world() 的直接写入，增量回流到状态、维护钩子、调度器与触发器"""
        if not self._has_pending_flush():
            return
        w = self._world
        assert w is not None
        feed, roster_touched, unindexed = _world_legacy.absorb_world_writes(
            self, context, w, ends, cause
        )
        if self._commit_table.has_loaded() and (feed or roster_touched):
            ran = self._commit_table.dispatch(
                w, feed, roster_touched, cause, unindexed
            )
            if ran and self._has_pending_flush():
                _world_legacy.absorb_world_writes(self, context, w, ends, cause)

    def flush_if_idle(self, context: Any, ends: set[str]) -> None:
        """在 idle 阶段且不处于活跃选择草稿时，若外部直接修改了 core.world()，增量回流到 boundary/state"""
        if (
            context.phase != "idle"
            or _wd.in_pick_draft()
            or not self._has_pending_flush()
        ):
            return
        w = self._world
        assert w is not None
        if not w.journal.has_active_marks:
            self._activate(context, w)
        self.flush_direct_writes(context, ends, "direct")
        context.boundary = context.state
        if isinstance(context.state, Boundary):
            context.state.world.journal.discard_undo()
            context.state.rebase()

    def sync_derived_live(self) -> None:
        """在不排空步变更流的前提下，将未同步的直接写入增量同步至实时 World 派生索引"""
        _world_legacy.sync_derived_live(self)

    def sync_snapshot(
        self,
        before: GameState,
        after: GameState,
        changed_slots: set[Slot],
        roster_touched: set[str],
        *,
        cause: CommitCause = "direct",
    ) -> GameState:
        """统一快照提交入口：执行已载入的 @on_commit 与 @on_world_commit 派生维护器"""
        return _world_legacy.sync_snapshot(
            self, before, after, changed_slots, roster_touched, cause=cause
        )

    def sync_world_preview(
        self,
        before: GameState,
        after: GameState,
        changed_slots: set[Slot],
        roster_touched: set[str],
        scan_fallback: bool,
        cause: CommitCause,
    ) -> GameState:
        """在离线 preview 路径上按改动槽位运行命中的 @on_world_commit 监听器"""
        return _world_legacy.sync_world_preview(
            self,
            before,
            after,
            changed_slots,
            roster_touched,
            scan_fallback,
            cause,
        )

    def eval_world_trigger(
        self, spec: EventSpec, who: str | None, game: State, sub: int = 0
    ) -> tuple[object, set[Slot]]:
        """在只读保护锁下求值 World 原生触发器，并返回 (触发数据, 精确触达槽集合)"""
        return _world_legacy.eval_world_trigger(self, spec, who, game, sub)
