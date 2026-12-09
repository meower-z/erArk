"""
场景运行态：门锁状态与 GameState.index 反向房间索引
===================================================
全局键 scene.closed 存放已关门场景的门锁状态（immutables.Map[str, int]）。
索引键 scene.by_room 存放在 GameState.index 中（Map[str, Map[str, int]]，不落盘），
由 @core.on_commit 以 O(log K) 增量维护，读档与 Reset 对齐后确定性重建。
提供零拷贝无序视图（occupants_view / room_occupants）与惰性缓存的升序元组（occupants / room_occupants_sorted）。
"""

import os
from collections.abc import Collection, Mapping
from typing import Any, cast

from Script.Core import constant
from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import activity, roster
from Script.Modules.domains.room_set import (
    EMPTY_OCCUPANTS as EMPTY_OCCUPANTS,
    EMPTY_ROOM_SET as _EMPTY_ROOM_SET,
    RoomMap as _RoomMap,
    RoomOccupants as RoomOccupants,
    RoomSet as _RoomSet,
    apply_room_delta as _apply_room_delta,
    sorted_room_set as _sorted_room_set,
)
from Script.Modules.gameplay_resolution import derived_registry
from plugins import working_buffer as working

CLOSED = "scene.closed"
""" 全局键：已关门场景到门锁状态的映射 """
BY_ROOM = "scene.by_room"
""" 派生索引键：存放在 GameState.index 中的持久化反向房间成员集合索引（运行态派生，不落盘） """

working.register(CLOSED, kernel_state.EMPTY_DATA)


def _parse_active_cid(who: str) -> int | None:
    if who == "0":
        return 0
    if who and who[0] != "0" and who.isascii() and who.isdigit():
        return int(who)
    return None


def _active_ids(game: core.GameState | None = None) -> tuple[int, ...]:
    return (0, *roster.active_sorted(game))


def _active_position(
    cid: int, game: core.GameState | None
) -> tuple[str, ...] | None:
    if cid < 0:
        return None
    if cid != 0 and not roster.has(cid, game):
        return None
    return activity.position_tuple(cid, game)


def _offstage_pos_raw(game: core.GameState, who: str) -> core.JSON:
    offstage = game.data.get(working.OFFSTAGE)
    if not isinstance(offstage, Mapping):
        return None
    entry = offstage.get(who)
    return entry.get(activity.POSITION) if isinstance(entry, Mapping) else None


def _build_room_dict(
    game: core.GameState | None,
) -> dict[str, _RoomSet]:
    grouped: dict[str, kernel_state.MapBatch] = {}
    for cid in _active_ids(game):
        room = os.sep.join(activity.position_tuple(cid, game))
        batch = grouped.get(room)
        if batch is None:
            batch = kernel_state.MapBatch()
            grouped[room] = batch
        batch[str(cid)] = cid
    return {
        room: cast(_RoomSet, batch.finish()) for room, batch in grouped.items()
    }


def _build_by_room(game: core.GameState) -> core.StateData:
    batch = kernel_state.MapBatch()
    for room, occ in _build_room_dict(game).items():
        batch[room] = cast(core.JSON, occ)
    return batch.finish()


def _closed(game: core.GameState | None) -> Mapping[str, int]:
    return cast(Mapping[str, int], working.get(None, CLOSED, game))


def closed(game: core.GameState | None = None) -> Mapping[str, int]:
    """返回已关门场景到门锁状态的只读持久化映射（game 缺省读当前缓冲区）"""
    return _closed(game)


def close_flag(path: str, game: core.GameState | None = None) -> int:
    """读取指定场景的门锁状态，未在表内时返回 0（game 缺省读当前缓冲区）"""
    return _closed(game).get(path, 0)


def set_close_flag(path: str, value: int) -> None:
    """
    将指定场景的门锁状态写入当前缓冲区；value 为 0 时移除条目，与当前值相同时不写入
    Keyword arguments:
    path -- 场景路径字符串
    value -- 新的门锁状态（0 表示未关门，1 表示正常关门，2 表示小隔间关门）
    """
    stored = _closed(None)
    if stored.get(path, 0) == value:
        return
    base = cast(Mapping[str, core.JSON], stored)
    updated = (
        kernel_state.map_set(base, path, value)
        if value
        else kernel_state.map_delete(base, path)
    )
    working.put(None, CLOSED, updated)


def room_of(cid: int, game: core.GameState | None = None) -> str | None:
    """常数复杂度查询活跃角色所在场景路径，不在活跃集合中时返回 None"""
    pos = _active_position(cid, game)
    return None if pos is None else os.sep.join(pos)


def in_room(cid: int, path: str, game: core.GameState | None = None) -> bool:
    """判断活跃角色是否位于指定场景"""
    return room_of(cid, game) == path


