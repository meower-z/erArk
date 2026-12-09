"""
单房间持久化成员集合与惰性排序视图
==================================
封装 scene.by_room 单房间内部的持久化无序映射（immutables.Map[str, int]，{str(cid): cid}），
提供 O(log K) 单人增删、零拷贝无序只读视图（RoomOccupants）以及按底层不可变 Map 标识惰性缓存的
确定性升序元组（sorted_room_set）。
"""

from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import Any, cast

from Script.Kernel import core, state as kernel_state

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


class LocationOccupants(Collection[int]):
    """基于 character_location.by_location 单房间角色键元组的只读整型成员集合视图"""

    __slots__ = ("_sorted", "_set")

    def __init__(
        self, ordered: tuple[int, ...], members: frozenset[int]
    ) -> None:
        self._sorted = ordered
        self._set = members

    def __contains__(self, value: object) -> bool:
        return type(value) is int and value in self._set

    def __iter__(self) -> Iterator[int]:
        return iter(self._sorted)

    def __len__(self) -> int:
        return len(self._sorted)

    def __bool__(self) -> bool:
        return bool(self._sorted)

    def __repr__(self) -> str:
        return f"LocationOccupants({list(self._sorted)!r})"


def _parse_cid(who: str) -> int | None:
    if who == "0":
        return 0
    if who and who[0] != "0" and who.isascii() and who.isdigit():
        return int(who)
    return None


_LOC_BUCKET_CACHE_LIMIT = 512
_LOC_BUCKET_CACHE: dict[
    int, tuple[tuple[str, ...], tuple[int, ...], Collection[int]]
] = {}
""" character_location.by_location 不可变字符串元组至 (升序整型元组, LocationOccupants视图) 的有界缓存 """


def decode_location_bucket(
    bucket: tuple[str, ...],
) -> tuple[tuple[int, ...], Collection[int]]:
    """将 character_location.by_location 的角色键元组解码为缓存的升序整型元组与 O(1) 集合视图"""
    if not bucket:
        return ((), EMPTY_OCCUPANTS)
    ident = id(bucket)
    hit = _LOC_BUCKET_CACHE.get(ident)
    if hit is not None and hit[0] is bucket:
        return (hit[1], hit[2])
    ordered = tuple(
        sorted(cid for who in bucket if (cid := _parse_cid(who)) is not None)
    )
    view: Collection[int] = (
        EMPTY_OCCUPANTS
        if not ordered
        else LocationOccupants(ordered, frozenset(ordered))
    )
    if len(_LOC_BUCKET_CACHE) >= _LOC_BUCKET_CACHE_LIMIT:
        _LOC_BUCKET_CACHE.pop(next(iter(_LOC_BUCKET_CACHE)))
    _LOC_BUCKET_CACHE[ident] = (bucket, ordered, view)
    return (ordered, view)


_SORTED_ROOM_CACHE_LIMIT = 256
_SORTED_ROOM_CACHE: dict[int, tuple[Mapping[Any, Any], tuple[int, ...]]] = {}
""" 不可变单房间持久化映射至升序角色 id 元组的有界惰性缓存，按底层映射标识索引并保活底表防地址复用 """


def sorted_room_set(room_set: RoomSet) -> tuple[int, ...]:
    """返回单房间成员的确定性升序元组，对不可变持久化映射按底层标识惰性缓存结果"""
    if not room_set:
        return ()
    if kernel_state.is_persistent_map(room_set):
        ident = kernel_state.map_identity(room_set)
        entry = _SORTED_ROOM_CACHE.get(ident)
        if entry is not None and type(entry[0]) is type(room_set):
            return entry[1]
        ordered = tuple(sorted(room_set.values()))
        if len(_SORTED_ROOM_CACHE) >= _SORTED_ROOM_CACHE_LIMIT:
            _SORTED_ROOM_CACHE.pop(next(iter(_SORTED_ROOM_CACHE)))
        _SORTED_ROOM_CACHE[ident] = (room_set, ordered)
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


def apply_room_delta(
    base_map: RoomMap,
    transitions: Iterable[tuple[int, str | None, str | None]],
) -> dict[str, RoomSet]:
    """按单步角色迁移差量以 O(k log K) 仅更新受影响房间的持久化成员集合"""
    room_occ: dict[str, RoomSet] = {}
    for cid, old_room, new_room in transitions:
        if old_room == new_room:
            if new_room is not None:
                occ = room_occ.get(
                    new_room, base_map.get(new_room, EMPTY_ROOM_SET)
                )
                updated = add_occupant(occ, cid)
                if updated is not occ:
                    room_occ[new_room] = updated
            continue
        if old_room is not None:
            occ = room_occ.get(old_room, base_map.get(old_room, EMPTY_ROOM_SET))
            room_occ[old_room] = remove_occupant(occ, cid)
        if new_room is not None:
            occ = room_occ.get(new_room, base_map.get(new_room, EMPTY_ROOM_SET))
            room_occ[new_room] = add_occupant(occ, cid)
    return room_occ
