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
from Script.Kernel import core, journal, schema, state as kernel_state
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
""" 派生索引键：存放在 GameState.index 与 World 派生索引中的持久化反向房间成员集合索引（运行态派生，不落盘） """
CHAR_ROOM = "scene.char_room"
""" 派生索引键：角色 id 到已入库房间路径的映射，供 on_world_commit 在 O(dirty) 内定位旧房间 """

working.register(CLOSED, kernel_state.EMPTY_DATA)
schema.declare_family(CLOSED, "global", schema.Int(0), sparse=True)


def _parse_active_cid(who: str) -> int | None:
    if who == "0":
        return 0
    if who and who[0] != "0" and who.isascii() and who.isdigit():
        return int(who)
    return None


def _active_ids(game: core.GameState | None = None) -> tuple[int, ...]:
    return (0, *roster.active_sorted(game))


def _active_position(
    cid: int, game: working.StateView | None
) -> tuple[str, ...] | None:
    if cid < 0:
        return None
    if cid != 0 and not roster.has(cid, game):
        return None
    return activity.position_tuple(cid, game)


def _build_room_indices(
    game: core.GameState,
) -> tuple[core.StateData, core.StateData]:
    grouped: dict[str, kernel_state.MapBatch] = {}
    char_rooms = kernel_state.MapBatch()
    for cid in _active_ids(game):
        room = os.sep.join(activity.position_tuple(cid, game))
        key = str(cid)
        char_rooms[key] = room
        batch = grouped.get(room)
        if batch is None:
            batch = kernel_state.MapBatch()
            grouped[room] = batch
        batch[key] = cid
    by_room = kernel_state.MapBatch()
    for room, batch in grouped.items():
        by_room[room] = cast(core.JSON, batch.finish())
    return by_room.finish(), char_rooms.finish()


def _room_of_world(
    world: core.World | core.ReadOnlyWorldView, cid: int
) -> str | None:
    if cid < 0:
        return None
    who = str(cid)
    if world.has_character(who):
        raw = world.get_table(who, activity.POSITION)
    elif cid == 0:
        offstage = world.get_table(None, working.OFFSTAGE)
        entry = offstage.get("0") if isinstance(offstage, Mapping) else None
        raw = (
            entry.get(activity.POSITION) if isinstance(entry, Mapping) else None
        )
    else:
        return None
    pos = cast(tuple[str, ...], raw) if isinstance(raw, tuple) else ("0", "0")
    return os.sep.join(pos)


def _build_room_indices_world(
    world: core.World | core.ReadOnlyWorldView,
) -> tuple[core.StateData, core.StateData]:
    grouped: dict[str, kernel_state.MapBatch] = {}
    char_rooms = kernel_state.MapBatch()
    cids = (
        0,
        *sorted(
            cid
            for who in world.character_keys()
            if (cid := _parse_active_cid(who)) is not None and cid != 0
        ),
    )
    for cid in cids:
        room = _room_of_world(world, cid)
        if room is None:
            continue
        key = str(cid)
        char_rooms[key] = room
        batch = grouped.get(room)
        if batch is None:
            batch = kernel_state.MapBatch()
            grouped[room] = batch
        batch[key] = cid
    by_room = kernel_state.MapBatch()
    for room, batch in grouped.items():
        by_room[room] = cast(core.JSON, batch.finish())
    return by_room.finish(), char_rooms.finish()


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


def room_of(cid: int, game: working.StateView | None = None) -> str | None:
    """常数复杂度查询活跃角色所在场景路径，不在活跃集合中时返回 None"""
    pos = _active_position(cid, game)
    return None if pos is None else os.sep.join(pos)


def in_room(cid: int, path: str, game: working.StateView | None = None) -> bool:
    """判断活跃角色是否位于指定场景"""
    return room_of(cid, game) == path