def same_room(
    cid_a: int, cid_b: int, game: core.GameState | None = None
) -> bool:
    """常数复杂度直接比较两名活跃角色的规范位置，仅订阅角色存在性与 activity.position"""
    pos_a = _active_position(cid_a, game)
    if pos_a is None:
        return False
    if cid_a == cid_b:
        return True
    pos_b = _active_position(cid_b, game)
    return pos_b is not None and pos_a == pos_b


def _room_set_in_state(path: str, game: core.GameState) -> _RoomSet:
    by_room = core.index_value(game, BY_ROOM)
    if by_room is not None:
        return cast(_RoomMap, by_room).get(path, _EMPTY_ROOM_SET)
    batch = kernel_state.MapBatch()
    for cid in _active_ids(game):
        if os.sep.join(activity.position_tuple(cid, game)) == path:
            batch[str(cid)] = cid
    return cast(_RoomSet, batch.finish())


_room_overlay_cache: (
    tuple[object, core.GameState, tuple[int, int], dict[str, _RoomSet]] | None
) = None
""" 单缓冲区内按 (buffer, base_state, (pos_rev, roster_rev)) 缓存的房间增量覆盖表 """


def _room_set(path: str, game: core.GameState | None = None) -> _RoomSet:
    global _room_overlay_cache
    if game is not None:
        return _room_set_in_state(path, game)
    buf, base, revs = working.revision(
        activity.POSITION, working.ROSTER_REVISION, working.OFFSTAGE
    )
    if type(base) is not core.GameState:
        return _room_set_in_state(path, working.snapshot())
    if not any(revs):
        return _room_set_in_state(path, base)
    snap_cache = getattr(buf, "_snap", None)
    if (
        snap_cache is not None
        and snap_cache.state is not None
        and snap_cache.base is base
        and not snap_cache.dirty_keys
        and not snap_cache.dirty_roster
        and len(getattr(buf, "forgotten", ())) == snap_cache.forgotten_len
    ):
        return _room_set_in_state(path, snap_cache.state)
    if revs[2]:
        return _room_set_in_state(path, working.snapshot())
    by_room = core.index_value(base, BY_ROOM)
    if by_room is None:
        return _room_set_in_state(path, working.snapshot())
    room_map = cast(_RoomMap, by_room)
    rev_key = (revs[0], revs[1])
    cached = _room_overlay_cache
    if (
        cached is not None
        and cached[0] is buf
        and cached[1] is base
        and cached[2] == rev_key
    ):
        overlay = cached[3]
    else:
        pending_pos = (
            working.pending_values(activity.POSITION) if revs[0] else ()
        )
        pending_roster = working.pending_roster() if revs[1] else ()
        touched: set[int] = set()
        for who in pending_pos:
            if who is not None and (cid := _parse_active_cid(who)) is not None:
                touched.add(cid)
        for who in pending_roster:
            if (cid := _parse_active_cid(who)) is not None:
                touched.add(cid)
        overlay = (
            _apply_room_delta(
                room_map,
                (
                    (cid, room_of(cid, base), room_of(cid, None))
                    for cid in touched
                ),
            )
            if touched
            else {}
        )
        _room_overlay_cache = (buf, base, rev_key, overlay)
    if overlay and path in overlay:
        return overlay[path]
    return room_map.get(path, _EMPTY_ROOM_SET)


def occupants_view(
    path: str, game: core.GameState | None = None
) -> Collection[int]:
    """
    返回指定场景的零拷贝无序活跃角色集合视图（含玩家 0 与在编干员）；
    不排序、不分配列表，触发器读取时仅订阅该房间的细粒度索引子键槽
    Keyword arguments:
    path -- 场景路径字符串
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    Collection[int] -- 该场景内活跃角色 id 的无序只读集合视图
    """
    room_set = _room_set(path, game)
    return EMPTY_OCCUPANTS if not room_set else RoomOccupants(room_set)


def occupants(path: str, game: core.GameState | None = None) -> tuple[int, ...]:
    """
    返回指定场景的升序活跃角色 id 不可变元组（含玩家 0 与在编干员），
    对未变动的持久化房间集合惰性缓存排序结果；触发器读取时仅订阅该房间的细粒度索引子键槽
    Keyword arguments:
    path -- 场景路径字符串
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    tuple[int, ...] -- 该场景内角色 id 的升序不可变元组
    """
    return _sorted_room_set(_room_set(path, game))


def room_occupants(
    cid: int, game: core.GameState | None = None
) -> Collection[int]:
    """
    零拷贝读取角色 cid 当前所在场景的无序活跃角色集合视图（不排序、不复制列表）
    Keyword arguments:
    cid -- 角色 id
    game -- 给出时只读这个 GameState，省略时读当前缓冲区
    Return arguments:
    Collection[int] -- 同场景内活跃角色 id 的无序只读集合视图
    """
    return occupants_view(os.sep.join(activity.position_tuple(cid, game)), game)


