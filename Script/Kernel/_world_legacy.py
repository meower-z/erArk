"""
内核 Rust 快速路径与惰性 World 运行时桥接及回流辅助
================================================
封装未启用 World 特性时进入 Rust KernelEngine 步循环的收尾、异常回滚兜底、
步内首次惰性访问 core.world() 时的效果差分同步，以及直接写入回流与提交监听派发；
全模块零领域知识。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from Script.Kernel import _world_draft as _wd
from Script.Kernel._world_boundary import (
    Boundary,
    State,
    collect_field_slots,
    freeze,
)
from Script.Kernel._world_commit import (
    apply_commit_hooks_to_world,
    apply_slots_to_world,
    collect_feed_slots,
    static_slots_for_spec,
    sync_world_by_diff,
)
from Script.Kernel._world_preview import sync_preview_fast
from Script.Kernel._world_undo import clear_pending_flush
from Script.Kernel.commit_hooks import CommitCause
from Script.Kernel.journal import SCOPE_ROSTER
from Script.Kernel.read_track import Slot, unwrap_game
from Script.Kernel.state import GameState
from Script.Kernel.triggers import EventSpec
from Script.Kernel.world import World

if TYPE_CHECKING:
    from Script.Kernel._world_runtime import WorldRuntime
    from Script.Kernel.plugins import EventTable


def ensure_world(rt: WorldRuntime, state: State, *, sub: int = 0) -> World:
    """确保返回与给定 state 及最新 Schema 同步的实时 World 实例"""
    table_count = len(rt._schema.tables())
    w = rt._world
    if (
        w is not None
        and rt._synced_state is state
        and rt._schema_table_count == table_count
    ):
        return w
    preserve_pending = (
        w is not None and rt._synced_state is state and rt._has_pending_flush()
    )
    pending_state = (
        w.to_game_state() if preserve_pending and w is not None else None
    )
    pending_sub = w.sub if preserve_pending and w is not None else sub
    pending_index = w._index if preserve_pending and w is not None else None
    pending_index_written = (
        w._index_written if preserve_pending and w is not None else False
    )
    pending_index_slots = (
        set(w._dirty_index_slots)
        if preserve_pending and w is not None
        else set()
    )
    if w is not None:
        w.bump_epoch()
        w.mark_detached()
    base = freeze(state)
    fresh = World.from_game_state(base, rt._schema)
    if sub != 0:
        fresh.set_sub(sub)
        fresh.journal.clear()
        fresh._clear_dirty()
    if pending_state is not None:
        sync_world_by_diff(fresh, base, pending_state)
        if pending_index is not None:
            fresh._index = pending_index
            fresh._index_written = pending_index_written
        if pending_index_slots:
            fresh._dirty_index_slots.update(pending_index_slots)
        if pending_sub != sub:
            fresh.set_sub(pending_sub)
    if isinstance(state, Boundary):
        state.world = fresh
        state.snapshot = base
        fresh.journal.retain_undo = True
        state.position = (0, 0)
        state._old = None
    fresh._read_only_depth = rt._read_only_depth
    rt._world = fresh
    rt._synced_state = state
    rt._synced_epoch = fresh.epoch
    rt._synced_feed_len = 0
    rt._reset_derived_tracking(fresh)
    rt._schema_table_count = table_count
    return fresh


def try_legacy_step(
    rt: WorldRuntime,
    engine: Any,
    context: Any,
    event_table: EventTable,
    events: Sequence[str],
) -> bool:
    """未启用持久 World 特性时执行 Rust 快速路径步循环，并在步内触达 World 时收尾"""
    if engine is None or rt.needs_world_step(event_table, events):
        return False
    if isinstance(context.state, Boundary):
        context.state = context.boundary = context.state.freeze()
        if rt._world is not None:
            rt._world.journal.retain_undo = False
            rt._mark_synced(context.state, rt._world)
    rt._legacy_rolled_back = False
    rt._legacy_reset_world = False
    try:
        engine.step()
    except BaseException:
        _wd.discard_active_draft(rt)
        if not rt._legacy_rolled_back and rt._world is not None:
            rt.commit_reset(context.state, None, lazy=True)
        raise
    if rt._world is not None and not rt._legacy_reset_world:
        finish_legacy_step(rt, context, event_table, events)
    return True


def finish_legacy_step(
    rt: WorldRuntime,
    context: Any,
    event_table: EventTable,
    events: Sequence[str],
) -> None:
    """若 Rust 快速路径步内访问了 World，令视图过期并按需释放临时 World"""
    w = rt._world
    if w is None:
        return
    if not rt.needs_world_step(event_table, events):
        rt.commit_reset(context.state, None, lazy=True)
        return
    if rt._synced_state is not context.state:
        rt.commit_reset(context.state, None, lazy=False)
        w = rt._world
        assert w is not None
        if context.sub != 0:
            w.set_sub(context.sub)
            w.journal.clear()
            w._clear_dirty()
        rt._synced_epoch = w.epoch
        return
    w.set_sub(context.sub)
    w.journal.clear_feed()
    clear_pending_flush(w)
    w.bump_epoch()
    rt._synced_epoch = w.epoch
    rt._synced_feed_len = 0


def absorb_world_writes(
    rt: WorldRuntime,
    context: Any,
    w: World,
    ends: set[str],
    cause: CommitCause,
) -> tuple[tuple[tuple[int, int, int], ...], frozenset[str], frozenset[str]]:
    """将实时 World 上尚未回流的直接写入增量物化至 GameState 并更新维护器/调度器/触发器"""
    before = context.state
    evicted = rt._synced_epoch < w._dirty_base_epoch
    feed = w.journal.drain_feed()
    rt._reset_derived_tracking(w)
    char_unindexed = {
        row: frozenset(tbls)
        for row, tbls in w._char_store.dirty_unindexed_by_row.items()
    }
    glob_unindexed = frozenset(
        w._global_store.dirty_unindexed_by_row.get(0, ())
    )
    roster_keys: set[str] = set(w._pending_roster_keys)
    index_slots: set[Slot] = set(w._dirty_index_slots)
    if index_slots and context.phase == "idle" and w.journal.has_active_marks:

        def restore_indexes(slots: set[Slot]) -> None:
            if rt._world is not w:
                return
            current = context.state
            restored = before
            if isinstance(before, Boundary):
                if before.position != w.journal.position():
                    restored = Boundary(w)
            else:
                restored = GameState(
                    current.clock, current.characters, current.data, w._index
                )
            context.state = context.boundary = restored
            rt._mark_synced(restored, w)
            context.scheduler.apply_delta(current, restored, set(), False, ends)
            context.triggers.apply_delta(current, restored, slots, set(), False)

        w.journal.track_index_flush(index_slots, restore_indexes)
    clear_pending_flush(w)
    changed_slots, action_touched = collect_feed_slots(
        w, feed, char_unindexed, glob_unindexed, roster_keys
    )
    changed_slots.update(index_slots)
    extra_tables: set[str] = set(glob_unindexed)
    for tbls in char_unindexed.values():
        extra_tables.update(tbls)
    after: State = (
        Boundary(w) if isinstance(before, Boundary) else w.snapshot_with_index()
    )
    after, sched_rebuild, trig_rebuild, maintainer_feed = (
        apply_commit_hooks_to_world(
            rt._commit_hooks,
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
    )
    if maintainer_feed:
        feed = tuple(dict.fromkeys((*feed, *maintainer_feed)))
    context.state = after
    if after.clock != before.clock:
        context.scheduler.invalidate()
        context.triggers.invalidate()
    else:
        context.scheduler.apply_delta(
            before, after, action_touched, sched_rebuild, ends
        )
        changed_slots.update(collect_field_slots(w, before, feed))
        context.triggers.apply_delta(
            before, after, changed_slots, roster_keys, trig_rebuild
        )
    rt._mark_synced(after, w)
    return feed, frozenset(roster_keys), frozenset(extra_tables)


def finish_world_sync(
    rt: WorldRuntime,
    context: Any,
    w: World,
    before: GameState,
    after: State,
    all_roster: frozenset[str],
    hint_tables: frozenset[str],
    cause: CommitCause,
    ends: set[str],
) -> None:
    """完成单轮效果向实时 World 的同步并派发已载入的 on_world_commit 监听器"""
    feed = w.journal.drain_feed()
    fields = collect_field_slots(w, before, feed)
    if fields:
        context.triggers.apply_delta(after, after, fields, set(), False)
    if not rt._commit_table.has_loaded():
        clear_pending_flush(w)
        rt._mark_synced(after, w)
        return
    unindexed_set: set[str] = set(
        w._global_store.dirty_unindexed_by_row.get(0, ())
    )
    for tbls in w._char_store.dirty_unindexed_by_row.values():
        unindexed_set.update(tbls)
    unindexed = frozenset(unindexed_set)
    clear_pending_flush(w)
    rt._mark_synced(after, w)
    if feed or all_roster:
        ran = rt._commit_table.dispatch(
            w, feed, all_roster, cause, unindexed | hint_tables
        )
        if ran and rt._has_pending_flush():
            absorb_world_writes(rt, context, w, ends, cause)


def sync_legacy_after_effects(
    rt: WorldRuntime,
    context: Any,
    before: GameState,
    after: GameState,
    cause: CommitCause,
    ends: set[str],
) -> None:
    """Rust 快速路径应用效果后、派发 Notice 前，将结果状态差分同步回惰性 World"""
    w = rt._world
    if w is None or rt._synced_state is after:
        return
    base = freeze(rt._synced_state) if rt._synced_state is not None else before
    w.journal.clear_feed()
    clear_pending_flush(w)
    diff_roster, diff_tables = sync_world_by_diff(w, base, after)
    finish_world_sync(
        rt,
        context,
        w,
        base,
        after,
        frozenset(diff_roster),
        frozenset(diff_tables),
        cause,
        ends,
    )


def commit_round(
    rt: WorldRuntime,
    context: Any,
    before: GameState,
    result: tuple[GameState, set[str], bool, set[Slot], set[str], bool],
    cause: CommitCause,
    ends: set[str],
    engine: Any,
) -> None:
    after, touched, needs_rebuild, changed, roster, trig_rebuild = result
    if before is after and not changed and not roster and not touched:
        return
    previous = context.state
    current: State = after
    w = None
    tables: set[str] = set()
    if rt.should_sync(engine):
        w = rt.ensure_world(previous, sub=context.sub)
        w.journal.clear_feed()
        clear_pending_flush(w)
        if needs_rebuild or trig_rebuild:
            diff_roster, tables = sync_world_by_diff(w, before, after)
            roster.update(diff_roster)
        else:
            apply_slots_to_world(w, after, touched, changed, roster)
        if isinstance(previous, Boundary):
            current = Boundary(w, after)
    context.state = current
    context.scheduler.apply_delta(
        previous, current, touched, needs_rebuild, ends
    )
    context.triggers.apply_delta(
        previous, current, changed, roster, trig_rebuild
    )
    if w is not None:
        finish_world_sync(
            rt,
            context,
            w,
            before,
            current,
            frozenset(roster),
            frozenset(tables),
            cause,
            ends,
        )


def sync_derived_live(rt: WorldRuntime) -> None:
    """在不排空步变更流的前提下，将未同步的直接写入增量同步至实时 World 派生索引"""
    w = rt._world
    if (
        w is None
        or rt._read_only_depth > 0
        or not rt._commit_table.has_loaded()
    ):
        return
    cur_gen = w.journal.feed_generation
    cur_len = w.journal.pending_feed_count
    if cur_gen != rt._derived_feed_gen or cur_len < rt._derived_sync_cursor:
        rt._derived_sync_cursor = 0
        rt._derived_roster_synced.clear()
    new_roster = w._pending_roster_keys - rt._derived_roster_synced
    if cur_len <= rt._derived_sync_cursor and not new_roster:
        rt._derived_feed_gen = cur_gen
        return
    feed = w.journal.peek_feed_from(rt._derived_sync_cursor)
    if not feed and not new_roster:
        rt._derived_sync_cursor = cur_len
        rt._derived_feed_gen = cur_gen
        return
    roster_arg = (
        frozenset(w._pending_roster_keys)
        if any(sc == SCOPE_ROSTER for sc, _, _ in feed)
        else frozenset(new_roster)
    )
    rt._commit_table.dispatch(w, feed, roster_arg, "direct")
    rt._derived_sync_cursor = w.journal.pending_feed_count
    rt._derived_feed_gen = w.journal.feed_generation
    rt._derived_roster_synced.update(roster_arg)


def sync_world_preview(
    rt: WorldRuntime,
    before: GameState,
    after: GameState,
    changed_slots: set[Slot],
    roster_touched: set[str],
    scan_fallback: bool,
    cause: CommitCause,
) -> GameState:
    """在离线 preview / sync_snapshot 路径上按改动槽位以 O(dirty) 运行命中的 @on_world_commit 监听器"""
    if not rt._commit_table.has_loaded():
        return after
    if not scan_fallback:
        return sync_preview_fast(
            rt._schema,
            rt._commit_table,
            before,
            after,
            changed_slots,
            roster_touched,
            cause,
        )
    w = World.from_game_state(before, rt._schema)
    diff_roster, diff_tables = sync_world_by_diff(w, before, after)
    all_roster = frozenset(roster_touched | diff_roster)
    hint_tables = frozenset(diff_tables)
    feed = w.journal.drain_feed()
    unindexed_set: set[str] = set(
        w._global_store.dirty_unindexed_by_row.get(0, ())
    )
    for tbls in w._char_store.dirty_unindexed_by_row.values():
        unindexed_set.update(tbls)
    unindexed = frozenset(unindexed_set)
    clear_pending_flush(w)
    if not feed and not all_roster:
        return after
    ep = w.bump_epoch()
    ran = rt._commit_table.dispatch(
        w, feed, all_roster, cause, unindexed | hint_tables
    )
    if not ran or (
        w.journal.pending_feed_count == 0 and not w._dirty_index_slots
    ):
        return after
    changed_slots.update(w._dirty_index_slots)
    return w.incremental_snapshot(after, ep)


def sync_snapshot(
    rt: WorldRuntime,
    before: GameState,
    after: GameState,
    changed_slots: set[Slot],
    roster_touched: set[str],
    *,
    cause: CommitCause = "direct",
) -> GameState:
    """统一快照提交入口：先跑 @on_commit 维护钩子，再按改动槽位运行命中的 @on_world_commit 监听器"""
    raw_before = unwrap_game(before)
    synced = (
        rt._commit_hooks.sync_snapshot(
            before, after, changed_slots, roster_touched, cause=cause
        )
        if rt._commit_hooks is not None
        else unwrap_game(after)
    )
    if not rt._commit_table.has_loaded():
        return synced
    return sync_world_preview(
        rt, raw_before, synced, changed_slots, roster_touched, False, cause
    )


def eval_world_trigger(
    rt: WorldRuntime,
    spec: EventSpec,
    who: str | None,
    game: State,
    sub: int = 0,
) -> tuple[object, set[Slot]]:
    """在只读保护锁下求值 World 原生触发器，并返回 (触发数据, 精确触达槽集合)"""
    wt = spec.world_trigger
    assert wt is not None
    w = rt.ensure_world(game, sub=sub)
    reads: set[Slot] = set()
    token = rt.enter_read_only()
    prev_view = rt._active_world_view
    try:
        view = w.read_only_view(reads=reads)
        rt._active_world_view = view
        data = wt(view) if who is None else wt(view, who)
    finally:
        rt._active_world_view = prev_view
        rt.exit_read_only(token)
    if data is False:
        raise RuntimeError(f"{spec.name}'s trigger returned False, not None")
    if spec.scope == "global" and not reads:
        return data, static_slots_for_spec(spec, who, w)
    return data, reads
