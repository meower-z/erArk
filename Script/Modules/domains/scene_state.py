"""
场景运行态：门锁状态与单层持久化反向房间索引
============================================
全局键 scene.closed（常量 CLOSED）存放已关门场景的门锁状态，形状为 immutables.Map[str, int]（{场景路径: 1 | 2}），默认值为 EMPTY_DATA。
全局键 scene.by_room（常量 BY_ROOM）存放地图领域自有的单层持久化反向房间索引（immutables.Map[str, tuple[int, ...]]），
仅记录在岛活跃角色（玩家 0 与 GameState.characters 中的在编干员），空房间经 core.DELETE 删键。
正向位置以 GameState.characters 与 activity.position 为规范源；反向索引由本模块 @core.on_commit 增量维护，
并经 working.register_derived 登记为不落盘派生键，读档与 Reset 对齐后确定性重建；未提交缓冲区内经只读叠加视图支持写后即读。
"""

import bisect
import os
from collections.abc import Iterable, Mapping
from typing import Any, cast

from immutables import Map

from Script.Core import constant
from Script.Kernel import core, state as kernel_state
from Script.Modules import persisted_values
from Script.Modules.domains import activity, roster
from Script.Modules.gameplay_resolution import working

CLOSED = "scene.closed"
""" 全局键：已关门场景到门锁状态的映射 """
BY_ROOM = "scene.by_room"
""" 全局键：地图领域单层持久化反向房间索引（运行态派生，不落盘） """

working.register(CLOSED, kernel_state.EMPTY_DATA)
persisted_values.register(CLOSED, persisted_values.as_map)

type _RoomMap = Mapping[str, tuple[int, ...]]
type _Overlay = tuple[
    object,
    core.GameState | None,
    tuple[int, ...],
    _RoomMap | None,
    dict[str, tuple[int, ...]],
]
_overlay: _Overlay = (None, None, (0, 0), None, {})


def _add_occupant(occ: tuple[int, ...], cid: int) -> tuple[int, ...]:
    pos = bisect.bisect_left(occ, cid)
    if pos < len(occ) and occ[pos] == cid:
        return occ
    return (*occ[:pos], cid, *occ[pos:])


def _remove_occupant(occ: tuple[int, ...], cid: int) -> tuple[int, ...]:
    pos = bisect.bisect_left(occ, cid)
    if pos >= len(occ) or occ[pos] != cid:
        return occ
    return (*occ[:pos], *occ[pos + 1 :])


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
) -> dict[str, tuple[int, ...]]:
    grouped: dict[str, list[int]] = {}
    for cid in _active_ids(game):
        room = os.sep.join(activity.position_tuple(cid, game))
        grouped.setdefault(room, []).append(cid)
    return {room: tuple(cids) for room, cids in grouped.items()}


def _build_by_room(game: core.GameState) -> core.StateData:
    batch = kernel_state.MapBatch()
    for room, cids in _build_room_dict(game).items():
        batch[room] = cids
    return batch.finish()


def _apply_room_delta(
    base_map: _RoomMap,
    transitions: Iterable[tuple[int, str | None, str | None]],
) -> dict[str, tuple[int, ...]]:
    room_occ: dict[str, tuple[int, ...]] = {}
    for cid, old_room, new_room in transitions:
        if old_room == new_room:
            if new_room is not None:
                occ = room_occ.get(new_room, base_map.get(new_room, ()))
                if cid not in occ:
                    room_occ[new_room] = _add_occupant(occ, cid)
            continue
        if old_room is not None:
            occ = room_occ.get(old_room, base_map.get(old_room, ()))
            room_occ[old_room] = _remove_occupant(occ, cid)
        if new_room is not None:
            occ = room_occ.get(new_room, base_map.get(new_room, ()))
            room_occ[new_room] = _add_occupant(occ, cid)
    return room_occ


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


def _occupants_in_state(path: str, game: core.GameState) -> tuple[int, ...]:
    by_room = core.value(game, None, BY_ROOM)
    if by_room is not None:
        return cast(_RoomMap, by_room).get(path, ())
    return tuple(
        cid
        for cid in _active_ids(game)
        if os.sep.join(activity.position_tuple(cid, game)) == path
    )


