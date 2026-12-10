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

from Script.Kernel._world_commit import (
    apply_commit_hooks_to_world,
    apply_slots_to_world,
    collect_feed_slots,
    sync_world_by_diff,
)
from Script.Kernel._world_undo import clear_pending_flush
from Script.Kernel.commit_hooks import CommitCause
from Script.Kernel.read_track import Slot
from Script.Kernel.state import GameState
from Script.Kernel.world import World

if TYPE_CHECKING:
    from Script.Kernel._world_runtime import WorldRuntime
    from Script.Kernel.plugins import EventTable

type _EffectDelta = tuple[set[str], bool, set[Slot], set[str], bool]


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
    rt._legacy_rolled_back = False
    try:
        engine.step()
    except BaseException:
        if not rt._legacy_rolled_back and rt._world is not None:
            rt.commit_reset(context.state, None, lazy=True)
        raise
    if rt._world is not None:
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
    char_unindexed = {
        row: frozenset(tbls)
        for row, tbls in w._char_store.dirty_unindexed_by_row.items()
    }
    glob_unindexed = frozenset(
        w._global_store.dirty_unindexed_by_row.get(0, ())
    )
    roster_keys: set[str] = set(w._pending_roster_keys)
    clear_pending_flush(w)
    after = w.incremental_snapshot(before, rt._synced_epoch)
    changed_slots, action_touched = collect_feed_slots(
        w, feed, char_unindexed, glob_unindexed, roster_keys
    )
    extra_tables: set[str] = set(glob_unindexed)
    for tbls in char_unindexed.values():
        extra_tables.update(tbls)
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
        context.triggers.apply_delta(
            before, after, changed_slots, roster_keys, trig_rebuild
        )
    rt._mark_synced(after, w)
    return feed, frozenset(roster_keys), frozenset(extra_tables)


def finish_world_sync(
    rt: WorldRuntime,
    context: Any,
    w: World,
    after: GameState,
    all_roster: frozenset[str],
    hint_tables: frozenset[str],
    cause: CommitCause,
    ends: set[str],
) -> None:
    """完成单轮效果向实时 World 的同步并派发已载入的 on_world_commit 监听器"""
    if not rt._commit_table.has_loaded():
        w.journal.clear_feed()
        clear_pending_flush(w)
        rt._mark_synced(after, w)
        return
    feed = w.journal.drain_feed()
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
    base = rt._synced_state if rt._synced_state is not None else before
    w.journal.clear_feed()
    clear_pending_flush(w)
    diff_roster, diff_tables = sync_world_by_diff(w, base, after)
    finish_world_sync(
        rt,
        context,
        w,
        after,
        frozenset(diff_roster),
        frozenset(diff_tables),
        cause,
        ends,
    )


def sync_effects_delta(
    rt: WorldRuntime,
    context: Any,
    before: GameState,
    after: GameState,
    delta: _EffectDelta,
    cause: CommitCause,
    ends: set[str],
) -> None:
    """按 O(changed_keys) 将单轮效果增量同步进实时 World 并派发 on_world_commit 监听器"""
    touched, needs_rebuild, changed_slots, roster_touched, trig_rebuild = delta
    if (
        before is after
        and not changed_slots
        and not roster_touched
        and not touched
    ):
        return
    w = rt.ensure_world(before, sub=context.sub)
    w.journal.clear_feed()
    clear_pending_flush(w)
    hint_tables: frozenset[str] = frozenset()
    if needs_rebuild or trig_rebuild:
        diff_roster, diff_tables = sync_world_by_diff(w, before, after)
        all_roster = frozenset(roster_touched | diff_roster)
        hint_tables = frozenset(diff_tables)
    else:
        apply_slots_to_world(w, after, touched, changed_slots, roster_touched)
        all_roster = frozenset(roster_touched)
    finish_world_sync(
        rt, context, w, after, all_roster, hint_tables, cause, ends
    )
