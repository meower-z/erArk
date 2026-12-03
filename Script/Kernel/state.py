"""
内核持久化状态与批量提交
========================
以不可变持久化映射（immutables.Map）保存角色表、角色数据与全局数据，
提供单键更新、批量全局更新与单步瞬态批量提交（StateBatch），
使每步状态提交开销仅随本步改动条目增长，并保持旧快照完全不可变。
"""

import weakref
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
from types import MappingProxyType
from typing import Any

from immutables import Map, MapMutation

type _Scalar = None | bool | int | float | Fraction | str
type JSON = _Scalar | tuple[JSON, ...] | Mapping[str, JSON]
type Data = Mapping[str, JSON]
type StateData = Map[str, JSON]
type Characters = Map[str, Character]

_ATOMS = frozenset((type(None), bool, int, float, Fraction, str))
""" 冻结时原样沿用的标量类型 """
_STR_ONLY = frozenset((str,))
""" 字典快速路径允许的原生键类型 """
_VERIFIED_MAPS: dict[int, weakref.ref[Map[Any, Any]]] = {}
""" 已通过递归键与值冻结校验的持久化 Map 弱引用登记表，对象回收时自动移除 """


def _drop_verified(ref: weakref.ref[Map[Any, Any]]) -> None:
    if isinstance(ref, _MapRef) and _VERIFIED_MAPS.get(ref.ident) is ref:
        _VERIFIED_MAPS.pop(ref.ident, None)


class _MapRef(weakref.ref[Map[Any, Any]]):
    """带对象标识的弱引用，避免每次登记持久化 Map 时额外分配闭包"""

    __slots__ = ("ident",)
    ident: int

    def __new__(cls, mapping: Map[Any, Any], ident: int) -> "_MapRef":
        ref = super().__new__(cls, mapping, _drop_verified)
        ref.ident = ident
        return ref


def _mark_verified(mapping: StateData) -> StateData:
    ident = id(mapping)
    ref = _VERIFIED_MAPS.get(ident)
    if ref is None or ref() is not mapping:
        _VERIFIED_MAPS[ident] = _MapRef(mapping, ident)
    return mapping


def _is_verified_map(value: object) -> bool:
    if type(value) is not Map:
        return False
    ref = _VERIFIED_MAPS.get(id(value))
    return ref is not None and ref() is value


def _inherit_verified(base: StateData, updated: StateData) -> StateData:
    return _mark_verified(updated) if _is_verified_map(base) else updated


EMPTY_DATA: StateData = _mark_verified(Map())
""" 空持久化数据表 """
EMPTY_CHARACTERS: Characters = Map()
""" 空持久化角色表 """

_data_only_frames: list[dict[int, Characters]] = []


def _record_data_only_chars(
    old_chars: Characters, new_chars: Characters
) -> None:
    old_id, new_id = id(old_chars), id(new_chars)
    for frame in _data_only_frames:
        if old_id in frame:
            frame[new_id] = new_chars


def begin_data_only_scope(characters: Characters) -> dict[int, Characters]:
    """开启纯数据角色表谱系追踪作用域，返回以起点角色表初始化的映射"""
    frame: dict[int, Characters] = {id(characters): characters}
    _data_only_frames.append(frame)
    return frame


def end_data_only_scope(frame: dict[int, Characters]) -> None:
    """结束并弹出对应的纯数据角色表谱系追踪作用域"""
    if not _data_only_frames or _data_only_frames.pop() is not frame:
        raise RuntimeError("data-only character scope mismatch")


@dataclass(frozen=True)
class Action:
    """角色的单个行动：who 角色键、action_id 行动名、action_data 数据、start/duration 分钟"""

    who: str
    action_id: str
    action_data: JSON
    start: int
    duration: int


@dataclass(frozen=True)
class Character:
    """角色：action 为当前的行动，data 为角色的持久化数据表"""

    action: Action
    data: StateData = EMPTY_DATA


@dataclass(frozen=True)
class GameState:
    """游戏状态：clock 当前分钟、characters 持久化角色表、data 持久化全局数据表"""

    clock: int
    characters: Characters = EMPTY_CHARACTERS
    data: StateData = EMPTY_DATA


def _frozen_key(key: object) -> str:
    if type(key) is str:
        return key
    if isinstance(key, Enum) and isinstance(key, str):
        return str.__str__(key)
    raise TypeError(f"JSON key {key!r} is not a str")


def frozen(value: JSON) -> JSON:
    """将 JSON 值冻结为不可变表示，已校验持久化 Map 以 O(1) 沿用，枚举标量归一化为原生标量"""
    kind = type(value)
    if kind in _ATOMS or kind is MappingProxyType:
        return value
    if isinstance(value, Map):
        return value if _is_verified_map(value) else frozen_data(value)
    if isinstance(value, Mapping):
        if (
            kind is dict
            and set(map(type, value)) <= _STR_ONLY
            and set(map(type, value.values())) <= _ATOMS
        ):
            return MappingProxyType(dict(value))
        return MappingProxyType(
            {_frozen_key(k): frozen(v) for k, v in value.items()}
        )
    if isinstance(value, tuple | list):
        if kind is tuple and all(type(item) in _ATOMS for item in value):
            return value
        out = tuple(frozen(item) for item in value)
        if kind is tuple and all(
            a is b for a, b in zip(out, value, strict=True)
        ):
            return value
        return out
    if isinstance(value, Enum):
        if isinstance(value, str):
            return str.__str__(value)
        if isinstance(value, int):
            return int.__int__(value)
    raise TypeError(f"{value!r} is not JSON")


