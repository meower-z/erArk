"""
内核 World 级选择草稿与直接打断原语
===================================
提供零领域知识的 Journal 投机选择草稿（begin_pick_draft / end_pick_draft /
replay_pick_draft）与直接打断（interrupt_world），支撑玩家选行动草稿隔离与重放。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from Script.Kernel import _world_undo
from Script.Kernel._contract_changes import encode_change
from Script.Kernel._contract_runtime import RUNTIME as _contract_rt
from Script.Kernel._world_draft_replay import (
    collect_touched,
    emit_action_diff,
    emit_table_diff,
    encode_action,
    replay_pick_draft as replay_pick_draft,
    rollback_mark,
    same_json as same_json,
    table_slot,
)
from Script.Kernel.state import JSON, Action, ActionStatus
from Script.Kernel.world import World
from Script.Kernel.world_views import StaleViewError

if TYPE_CHECKING:
    from Script.Kernel._world_runtime import WorldRuntime


@dataclass(slots=True)
class PickDraft:
    """一次玩家选择草稿的投机帧令牌，记录回滚水位、只读锁深度与草稿期打断"""

    world: World
    mark_id: int
    dirty_snap: _world_undo._DirtySnapshot
    target_scalar: int
    target_obj: int
    target_changes: int
    saved_world_ro: int
    saved_rt_ro: int
    interrupts: dict[str, None] = field(default_factory=dict)
    active: bool = True


_active_draft: PickDraft | None = None


def in_pick_draft() -> bool:
    """当前是否存在活跃的 World 选择草稿帧"""
    return _active_draft is not None and _active_draft.active


def record_draft_interrupt(who: str) -> bool:
    """若当前处于活跃选择草稿内则记录打断角色键并返回 True，否则返回 False"""
    draft = _active_draft
    if draft is not None and draft.active:
        draft.interrupts[who] = None
        return True
    return False


def suspend_active_draft() -> PickDraft | None:
    """在 reset 期间暂存并挂起当前活跃草稿，防止重置钩子误入草稿态"""
    global _active_draft
    prev = _active_draft
    _active_draft = None
    return prev


def restore_active_draft(draft: PickDraft | None) -> None:
    """reset 失败回退时恢复先前挂起的活跃选择草稿"""
    global _active_draft
    _active_draft = draft


def discard_draft(draft: PickDraft | None) -> None:
    """reset 提交成功后将挂起的旧选择草稿标记为失效，使后续 end_pick_draft 安全返回空"""
    if draft is not None:
        draft.active = False


def discard_active_draft(
    rt: WorldRuntime | None = None,
    *,
    world_ro: int = 0,
    rt_ro: int = 0,
) -> None:
    """在步异常或只读域退出时立即丢弃活跃选择草稿，回滚标记并设回目标只读深度"""
    global _active_draft
    draft = _active_draft
    if draft is None:
        return
    _active_draft = None
    if not draft.active:
        return
    draft.active = False
    _contract_rt.take_pending(draft.target_changes)
    w = draft.world
    try:
        if not w._detached:
            w._read_only_depth = 0
            marks = w._journal._marks
            if any(m.mark_id == draft.mark_id for m in marks):
                while marks and marks[-1].mark_id != draft.mark_id:
                    w._journal.rollback_to(marks[-1].mark_id, w)
                rollback_mark(w, draft.mark_id, draft.dirty_snap)
    finally:
        if not w._detached:
            w._read_only_depth = world_ro
            w.bump_epoch()
        if rt is not None:
            rt._read_only_depth = rt_ro


def discard_draft_for_read_only_exit(rt: WorldRuntime, prev_depth: int) -> None:
    """当包裹活跃草稿的外层只读锁退出时，自动丢弃未闭合草稿并还原外层只读深度"""
    draft = _active_draft
    if draft is None or not draft.active or draft.saved_rt_ro <= prev_depth:
        return
    delta = draft.saved_rt_ro - prev_depth
    discard_active_draft(
        rt,
        world_ro=max(0, draft.saved_world_ro - delta),
        rt_ro=prev_depth,
    )


def begin_pick_draft(world: World, rt: WorldRuntime | None = None) -> PickDraft:
    """在 World 上开启 Journal 投机选择草稿帧，临时放开只读锁以便读写试探"""
    global _active_draft
    if _active_draft is not None and _active_draft.active:
        raise RuntimeError("a pick draft is already active")
    if world._detached:
        raise StaleViewError(
            "World handle is detached: call core.world() for the active World"
        )
    saved_world_ro = world._read_only_depth
    saved_rt_ro = 0 if rt is None else rt._read_only_depth
    world._read_only_depth = 0
    if rt is not None:
        rt._read_only_depth = 0
    try:
        dirty_snap = _world_undo.snapshot_dirty(world)
        target_scalar = len(world._journal._scalar)
        target_obj = len(world._journal._obj)
        mark_id = world._journal.mark()
    except BaseException:
        world._read_only_depth = saved_world_ro
        if rt is not None:
            rt._read_only_depth = saved_rt_ro
        raise
    draft = PickDraft(
        world=world,
        mark_id=mark_id,
        dirty_snap=dirty_snap,
        target_scalar=target_scalar,
        target_obj=target_obj,
        target_changes=_contract_rt.pending_count(),
        saved_world_ro=saved_world_ro,
        saved_rt_ro=saved_rt_ro,
    )
    _active_draft = draft
    return draft


def end_pick_draft(
    draft: PickDraft, rt: WorldRuntime | None = None
) -> tuple[tuple[JSON, ...], tuple[str, ...]]:
    """提取草稿期最小携带增量与打断元组，并无条件回滚 World 与恢复只读锁"""
    global _active_draft
    if not draft.active or _active_draft is not draft:
        return ((), ())
    _active_draft = None
    draft.active = False
    changes = _contract_rt.take_pending(draft.target_changes)
    w = draft.world
    (
        touched_roster,
        touched_global,
        touched_char_rows,
        touched_action_rows,
    ) = collect_touched(w, draft.target_scalar, draft.target_obj)
    post_active = {who: w.has_character(who) for who in touched_roster}
    post_char_full = {
        who: w.character_data(who)
        for who, active in post_active.items()
        if active
    }
    post_char_action = {
        who: w.action(who) for who, active in post_active.items() if active
    }
    glob_derived = w._global_store.derived_tables
    post_global = {
        key: table_slot(w, None, key)
        for key in touched_global
        if key not in glob_derived
    }
    char_derived = w._char_store.derived_tables
    post_char: dict[tuple[str, str], tuple[bool, JSON]] = {}
    for row, keys in touched_char_rows.items():
        if 0 <= row < w._next_row:
            who = w._row_to_key[row]
            if who is not None and who not in touched_roster:
                for key in keys:
                    if key not in char_derived:
                        post_char[(who, key)] = table_slot(w, who, key)
    post_actions: dict[str, Action] = {}
    for row in touched_action_rows:
        if 0 <= row < w._next_row:
            who = w._row_to_key[row]
            if who is not None and who not in touched_roster:
                post_actions[who] = w.action(who)
    try:
        rollback_mark(w, draft.mark_id, draft.dirty_snap)
    finally:
        w._read_only_depth = draft.saved_world_ro
        if rt is not None:
            rt._read_only_depth = draft.saved_rt_ro
        w.bump_epoch()

    carried: list[JSON] = []
    for who in sorted(touched_roster):
        pre_in = w.has_character(who)
        post_in = post_active[who]
        if post_in and not pre_in:
            carried.append(
                {
                    "op": "add_character",
                    "who": who,
                    "action": encode_action(post_char_action[who]),
                }
            )
            full = post_char_full[who]
            for key in sorted(full):
                emit_table_diff(carried, who, key, False, None, True, full[key])
        elif not post_in and pre_in:
            carried.append({"op": "remove_character", "who": who})
        elif post_in and pre_in:
            emit_action_diff(carried, who, w.action(who), post_char_action[who])
            pre_full, post_full = w.character_data(who), post_char_full[who]
            for key in sorted(set(pre_full) | set(post_full)):
                emit_table_diff(
                    carried,
                    who,
                    key,
                    key in pre_full,
                    pre_full.get(key),
                    key in post_full,
                    post_full.get(key),
                )
    for who in sorted(post_actions):
        emit_action_diff(carried, who, w.action(who), post_actions[who])
    for key in sorted(post_global):
        emit_table_diff(
            carried, None, key, *table_slot(w, None, key), *post_global[key]
        )
    for who, key in sorted(post_char):
        emit_table_diff(
            carried, who, key, *table_slot(w, who, key), *post_char[(who, key)]
        )
    carried.extend(
        {"op": "contract", "change": encode_change(c)} for c in changes
    )
    return (tuple(carried), tuple(draft.interrupts))


def interrupt_world(
    world: World, who: str, current_action: Action | None
) -> None:
    """在 World 上直接标记角色行动为 INTERRUPTED；选择草稿期记入草稿，正在开始的本人忽略"""
    if type(who) is not str:
        raise TypeError(f"character key must be str, got {who!r}")
    if record_draft_interrupt(who):
        return
    world._require_writable()
    if (
        current_action is not None
        and current_action.status is ActionStatus.IN_PROGRESS
        and current_action.who == who
    ):
        return
    if not world.has_character(who):
        return
    act = world.action(who)
    if (
        act.status is ActionStatus.IN_PROGRESS
        and act.start <= world.clock < act.start + act.duration
    ):
        world.set_action(
            who,
            replace(
                act,
                status=ActionStatus.INTERRUPTED,
                interrupted_at=world.clock,
            ),
        )
