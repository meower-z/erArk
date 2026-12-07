"""
单房间持久化成员集合与惰性排序视图
==================================
封装 scene.by_room 单房间内部的持久化无序映射（immutables.Map[str, int]，{str(cid): cid}），
提供 O(log K) 单人增删、零拷贝无序只读视图（RoomOccupants）以及按不可变 Map 弱引用惰性缓存的
确定性升序元组（sorted_room_set）。
"""

import weakref
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native

_rust = load_native()

type RoomSet = Mapping[str, int]
type RoomMap = Mapping[str, RoomSet]

EMPTY_ROOM_SET: RoomSet = cast(RoomSet, kernel_state.EMPTY_DATA)
""" 空房间的不可变持久化成员映射 """


class RoomOccupants(Collection[int]):
    """单房间持久化成员集合的零拷贝无序只读视图，支持 O(1) 判空/计数与 O(log K) 成员判定"""

    __slots__ = ("_map",)

    def __init__(self, mapping: RoomSet) -> None:
        """包装不可变单房间成员映射"""
        self._map = mapping

    def __contains__(self, value: object) -> bool:
        return type(value) is int and str(value) in self._map

    def __iter__(self) -> Iterator[int]:
        return iter(self._map.values())

    def __len__(self) -> int:
        return len(self._map)

    def __bool__(self) -> bool:
        return bool(self._map)

    def __repr__(self) -> str:
        return f"RoomOccupants({sorted(self._map.values())!r})"


EMPTY_OCCUPANTS: Collection[int] = RoomOccupants(EMPTY_ROOM_SET)
""" 空房间的零拷贝只读成员集合视图 """

_SORTED_ROOM_CACHE: dict[
    int, tuple[weakref.ref[Mapping[Any, Any]], tuple[int, ...]]
] = {}
""" 不可变单房间持久化映射至升序角色 id 元组的弱引用惰性缓存，仅在请求有序视图时按需填充 """


def _drop_sorted_room(ref: weakref.ref[Mapping[Any, Any]]) -> None:
    if isinstance(ref, _SortedRoomRef):
        entry = _SORTED_ROOM_CACHE.get(ref.ident)
        if entry is not None and entry[0] is ref:
            _SORTED_ROOM_CACHE.pop(ref.ident, None)


class _SortedRoomRef(weakref.ref[Mapping[Any, Any]]):
    """带对象标识的单房间持久化映射弱引用，避免回收回调分配闭包"""

    __slots__ = ("ident",)
    ident: int

    def __new__(
        cls, mapping: Mapping[Any, Any], ident: int
    ) -> "_SortedRoomRef":
        ref = super().__new__(cls, mapping, _drop_sorted_room)
        ref.ident = ident
        return ref


def sorted_room_set(room_set: RoomSet) -> tuple[int, ...]:
    """返回单房间成员的确定性升序元组，对不可变持久化映射以弱引用惰性缓存结果"""
    if not room_set:
        return ()
    if kernel_state.is_persistent_map(room_set):
        ident = id(room_set)
        entry = _SORTED_ROOM_CACHE.get(ident)
        if entry is not None and entry[0]() is room_set:
            return entry[1]
        ordered = tuple(sorted(room_set.values()))
        _SORTED_ROOM_CACHE[ident] = (
            _SortedRoomRef(room_set, ident),
            ordered,
        )
        return ordered
    return tuple(sorted(room_set.values()))


def add_occupant(occ: RoomSet, cid: int) -> RoomSet:
    """以 O(log K) 将角色 cid 加入持久化房间集合，已在房内时原样返回"""
    key = str(cid)
    if key in occ:
        return occ
    return cast(
        RoomSet,
        kernel_state.map_set(cast(Mapping[str, core.JSON], occ), key, cid),
    )


def remove_occupant(occ: RoomSet, cid: int) -> RoomSet:
    """以 O(log K) 将角色 cid 移出持久化房间集合，不在房内时原样返回"""
    key = str(cid)
    if key not in occ:
        return occ
    return cast(
        RoomSet,
        kernel_state.map_delete(cast(Mapping[str, core.JSON], occ), key),
    )


def _collapse_location_transitions_py(
    transitions: Iterable[tuple[int, str | None, str | None]],
) -> list[tuple[str, list[int], list[int]]]:
    """纯 Python 回退：将一批角色房间迁移折叠为按房间排序的移除与加入列表"""
    ops: dict[str, dict[int, bool]] = {}
    for cid, old_room, new_room in transitions:
        if old_room == new_room:
            if new_room is not None:
                ops.setdefault(new_room, {})[cid] = True
            continue
        if old_room is not None:
            ops.setdefault(old_room, {})[cid] = False
        if new_room is not None:
            ops.setdefault(new_room, {})[cid] = True
    collapsed: list[tuple[str, list[int], list[int]]] = []
    for room in sorted(ops):
        to_remove: list[int] = []
        to_add: list[int] = []
        for cid, is_add in sorted(ops[room].items()):
            if is_add:
                to_add.append(cid)
            else:
                to_remove.append(cid)
        collapsed.append((room, to_remove, to_add))
    return collapsed


def apply_room_delta(
    base_map: RoomMap,
    transitions: Iterable[tuple[int, str | None, str | None]],
) -> dict[str, RoomSet]:
    """按单步角色迁移差量以 O(k log K) 仅更新受影响房间的持久化成员集合"""
    collapsed = (
        _rust.collapse_location_transitions(transitions)
        if _rust is not None
        else _collapse_location_transitions_py(transitions)
    )
    room_occ: dict[str, RoomSet] = {}
    for room, to_remove, to_add in collapsed:
        base_occ = base_map.get(room, EMPTY_ROOM_SET)
        occ = base_occ
        for cid in to_remove:
            occ = remove_occupant(occ, cid)
        for cid in to_add:
            occ = add_occupant(occ, cid)
        if occ is not base_occ:
            room_occ[room] = occ
    return room_occ