def frozen_data(data: Mapping[str, JSON]) -> StateData:
    """将键为字符串的映射冻结为持久化 Map，已校验持久化 Map 以 O(1) 原样沿用"""
    if type(data) is Map:
        if _is_verified_map(data):
            return data
        mut: MapMutation[str, JSON] | None = None
        for key, item in data.items():
            fixed_key = _frozen_key(key)
            fixed = frozen(item)
            if fixed_key is not key or fixed is not item:
                if mut is None:
                    mut = data.mutate()
                if fixed_key is not key:
                    del mut[key]
                mut[fixed_key] = fixed
        return _mark_verified(data if mut is None else mut.finish())
    mut = EMPTY_DATA.mutate()
    for key, item in data.items():
        mut[_frozen_key(key)] = frozen(item)
    return _mark_verified(mut.finish())


def map_set(base: Mapping[str, JSON], key: str, value: JSON) -> StateData:
    """返回更新持久化映射单键后的已校验 StateData"""
    verified = frozen_data(base)
    return _mark_verified(verified.set(_frozen_key(key), frozen(value)))


def map_delete(base: Mapping[str, JSON], key: str) -> StateData:
    """返回移除持久化映射单键后的已校验 StateData，键缺失时原样返回"""
    verified = frozen_data(base)
    return _mark_verified(verified.delete(key)) if key in verified else verified


class MapBatch:
    """持久化状态映射的瞬态批量修改器，仅校验冻结本批改动键并产出已校验 StateData"""

    __slots__ = ("_base", "_mut")

    def __init__(self, base: Mapping[str, JSON] = EMPTY_DATA) -> None:
        """以 base 为底初始化修改器，未校验输入先归一化为已校验 StateData"""
        self._base: StateData = frozen_data(base)
        self._mut: MapMutation[str, JSON] | None = None

    def _writable(self) -> MapMutation[str, JSON]:
        if self._mut is None:
            self._mut = self._base.mutate()
        return self._mut

    def _current(self) -> StateData | MapMutation[str, JSON]:
        mut = self._mut
        return mut if mut is not None else self._base

    def __contains__(self, key: str) -> bool:
        return key in self._current()

    def __getitem__(self, key: str) -> JSON:
        return self._current()[key]

    def get(self, key: str, default: JSON = None) -> JSON:
        """读取批次内键对应的值，缺失时返回 default"""
        return self._current().get(key, default)

    def __setitem__(self, key: str, value: JSON) -> None:
        self._writable()[_frozen_key(key)] = frozen(value)

    def pop(self, key: str, default: JSON = None) -> JSON:
        """删除并返回键对应的值，键缺失时返回 default"""
        if self._mut is None and key not in self._base:
            return default
        return self._writable().pop(key, default)

    def finish(self) -> StateData:
        """提交本批写入并返回已校验的 StateData，无改动时原样返回底表"""
        if self._mut is None:
            return self._base
        return _mark_verified(self._mut.finish())


def frozen_action(act: Action) -> Action:
    """冻结行动的数据字段并返回行动副本"""
    item = frozen(act.action_data)
    return act if item is act.action_data else replace(act, action_data=item)


def frozen_game(game: GameState) -> GameState:
    """将整份 GameState 的角色表、各角色行动与数据及全局数据冻结为持久化表示"""
    mut = EMPTY_CHARACTERS.mutate()
    for who, char in game.characters.items():
        act = frozen_action(char.action)
        data = frozen_data(char.data)
        mut[who] = (
            char
            if act is char.action and data is char.data
            else Character(act, data)
        )
    return GameState(game.clock, mut.finish(), frozen_data(game.data))


def value(game: GameState, who: str | None, key: str) -> JSON:
    """读取全局（who 为 None）或角色数据中的指定键，缺失时为 None"""
    src = game.data if who is None else game.characters[who].data
    return src.get(key)


def with_value(
    game: GameState, who: str | None, key: str, new: JSON
) -> GameState:
    """返回改了一项数据的新状态，仅冻结 new 并按路径共享更新持久化映射"""
    fixed_key = _frozen_key(key)
    item = frozen(new)
    if who is None:
        updated = _inherit_verified(game.data, game.data.set(fixed_key, item))
        return replace(game, data=updated)
    doer = game.characters[who]
    updated = _inherit_verified(doer.data, doer.data.set(fixed_key, item))
    new_chars = game.characters.set(who, replace(doer, data=updated))
    if _data_only_frames:
        _record_data_only_chars(game.characters, new_chars)
    return replace(game, characters=new_chars)


