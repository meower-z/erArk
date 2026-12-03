"""
内核持久化状态与批量提交
========================
以不可变持久化映射（immutables.Map）保存角色表、角色数据与全局数据，
提供单键更新、批量全局更新与单步瞬态批量提交（StateBatch），
使每步状态提交开销仅随本步改动条目增长，并保持旧快照完全不可变。
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from types import MappingProxyType

from immutables import Map, MapMutation

type _Scalar = None | bool | int | float | Fraction | str
type JSON = _Scalar | tuple[JSON, ...] | Mapping[str, JSON]
type Data = Mapping[str, JSON]
type StateData = Map[str, JSON]
type Characters = Map[str, Character]

_ATOMS = frozenset((type(None), bool, int, float, Fraction, str))
""" 冻结时原样沿用的标量类型 """

EMPTY_DATA: StateData = Map()
""" 空持久化数据表 """
EMPTY_CHARACTERS: Characters = Map()
""" 空持久化角色表 """

_data_only_frames: list[dict[int, Characters]] = []


def _record_data_only_chars(
    old_chars: Characters, new_chars: Characters
) -> None:
    old_id = id(old_chars)
    new_id = id(new_chars)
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


def _is_frozen_value(value: object) -> bool:
    kind = type(value)
    if kind in _ATOMS or kind is MappingProxyType:
        return True
    if isinstance(value, Map):
        return all(
            isinstance(k, str) and _is_frozen_value(v) for k, v in value.items()
        )
    if isinstance(value, tuple) and kind is tuple:
        return all(_is_frozen_value(item) for item in value)
    return isinstance(value, bool | int | float | Fraction | str)


def frozen(value: JSON) -> JSON:
    """
    将 JSON 值冻结为不可变表示，校验嵌套 Map 的字符串键并递归冻结可变子值
    Keyword arguments:
    value -- 待冻结的 JSON 值，可以含 Fraction 与 StrEnum/IntEnum 标量
    Return arguments:
    JSON -- 冻结后的不可变值
    """
    kind = type(value)
    if kind in _ATOMS or kind is MappingProxyType:
        return value
    if isinstance(value, Map):
        return frozen_data(value)
    if isinstance(value, Mapping):
        for key in value:
            if not isinstance(key, str):
                raise TypeError(f"JSON key {key!r} is not a str")
        return MappingProxyType({k: frozen(v) for k, v in value.items()})
    if isinstance(value, tuple | list):
        if kind is tuple:
            changed = False
            out: list[JSON] = []
            for item in value:
                fixed = frozen(item)
                if fixed is not item:
                    changed = True
                out.append(fixed)
            return tuple(out) if changed else value
        return tuple(frozen(item) for item in value)
    if isinstance(value, bool | int | float | Fraction | str):
        return value
    raise TypeError(f"{value!r} is not JSON")


def frozen_data(data: Mapping[str, JSON]) -> StateData:
    """将键为字符串的映射冻结为持久化 Map，已是合法冻结 Map 时原样沿用"""
    if type(data) is Map:
        mut: MapMutation[str, JSON] | None = None
        for key, item in data.items():
            if not isinstance(key, str):
                raise TypeError(f"JSON key {key!r} is not a str")
            fixed = frozen(item)
            if fixed is not item:
                if mut is None:
                    mut = data.mutate()
                mut[key] = fixed
        return data if mut is None else mut.finish()
    mut = EMPTY_DATA.mutate()
    for key, item in data.items():
        if not isinstance(key, str):
            raise TypeError(f"JSON key {key!r} is not a str")
        mut[key] = frozen(item)
    return mut.finish()


def frozen_action(act: Action) -> Action:
    """冻结行动的数据字段并返回行动副本"""
    if _is_frozen_value(act.action_data):
        return act
    return replace(act, action_data=frozen(act.action_data))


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
    """
    读一项数据
    Keyword arguments:
    game -- 游戏状态
    who -- 角色键，None 为全局数据
    key -- 数据项名
    Return arguments:
    JSON -- 数据值，没有这一项时为 None
    """
    if who is None:
        return game.data.get(key)
    return game.characters[who].data.get(key)


def with_value(
    game: GameState, who: str | None, key: str, new: JSON
) -> GameState:
    """
    返回改了一项数据的新状态。仅冻结 new 并按路径共享更新持久化映射
    Keyword arguments:
    game -- 游戏状态
    who -- 角色键，None 为全局数据
    key -- 数据项名
    new -- 新值，可以含 Fraction
    Return arguments:
    GameState -- 新状态
    """
    if not isinstance(key, str):
        raise TypeError(f"JSON key {key!r} is not a str")
    item = frozen(new)
    if who is None:
        return replace(game, data=game.data.set(key, item))
    doer = game.characters[who]
    updated = replace(doer, data=doer.data.set(key, item))
    new_chars = game.characters.set(who, updated)
    if _data_only_frames:
        _record_data_only_chars(game.characters, new_chars)
    return replace(game, characters=new_chars)


def with_action(game: GameState, who: str, act: Action) -> GameState:
    """
    返回更新单个角色当前行动的新状态
    Keyword arguments:
    game -- 游戏状态
    who -- 角色键
    act -- 新的行动
    Return arguments:
    GameState -- 新状态
    """
    doer = game.characters[who]
    return replace(
        game, characters=game.characters.set(who, replace(doer, action=act))
    )


def with_data(game: GameState, updates: Mapping[str, JSON]) -> GameState:
    """
    以瞬态批量写入更新多项全局数据并返回新状态
    Keyword arguments:
    game -- 游戏状态
    updates -- 待写入的全局键到值的映射
    Return arguments:
    GameState -- 新状态
    """
    if not updates:
        return game
    mut = game.data.mutate()
    for key, item in updates.items():
        if not isinstance(key, str):
            raise TypeError(f"JSON key {key!r} is not a str")
        mut[key] = frozen(item)
    return replace(game, data=mut.finish())


class StateBatch:
    """
    基于瞬态 MapMutation 的单步状态批量提交构建器。
    对同一角色表、角色数据表或全局表的多次写入在批内复用同一瞬态句柄，
    finish 时一次性冻结并产出新的不可变 GameState，不修改原状态。
    """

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

    def _has_character(self, who: str) -> bool:
        if self._chars_mut is not None:
            return who in self._chars_mut
        return who in self._base.characters

    def _base_character(self, who: str) -> Character:
        if self._chars_mut is not None:
            if who not in self._chars_mut:
                raise RuntimeError(f"{who} is not in the game")
            return self._chars_mut[who]
        if who not in self._base.characters:
            raise RuntimeError(f"{who} is not in the game")
        return self._base.characters[who]

    def action_of(self, who: str) -> Action:
        """读取批次内角色 who 当前最新的行动"""
        act = self._char_actions.get(who)
        if act is not None:
            return act
        return self._base_character(who).action

    def value(self, who: str | None, key: str) -> JSON:
        """读取批次内指定键当前最新的值，缺失时为 None"""
        if who is None:
            if self._data_mut is not None:
                return self._data_mut.get(key)
            return self._base.data.get(key)
        char_mut = self._char_data_muts.get(who)
        if char_mut is not None:
            return char_mut.get(key)
        return self._base_character(who).data.get(key)

    def set_value(self, who: str | None, key: str, new: JSON) -> None:
        """在当前批次内写入一项数据，冻结后存入"""
        if not isinstance(key, str):
            raise TypeError(f"JSON key {key!r} is not a str")
        item = frozen(new)
        if who is None:
            if self._data_mut is None:
                self._data_mut = self._base.data.mutate()
            self._data_mut[key] = item
            return
        char_mut = self._char_data_muts.get(who)
        if char_mut is None:
            char_mut = self._base_character(who).data.mutate()
            self._char_data_muts[who] = char_mut
        char_mut[key] = item

    def set_action(self, who: str, act: Action) -> None:
        """在当前批次内更新角色 who 的行动"""
        self._base_character(who)
        self._char_actions[who] = act

    def add_character(
        self, who: str, act: Action, data: Mapping[str, JSON]
    ) -> None:
        """在当前批次内加入新角色"""
        if self._has_character(who):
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
        """
        一次性冻结所有瞬态写入并产出新的 GameState；无改动时原样返回起点状态
        Return arguments:
        GameState -- 提交后的不可变状态
        """
        if not self.dirty:
            return self._base
        data_only_chars = (
            self._chars_mut is None
            and not self._char_actions
            and bool(self._char_data_muts)
        )
        touched = set(self._char_data_muts) | set(self._char_actions)
        if touched:
            if self._chars_mut is None:
                self._chars_mut = self._base.characters.mutate()
            for who in touched:
                current = self._chars_mut[who]
                act = self._char_actions.get(who, current.action)
                char_mut = self._char_data_muts.get(who)
                data = (
                    char_mut.finish() if char_mut is not None else current.data
                )
                self._chars_mut[who] = Character(act, data)
        characters = (
            self._chars_mut.finish()
            if self._chars_mut is not None
            else self._base.characters
        )
        if data_only_chars and _data_only_frames:
            _record_data_only_chars(self._base.characters, characters)
        data = (
            self._data_mut.finish()
            if self._data_mut is not None
            else self._base.data
        )
        return GameState(self._base.clock, characters, data)
