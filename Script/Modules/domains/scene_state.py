"""
场景运行态：门锁状态与持久化双向房间索引
========================================
全局键 scene.closed（常量 CLOSED）存放已关门场景的门锁状态，形状为 {场景路径: 1 | 2}，默认值为 {}。
全局键 scene.index（常量 INDEX）存放地图领域自有的持久化双向房间索引（角色 -> 房间 与 房间 -> 升序在场角色元组），
仅记录在岛活跃角色（玩家 0 与 roster.active），不含清醒人数等无关状态，由本模块规则 apply 原子维护。
存档时跳过 scene.index（只保存各角色正向位置 activity.position），读档时确定性重建反向索引。
读函数传入 game 时只读该 GameState，未传入时读当前缓冲区（含尚未套用的写入）。
"""

import os
from collections.abc import Iterable, Mapping
from typing import Any, cast

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.domains import activity, roster, scene_index
from Script.Modules.gameplay_resolution import working

CLOSED = "scene.closed"
""" 全局键：已关门场景到门锁状态的映射 """
INDEX = "scene.index"
""" 全局键：地图领域持久化双向房间索引（运行态派生，不落盘） """


def _fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    双向房间索引的规则折叠函数：按操作原子同步正向与反向映射
    Keyword arguments:
    old -- 原索引节点，首次初始化前为 None
    op -- 操作名（move、join、leave、leave_many、clear_npcs、reset）
    operand -- 操作数
    Return arguments:
    core.JSON -- 更新后的不可变索引节点
    """
    current = (
        scene_index.EMPTY if old is None else cast(scene_index.IndexMap, old)
    )
    if op == "move":
        cid, room = cast(tuple[int, str], operand)
        return scene_index.move_char(current, cid, room)
    if op == "join":
        cid, room = cast(tuple[int, str], operand)
        return scene_index.set_char(current, cid, room)
    if op == "leave":
        return scene_index.remove_char(current, cast(int, operand))
    if op == "leave_many":
        updated = current
        for cid in cast(tuple[int, ...], operand):
            updated = scene_index.remove_char(updated, cid)
        return updated
    if op == "clear_npcs":
        return scene_index.clear_npcs(current)
    if op == "reset":
        pairs = cast(tuple[tuple[int, str], ...], operand)
        return scene_index.build(pairs)
    raise ValueError(f"{INDEX} has no op {op}")


working.register(CLOSED, {})
working.register(INDEX, None, _fold)


@core.rule(INDEX)
def apply(game: core.GameState, change: core.Change) -> core.GameState:
    """
    scene.index 的所有者规则：把 Change 携带的操作序列折叠到双向房间索引
    Keyword arguments:
    game -- 原状态
    change -- working.flush 产出的 Change，operand 为操作序列
    Return arguments:
    core.GameState -- 更新后的状态
    """
    old = core.value(game, change.who, INDEX)
    ops = cast(tuple[core.JSON, ...], change.operand)
    return core.with_value(
        game, change.who, INDEX, working.fold_all(INDEX, old, ops)
    )


def _closed(game: core.GameState | None) -> Mapping[str, int]:
    return cast(Mapping[str, int], working.get(None, CLOSED, game))


def _stored_index(
    game: core.GameState | None,
) -> Mapping[str, core.JSON] | None:
    raw = working.get(None, INDEX, game)
    if raw is None:
        return None
    return cast(Mapping[str, core.JSON], raw)


def _active_pairs(
    game: core.GameState | None = None,
) -> tuple[tuple[int, str], ...]:
    active_ids = (0, *roster.active_sorted(game))
    return tuple(
        (cid, os.sep.join(activity.position_tuple(cid, game)))
        for cid in active_ids
    )


def _index_for_read(game: core.GameState | None) -> Mapping[str, core.JSON]:
    stored = _stored_index(game)
    if stored is not None:
        return stored
    return scene_index.build(_active_pairs(game))


def closed(game: core.GameState | None = None) -> dict[str, int]:
    """
    返回已关门场景到门锁状态的映射副本
    Keyword arguments:
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    dict[str, int] -- 场景路径到非 0 门锁状态的新字典
    """
    return dict(_closed(game))


def close_flag(path: str, game: core.GameState | None = None) -> int:
    """
    读取指定场景的门锁状态，未在表内时返回 0
    Keyword arguments:
    path -- 场景路径字符串
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    int -- 门锁状态（0 表示未关门，1 表示正常关门，2 表示小隔间关门）
    """
    return _closed(game).get(path, 0)


def set_close_flag(path: str, value: int) -> None:
    """
    将指定场景的门锁状态写入当前缓冲区。value 为 0 时移除该场景条目，与当前值相同时不写入。须在一步结算、玩家选择草稿或
    working 缓冲区内调用
    Keyword arguments:
    path -- 场景路径字符串
    value -- 新的门锁状态（0 表示未关门）
    """
    stored = _closed(None)
    if stored.get(path, 0) == value:
        return
    table = {k: v for k, v in stored.items() if k != path}
    if value:
        table[path] = value
    working.put(None, CLOSED, table)


def room_of(cid: int, game: core.GameState | None = None) -> str | None:
    """
    查询活跃角色当前所在场景路径，角色不在在编活跃集合中时返回 None
    Keyword arguments:
    cid -- 角色 id
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    str | None -- 场景路径字符串，不在岛上活跃集合内时返回 None
    """
    stored = _stored_index(game)
    if stored is not None:
        return scene_index.room_of(stored, cid)
    if cid != 0 and not roster.has(cid, game):
        return None
    return os.sep.join(activity.position_tuple(cid, game))


def in_room(cid: int, path: str, game: core.GameState | None = None) -> bool:
    """
    判断活跃角色是否位于指定场景
    Keyword arguments:
    cid -- 角色 id
    path -- 场景路径字符串
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    bool -- 角色在岛且位于 path 时返回 True
    """
    return room_of(cid, game) == path


def same_room(
    cid_a: int, cid_b: int, game: core.GameState | None = None
) -> bool:
    """
    常数复杂度判断两名活跃角色是否位于同一场景，任一角色不在岛上活跃集合内时返回 False
    Keyword arguments:
    cid_a -- 角色 A 的 id
    cid_b -- 角色 B 的 id
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    bool -- 两名角色均在岛且位于同一场景时返回 True
    """
    stored = _stored_index(game)
    if stored is not None:
        room_a = scene_index.room_of(stored, cid_a)
        if room_a is None:
            return False
        return cid_a == cid_b or room_a == scene_index.room_of(stored, cid_b)
    room_a = room_of(cid_a, game)
    if room_a is None:
        return False
    return cid_a == cid_b or room_a == room_of(cid_b, game)


def occupants(path: str, game: core.GameState | None = None) -> tuple[int, ...]:
    """
    返回当前位于指定场景的升序活跃角色 id 不可变元组（含玩家 0 与在编干员）
    Keyword arguments:
    path -- 场景路径字符串
    game -- 给出时只读这个 GameState，省略时读当前缓冲区（含尚未套用的写入）
    Return arguments:
    tuple[int, ...] -- 该场景内角色 id 的升序不可变元组
    """
    return scene_index.occupants(_index_for_read(game), path)


def rebuild() -> None:
    """按当前缓冲区的在编名册与角色位置确定性重建持久化双向房间索引"""
    working.change(None, INDEX, "reset", _active_pairs(None))


def _has_location_data(game: core.GameState) -> bool:
    if game.data.get(roster.ACTIVE) or game.data.get(CLOSED):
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
    """
    返回基于给定 GameState 正向位置与在编名册重建双向房间索引后的新状态
    Keyword arguments:
    game -- 原状态
    Return arguments:
    core.GameState -- 带有重建后 scene.index 的状态
    """
    rebuilt = scene_index.build(_active_pairs(game))
    return core.with_value(game, None, INDEX, rebuilt)


def rebuild_for_decode(game: core.GameState) -> core.GameState:
    """
    读档解码后的派生索引重建回调：仅在状态包含位置、在编名册或门锁数据时重建 scene.index，
    不含地图数据的最小合成状态原样返回
    Keyword arguments:
    game -- 解码后的基础 GameState
    Return arguments:
    core.GameState -- 按需附带重建后 scene.index 的状态
    """
    if not _has_location_data(game):
        return game
    return rebuild_state(game)


def sync_position(cid: int, pos: tuple[str, ...]) -> None:
    """
    角色位置写入后原子同步双向房间索引；离场角色不入表且不触发写入
    Keyword arguments:
    cid -- 角色 id
    pos -- 新位置坐标元组
    """
    stored = _stored_index(None)
    if stored is None:
        rebuild()
        return
    old_room = scene_index.room_of(stored, cid)
    if old_room is None:
        return
    new_room = os.sep.join(pos)
    if old_room == new_room:
        return
    working.change(None, INDEX, "move", (cid, new_room))


def sync_join(cid: int) -> None:
    """
    角色加入在编名册后原子写入双向房间索引
    Keyword arguments:
    cid -- 新加入的角色 id
    """
    stored = _stored_index(None)
    if stored is None:
        rebuild()
        return
    room = os.sep.join(activity.position_tuple(cid))
    if scene_index.room_of(stored, cid) == room:
        return
    working.change(None, INDEX, "join", (cid, room))


def sync_leave(cid: int) -> None:
    """
    角色移出在编名册后原子移出双向房间索引（0 号玩家永不移出）
    Keyword arguments:
    cid -- 移出的角色 id
    """
    if cid <= 0:
        return
    stored = _stored_index(None)
    if stored is None:
        rebuild()
        return
    if scene_index.room_of(stored, cid) is None:
        return
    working.change(None, INDEX, "leave", cid)


def sync_leave_many(cids: Iterable[int]) -> None:
    """
    批量移出在编角色时原子更新双向房间索引
    Keyword arguments:
    cids -- 被移出的角色 id 序列
    """
    stored = _stored_index(None)
    if stored is None:
        rebuild()
        return
    leaving = tuple(
        cid
        for cid in cids
        if cid > 0 and scene_index.room_of(stored, cid) is not None
    )
    if leaving:
        working.change(None, INDEX, "leave_many", leaving)


def sync_clear_npcs() -> None:
    """清空在编名册时保留 0 号玩家并清除全部干员房间索引"""
    stored = _stored_index(None)
    if stored is None:
        rebuild()
        return
    working.change(None, INDEX, "clear_npcs", None)


def sync_active_replaced(
    old_active: tuple[int, ...], new_active: tuple[int, ...]
) -> None:
    """
    整表替换在编名册后按差集原子同步双向房间索引
    Keyword arguments:
    old_active -- 替换前的在编干员 id 元组
    new_active -- 替换后的在编干员 id 元组
    """
    stored = _stored_index(None)
    if stored is None:
        rebuild()
        return
    old_set = set(old_active)
    new_set = set(new_active)
    left = tuple(cid for cid in old_active if cid > 0 and cid not in new_set)
    if left:
        working.change(None, INDEX, "leave_many", left)
    for cid in new_active:
        if cid > 0 and cid not in old_set:
            room = os.sep.join(activity.position_tuple(cid))
            working.change(None, INDEX, "join", (cid, room))


def adopt_old_save(loaded_dict: dict[str, Any]) -> None:
    """
    读档时导入旧存档的门锁、清理 scene.closed 并重建双向房间索引。
    先从 loaded_dict 移除 scene_data，若其为字典，将存在于 constant.scene_data 且 close_flag 非 0 的门锁写入
    scene.closed。
    不读取旧存档里的场景角色列表，场景内角色由存档中的位置与在编名册确定性重建。
    随后将 scene.closed 键中的异系统路径分隔符转为当前系统的 os.sep，并剔除不在 constant.scene_data 中的条目。
    仅在清理结果与原表不同时写回 scene.closed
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
    stored = dict(_closed(None))
    kept = {}
    for path, flag in stored.items():
        local = path.replace(foreign, os.sep)
        if local in constant.scene_data:
            kept[local] = flag
    if kept != stored:
        working.put(None, CLOSED, kept)
    rebuild()