def _buffer_overlay(
    buf: object,
    base: core.GameState,
    revs: tuple[int, ...],
) -> tuple[_RoomMap | None, dict[str, tuple[int, ...]]]:
    global _overlay
    if _overlay[0] is buf and _overlay[1] is base and _overlay[2] == revs:
        return _overlay[3], _overlay[4]
    pending_pos = working.pending_values(activity.POSITION)
    pending_ros = working.pending_roster()
    base_map = cast(_RoomMap | None, core.value(base, None, BY_ROOM))
    if base_map is None:
        overrides = _build_room_dict(None)
    elif not pending_pos and not pending_ros:
        overrides = {}
    else:
        touched = {
            cid
            for who in (*pending_pos, *pending_ros)
            if isinstance(who, str)
            and (cid := _parse_active_cid(who)) is not None
        }
        overrides = _apply_room_delta(
            base_map,
            ((cid, room_of(cid, base), room_of(cid)) for cid in touched),
        )
    _overlay = (buf, base, revs, base_map, overrides)
    return base_map, overrides


def occupants(path: str, game: core.GameState | None = None) -> tuple[int, ...]:
    """
    返回指定场景的升序活跃角色 id 不可变元组（含玩家 0 与在编干员）；
    触发器读取时仅订阅该房间的细粒度子键槽
    Keyword arguments:
    path -- 场景路径字符串
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    tuple[int, ...] -- 该场景内角色 id 的升序不可变元组
    """
    if game is not None:
        return _occupants_in_state(path, game)
    buf, base, revs = working.revision(
        activity.POSITION, working.ROSTER_REVISION
    )
    if revs == (0, 0):
        return _occupants_in_state(path, base)
    base_map, overrides = _buffer_overlay(buf, base, revs)
    if path in overrides:
        return overrides[path]
    return base_map.get(path, ()) if base_map is not None else ()


def _rooms_in_state(cid: int, game: core.GameState) -> tuple[str, ...]:
    found: set[str] = set()
    fwd = room_of(cid, game)
    if fwd is not None:
        found.add(fwd)
    raw = core.value(game, None, BY_ROOM)
    if isinstance(raw, Mapping):
        for room, occ in raw.items():
            if isinstance(occ, tuple) and cid in occ:
                found.add(room)
    return tuple(sorted(found))


def rooms_with(cid: int, game: core.GameState | None = None) -> tuple[str, ...]:
    """汇总正向位置与反向索引 scene.by_room 中包含角色 cid 的全部场景路径，用于核验无残留"""
    if game is not None:
        return _rooms_in_state(cid, game)
    buf, base, revs = working.revision(
        activity.POSITION, working.ROSTER_REVISION
    )
    if revs == (0, 0):
        return _rooms_in_state(cid, base)
    found: set[str] = set()
    fwd = room_of(cid)
    if fwd is not None:
        found.add(fwd)
    base_map, overrides = _buffer_overlay(buf, base, revs)
    for room, occ in overrides.items():
        if cid in occ:
            found.add(room)
    if base_map is not None:
        for room, occ in base_map.items():
            if room not in overrides and isinstance(occ, tuple) and cid in occ:
                found.add(room)
    return tuple(sorted(found))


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
    """返回基于给定 GameState 正向位置与在编名册重建 scene.by_room 后的新状态"""
    return core.with_value(game, None, BY_ROOM, _build_by_room(game))


def rebuild_for_decode(game: core.GameState) -> core.GameState:
    """读档解码与 Reset 对齐后的派生索引重建回调，不含地图数据的最小状态原样返回"""
    if not _has_location_data(game) and BY_ROOM not in game.data:
        return game
    return rebuild_state(game)


working.register_derived(BY_ROOM, rebuild_for_decode)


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
    """提交期增量维护 scene.by_room：按本轮位置与名册差量以 O(k log M) 仅更新受影响房间"""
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
    raw = after.data.get(BY_ROOM)
    if type(raw) is not Map:
        return core.with_value(after, None, BY_ROOM, _build_by_room(after))
    current = cast(_RoomMap, raw)
    room_occ = _apply_room_delta(
        current,
        ((cid, room_of(cid, before), room_of(cid, after)) for cid in touched),
    )
    updates: dict[str, core.JSON | kernel_state._DeleteSentinel] = {}
    for room, occ in room_occ.items():
        prev_occ = current.get(room)
        if occ:
            if occ != prev_occ:
                updates[room] = occ
        elif prev_occ is not None:
            updates[room] = core.DELETE
    if not updates:
        return after
    return core.with_map_updates(after, None, BY_ROOM, updates)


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
    elif not isinstance(stored, Map):
        working.put(None, CLOSED, kernel_state.frozen_data(stored))