def with_action(game: GameState, who: str, act: Action) -> GameState:
    """返回更新单个角色当前行动的新状态"""
    doer = game.characters[who]
    return replace(
        game, characters=game.characters.set(who, replace(doer, action=act))
    )


def with_data(game: GameState, updates: Mapping[str, JSON]) -> GameState:
    """以瞬态批量写入更新多项全局数据并返回新状态"""
    if not updates:
        return game
    mut = game.data.mutate()
    for key, item in updates.items():
        mut[_frozen_key(key)] = frozen(item)
    return replace(game, data=_inherit_verified(game.data, mut.finish()))


class StateBatch:
    """基于瞬态 MapMutation 的单步状态批量提交构建器，finish 时一次性产出不可变 GameState"""

    __slots__ = (
        "_base",
        "_chars_mut",
        "_data_mut",
        "_char_data_muts",
        "_char_actions",
    )

    def __init__(self, base: GameState) -> None:
        """以 base 为起点初始化空批量提交构建器"""
        self._base = base
        self._chars_mut: MapMutation[str, Character] | None = None
        self._data_mut: MapMutation[str, JSON] | None = None
        self._char_data_muts: dict[str, MapMutation[str, JSON]] = {}
        self._char_actions: dict[str, Action] = {}

    @property
    def dirty(self) -> bool:
        """当前批次是否已记录尚未提交的改动"""
        return (
            self._chars_mut is not None
            or self._data_mut is not None
            or bool(self._char_data_muts)
            or bool(self._char_actions)
        )

    def _chars(self) -> Characters | MapMutation[str, Character]:
        mut = self._chars_mut
        return mut if mut is not None else self._base.characters

    def _base_character(self, who: str) -> Character:
        src = self._chars()
        if who not in src:
            raise RuntimeError(f"{who} is not in the game")
        return src[who]

    def action_of(self, who: str) -> Action:
        """读取批次内角色 who 当前最新的行动"""
        act = self._char_actions.get(who)
        return act if act is not None else self._base_character(who).action

    def value(self, who: str | None, key: str) -> JSON:
        """读取批次内指定键当前最新的值，缺失时为 None"""
        if who is None:
            mut = self._data_mut
            return (mut if mut is not None else self._base.data).get(key)
        char_mut = self._char_data_muts.get(who)
        if char_mut is not None:
            return char_mut.get(key)
        return self._base_character(who).data.get(key)

    def set_value(self, who: str | None, key: str, new: JSON) -> None:
        """在当前批次内写入一项数据，冻结后存入"""
        fixed_key = _frozen_key(key)
        item = frozen(new)
        if who is None:
            if self._data_mut is None:
                self._data_mut = self._base.data.mutate()
            self._data_mut[fixed_key] = item
            return
        char_mut = self._char_data_muts.get(who)
        if char_mut is None:
            char_mut = self._base_character(who).data.mutate()
            self._char_data_muts[who] = char_mut
        char_mut[fixed_key] = item

    def set_action(self, who: str, act: Action) -> None:
        """在当前批次内更新角色 who 的行动"""
        self._base_character(who)
        self._char_actions[who] = act

    def add_character(
        self, who: str, act: Action, data: Mapping[str, JSON]
    ) -> None:
        """在当前批次内加入新角色"""
        if who in self._chars():
            raise RuntimeError(f"{who} is already in the game")
        if self._chars_mut is None:
            self._chars_mut = self._base.characters.mutate()
        self._chars_mut[who] = Character(act, frozen_data(data))

    def remove_character(self, who: str) -> None:
        """在当前批次内移除角色 who"""
        self._base_character(who)
        if self._chars_mut is None:
            self._chars_mut = self._base.characters.mutate()
        del self._chars_mut[who]
        self._char_data_muts.pop(who, None)
        self._char_actions.pop(who, None)

    def finish(self) -> GameState:
        """一次性冻结所有瞬态写入并产出新的 GameState，无改动时原样返回起点状态"""
        if not self.dirty:
            return self._base
        data_only = (
            self._chars_mut is None
            and not self._char_actions
            and bool(self._char_data_muts)
        )
        touched = set(self._char_data_muts) | set(self._char_actions)
        chars_mut = self._chars_mut
        if touched:
            if chars_mut is None:
                chars_mut = self._base.characters.mutate()
            for who in touched:
                cur = chars_mut[who]
                act = self._char_actions.get(who, cur.action)
                cm = self._char_data_muts.get(who)
                data = (
                    cur.data
                    if cm is None
                    else _inherit_verified(cur.data, cm.finish())
                )
                chars_mut[who] = Character(act, data)
        chars = (
            self._base.characters if chars_mut is None else chars_mut.finish()
        )
        if data_only and _data_only_frames:
            _record_data_only_chars(self._base.characters, chars)
        data = (
            self._base.data
            if self._data_mut is None
            else _inherit_verified(self._base.data, self._data_mut.finish())
        )
        return GameState(self._base.clock, chars, data)