def room_occupants_sorted(
    cid: int, game: core.GameState | None = None
) -> tuple[int, ...]:
    """
    读取角色 cid 当前所在场景的升序活跃角色 id 不可变元组（供依赖确定性顺序的调用方使用）
    Keyword arguments:
    cid -- 角色 id
    game -- 给出时只读这个 GameState，省略时读当前缓冲区
    Return arguments:
    tuple[int, ...] -- 同场景内活跃角色 id 的升序不可变元组
    """
    return occupants(os.sep.join(activity.position_tuple(cid, game)), game)


def _rooms_in_state(cid: int, game: core.GameState) -> tuple[str, ...]:
    found: set[str] = set()
    fwd = room_of(cid, game)
    if fwd is not None:
        found.add(fwd)
    cid_key = str(cid)
    raw = core.index_value(game, BY_ROOM)
    if isinstance(raw, Mapping):
        for room, occ in raw.items():
            if isinstance(occ, Mapping) and cid_key in occ:
                found.add(room)
    return tuple(sorted(found))


def rooms_with(cid: int, game: core.GameState | None = None) -> tuple[str, ...]:
    """汇总正向位置与反向索引 scene.by_room 中包含角色 cid 的全部场景路径，用于核验无残留"""
    return _rooms_in_state(cid, working.snapshot() if game is None else game)


def _has_location_data(game: core.GameState) -> bool:
    if game.data.get(CLOSED):
        return True
    if any(activity.POSITION in c.data for c in game.characters.values()):
        return True
    offstage = game.data.get(working.OFFSTAGE)
    if isinstance(offstage, Mapping):
        return any(
            isinstance(entry, Mapping) and activity.POSITION in entry
            for entry in offstage.values()
        )
    return False


def rebuild_state(game: core.GameState) -> core.GameState:
    """返回基于给定 GameState 正向位置与在编名册重建 GameState.index[BY_ROOM] 后的新状态"""
    return core.with_index(game, BY_ROOM, _build_by_room(game))


def rebuild_for_decode(game: core.GameState) -> core.GameState:
    """读档解码与 Reset 对齐后的派生索引重建回调，不含地图数据的最小状态原样返回"""
    if not _has_location_data(game) and BY_ROOM not in game.index:
        return game
    return rebuild_state(game)


derived_registry.register_derived(BY_ROOM, rebuild_for_decode)


@core.on_commit(
    char_keys=(activity.POSITION,),
    global_keys=(working.OFFSTAGE,),
    roster=True,
)
def _maintain_by_room(
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    """提交期增量维护 GameState.index[BY_ROOM]：按本轮位置与名册差量以 O(k log K) 仅更新受影响房间"""
    touched = {
        cid
        for who in (
            *delta.char_keys.get(activity.POSITION, ()),
            *delta.roster_touched,
        )
        if (cid := _parse_active_cid(who)) is not None
    }
    if (
        working.OFFSTAGE in delta.global_keys
        and "0" not in after.characters
        and _offstage_pos_raw(before, "0") != _offstage_pos_raw(after, "0")
    ):
        touched.add(0)
    if not touched:
        return after
    raw = after.index.get(BY_ROOM)
    if not kernel_state.is_persistent_map(raw):
        return core.with_index(after, BY_ROOM, _build_by_room(after))
    current = cast(_RoomMap, raw)
    room_occ = _apply_room_delta(
        current,
        ((cid, room_of(cid, before), room_of(cid, after)) for cid in touched),
    )
    updates: dict[str, core.JSON | kernel_state._DeleteSentinel] = {}
    for room, occ in room_occ.items():
        prev_occ = current.get(room)
        if occ:
            if not kernel_state.same_map(occ, prev_occ):
                updates[room] = cast(core.JSON, occ)
        elif prev_occ is not None:
            updates[room] = core.DELETE
    if not updates:
        return after
    return core.with_index_updates(after, BY_ROOM, updates)


def adopt_old_save(loaded_dict: dict[str, Any]) -> None:
    """
    读档时导入旧存档门锁并清理 scene.closed，规范化异系统路径分隔符并剔除无效场景；
    反向房间索引由 Reset 流程在 reconcile_roster_data 之后经 rebuild_derived 统一重建
    Keyword arguments:
    loaded_dict -- 读档阶段加载的缓存字段字典
    """
    saved = loaded_dict.pop("scene_data", None)
    if isinstance(saved, dict):
        for path, scene in saved.items():
            flag = getattr(scene, "close_flag", 0)
            if flag and path in constant.scene_data:
                set_close_flag(path, flag)
    foreign = "\\" if os.sep == "/" else "/"
    stored = _closed(None)
    batch: kernel_state.MapBatch | None = None
    for path, flag in stored.items():
        local = path.replace(foreign, os.sep)
        if local not in constant.scene_data:
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], stored)
                )
            batch.pop(path, None)
        elif local != path:
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], stored)
                )
            batch.pop(path, None)
            if local not in stored:
                batch[local] = flag
    if batch is not None:
        working.put(None, CLOSED, batch.finish())
