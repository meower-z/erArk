"""
内核实时 World 与 Journal 运行时协调器
====================================
管理内核上下文中实时列式 World 的生命周期、只读阶段保护锁、步事务回滚、
增量效果同步、直接 World 写入回流与 World 原生触发器求值，全模块零领域知识。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from Script.Kernel._world_commit import (
    WorldCommitListener as WorldCommitListener,
    WorldCommitTable as WorldCommitTable,
    apply_commit_hooks_to_world,
    apply_slots_to_world,
    collect_feed_slots,
    static_slots_for_spec,
    sync_action_diffs,
    sync_world_by_diff,
)
from Script.Kernel._world_undo import clear_pending_flush
from Script.Kernel.commit_hooks import CommitCause, CommitHookTable
from Script.Kernel.read_track import Slot
from Script.Kernel.schema import Schema
from Script.Kernel.state import Action, GameState
from Script.Kernel.triggers import EventSpec
from Script.Kernel.world import World

type _WorldHandle = tuple[World | None, GameState | None, int, int, int, int]
type _EffectDelta = tuple[set[str], bool, set[Slot], set[str], bool]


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
        "_schema_table_count",
        "_read_only_depth",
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
        self._synced_state: GameState | None = None
        self._synced_epoch: int = 0
        self._synced_feed_len: int = 0
        self._schema_table_count: int = -1
        self._read_only_depth: int = 0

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
        commit_table: WorldCommitTable,
        event_specs: Mapping[str, EventSpec],
        events: Sequence[str],
    ) -> bool:
        """判断是否启用了任意 World 运行时特性（实时 World / 提交监听 / World 触发器）"""
        if self._world is not None or commit_table.has_loaded():
            return True
        for name in events:
            spec = event_specs.get(name)
            if spec is not None and spec.world_trigger is not None:
                return True
        return False

    def try_legacy_step(
        self,
        engine: Any,
        context: Any,
        ends: set[str],
        event_specs: Mapping[str, EventSpec],
        events: Sequence[str],
    ) -> bool:
        """未启用 World 特性时执行 Rust 快速路径步循环，并在步内惰性触达 World 时收尾"""
        if engine is None or self.needs_world_step(
            self._commit_table, event_specs, events
        ):
            return False
        try:
            engine.step()
        except BaseException:
            if self._world is not None:
                self.commit_reset(context.state, None, lazy=True)
            raise
        if self._world is not None:
            self.finish_legacy_step(context, ends)
        return True

    def ensure_world(self, state: GameState, *, sub: int = 0) -> World:
        """确保返回与给定 state 及最新 Schema 同步的实时 World 实例"""
        table_count = len(self._schema.tables())
        w = self._world
        if (
            w is not None
            and self._synced_state is state
            and self._schema_table_count == table_count
        ):
            return w
        if w is not None:
            w.bump_epoch()
        fresh = World.from_game_state(state, self._schema)
        if sub != 0:
            fresh.set_sub(sub)
            fresh.journal.clear()
            fresh._clear_dirty()
        fresh._read_only_depth = self._read_only_depth
        self._world = fresh
        self._synced_state = state
        self._synced_epoch = fresh.epoch
        self._synced_feed_len = 0
        self._schema_table_count = table_count
        return fresh

    def call_read_only[R](
        self, state: GameState, sub: int, fn: Any, *args: object
    ) -> R:
        """在当前同步 World 只读保护锁下执行回调，兼容 pick 内 reset_state 换入新世界"""
        prev_depth = self._read_only_depth
        w = self.ensure_world(state, sub=sub)
        self._read_only_depth = prev_depth + 1
        w._read_only_depth += 1
        try:
            return fn(*args)
        finally:
            w._read_only_depth -= 1
            if self._world is w:
                self._read_only_depth = prev_depth
            elif self._read_only_depth > prev_depth:
                self._read_only_depth = prev_depth

    def call_trigger_read_only[R](self, fn: Any, *args: object) -> R:
        """在不预先构造 World 的前提下对触发器求值施加只读锁，惰性构造时自动继承锁深度"""
        self._read_only_depth += 1
        w_before = self._world
        if w_before is not None:
            w_before._read_only_depth += 1
        try:
            return fn(*args)
        finally:
            self._read_only_depth -= 1
            w_after = self._world
            if w_after is not None:
                w_after._read_only_depth -= 1
            if w_before is not None and w_before is not w_after:
                w_before._read_only_depth -= 1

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

    def install_temp_world(self) -> None:
        """在 Reset 钩子执行期间暂存空句柄，确保按需按换入态构造无只读锁的新 World"""
        self._world = None
        self._synced_state = None
        self._synced_epoch = 0
        self._synced_feed_len = 0
        self._read_only_depth = 0

    def restore_handle(self, handle: _WorldHandle) -> None:
        """在 reset_state 失败时过期临时 World 并恢复先前句柄"""
        if self._world is not None and self._world is not handle[0]:
            self._world.bump_epoch()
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
        if self._world is not None and self._world is not old_w:
            self._world.bump_epoch()
        self._read_only_depth = 0
        if lazy:
            self._world = None
            self._synced_state = None
            self._synced_epoch = 0
            self._synced_feed_len = 0
            self._schema_table_count = -1
            return None
        fresh = World.from_game_state(game, self._schema)
        self._world = fresh
        self._synced_state = game
        self._synced_epoch = fresh.epoch
        self._synced_feed_len = 0
        self._schema_table_count = len(self._schema.tables())
        return fresh

    def begin_step(self, before: GameState, sub: int) -> tuple[World, int]:
        """在步开始时同步实时 World、清空残留变更流与待回流标记并压入步事务标记"""
        w = self.ensure_world(before, sub=sub)
        w.journal.clear_feed()
        clear_pending_flush(w)
        self._synced_feed_len = 0
        self._synced_epoch = w.epoch
        return w, w.journal.mark()

    def _mark_synced(self, state: GameState, w: World) -> None:
        self._synced_state = state
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0

    def commit_step(
        self, w: World, mark: int, after: GameState, new_sub: int
    ) -> None:
        """步成功结束时写入子步、提交步事务标记、排空变更流并递增 epoch"""
        if self._world is not w:
            return
        w.set_sub(new_sub)
        w.journal.commit_mark(mark)
        w.journal.clear_feed()
        clear_pending_flush(w)
        w.bump_epoch()
        self._mark_synced(after, w)

    def rollback_step(self, w: World, mark: int, before: GameState) -> None:
        """步异常失败时经 Journal 精确回滚实时 World 并递增 epoch"""
        if self._world is w:
            w.journal.rollback_to(mark, w)
            w.journal.clear_feed()
            clear_pending_flush(w)
            w.bump_epoch()
            self._mark_synced(before, w)
        else:
            self.commit_reset(before, None)

    def _has_pending_flush(self) -> bool:
        w = self._world
        return (
            w is not None
            and self._synced_state is not None
            and (
                w.journal.pending_feed_count != self._synced_feed_len
                or self._synced_epoch < w._dirty_base_epoch
            )
        )

    def finish_legacy_step(self, context: Any, ends: set[str]) -> None:
        """若 Rust 快速路径步内首次惰性访问了 World，补齐回流、子步同步与 epoch 递增"""
        w = self._world
        if w is None:
            return
        if self._has_pending_flush():
            synced = self._synced_state
            if synced is not None and synced is not context.state:
                sync_action_diffs(w, synced, context.state)
            self.flush_direct_writes(context, ends, "direct")
            context.boundary = context.state
        if self._synced_state is not context.state:
            self.commit_reset(context.state, None, lazy=False)
            w = self._world
            assert w is not None
            if context.sub != 0:
                w.set_sub(context.sub)
                w.journal.clear()
                w._clear_dirty()
            self._synced_epoch = w.epoch
            return
        w.set_sub(context.sub)
        w.journal.clear_feed()
        clear_pending_flush(w)
        w.bump_epoch()
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0

    def on_action_change(
        self, before: GameState, after: GameState, who: str, act: Action
    ) -> None:
        """同步单角色行动变更到实时 World，保留尚未回流的直接写入变更流"""
        w = self.ensure_world(before)
        has_direct = w.journal.pending_feed_count != self._synced_feed_len
        w.set_action(who, act)
        if not has_direct:
            w.journal.clear_feed()
            self._synced_feed_len = 0
        self._synced_state = after

    def on_clock_advance(
        self, before: GameState, after: GameState, expired: list[str]
    ) -> None:
        """时间流逝推进时钟与批量过期无结束函数行动，并递增 epoch 令夹紧期视图过期"""
        w = self.ensure_world(before)
        w.set_clock(after.clock)
        for who in expired:
            w.set_action(who, after.characters[who].action)
        w.journal.clear_feed()
        clear_pending_flush(w)
        w.bump_epoch()
        self._mark_synced(after, w)

    def _absorb_world_writes(
        self, context: Any, w: World, ends: set[str], cause: CommitCause
    ) -> tuple[
        tuple[tuple[int, int, int], ...], frozenset[str], frozenset[str]
    ]:
        before = context.state
        evicted = self._synced_epoch < w._dirty_base_epoch
        feed = w.journal.drain_feed()
        char_unindexed = frozenset(w._char_store.dirty_unindexed_tables)
        glob_unindexed = frozenset(w._global_store.dirty_unindexed_tables)
        roster_keys: set[str] = set(w._pending_roster_keys)
        clear_pending_flush(w)
        after = w.incremental_snapshot(before, self._synced_epoch)
        changed_slots, action_touched = collect_feed_slots(
            w, feed, char_unindexed, glob_unindexed, roster_keys
        )
        extra_tables: set[str] = set(char_unindexed | glob_unindexed)
        after, sched_rebuild, trig_rebuild = apply_commit_hooks_to_world(
            self._commit_hooks,
            w,
            before,
            after,
            changed_slots,
            roster_keys,
            action_touched,
            extra_tables,
            evicted,
            cause,
        )
        context.state = after
        if after.clock != before.clock:
            context.scheduler.invalidate()
            context.triggers.invalidate()
        else:
            context.scheduler.apply_delta(
                before, after, action_touched, sched_rebuild, ends
            )
            context.triggers.apply_delta(
                before, after, changed_slots, roster_keys, trig_rebuild
            )
        self._mark_synced(after, w)
        return feed, frozenset(roster_keys), frozenset(extra_tables)

    def flush_direct_writes(
        self, context: Any, ends: set[str], cause: CommitCause
    ) -> None:
        """若结算期存在对 core.world() 的直接写入，增量回流到状态、维护钩子、调度器与触发器"""
        if not self._has_pending_flush():
            return
        w = self._world
        assert w is not None
        feed, roster_touched, unindexed = self._absorb_world_writes(
            context, w, ends, cause
        )
        if self._commit_table.has_loaded() and (feed or roster_touched):
            ran = self._commit_table.dispatch(
                w, feed, roster_touched, cause, unindexed
            )
            if ran and self._has_pending_flush():
                self._absorb_world_writes(context, w, ends, cause)

    def flush_if_idle(self, context: Any, ends: set[str]) -> None:
        """在 idle 阶段若外部直接修改了 core.world()，增量回流到 boundary/state"""
        if context.phase != "idle" or not self._has_pending_flush():
            return
        self.flush_direct_writes(context, ends, "direct")
        context.boundary = context.state

    def sync_effects_delta(
        self,
        context: Any,
        before: GameState,
        after: GameState,
        delta: _EffectDelta,
        cause: CommitCause,
        ends: set[str],
    ) -> None:
        """按 O(changed_keys) 将单轮效果增量同步进实时 World 并派发 on_world_commit 监听器"""
        touched, needs_rebuild, changed_slots, roster_touched, trig_rebuild = (
            delta
        )
        if (
            before is after
            and not changed_slots
            and not roster_touched
            and not touched
        ):
            return
        w = self.ensure_world(before, sub=context.sub)
        w.journal.clear_feed()
        clear_pending_flush(w)
        hint_tables: frozenset[str] = frozenset()
        if needs_rebuild or trig_rebuild:
            diff_roster, diff_tables = sync_world_by_diff(w, before, after)
            all_roster = frozenset(roster_touched | diff_roster)
            hint_tables = frozenset(diff_tables)
        else:
            apply_slots_to_world(
                w, after, touched, changed_slots, roster_touched
            )
            all_roster = frozenset(roster_touched)
        if not self._commit_table.has_loaded():
            w.journal.clear_feed()
            clear_pending_flush(w)
            self._mark_synced(after, w)
            return
        feed = w.journal.drain_feed()
        unindexed = frozenset(
            w._char_store.dirty_unindexed_tables
            | w._global_store.dirty_unindexed_tables
        )
        clear_pending_flush(w)
        self._mark_synced(after, w)
        if feed or all_roster:
            ran = self._commit_table.dispatch(
                w, feed, all_roster, cause, unindexed | hint_tables
            )
            if ran and self._has_pending_flush():
                self._absorb_world_writes(context, w, ends, cause)

    def eval_world_trigger(
        self, spec: EventSpec, who: str | None, game: GameState, sub: int = 0
    ) -> tuple[object, set[Slot]]:
        """在只读保护锁下求值 World 原生触发器，并返回 (触发数据, 静态依赖槽集合)"""
        wt = spec.world_trigger
        assert wt is not None
        w = self.ensure_world(game, sub=sub)
        self._read_only_depth += 1
        w._read_only_depth += 1
        try:
            view = w.read_only_view()
            data = wt(view) if who is None else wt(view, who)
        finally:
            self._read_only_depth -= 1
            w._read_only_depth -= 1
            if self._world is not None and self._world is not w:
                self._world._read_only_depth -= 1
        if data is False:
            raise RuntimeError(
                f"{spec.name}'s trigger returned False, not None"
            )
        return data, static_slots_for_spec(spec, who, w)
