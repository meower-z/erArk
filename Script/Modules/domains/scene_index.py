"""
持久化双向房间索引的不可变 HAMT 实现
====================================
以 immutables.Map 持久化哈希数组映射树同时保存：
- by_char：在岛活跃角色 id 字符串到房间路径字符串的映射；
- by_room：房间路径字符串到升序角色 id 元组的映射（空房间不入表）。
所有表均为纯 core.JSON 且直接受内核持久化冻结原样沿用，单角色移动与入离岛仅更新
受影响的路径节点（O(log N) / O(k)），不复制整张角色表或房间表，且结构与插入顺序无关。
"""

import bisect
from collections.abc import Iterable, Mapping
from typing import Any, cast

from immutables import Map

from Script.Kernel import core

type IndexMap = Map[str, core.JSON]
type _CharMap = Map[str, str]
type _RoomMap = Map[str, tuple[int, ...]]

_EMPTY_CHARS: _CharMap = Map()
""" 空正向角色房间映射 """
_EMPTY_ROOMS: _RoomMap = Map()
""" 空反向房间成员映射 """

EMPTY: IndexMap = Map({"by_char": _EMPTY_CHARS, "by_room": _EMPTY_ROOMS})
""" 空双向房间索引 """


def _add_occupant(occ: tuple[int, ...], cid: int) -> tuple[int, ...]:
    """
    将角色 id 按升序插入有序元组，已存在时原样返回
    Keyword arguments:
    occ -- 升序角色 id 元组
    cid -- 角色 id
    Return arguments:
    tuple[int, ...] -- 插入后的升序元组
    """
    pos = bisect.bisect_left(occ, cid)
    if pos < len(occ) and occ[pos] == cid:
        return occ
    return (*occ[:pos], cid, *occ[pos:])


def _remove_occupant(occ: tuple[int, ...], cid: int) -> tuple[int, ...]:
    """
    从升序角色 id 元组中移除指定角色 id，不存在时原样返回
    Keyword arguments:
    occ -- 升序角色 id 元组
    cid -- 角色 id
    Return arguments:
    tuple[int, ...] -- 移除后的升序元组
    """
    pos = bisect.bisect_left(occ, cid)
    if pos >= len(occ) or occ[pos] != cid:
        return occ
    return (*occ[:pos], *occ[pos + 1 :])


def _chars(index: Mapping[str, core.JSON]) -> _CharMap:
    return cast(_CharMap, index["by_char"])


def _rooms(index: Mapping[str, core.JSON]) -> _RoomMap:
    return cast(_RoomMap, index["by_room"])


def _pack(by_char: _CharMap, by_room: _RoomMap) -> IndexMap:
    return cast(IndexMap, Map({"by_char": by_char, "by_room": by_room}))


def room_of(index: Mapping[str, core.JSON], cid: int) -> str | None:
    """
    常数复杂度查询活跃角色所在房间路径，不在索引中时返回 None
    Keyword arguments:
    index -- 双向房间索引映射
    cid -- 角色 id
    Return arguments:
    str | None -- 房间路径字符串，或 None
    """
    if cid < 0:
        return None
    return _chars(index).get(str(cid))


def occupants(index: Mapping[str, core.JSON], path: str) -> tuple[int, ...]:
    """
    常数复杂度查询指定房间的升序活跃在场角色元组，空房间返回空元组
    Keyword arguments:
    index -- 双向房间索引映射
    path -- 房间路径字符串
    Return arguments:
    tuple[int, ...] -- 升序在场角色 id 不可变元组
    """
    return _rooms(index).get(path, ())


def set_char(index: IndexMap, cid: int, room: str) -> IndexMap:
    """
    原子地将角色置入指定房间（同时支持新入岛与房间移动）
    Keyword arguments:
    index -- 双向房间索引映射
    cid -- 角色 id
    room -- 目标房间路径字符串
    Return arguments:
    IndexMap -- 更新后的双向房间索引
    """
    if cid < 0:
        return index
    key = str(cid)
    by_char = _chars(index)
    old_room = by_char.get(key)
    if old_room == room:
        return index
    by_room = _rooms(index)
    if old_room is not None:
        shrunk = _remove_occupant(by_room.get(old_room, ()), cid)
        by_room = (
            by_room.set(old_room, shrunk)
            if shrunk
            else by_room.delete(old_room)
        )
    grown = _add_occupant(by_room.get(room, ()), cid)
    by_room = by_room.set(room, grown)
    by_char = by_char.set(key, room)
    return _pack(by_char, by_room)


def move_char(index: IndexMap, cid: int, room: str) -> IndexMap:
    """
    仅当角色已在索引中时将其移动至新房间，离场角色保持不在索引中
    Keyword arguments:
    index -- 双向房间索引映射
    cid -- 角色 id
    room -- 目标房间路径字符串
    Return arguments:
    IndexMap -- 更新后的双向房间索引
    """
    if room_of(index, cid) is None:
        return index
    return set_char(index, cid, room)


def remove_char(index: IndexMap, cid: int) -> IndexMap:
    """
    原子地将非玩家角色移出双向房间索引，0 号玩家不可移出
    Keyword arguments:
    index -- 双向房间索引映射
    cid -- 角色 id
    Return arguments:
    IndexMap -- 更新后的双向房间索引
    """
    if cid <= 0:
        return index
    key = str(cid)
    by_char = _chars(index)
    old_room = by_char.get(key)
    if old_room is None:
        return index
    by_room = _rooms(index)
    shrunk = _remove_occupant(by_room.get(old_room, ()), cid)
    by_room = (
        by_room.set(old_room, shrunk) if shrunk else by_room.delete(old_room)
    )
    by_char = by_char.delete(key)
    return _pack(by_char, by_room)


def clear_npcs(index: IndexMap) -> IndexMap:
    """
    清空除 0 号玩家外的全部干员记录，保留 0 号玩家当前房间
    Keyword arguments:
    index -- 双向房间索引映射
    Return arguments:
    IndexMap -- 仅含 0 号玩家的双向房间索引
    """
    player_room = room_of(index, 0)
    if player_room is None:
        return EMPTY
    return set_char(EMPTY, 0, player_room)


def build(pairs: Iterable[tuple[int, str]]) -> IndexMap:
    """
    由 (角色 id, 房间路径) 序列经瞬态批量构建确定性双向房间索引
    Keyword arguments:
    pairs -- (角色 id, 房间路径字符串) 序列
    Return arguments:
    IndexMap -- 重建后的双向房间索引
    """
    seen: dict[int, str] = {}
    for cid, room in pairs:
        if cid >= 0:
            seen[cid] = room
    char_mut: Any = _EMPTY_CHARS.mutate()
    grouped: dict[str, list[int]] = {}
    for cid, room in seen.items():
        char_mut[str(cid)] = room
        grouped.setdefault(room, []).append(cid)
    room_mut: Any = _EMPTY_ROOMS.mutate()
    for room, cids in grouped.items():
        cids.sort()
        room_mut[room] = tuple(cids)
    return _pack(char_mut.finish(), room_mut.finish())
