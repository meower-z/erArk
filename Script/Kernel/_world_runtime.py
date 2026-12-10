"""
内核实时 World 与 Journal 运行时协调器
====================================
管理内核上下文中实时列式 World 的生命周期、只读阶段保护锁、步事务回滚、
增量效果同步、直接 World 写入回流与 World 原生触发器求值，全模块零领域知识。
"""

from __future__ import annotations

from types import TracebackType
from typing import Any

from Script.Kernel._world_commit import (
    WorldCommitListener as WorldCommitListener,
    WorldCommitTable as WorldCommitTable,
    slot_table_name,
    static_slots_for_spec,
    sync_world_by_diff,
)
from Script.Kernel.commit_hooks import CommitCause
from Script.Kernel.journal import SCOPE_ACTION, SCOPE_CHARACTER, SCOPE_GLOBAL
from Script.Kernel.read_track import Slot
from Script.Kernel.schema import Schema
from Script.Kernel.state import Action, GameState
from Script.Kernel.triggers import EventSpec
from Script.Kernel.world import World
from Script.Kernel.world_views import ReadOnlyWorldView

type _WorldHandle = tuple[World | None, GameState | None, int, int, int]
type _EffectDelta = tuple[set[str], bool, set[Slot], set[str], bool]


class _RuntimeReadOnlyGuard:
    """针对特定 World 实例的只读阶段保护锁，退出时精准释放所进入的 World 锁"""

    __slots__ = ("_world",)

    def __init__(self, world: World) -> None:
        self._world = world

    def __enter__(self) -> ReadOnlyWorldView:
        self._world._read_only_depth += 1
        return self._world.read_only_view()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._world._read_only_depth -= 1


