"""
内核 World 级选择草稿与直接打断原语
===================================
提供零领域知识的 Journal 投机选择草稿（begin_pick_draft / end_pick_draft /
replay_pick_draft）与直接打断（interrupt_world），支撑玩家选行动草稿隔离与重放。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import TYPE_CHECKING, cast

from Script.Kernel import _world_undo
from Script.Kernel._world_store import _ScopeStore
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_CHAR_STRUCT_PRESENT,
    LANE_GLOBAL_CELL,
    LANE_GLOBAL_STRUCT_PRESENT,
    OBJ_ADD_CHAR,
    OBJ_CHAR_BAG,
    OBJ_CHAR_EXTRA,
    OBJ_CHAR_FAMILY,
    OBJ_CHAR_SPILL,
    OBJ_CHAR_STRUCT_EXTRA,
    OBJ_CHAR_STRUCT_RAW,
    OBJ_GLOBAL_BAG,
    OBJ_GLOBAL_EXTRA,
    OBJ_GLOBAL_FAMILY,
    OBJ_GLOBAL_SPILL,
    OBJ_GLOBAL_STRUCT_EXTRA,
    OBJ_GLOBAL_STRUCT_RAW,
    OBJ_REMOVE_CHAR,
)
from Script.Kernel.state import JSON, Action, ActionStatus, same_map
from Script.Kernel.world import World
from Script.Kernel.world_views import StaleViewError

if TYPE_CHECKING:
    from Script.Kernel._world_runtime import WorldRuntime

_ATOM_TYPES = frozenset((int, bool, float, str, Fraction, type(None)))


def same_json(a: object, b: object) -> bool:
    """按 JSON 语义比较两值：无序比对 Mapping、tuple/list 互通、标量要求类型与值一致"""
    if a is b or same_map(a, b):
        return True
    ta = type(a)
    if ta is type(b) and ta in _ATOM_TYPES:
        return bool(a == b)
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return len(a) == len(b) and all(
            k in b and same_json(v, b[k]) for k, v in a.items()
        )
    if isinstance(a, tuple | list) and isinstance(b, tuple | list):
        return len(a) == len(b) and all(map(same_json, a, b))
    return ta is type(b) and bool(a == b)


@dataclass(slots=True)
class PickDraft:
    """一次玩家选择草稿的投机帧令牌，记录回滚水位、只读锁深度与草稿期打断"""

    world: World
    mark_id: int
    dirty_snap: _world_undo._DirtySnapshot
    target_scalar: int
    target_obj: int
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


def discard_active_draft(rt: WorldRuntime | None = None) -> None:
    """在步异常等场景立即丢弃当前活跃选择草稿，回滚其 Journal 标记并恢复只读锁"""
    global _active_draft
    draft = _active_draft
    if draft is None:
        return
    _active_draft = None
    if not draft.active:
        return
    draft.active = False
    w = draft.world
    try:
        marks = w._journal._marks
        if any(m.mark_id == draft.mark_id for m in marks):
            while marks and marks[-1].mark_id != draft.mark_id:
                w._journal.rollback_to(marks[-1].mark_id, w)
            feed_replayed = w._journal.mark_has_drained_feed(draft.mark_id)
            w._journal.rollback_to(draft.mark_id, w)
            _world_undo.restore_dirty(
                w, draft.dirty_snap, feed_replayed=feed_replayed
            )
    finally:
        w._read_only_depth = draft.saved_world_ro
        if rt is not None:
            rt._read_only_depth = draft.saved_rt_ro
        w.bump_epoch()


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
        saved_world_ro=saved_world_ro,
        saved_rt_ro=saved_rt_ro,
    )
    _active_draft = draft
    return draft


def _collect_touched(
    world: World, target_scalar: int, target_obj: int
) -> tuple[dict[str, None], set[str], dict[int, set[str]]]:
    touched_roster: dict[str, None] = {}
    touched_global: set[str] = set()
    touched_char_rows: dict[int, set[str]] = {}
    cs: _ScopeStore = world._char_store
    gs: _ScopeStore = world._global_store
    scalar = world._journal._scalar
    for idx in range(target_scalar, len(scalar), 4):
        lane, flat = scalar[idx], scalar[idx + 1]
        if lane == LANE_CHAR_CELL:
            row, slot_id = divmod(flat, cs.stride)
            touched_char_rows.setdefault(row, set()).add(cs.cols[slot_id].table)
        elif lane == LANE_GLOBAL_CELL:
            touched_global.add(gs.cols[flat].table)
        elif lane == LANE_CHAR_STRUCT_PRESENT:
            row, sid = divmod(flat, cs.struct_count)
            touched_char_rows.setdefault(row, set()).add(cs.structs[sid].key)
        elif lane == LANE_GLOBAL_STRUCT_PRESENT:
            touched_global.add(gs.structs[flat].key)
    obj = world._journal._obj
    for idx in range(target_obj, len(obj)):
        op_tag, index, aux, _ = obj[idx]
        if op_tag in (OBJ_ADD_CHAR, OBJ_REMOVE_CHAR):
            touched_roster[str(aux)] = None
        elif op_tag == OBJ_CHAR_SPILL:
            row, slot_id = divmod(index, cs.stride)
            touched_char_rows.setdefault(row, set()).add(cs.cols[slot_id].table)
        elif op_tag == OBJ_GLOBAL_SPILL:
            touched_global.add(gs.cols[index].table)
        elif op_tag == OBJ_CHAR_FAMILY:
            row, fid = divmod(index, cs.fam_count)
            touched_char_rows.setdefault(row, set()).add(cs.fams[fid].table)
        elif op_tag == OBJ_GLOBAL_FAMILY:
            touched_global.add(gs.fams[index].table)
        elif op_tag == OBJ_CHAR_BAG:
            row, bid = divmod(index, cs.bag_count)
            touched_char_rows.setdefault(row, set()).add(
                cs.bags_meta[bid].table
            )
        elif op_tag == OBJ_GLOBAL_BAG:
            touched_global.add(gs.bags_meta[index].table)
        elif op_tag == OBJ_CHAR_EXTRA:
            touched_char_rows.setdefault(index, set()).add(str(aux))
        elif op_tag == OBJ_GLOBAL_EXTRA:
            touched_global.add(str(aux))
        elif op_tag in (OBJ_CHAR_STRUCT_EXTRA, OBJ_CHAR_STRUCT_RAW):
            row, sid = divmod(index, cs.struct_count)
            touched_char_rows.setdefault(row, set()).add(cs.structs[sid].key)
        elif op_tag in (OBJ_GLOBAL_STRUCT_EXTRA, OBJ_GLOBAL_STRUCT_RAW):
            touched_global.add(gs.structs[index].key)
    return touched_roster, touched_global, touched_char_rows


def _emit_table_diff(
    out: list[JSON],
    who: str | None,
    key: str,
    pre_has: bool,
    pre_val: JSON,
    post_has: bool,
    post_val: JSON,
) -> None:
    if pre_has == post_has and (not pre_has or same_json(pre_val, post_val)):
        return
    if post_has:
        out.append(
            {
                "op": "set",
                "who": who,
                "key": key,
                "old_present": pre_has,
                "old": pre_val,
                "new": post_val,
            }
        )
    else:
        out.append({"op": "delete", "who": who, "key": key, "old": pre_val})


def end_pick_draft(
    draft: PickDraft, rt: WorldRuntime | None = None
) -> tuple[tuple[JSON, ...], tuple[str, ...]]:
    """提取草稿期最小携带增量与打断元组，并无条件回滚 World 与恢复只读锁"""
    global _active_draft
    if not draft.active or _active_draft is not draft:
        return ((), ())
    _active_draft = None
    draft.active = False
    w = draft.world
    touched_roster, touched_global, touched_char_rows = _collect_touched(
        w, draft.target_scalar, draft.target_obj
    )
    post_active = {who: w.has_character(who) for who in touched_roster}
    post_char_full = {
        who: w.character_data(who)
        for who, active in post_active.items()
        if active
    }
    glob_derived = w._global_store.derived_tables
    post_global: dict[str, tuple[bool, JSON]] = {}
    for key in touched_global:
        if key not in glob_derived:
            present = w.has_table(None, key)
            post_global[key] = (
                (True, w.get_table(None, key)) if present else (False, None)
            )
    char_derived = w._char_store.derived_tables
    post_char: dict[tuple[str, str], tuple[bool, JSON]] = {}
    for row, keys in touched_char_rows.items():
        if 0 <= row < w._next_row:
            who = w._row_to_key[row]
            if who is not None and who not in touched_roster:
                for key in keys:
                    if key not in char_derived:
                        present = w.has_table(who, key)
                        post_char[(who, key)] = (
                            (True, w.get_table(who, key))
                            if present
                            else (False, None)
                        )
    try:
        feed_replayed = w._journal.mark_has_drained_feed(draft.mark_id)
        w._journal.rollback_to(draft.mark_id, w)
        _world_undo.restore_dirty(
            w, draft.dirty_snap, feed_replayed=feed_replayed
        )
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
            carried.append({"op": "add_character", "who": who})
            full = post_char_full[who]
            for key in sorted(full):
                _emit_table_diff(
                    carried, who, key, False, None, True, full[key]
                )
        elif not post_in and pre_in:
            carried.append({"op": "remove_character", "who": who})
        elif post_in and pre_in:
            pre_full, post_full = w.character_data(who), post_char_full[who]
            for key in sorted(set(pre_full) | set(post_full)):
                _emit_table_diff(
                    carried,
                    who,
                    key,
                    key in pre_full,
                    pre_full.get(key),
                    key in post_full,
                    post_full.get(key),
                )
    for key in sorted(post_global):
        pre_has = w.has_table(None, key)
        pre_val = w.get_table(None, key) if pre_has else None
        _emit_table_diff(
            carried, None, key, pre_has, pre_val, *post_global[key]
        )
    for who, key in sorted(post_char):
        pre_has = w.has_table(who, key)
        pre_val = w.get_table(who, key) if pre_has else None
        _emit_table_diff(
            carried, who, key, pre_has, pre_val, *post_char[(who, key)]
        )
    return (tuple(carried), tuple(draft.interrupts))


def replay_pick_draft(
    world: World,
    carried: Sequence[JSON],
    interrupts: Sequence[str],
    idle_name: str,
    interrupt_fn: Callable[[str], None],
) -> None:
    """按基线校验将选择草稿增量与打断原子重放到目标 World，失败时回滚至重放前"""
    world._require_writable()
    dirty_snap = _world_undo.snapshot_dirty(world)
    mark_id = world._journal.mark()
    try:
        for item in carried:
            entry = cast(Mapping[str, JSON], item)
            op = entry.get("op")
            if op == "add_character":
                who = str(entry["who"])
                if world.has_character(who):
                    raise RuntimeError(
                        f"{who} add_character does not follow the pick"
                    )
                act = Action(
                    who,
                    idle_name,
                    None,
                    world.clock,
                    0,
                    ActionStatus.FINISHED,
                    None,
                    True,
                )
                world.add_character(who, act)
            elif op == "remove_character":
                who = str(entry["who"])
                if not world.has_character(who):
                    raise RuntimeError(
                        f"{who} remove_character does not follow the pick"
                    )
                world.remove_character(who)
            elif op == "set":
                who_opt, key = cast(str | None, entry["who"]), str(entry["key"])
                old_present = bool(
                    entry.get("old_present", entry.get("old") is not None)
                )
                cur_has = world.has_table(who_opt, key)
                cur_val = world.get_table(who_opt, key) if cur_has else None
                if cur_has != old_present or (
                    cur_has and not same_json(cur_val, entry.get("old"))
                ):
                    raise RuntimeError(
                        f"{key} of {who_opt} does not follow the pick"
                    )
                world.set_table(who_opt, key, entry["new"])
            elif op == "delete":
                who_opt, key = cast(str | None, entry["who"]), str(entry["key"])
                cur_has = world.has_table(who_opt, key)
                cur_val = world.get_table(who_opt, key) if cur_has else None
                if not cur_has or not same_json(cur_val, entry.get("old")):
                    raise RuntimeError(
                        f"{key} of {who_opt} does not follow the pick"
                    )
                world.delete_table(who_opt, key)
            else:
                raise RuntimeError(f"unsupported pick draft entry {entry!r}")
        for who in interrupts:
            interrupt_fn(str(who))
    except BaseException:
        feed_replayed = world._journal.mark_has_drained_feed(mark_id)
        world._journal.rollback_to(mark_id, world)
        _world_undo.restore_dirty(
            world, dirty_snap, feed_replayed=feed_replayed
        )
        raise
    world._journal.commit_mark(mark_id)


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
