"""
主角上下文同房索引的纯函数构建与增量更新（_index）
==============================================
提供主角同房非持久化索引（PlayerContextIndex 与 GameState.index 映射）的
全量重建、按房间桶构建及按单轮差量 O(k) 增量更新实现，
原生扩展可用时委托给 Rust player_context crate，缺失时回退至等价纯 Python 实现。
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native

_rust = load_native()
type _Entry = tuple[str, str | None]
type _Transition = tuple[str, bool]

FIELD_PROTAGONIST = "protagonist"
FIELD_LOCATION = "location"
FIELD_OTHERS = "others"
FIELD_ALL = "all"
FIELD_MEMBERS = "members"
FIELD_DEFAULT_TARGET = "default_target"


def _norm_non_empty(raw: object) -> str | None:
    if type(raw) is str:
        return raw if raw else None
    if isinstance(raw, str):
        text = str.__str__(raw)
        return text if text else None
    return None


def _decode_sorted_str_tuple(raw: object) -> list[str]:
    if not isinstance(raw, tuple):
        return []
    items = [
        item if type(item) is str else str.__str__(item)
        for item in raw
        if isinstance(item, str) and item
    ]
    if any(items[i] >= items[i + 1] for i in range(len(items) - 1)):
        items = sorted(set(items))
    return items


def _insert_sorted(bucket: list[str], who: str) -> None:
    pos = bisect.bisect_left(bucket, who)
    if pos == len(bucket) or bucket[pos] != who:
        bucket.insert(pos, who)


def _remove_sorted(bucket: list[str], who: str) -> None:
    pos = bisect.bisect_left(bucket, who)
    if pos < len(bucket) and bucket[pos] == who:
        bucket.pop(pos)


def is_valid_index_map(raw: object) -> bool:
    """判断给定对象是否为结构完整的同房持久化索引映射。"""
    if not kernel_state.is_persistent_map(raw):
        return False
    protag = raw.get(FIELD_PROTAGONIST)
    loc = raw.get(FIELD_LOCATION)
    default_target = raw.get(FIELD_DEFAULT_TARGET)
    return (
        (protag is None or isinstance(protag, str))
        and (loc is None or isinstance(loc, str))
        and isinstance(raw.get(FIELD_OTHERS), tuple)
        and isinstance(raw.get(FIELD_ALL), tuple)
        and isinstance(raw.get(FIELD_MEMBERS), Mapping)
        and (default_target is None or isinstance(default_target, str))
    )


class PlayerContextIndex:
    """不可变主角同房增量索引的纯 Python 等价实现。"""

    __slots__ = (
        "_protagonist",
        "_location",
        "_others",
        "_all",
        "_members",
        "_default_target",
    )

    def __init__(
        self,
        protagonist: str | None,
        location: str | None,
        others: tuple[str, ...],
        all_chars: tuple[str, ...],
        members: frozenset[str],
        default_target: str | None,
    ) -> None:
        """以已归一化的不可变字段构造同房索引快照。"""
        self._protagonist = protagonist
        self._location = location
        self._others = others
        self._all = all_chars
        self._members = members
        self._default_target = default_target

    @classmethod
    def empty(cls) -> PlayerContextIndex:
        """返回无主角状态的空同房索引快照。"""
        return cls(None, None, (), (), frozenset(), None)

    @classmethod
    def _from_parts(
        cls,
        protagonist: str,
        location: str | None,
        others_set: set[str],
    ) -> PlayerContextIndex:
        others = tuple(sorted(others_set))
        members = frozenset((*others, protagonist))
        return cls(
            protagonist,
            location,
            others,
            tuple(sorted(members)),
            members,
            others[0] if others else None,
        )

    @classmethod
    def build(
        cls,
        protagonist: str | None,
        location: str | None,
        entries: Iterable[_Entry],
    ) -> PlayerContextIndex:
        """基于主角、主角地点与全量活跃角色地点条目构建同房索引快照。"""
        protag = _norm_non_empty(protagonist)
        if protag is None:
            return cls.empty()
        loc = _norm_non_empty(location)
        others_set = {
            who
            for raw_who, raw_loc in entries
            if (who := _norm_non_empty(raw_who)) is not None
            and who != protag
            and (loc is None or _norm_non_empty(raw_loc) == loc)
        }
        return cls._from_parts(protag, loc, others_set)

    @classmethod
    def from_room_bucket(
        cls,
        protagonist: str,
        location: str,
        bucket: Iterable[str],
    ) -> PlayerContextIndex:
        """基于目标房间成员集合以 O(room_size) 构建同房索引快照。"""
        protag = _norm_non_empty(protagonist)
        if protag is None:
            return cls.empty()
        others_set = {
            who
            for raw_who in bucket
            if (who := _norm_non_empty(raw_who)) is not None and who != protag
        }
        return cls._from_parts(protag, _norm_non_empty(location), others_set)

    @classmethod
    def from_persistent_map(
        cls, mapping: Mapping[str, core.JSON]
    ) -> PlayerContextIndex | None:
        """从 GameState.index 持久化映射解码为同房索引对象。"""
        if not is_valid_index_map(mapping):
            return None
        protag = _norm_non_empty(mapping.get(FIELD_PROTAGONIST))
        if protag is None:
            return cls.empty()
        others_set = {
            who
            for who in _decode_sorted_str_tuple(mapping.get(FIELD_OTHERS))
            if who != protag
        }
        return cls._from_parts(
            protag, _norm_non_empty(mapping.get(FIELD_LOCATION)), others_set
        )

    def to_persistent_map(self) -> core.StateData:
        """编码为可存入 GameState.index 的不可变持久化映射。"""
        members_batch = kernel_state.MapBatch()
        for who in self._all:
            members_batch[who] = True
        batch = kernel_state.MapBatch()
        batch[FIELD_PROTAGONIST] = self._protagonist
        batch[FIELD_LOCATION] = self._location
        batch[FIELD_OTHERS] = self._others
        batch[FIELD_ALL] = self._all
        batch[FIELD_MEMBERS] = members_batch.finish()
        batch[FIELD_DEFAULT_TARGET] = self._default_target
        return batch.finish()

    def apply_delta(
        self, transitions: Iterable[_Transition]
    ) -> PlayerContextIndex:
        """按非主角角色的进出差量增量产出新同房索引快照，无变化时原样返回。"""
        protag = self._protagonist
        if protag is None:
            return self
        folded: dict[str, bool] = {}
        for raw_who, in_room in transitions:
            who = _norm_non_empty(raw_who)
            if who is not None and who != protag:
                folded[who] = bool(in_room)
        if not folded or not any(
            (who in self._members) != in_room for who, in_room in folded.items()
        ):
            return self
        others_set = set(self._others)
        for who, in_room in folded.items():
            if in_room:
                others_set.add(who)
            else:
                others_set.discard(who)
        return self._from_parts(protag, self._location, others_set)

    @property
    def protagonist(self) -> str | None:
        """返回索引记录的主角键。"""
        return self._protagonist

    @property
    def location(self) -> str | None:
        """返回索引记录的主角地点标识。"""
        return self._location

    def same_room_characters(
        self, include_protagonist: bool = False
    ) -> tuple[str, ...]:
        """以 O(1) 返回同房活跃角色升序元组。"""
        return self._all if include_protagonist else self._others

    def in_same_room(self, who: str) -> bool:
        """以 O(1) 判断给定角色键是否与主角同房。"""
        return isinstance(who, str) and bool(who) and who in self._members

    def default_room_target(self) -> str | None:
        """以 O(1) 返回确定性首位同房非主角角色键，独处或无主角时返回 None。"""
        return self._default_target

    def can_see(self, who: str) -> bool:
        """以 O(1) 按默认同房可见性规则判断主角是否可见目标角色。"""
        return self.in_same_room(who)


def _apply_same_room_delta_py(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_Transition],
) -> kernel_state.MapUpdate:
    if not transitions:
        return {}
    protag = _norm_non_empty(current.get(FIELD_PROTAGONIST))
    raw_members = current.get(FIELD_MEMBERS)
    if protag is None or not isinstance(raw_members, Mapping):
        return {}
    folded: dict[str, bool] = {}
    for raw_who, in_room in transitions:
        who = _norm_non_empty(raw_who)
        if who is not None and who != protag:
            folded[who] = bool(in_room)
    actual = [
        (who, in_room)
        for who, in_room in folded.items()
        if (who in raw_members) != in_room
    ]
    if not actual:
        return {}

    others = _decode_sorted_str_tuple(current.get(FIELD_OTHERS))
    all_chars = _decode_sorted_str_tuple(current.get(FIELD_ALL))
    members_batch = kernel_state.MapBatch(raw_members)
    for who, in_room in actual:
        if in_room:
            _insert_sorted(others, who)
            _insert_sorted(all_chars, who)
            members_batch[who] = True
        else:
            _remove_sorted(others, who)
            _remove_sorted(all_chars, who)
            members_batch.pop(who, None)

    new_default: str | None = others[0] if others else None
    updates: dict[str, Any] = {
        FIELD_OTHERS: tuple(others),
        FIELD_ALL: tuple(all_chars),
        FIELD_MEMBERS: members_batch.finish(),
    }
    if current.get(FIELD_DEFAULT_TARGET) != new_default:
        updates[FIELD_DEFAULT_TARGET] = new_default
    return updates


def build_empty_index() -> core.StateData:
    """构造无主角状态的空同房持久化索引映射。"""
    if _rust is not None:
        return _rust.player_context_build_index(None, None, ())
    return PlayerContextIndex.empty().to_persistent_map()


def build_same_room_index(
    protagonist: str | None,
    location: str | None,
    entries: Iterable[_Entry],
) -> core.StateData:
    """全量构建主角同房持久化索引映射，原生可用时委托给 Rust。"""
    if _rust is not None:
        return _rust.player_context_build_index(protagonist, location, entries)
    return PlayerContextIndex.build(
        protagonist, location, entries
    ).to_persistent_map()


def build_same_room_from_bucket(
    protagonist: str,
    location: str,
    bucket: Iterable[str],
) -> core.StateData:
    """基于目标房间成员桶构建主角同房持久化索引映射，原生可用时委托给 Rust。"""
    if _rust is not None:
        return _rust.player_context_build_from_bucket(
            protagonist, location, bucket
        )
    return PlayerContextIndex.from_room_bucket(
        protagonist, location, bucket
    ).to_persistent_map()


def apply_same_room_delta(
    current: Mapping[str, core.JSON],
    transitions: Sequence[_Transition],
) -> kernel_state.MapUpdate:
    """按单轮非主角成员进出差量计算同房索引局部更新表。"""
    if not transitions:
        return {}
    if _rust is not None and type(current) is _rust.PersistentMap:
        return _rust.player_context_apply_delta(
            current, transitions, core.DELETE
        )
    return _apply_same_room_delta_py(current, transitions)


def make_index(
    protagonist: str | None,
    location: str | None,
    entries: Iterable[_Entry],
) -> Any:
    """构造同房索引快照对象，原生可用时返回 RustPlayerContextIndex。"""
    if _rust is not None:
        return _rust.RustPlayerContextIndex.build(
            protagonist, location, entries
        )
    return PlayerContextIndex.build(protagonist, location, entries)


def index_from_map(mapping: Mapping[str, core.JSON]) -> Any:
    """从持久化索引映射解码同房索引快照对象，原生可用时返回 RustPlayerContextIndex。"""
    if _rust is not None and type(mapping) is _rust.PersistentMap:
        return _rust.RustPlayerContextIndex.from_persistent_map(mapping)
    return PlayerContextIndex.from_persistent_map(mapping)