class WorldRuntime:
    """内核实时 World 运行时宿主：协调同步、只读锁、事务回滚、提交监听与原生触发器"""

    __slots__ = (
        "_schema",
        "_commit_table",
        "_world",
        "_synced_state",
        "_synced_epoch",
        "_synced_feed_len",
        "_schema_table_count",
    )

    def __init__(self, schema: Schema, commit_table: WorldCommitTable) -> None:
        """以给定模式与提交监听表初始化实时 World 运行时宿主"""
        self._schema = schema
        self._commit_table = commit_table
        self._world: World | None = None
        self._synced_state: GameState | None = None
        self._synced_epoch: int = 0
        self._synced_feed_len: int = 0
        self._schema_table_count: int = -1

    def current_world(self) -> World | None:
        """返回当前缓存的 World 实例（不触发重建）"""
        return self._world

    def synced_world(self, state: GameState) -> World | None:
        """若当前缓存的 World 已与给定 state 同步且模式未变则返回它，否则返回 None"""
        w = self._world
        if (
            w is not None
            and self._synced_state is state
            and len(self._schema.tables()) == self._schema_table_count
        ):
            return w
        return None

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
        self._world = fresh
        self._synced_state = state
        self._synced_epoch = fresh.epoch
        self._synced_feed_len = 0
        self._schema_table_count = table_count
        return fresh

    def read_only_guard(
        self, state: GameState, *, sub: int = 0
    ) -> _RuntimeReadOnlyGuard:
        """返回针对当前同步 World 的只读保护上下文管理器"""
        return _RuntimeReadOnlyGuard(self.ensure_world(state, sub=sub))

    def call_read_only[R](
        self, state: GameState, sub: int, fn: Any, *args: object
    ) -> R:
        """零额外分配地在当前同步 World 只读保护锁下执行回调"""
        w = self.ensure_world(state, sub=sub)
        w._read_only_depth += 1
        try:
            return fn(*args)
        finally:
            w._read_only_depth -= 1

    def snapshot_handle(self) -> _WorldHandle:
        """保存当前运行时句柄以便 reset_state 失败时原样恢复"""
        return (
            self._world,
            self._synced_state,
            self._synced_epoch,
            self._synced_feed_len,
            self._schema_table_count,
        )

    def install_temp_world(self) -> None:
        """在 Reset 钩子执行期间暂存空句柄，确保按需按换入态构造无只读锁的新 World"""
        self._world = None
        self._synced_state = None
        self._synced_epoch = 0
        self._synced_feed_len = 0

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
        """在步开始时同步实时 World、清空残留变更流并压入步事务标记"""
        w = self.ensure_world(before, sub=sub)
        w.journal.clear_feed()
        if w._char_store.dirty_unindexed_tables:
            w._char_store.dirty_unindexed_tables.clear()
        if w._global_store.dirty_unindexed_tables:
            w._global_store.dirty_unindexed_tables.clear()
        self._synced_feed_len = 0
        self._synced_epoch = w.epoch
        return w, w.journal.mark()

    def commit_step(
        self, w: World, mark: int, after: GameState, new_sub: int
    ) -> None:
        """步成功结束时写入子步、提交步事务标记、排空变更流并递增 epoch"""
        if self._world is not w:
            return
        w.set_sub(new_sub)
        w.journal.commit_mark(mark)
        w.journal.clear_feed()
        if w._char_store.dirty_unindexed_tables:
            w._char_store.dirty_unindexed_tables.clear()
        if w._global_store.dirty_unindexed_tables:
            w._global_store.dirty_unindexed_tables.clear()
        w.bump_epoch()
        self._synced_state = after
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0

    def rollback_step(self, w: World, mark: int, before: GameState) -> None:
        """步异常失败时经 Journal 精确回滚实时 World 并递增 epoch"""
        if self._world is w:
            w.journal.rollback_to(mark, w)
            w.journal.clear_feed()
            w._char_store.dirty_unindexed_tables.clear()
            w._global_store.dirty_unindexed_tables.clear()
            w.bump_epoch()
            self._synced_state = before
            self._synced_epoch = w.epoch
            self._synced_feed_len = 0
        else:
            self.commit_reset(before, None)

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
        w.bump_epoch()
        self._synced_state = after
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0

    def _absorb_world_writes(
        self, context: Any, w: World, ends: set[str]
    ) -> tuple[
        tuple[tuple[int, int, int], ...], frozenset[str], frozenset[str]
    ]:
        before = context.state
        feed = w.journal.drain_feed()
        char_unindexed = frozenset(w._char_store.dirty_unindexed_tables)
        glob_unindexed = frozenset(w._global_store.dirty_unindexed_tables)
        w._char_store.dirty_unindexed_tables.clear()
        w._global_store.dirty_unindexed_tables.clear()
        roster_keys: set[str] = set(w._dirty_roster_keys)
        for ep, _hd, _ha, hr in w._dirty_history:
            if ep >= self._synced_epoch:
                roster_keys.update(hr)
        after = w.incremental_snapshot(before, self._synced_epoch)
        changed_slots: set[Slot] = set()
        action_touched: set[str] = set(roster_keys)
        for scope_code, row_id, slot_id in feed:
            if scope_code == SCOPE_CHARACTER:
                if 0 <= row_id < w._next_row:
                    who = w._row_to_key[row_id]
                    if who is not None:
                        tbl = slot_table_name(w._char_store, slot_id)
                        if tbl is not None:
                            changed_slots.add(("c", who, tbl))
                        else:
                            for ukey in char_unindexed:
                                changed_slots.add(("c", who, ukey))
            elif scope_code == SCOPE_GLOBAL:
                tbl = slot_table_name(w._global_store, slot_id)
                if tbl is not None:
                    changed_slots.add(("g", tbl))
                else:
                    for ukey in glob_unindexed:
                        changed_slots.add(("g", ukey))
            elif scope_code == SCOPE_ACTION:
                if 0 <= row_id < w._next_row:
                    who = w._row_to_key[row_id]
                    if who is not None:
                        action_touched.add(who)
                        changed_slots.add(("a", who))
        context.state = after
        if after.clock != before.clock:
            context.scheduler.invalidate()
            context.triggers.invalidate()
        else:
            context.scheduler.apply_delta(
                before, after, action_touched, False, ends
            )
            context.triggers.apply_delta(
                before, after, changed_slots, roster_keys, False
            )
        self._synced_state = after
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0
        return feed, frozenset(roster_keys), char_unindexed | glob_unindexed

    def flush_direct_writes(
        self, context: Any, ends: set[str], cause: CommitCause
    ) -> None:
        """若结算期存在对 core.world() 的直接写入，增量回流到状态、调度器、触发器并派发提交监听"""
        w = self._world
        if (
            w is None
            or self._synced_state is None
            or w.journal.pending_feed_count == self._synced_feed_len
        ):
            return
        feed, roster_touched, unindexed = self._absorb_world_writes(
            context, w, ends
        )
        if self._commit_table.has_loaded() and (feed or roster_touched):
            ran = self._commit_table.dispatch(
                w, feed, roster_touched, cause, unindexed
            )
            if ran and w.journal.pending_feed_count > 0:
                self._absorb_world_writes(context, w, ends)

    def flush_if_idle(self, context: Any, ends: set[str]) -> None:
        """在 idle 阶段若外部直接修改了 core.world()，增量回流到 boundary/state"""
        if context.phase != "idle":
            return
        w = self._world
        if (
            w is None
            or self._synced_state is None
            or w.journal.pending_feed_count == self._synced_feed_len
        ):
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
        if w._char_store.dirty_unindexed_tables:
            w._char_store.dirty_unindexed_tables.clear()
        if w._global_store.dirty_unindexed_tables:
            w._global_store.dirty_unindexed_tables.clear()
        hint_tables: frozenset[str] = frozenset()
        if needs_rebuild or trig_rebuild:
            diff_roster, diff_tables = sync_world_by_diff(w, before, after)
            all_roster = frozenset(roster_touched | diff_roster)
            hint_tables = frozenset(diff_tables)
        else:
            for who in sorted(roster_touched):
                ch = after.characters.get(who)
                if ch is None:
                    if w.has_character(who):
                        w.remove_character(who)
                else:
                    if w.has_character(who):
                        w.remove_character(who)
                    w.add_character(who, ch.action)
                    for k, v in ch.data.items():
                        w.set_table(who, k, v)
            action_whos: set[str] = set(touched)
            seen_global: set[str] = set()
            for slot in changed_slots:
                tag = slot[0]
                if tag == "c":
                    who, key = slot[1], slot[2]
                    if who in roster_touched:
                        continue
                    ch = after.characters.get(who)
                    if ch is None:
                        continue
                    if key in ch.data:
                        w.set_table(who, key, ch.data[key])
                    else:
                        w.delete_table(who, key)
                elif tag == "g" or tag == "gs":
                    key = slot[1]
                    if key in seen_global:
                        continue
                    seen_global.add(key)
                    if key in after.data:
                        w.set_table(None, key, after.data[key])
                    else:
                        w.delete_table(None, key)
                elif tag == "a":
                    action_whos.add(slot[1])
            for who in action_whos:
                if who in roster_touched:
                    continue
                ch = after.characters.get(who)
                if ch is None:
                    if w.has_character(who):
                        w.remove_character(who)
                elif not w.has_character(who):
                    w.add_character(who, ch.action)
                    for k, v in ch.data.items():
                        w.set_table(who, k, v)
                elif w.action(who) != ch.action:
                    w.set_action(who, ch.action)
            all_roster = frozenset(roster_touched)
        if not self._commit_table.has_loaded():
            w.journal.clear_feed()
            if w._char_store.dirty_unindexed_tables:
                w._char_store.dirty_unindexed_tables.clear()
            if w._global_store.dirty_unindexed_tables:
                w._global_store.dirty_unindexed_tables.clear()
            self._synced_state = after
            self._synced_epoch = w.epoch
            self._synced_feed_len = 0
            return
        feed = w.journal.drain_feed()
        unindexed = frozenset(
            w._char_store.dirty_unindexed_tables
            | w._global_store.dirty_unindexed_tables
        )
        w._char_store.dirty_unindexed_tables.clear()
        w._global_store.dirty_unindexed_tables.clear()
        self._synced_state = after
        self._synced_epoch = w.epoch
        self._synced_feed_len = 0
        if feed or all_roster:
            ran = self._commit_table.dispatch(
                w, feed, all_roster, cause, unindexed | hint_tables
            )
            if ran and w.journal.pending_feed_count > 0:
                self._absorb_world_writes(context, w, ends)

    def eval_world_trigger(
        self, spec: EventSpec, who: str | None, game: GameState, sub: int = 0
    ) -> tuple[object, set[Slot]]:
        """在只读保护锁下求值 World 原生触发器，并返回 (触发数据, 静态依赖槽集合)"""
        wt = spec.world_trigger
        assert wt is not None
        w = self.ensure_world(game, sub=sub)
        with _RuntimeReadOnlyGuard(w) as view:
            data = wt(view) if who is None else wt(view, who)
        if data is False:
            raise RuntimeError(
                f"{spec.name}'s trigger returned False, not None"
            )
        return data, static_slots_for_spec(spec, who, w)
