"""
内核实时 World 与 Journal 运行时协调器
====================================
管理内核上下文中实时列式 World 的生命周期、只读阶段保护锁、步事务回滚、
增量效果同步、直接 World 写入回流与 World 原生触发器求值，全模块零领域知识。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from Script.Kernel import _world_draft as _wd, _world_legacy
from Script.Kernel._contract_runtime import RUNTIME as _contract_rt
from Script.Kernel._world_boundary import Boundary, State, freeze
from Script.Kernel._world_commit import (
    CommitCause,
    WorldCommitListener as WorldCommitListener,
    WorldCommitTable as WorldCommitTable,
)
from Script.Kernel._world_undo import clear_pending_flush
from Script.Kernel.schema import Schema
from Script.Kernel.state import Action, GameState, with_action
from Script.Kernel.triggers import EventSpec
from Script.Kernel.world import World
from Script.Kernel.world_views import CLOCK, ReadOnlyWorldView, Slot

type _WorldHandle = tuple[World | None, State | None, int, int, int, int]


class WorldRuntime:
    """内核实时 World 运行时宿主：协调同步、只读锁、事务回滚、提交监听与原生触发器"""

    __slots__ = (
        "_schema",
        "_commit_table",
        "_world",
        "_synced_state",
        "_synced_epoch",
        "_synced_feed_len",
        "_derived_sync_cursor",
        "_derived_feed_gen",
        "_derived_roster_synced",
        "_active_world_view",
        "_schema_version",
        "_read_only_depth",
    )

    def __init__(
        self,
        schema: Schema,
        commit_table: WorldCommitTable,
    ) -> None:
        """以给定模式与 World 提交监听表初始化实时 World 运行时宿主"""
        self._schema = schema
        self._commit_table = commit_table
        self._world: World | None = None
        self._synced_state: State | None = None
        self._synced_epoch: int = 0
        self._synced_feed_len: int = 0
        self._derived_sync_cursor: int = 0
        self._derived_feed_gen: int = 0
        self._derived_roster_synced: set[str] = set()
        self._active_world_view: ReadOnlyWorldView | None = None
        self._schema_version: int = -1
        self._read_only_depth: int = 0

    def active_world_view(self) -> ReadOnlyWorldView | None:
        return self._active_world_view

    def live_state(self, context: Any) -> GameState:
        """同步派生索引并返回反映实时 World 尚未回流写入的当前不可变 GameState"""
        if self._active_world_view is not None:
            self._active_world_view.mark_untracked()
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

    ensure_world = _world_legacy.ensure_world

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

    def snapshot_handle(self) -> _WorldHandle:
        """保存当前运行时句柄以便 reset_state 失败时原样恢复"""
        return (
            self._world,
            self._synced_state,
            self._synced_epoch,
            self._synced_feed_len,
            self._schema_version,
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
            self._schema_version,
            self._read_only_depth,
        ) = handle

    def commit_reset(
        self,
        game: GameState,
        old_handle: _WorldHandle | None,
        *,
        lazy: bool = False,
    ) -> World | None:
        """提交 reset_state：令旧 World 视图过期并重建全新实时 World"""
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
            self._schema_version = -1
            return None
        fresh = World.from_game_state(game, self._schema)
        self._world = fresh
        self._mark_synced(game, fresh)
        self._schema_version = self._schema.version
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
            after: State = with_action(before, who, act)
            if w.has_character(who):
                has_direct = (
                    w.journal.pending_feed_count != self._synced_feed_len
                )
                w.set_action(who, act)
                if _contract_rt.has_indexes():
                    _contract_rt.refresh_indexes(w, frozenset((("a", who),)))
                    if w._dirty_index_slots:
                        after = w.snapshot_with_index()
                if not has_direct:
                    w.journal.clear_feed()
                    self._synced_feed_len = 0
        else:
            pending = self._has_pending_flush()
            w.set_action(who, act)
            if _contract_rt.has_indexes() and w.has_character(who):
                _contract_rt.refresh_indexes(w, frozenset((("a", who),)))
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
        if end != before.clock:
            w.set_sub(0)
            context.sub = 0
        idx_slots: set[Slot] = set()
        if _contract_rt.has_indexes():
            _contract_rt.refresh_indexes(w, frozenset((CLOCK,)))
            if w._dirty_index_slots:
                idx_slots = set(w._dirty_index_slots)
                w._dirty_index_slots.clear()
        after, expired = context.scheduler.on_clock_change(
            before, Boundary(w), ends
        )
        w.journal.clear_feed()
        w.bump_epoch()
        self._mark_synced(after, w)
        context.triggers.on_clock_change(before, after)
        if idx_slots:
            context.triggers.apply_delta(after, after, idx_slots, set(), False)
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

    def rollback_step(
        self, w: World, mark: int, before: State, sub: int = 0
    ) -> None:
        """步异常失败时经 Journal 精确回滚实时 World 并递增 epoch"""
        if self._world is w:
            w.journal.rollback_to(mark, w)
            w.journal.clear_feed()
            clear_pending_flush(w)
            w.bump_epoch()
            self._mark_synced(before, w)
        else:
            fresh = self.commit_reset(freeze(before), None)
            if fresh is not None and sub:
                fresh.set_sub(sub)
                fresh.journal.clear()
                fresh._clear_dirty()
        _contract_rt.clear_pending()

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

    def flush_direct_writes(
        self, context: Any, ends: set[str], cause: CommitCause
    ) -> None:
        """若结算期存在对 core.world() 的直接写入或待提交契约变更，增量回流到状态、维护钩子、调度器与触发器"""
        contract_changed: frozenset[Slot] = frozenset()
        if _contract_rt.has_pending():
            w_cur = self.ensure_world(context.state, sub=context.sub)
            _, contract_changed = _contract_rt.commit_pending(w_cur)
        if not self._has_pending_flush():
            return
        w = self._world
        assert w is not None
        feed, roster_touched, unindexed, absorbed_slots = (
            _world_legacy.absorb_world_writes(self, context, w, ends, cause)
        )
        all_slots: set[Slot] = set(absorbed_slots) | set(contract_changed)
        if self._commit_table.has_loaded() and (feed or roster_touched):
            ran = self._commit_table.dispatch(
                w, feed, roster_touched, cause, unindexed
            )
            if ran and self._has_pending_flush():
                _, _, _, commit_slots = _world_legacy.absorb_world_writes(
                    self, context, w, ends, cause
                )
                all_slots.update(commit_slots)
        if _contract_rt.has_indexes() and all_slots:
            _contract_rt.refresh_indexes(w, frozenset(all_slots))
            if self._has_pending_flush():
                _world_legacy.absorb_world_writes(self, context, w, ends, cause)

    def flush_if_idle(self, context: Any, ends: set[str]) -> None:
        """在 idle 阶段且不处于活跃选择草稿时，若存在直接写入或待提交契约变更，增量回流到 boundary/state"""
        has_contract = _contract_rt.has_pending()
        if (
            context.phase != "idle"
            or _wd.in_pick_draft()
            or (not self._has_pending_flush() and not has_contract)
        ):
            return
        w = (
            self.ensure_world(context.state, sub=context.sub)
            if self._world is None
            else self._world
        )
        if not w.journal.has_active_marks:
            self._activate(context, w)
        self.flush_direct_writes(context, ends, "direct")
        context.boundary = context.state
        if isinstance(context.state, Boundary):
            context.state.world.journal.discard_undo()
            context.state.rebase()
        _contract_rt.after_step_commit()

    def sync_derived_live(self) -> None:
        """在不排空步变更流的前提下，将未同步的直接写入增量同步至实时 World 派生索引"""
        _world_legacy.sync_derived_live(self)

    def sync_world_preview(
        self,
        before: GameState,
        after: GameState,
        changed_slots: set[Slot],
        roster_touched: set[str],
        cause: CommitCause,
    ) -> GameState:
        """在离线 preview 路径上按改动槽位运行命中的 @on_world_commit 监听器"""
        return _world_legacy.sync_world_preview(
            self,
            before,
            after,
            changed_slots,
            roster_touched,
            cause,
        )

    def eval_world_trigger(
        self,
        spec: EventSpec,
        who: str | None,
        game: State,
        sub: int = 0,
        send: Callable[[str, tuple[object, ...]], object] | None = None,
    ) -> tuple[object, set[Slot]]:
        """在只读保护锁下求值 World 原生触发器，并返回 (触发数据, 精确触达槽集合)"""
        return _world_legacy.eval_world_trigger(
            self, spec, who, game, sub, send
        )