def same_room(
    cid_a: int, cid_b: int, game: working.StateView | None = None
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


def _room_set(path: str, game: core.GameState | None = None) -> _RoomSet:
    if game is None and working.is_live_path():
        core.sync_world_derived()
        view = core.read_only_world()
        by_room = view.get_index(BY_ROOM)
        if by_room is not None:
            return cast(_RoomMap, by_room).get(path, _EMPTY_ROOM_SET)
        batch = kernel_state.MapBatch()
        for cid in _active_ids(None):
            if _room_of_world(view, cid) == path:
                batch[str(cid)] = cid
        return cast(_RoomSet, batch.finish())
    return _room_set_in_state(
        path, working.snapshot() if game is None else game
    )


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
    if game is None and working.is_live_path():
        core.sync_world_derived()
        view = core.read_only_world()
        found: set[str] = set()
        fwd = _room_of_world(view, cid)
        if fwd is not None:
            found.add(fwd)
        cid_key = str(cid)
        raw = view.get_index(BY_ROOM)
        if isinstance(raw, Mapping):
            for room, occ in raw.items():
                if isinstance(occ, Mapping) and cid_key in occ:
                    found.add(room)
        return tuple(sorted(found))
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
    """返回基于给定 GameState 正向位置与在编名册重建 GameState.index 房间索引后的新状态"""
    by_room, char_room = _build_room_indices(game)
    with_rooms = core.with_index(game, BY_ROOM, by_room)
    return core.with_index(with_rooms, CHAR_ROOM, char_room)


def rebuild_for_decode(game: core.GameState) -> core.GameState:
    """读档解码与 Reset 对齐后的派生索引重建回调，不含地图数据的最小状态原样返回"""
    if not _has_location_data(game) and BY_ROOM not in game.index:
        return game
    return rebuild_state(game)


derived_registry.register_derived(BY_ROOM, rebuild_for_decode)


@core.on_world_commit(
    tables=(activity.POSITION, working.OFFSTAGE),
    roster=True,
)
def _maintain_by_room(
    world: core.World,
    feed: tuple[tuple[int, int, int], ...],
    roster_touched: frozenset[str],
    _cause: core.CommitCause,
) -> None:
    """提交期增量维护 World 派生索引 BY_ROOM：按本轮位置与名册变更流以 O(dirty) 更新受影响房间"""
    pos_slot = world.layout.character.column_index.get(
        (activity.POSITION, None), -1
    )
    offstage_bag = world.layout.global_.bag_index.get(working.OFFSTAGE)
    offstage_slot = (
        len(world.layout.global_.columns)
        + len(world.layout.global_.families)
        + offstage_bag
        if offstage_bag is not None
        else -1
    )
    touched: set[int] = set()
    offstage_touched = False
    for scope_code, row_id, slot_id in feed:
        if scope_code == journal.SCOPE_CHARACTER and slot_id == pos_slot:
            try:
                who = world.key_of(row_id)
            except (IndexError, KeyError):
                continue
            if (cid := _parse_active_cid(who)) is not None:
                touched.add(cid)
        elif scope_code == journal.SCOPE_GLOBAL and slot_id in (
            offstage_slot,
            -1,
        ):
            offstage_touched = True
    for who in roster_touched:
        if (cid := _parse_active_cid(who)) is not None:
            touched.add(cid)
    if offstage_touched and not world.has_character("0"):
        touched.add(0)
    if not touched:
        return
    raw_by_room = world.get_index(BY_ROOM)
    raw_char_room = world.get_index(CHAR_ROOM)
    if not kernel_state.is_persistent_map(
        raw_by_room
    ) or not kernel_state.is_persistent_map(raw_char_room):
        by_room, char_room = _build_room_indices_world(world)
        world.set_index(BY_ROOM, by_room)
        world.set_index(CHAR_ROOM, char_room)
        return
    current = cast(_RoomMap, raw_by_room)
    char_map = cast(Mapping[str, str], raw_char_room)
    deltas: list[tuple[int, str | None, str | None]] = []
    for cid in touched:
        old_room = char_map.get(str(cid))
        new_room = _room_of_world(world, cid)
        if old_room != new_room:
            deltas.append((cid, old_room, new_room))
    if not deltas:
        return
    room_occ = _apply_room_delta(current, deltas)
    room_updates: dict[str, core.JSON | kernel_state._DeleteSentinel] = {}
    for room, occ in room_occ.items():
        prev_occ = current.get(room)
        if occ:
            if not kernel_state.same_map(occ, prev_occ):
                room_updates[room] = cast(core.JSON, occ)
        elif prev_occ is not None:
            room_updates[room] = core.DELETE
    char_updates: dict[str, core.JSON | kernel_state._DeleteSentinel] = {
        str(cid): (new_room if new_room is not None else core.DELETE)
        for cid, _, new_room in deltas
    }
    if room_updates:
        world.update_index_map(BY_ROOM, room_updates)
    world.update_index_map(CHAR_ROOM, char_updates)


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
