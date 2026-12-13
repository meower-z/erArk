"""
内核 World 选择草稿增量提取、行动编解码与原子重放
=================================================
提供 JSON 语义等价比较、草稿期 Journal 触达扫描、Action JSON 编解码与差异构建、
以及选择草稿增量的基线校验原子重放；全模块零领域知识。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from typing import cast

from Script.Kernel import _world_undo
from Script.Kernel._contract_changes import Emit, emit
from Script.Kernel._world_store import _ScopeStore
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_CHAR_STRUCT_PRESENT,
    LANE_GLOBAL_CELL,
    LANE_GLOBAL_STRUCT_PRESENT,
    OBJ_ACTION,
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
from Script.Kernel.state import (
    JSON,
    Action,
    ActionStatus,
    MapBatch,
    StateData,
    frozen_action,
    same_map,
)
from Script.Kernel.world import World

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


def rollback_mark(
    w: World, mark_id: int, dirty_snap: _world_undo._DirtySnapshot
) -> None:
    """回滚 World 栈顶 Journal 标记并恢复对应的脏追踪水位"""
    feed_replayed = w._journal.mark_has_drained_feed(mark_id)
    w._journal.rollback_to(mark_id, w)
    _world_undo.restore_dirty(w, dirty_snap, feed_replayed=feed_replayed)


def table_slot(w: World, who: str | None, key: str) -> tuple[bool, JSON]:
    """读取 World 上单张表槽的存在标记与值"""
    if w.has_table(who, key):
        return (True, w.get_table(who, key))
    return (False, None)


def encode_action(act: Action) -> dict[str, JSON]:
    """将不可变 Action 编码为纯 JSON 字典，供选择草稿携带"""
    return {
        "who": act.who,
        "action_id": act.action_id,
        "action_data": act.action_data,
        "start": act.start,
        "duration": act.duration,
        "status": str(act.status.value),
        "interrupted_at": act.interrupted_at,
        "end_settled": act.end_settled,
    }


def decode_action(raw: object, who: str) -> Action:
    """从纯 JSON 字典解码并冻结 Action，字段缺失或非法时抛 RuntimeError"""
    if not isinstance(raw, Mapping):
        raise RuntimeError(f"invalid pick draft action {raw!r}")
    data = cast(Mapping[str, JSON], raw)
    aid, status = data.get("action_id"), data.get("status")
    if (
        ("who" in data and data["who"] != who)
        or type(aid) is not str
        or type(status) is not str
    ):
        raise RuntimeError(f"invalid pick draft action {raw!r}")
    try:
        return frozen_action(
            Action(
                who,
                aid,
                data.get("action_data"),
                cast(int, data["start"]),
                cast(int, data["duration"]),
                ActionStatus(status),
                cast(int | None, data.get("interrupted_at")),
                cast(bool, data.get("end_settled", False)),
            )
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"invalid pick draft action {raw!r}") from exc


def same_action(a: Action, b: Action) -> bool:
    """按精确类型与 JSON 语义比较两份 Action 是否完全一致"""
    return (
        a.who == b.who
        and a.action_id == b.action_id
        and a.start == b.start
        and a.duration == b.duration
        and a.status is b.status
        and a.interrupted_at == b.interrupted_at
        and a.end_settled is b.end_settled
        and same_json(a.action_data, b.action_data)
    )


def collect_touched(
    world: World, target_scalar: int, target_obj: int
) -> tuple[dict[str, None], set[str], dict[int, set[str]], set[int]]:
    """扫描草稿水位之后的 Journal 记录，提取触达的名册、全局表、角色行表与行动行"""
    touched_roster: dict[str, None] = {}
    touched_global: set[str] = set()
    touched_char_rows: dict[int, set[str]] = {}
    touched_action_rows: set[int] = set()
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
        elif op_tag == OBJ_ACTION:
            touched_action_rows.add(index)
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
    return (
        touched_roster,
        touched_global,
        touched_char_rows,
        touched_action_rows,
    )


def _diff_map(
    pre: Mapping[str, JSON], post: Mapping[str, JSON]
) -> dict[str, JSON]:
    entries: dict[str, JSON] = {}
    for k, new_v in post.items():
        if k not in pre:
            entries[k] = {"op": "add", "new": new_v}
            continue
        old_v = pre[k]
        if same_json(old_v, new_v):
            continue
        if isinstance(old_v, Mapping) and isinstance(new_v, Mapping):
            sub = _diff_map(
                cast(Mapping[str, JSON], old_v),
                cast(Mapping[str, JSON], new_v),
            )
            if sub:
                entries[k] = {"op": "patch", "entries": sub}
        else:
            entries[k] = {"op": "set", "old": old_v, "new": new_v}
    for k, old_v in pre.items():
        if k not in post:
            entries[k] = {"op": "del", "old": old_v}
    return entries


def _apply_map_patch(
    cur: Mapping[str, JSON], entries: Mapping[str, JSON], label: str
) -> StateData:
    batch = MapBatch(cur)
    for k, raw_spec in entries.items():
        if not isinstance(raw_spec, Mapping):
            raise RuntimeError(f"invalid map patch for {label}: {raw_spec!r}")
        spec = cast(Mapping[str, JSON], raw_spec)
        sub_op = spec.get("op")
        if sub_op == "add":
            if k in cur:
                raise RuntimeError(f"{label} does not follow the pick")
            batch[k] = spec["new"]
        elif sub_op == "del":
            if k not in cur or not same_json(cur[k], spec.get("old")):
                raise RuntimeError(f"{label} does not follow the pick")
            batch.pop(k)
        elif sub_op == "set":
            if k not in cur or not same_json(cur[k], spec.get("old")):
                raise RuntimeError(f"{label} does not follow the pick")
            batch[k] = spec["new"]
        elif sub_op == "patch":
            sub_entries = spec.get("entries")
            if (
                k not in cur
                or not isinstance(cur[k], Mapping)
                or not isinstance(sub_entries, Mapping)
            ):
                raise RuntimeError(f"{label} does not follow the pick")
            batch[k] = _apply_map_patch(
                cast(Mapping[str, JSON], cur[k]),
                cast(Mapping[str, JSON], sub_entries),
                label,
            )
        else:
            raise RuntimeError(f"invalid map patch op {sub_op!r} for {label}")
    return batch.finish()


def emit_table_diff(
    out: list[JSON],
    who: str | None,
    key: str,
    pre_has: bool,
    pre_val: JSON,
    post_has: bool,
    post_val: JSON,
) -> None:
    """当表槽前后存在净差异时追加 patch_map、set 或 delete 携带条目"""
    if pre_has == post_has and (not pre_has or same_json(pre_val, post_val)):
        return
    if (
        pre_has
        and post_has
        and isinstance(pre_val, Mapping)
        and isinstance(post_val, Mapping)
    ):
        entries = _diff_map(
            cast(Mapping[str, JSON], pre_val),
            cast(Mapping[str, JSON], post_val),
        )
        if entries:
            out.append(
                {
                    "op": "patch_map",
                    "who": who,
                    "key": key,
                    "entries": entries,
                }
            )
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


def emit_action_diff(
    out: list[JSON], who: str, pre_act: Action, post_act: Action
) -> None:
    """当角色行动前后存在净差异时追加 set_action 携带条目"""
    if not same_action(pre_act, post_act):
        out.append(
            {
                "op": "set_action",
                "who": who,
                "old": encode_action(pre_act),
                "new": encode_action(post_act),
            }
        )


def replay(
    world: World,
    carried: Sequence[JSON],
    interrupts: Sequence[str],
    idle_name: str,
    interrupt_fn: Callable[[str], None],
) -> list[Emit]:
    """按基线校验将选择草稿增量与打断原子重放到目标 World，失败时回滚至重放前"""
    world._require_writable()
    emits: list[Emit] = []
    dirty_snap = _world_undo.snapshot_dirty(world)
    mark_id = world._journal.mark()
    try:
        for entry in carried:
            if not isinstance(entry, Mapping):
                raise RuntimeError(f"invalid pick draft entry {entry!r}")
            op = entry.get("op")
            if op == "emit":
                owner, topic = entry.get("owner"), entry.get("topic")
                if type(owner) is not str or type(topic) is not str:
                    raise RuntimeError(f"invalid pick draft emit {entry!r}")
                emits.append(emit(topic, entry["payload"], owner=owner))
            elif op == "add_character":
                who = str(entry["who"])
                if world.has_character(who):
                    raise RuntimeError(
                        f"{who} add_character does not follow the pick"
                    )
                raw_act = entry.get("action")
                act = (
                    Action(
                        who,
                        idle_name,
                        None,
                        world.clock,
                        0,
                        ActionStatus.FINISHED,
                        None,
                        True,
                    )
                    if raw_act is None
                    else decode_action(raw_act, who)
                )
                world.add_character(who, act)
            elif op == "remove_character":
                who = str(entry["who"])
                if not world.has_character(who):
                    raise RuntimeError(
                        f"{who} remove_character does not follow the pick"
                    )
                world.remove_character(who)
            elif op == "set_action":
                who = str(entry["who"])
                if not world.has_character(who):
                    raise RuntimeError(
                        f"{who} set_action does not follow the pick"
                    )
                old_act = decode_action(entry.get("old"), who)
                new_act = decode_action(entry.get("new"), who)
                if not same_action(world.action(who), old_act):
                    raise RuntimeError(
                        f"action of {who} does not follow the pick"
                    )
                world.set_action(who, new_act)
            elif op == "patch_map":
                who_opt, key = cast(str | None, entry["who"]), str(entry["key"])
                cur_has, cur_val = table_slot(world, who_opt, key)
                raw_entries = entry.get("entries")
                if (
                    not cur_has
                    or not isinstance(cur_val, Mapping)
                    or not isinstance(raw_entries, Mapping)
                ):
                    raise RuntimeError(
                        f"{key} of {who_opt} does not follow the pick"
                    )
                patched = _apply_map_patch(
                    cast(Mapping[str, JSON], cur_val),
                    cast(Mapping[str, JSON], raw_entries),
                    f"{key} of {who_opt}",
                )
                world.set_table(who_opt, key, patched)
            elif op == "set":
                who_opt, key = cast(str | None, entry["who"]), str(entry["key"])
                old_present = bool(
                    entry.get("old_present", entry.get("old") is not None)
                )
                cur_has, cur_val = table_slot(world, who_opt, key)
                if cur_has != old_present or (
                    cur_has and not same_json(cur_val, entry.get("old"))
                ):
                    raise RuntimeError(
                        f"{key} of {who_opt} does not follow the pick"
                    )
                world.set_table(who_opt, key, entry["new"])
            elif op == "delete":
                who_opt, key = cast(str | None, entry["who"]), str(entry["key"])
                cur_has, cur_val = table_slot(world, who_opt, key)
                if not cur_has or not same_json(cur_val, entry.get("old")):
                    raise RuntimeError(
                        f"{key} of {who_opt} does not follow the pick"
                    )
                world.delete_table(who_opt, key)
            else:
                raise RuntimeError(f"unsupported pick draft entry {entry!r}")
        for who in interrupts:
            interrupt_fn(str(who))
    except BaseException as exc:
        rollback_mark(world, mark_id, dirty_snap)
        if isinstance(exc, (KeyError, TypeError, ValueError)):
            raise RuntimeError("invalid pick draft entry") from exc
        raise
    world._journal.commit_mark(mark_id)
    return emits
