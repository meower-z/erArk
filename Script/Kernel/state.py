"""
内核持久化状态与批量提交
========================
以不可变持久化映射（immutables.Map）统一保存整棵游戏状态 JSON 树中的全部映射
（含角色表、角色数据、全局数据与任意深度嵌套映射），
提供单键更新、批量全局更新与单步瞬态批量提交（StateBatch），
使每步状态提交开销仅随本步改动条目增长，并保持旧快照完全不可变。
"""

import weakref
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum, StrEnum
from fractions import Fraction
from typing import TYPE_CHECKING, Any, TypeGuard, cast

from immutables import Map, MapMutation

from Script.Kernel._native import load_native

type _Scalar = None | bool | int | float | Fraction | str
type JSON = _Scalar | tuple[JSON, ...] | Mapping[str, JSON]
type Data = Mapping[str, JSON]
type StateData = Map[str, JSON]
type Characters = Map[str, Character]

_rust = load_native()
_RUST_MAP: type[Any] | None = None if _rust is None else _rust.PersistentMap
_RUST_CHARACTERS: type[Any] | None = (
    None if _rust is None else _rust.PersistentCharacters
)
_RUST_ACTION: type[Any] | None = None if _rust is None else _rust.Action
_RUST_CHARACTER: type[Any] | None = None if _rust is None else _rust.Character
_RUST_GAME_STATE: type[Any] | None = None if _rust is None else _rust.GameState
_RUST_DIFF_MAP_KEYS: Any = None if _rust is None else _rust.diff_map_keys
_MISSING = object()
PersistentMap: type[Any] = Map if _RUST_MAP is None else _RUST_MAP
""" 内核当前生效的持久化映射实现（加载 Rust 扩展时为 _erark_rust.PersistentMap，否则为 immutables.Map） """
PERSISTENT_MAP_TYPES: tuple[type[Any], ...] = (
    (Map,) if _RUST_MAP is None else (_RUST_MAP, Map)
)
""" 内核识别为不可变持久化映射的类型元组 """
_FAST_MAP_TYPES: tuple[type[Any], ...] = (
    (dict, Map) if _RUST_MAP is None else (_RUST_MAP, dict, Map)
)
_NON_MAP_TYPES: frozenset[type[Any]] = frozenset(
    (type(None), bool, int, float, str, tuple, list, Fraction)
)


def is_persistent_map(value: object) -> TypeGuard[Map[str, Any]]:
    """判断给定对象是否为内核持久化映射实例（Rust PersistentMap 或 immutables.Map）"""
    kind = type(value)
    return kind is Map or (_RUST_MAP is not None and kind is _RUST_MAP)


def is_mapping(value: object) -> TypeGuard[Mapping[str, Any]]:
    """O(1) 判断给定对象是否为映射（优先具体类型直判，避免热路径触发 ABC 检查）"""
    kind = type(value)
    if kind in _FAST_MAP_TYPES:
        return True
    if kind in _NON_MAP_TYPES:
        return False
    return isinstance(value, Mapping)


def is_characters_map(value: object) -> bool:
    """判断给定对象是否为内核持久化角色表实例（Rust PersistentCharacters 或 immutables.Map）"""
    kind = type(value)
    return kind is Map or (
        _RUST_CHARACTERS is not None and kind is _RUST_CHARACTERS
    )


def map_identity(mapping: object) -> int:
    """返回持久化映射底层结构的唯一标识（Rust 映射/角色表走 identity_id，其余走对象 id）"""
    kind = type(mapping)
    if (_RUST_MAP is not None and kind is _RUST_MAP) or (
        _RUST_CHARACTERS is not None and kind is _RUST_CHARACTERS
    ):
        raw: Any = mapping
        return int(raw.identity_id())
    return id(mapping)


def same_map(left: object, right: object) -> bool:
    """O(1) 判断两个持久化映射或角色表是否共享同一底层不可变结构"""
    if left is right:
        return True
    lk = type(left)
    if lk is not type(right):
        return False
    if (_RUST_MAP is not None and lk is _RUST_MAP) or (
        _RUST_CHARACTERS is not None and lk is _RUST_CHARACTERS
    ):
        lraw: Any = left
        rraw: Any = right
        return bool(lraw.identity_id() == rraw.identity_id())
    return False


def same_character(left: object, right: object) -> bool:
    """O(1) 判断两个角色快照是否共享同一底层不可变结构"""
    if left is right:
        return True
    if (
        _RUST_CHARACTER is not None
        and type(left) is _RUST_CHARACTER
        and type(right) is _RUST_CHARACTER
    ):
        return bool(
            cast(Any, left).identity_id() == cast(Any, right).identity_id()
        )
    return False


class _DeleteSentinel:
    """持久化映射局部更新时表示删除指定子键的哨兵类型"""

    __slots__ = ()

    def __repr__(self) -> str:
        return "DELETE"


DELETE = _DeleteSentinel()
""" 持久化映射局部更新时用于删除指定子键的哨兵值 """
type MapUpdate = Mapping[str, JSON | _DeleteSentinel]

_ATOMS = frozenset((type(None), bool, int, float, Fraction, str))
""" 冻结时原样沿用的标量类型 """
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
    if _RUST_MAP is not None and type(mapping) is _RUST_MAP:
        return mapping
    ident = id(mapping)
    ref = _VERIFIED_MAPS.get(ident)
    if ref is None or ref() is not mapping:
        _VERIFIED_MAPS[ident] = _MapRef(mapping, ident)
    return mapping


def _is_verified_map(value: object) -> bool:
    if _RUST_MAP is not None and type(value) is _RUST_MAP:
        return True
    if type(value) is not Map:
        return False
    ref = _VERIFIED_MAPS.get(id(value))
    return ref is not None and ref() is value


def _inherit_verified(base: StateData, updated: StateData) -> StateData:
    if _RUST_MAP is not None and type(updated) is _RUST_MAP:
        return updated
    return _mark_verified(updated) if _is_verified_map(base) else updated


EMPTY_DATA: StateData = (
    cast(StateData, _rust.freeze_value({}))
    if _rust is not None
    else _mark_verified(Map())
)
""" 空持久化数据表 """
EMPTY_CHARACTERS: Characters = (
    cast(Characters, _RUST_CHARACTERS())
    if _RUST_CHARACTERS is not None
    else Map()
)
""" 空持久化角色表 """

_data_only_frames: list[dict[int, Characters]] = []


def _record_data_only_chars(
    old_chars: Characters, new_chars: Characters
) -> None:
    old_id, new_id = map_identity(old_chars), map_identity(new_chars)
    for frame in _data_only_frames:
        if old_id in frame:
            frame[new_id] = new_chars


def begin_data_only_scope(characters: Characters) -> dict[int, Characters]:
    """开启纯数据角色表谱系追踪作用域，返回以起点角色表初始化的映射"""
    frame: dict[int, Characters] = {map_identity(characters): characters}
    _data_only_frames.append(frame)
    return frame


def end_data_only_scope(frame: dict[int, Characters]) -> None:
    """结束并弹出对应的纯数据角色表谱系追踪作用域"""
    if not _data_only_frames or _data_only_frames.pop() is not frame:
        raise RuntimeError("data-only character scope mismatch")


class ActionStatus(StrEnum):
    """行动生命周期状态：进行中、正常结束或被提前打断"""

    IN_PROGRESS = "in_progress"
    FINISHED = "finished"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class Action:
    """角色的单个行动：who、action_id、action_data、start/duration 及生命周期状态"""

    who: str
    action_id: str
    action_data: JSON
    start: int
    duration: int
    status: ActionStatus = ActionStatus.IN_PROGRESS
    interrupted_at: int | None = None
    end_settled: bool = False

    def __post_init__(self) -> None:
        """校验行动的时间、状态、打断时刻与收尾标记不变量，拒绝非法组合"""
        if type(self.start) is not int or type(self.duration) is not int:
            raise TypeError("start and duration must be exact int")
        if self.duration < 0:
            raise ValueError("duration must be non-negative")
        if type(self.status) is not ActionStatus:
            raise TypeError("status must be an ActionStatus")
        if type(self.end_settled) is not bool:
            raise TypeError("end_settled must be a bool")
        if self.status is ActionStatus.IN_PROGRESS:
            if self.interrupted_at is not None or self.end_settled:
                raise ValueError(
                    "in_progress action cannot have interrupted_at or end_settled"
                )
        elif self.status is ActionStatus.FINISHED:
            if self.interrupted_at is not None:
                raise ValueError("finished action cannot have interrupted_at")
        else:
            at = self.interrupted_at
            if type(at) is not int:
                raise TypeError(
                    "interrupted action requires int interrupted_at"
                )
            if not (self.start <= at < self.start + self.duration):
                raise ValueError(
                    "interrupted_at must satisfy start <= interrupted_at < start + duration"
                )

    @property
    def end_time(self) -> int:
        """行动的实际结束分钟数：被打断时为 interrupted_at，否则为 start + duration"""
        if (
            self.status is ActionStatus.INTERRUPTED
            and self.interrupted_at is not None
        ):
            return self.interrupted_at
        return self.start + self.duration

    @property
    def elapsed(self) -> int:
        """行动实际持续的分钟数（end_time - start）"""
        return self.end_time - self.start


@dataclass(frozen=True)
class Character:
    """角色：action 为当前的行动，data 为角色的持久化数据表"""

    action: Action
    data: StateData = EMPTY_DATA


@dataclass(frozen=True)
class GameState:
    """游戏状态：clock 当前分钟、characters 持久化角色表、data 持久化全局数据表、index 运行态派生索引表"""

    clock: int
    characters: Characters = EMPTY_CHARACTERS
    data: StateData = EMPTY_DATA
    index: StateData = field(default=EMPTY_DATA, compare=False)

    def __post_init__(self) -> None:
        if type(self.clock) is not int:
            raise TypeError("clock must be exact int")


_PyAction = Action
_PyCharacter = Character
_PyGameState = GameState
if not TYPE_CHECKING and _rust is not None:
    _rust.register_action_status_type(ActionStatus)
    Action = _rust.Action
    Character = _rust.Character
    GameState = _rust.GameState


def _frozen_key(key: object) -> str:
    if type(key) is str:
        return key
    if isinstance(key, Enum) and isinstance(key, str):
        return str.__str__(key)
    raise TypeError(f"JSON key {key!r} is not a str")


def frozen(value: JSON) -> JSON:
    """将 JSON 值递归冻结为不可变持久化表示：所有映射均转为已校验持久化 Map，已校验 Map O(1) 沿用，枚举标量归一化为原生标量"""
    kind = type(value)
    if kind in _ATOMS:
        return value
    if _RUST_MAP is not None:
        if kind is _RUST_MAP:
            return value
        if kind is dict or kind is Map:
            return EMPTY_DATA if not value else cast(JSON, _RUST_MAP(value))
    elif kind is Map or kind is dict:
        return frozen_data(cast(Mapping[str, JSON], value))
    if kind is tuple:
        raw_tuple: Any = value
        if all(type(item) in _ATOMS for item in raw_tuple):
            return raw_tuple
        out = tuple(frozen(x) for x in raw_tuple)
        return (
            out
            if any(a is not b for a, b in zip(out, raw_tuple, strict=True))
            else raw_tuple
        )
    if kind is list:
        return tuple(frozen(item) for item in cast(list[JSON], value))
    if isinstance(value, Mapping):
        return frozen_data(value)
    if isinstance(value, tuple | list):
        return tuple(frozen(item) for item in value)
    if isinstance(value, Enum):
        if isinstance(value, str):
            return str.__str__(value)
        if isinstance(value, int):
            return int.__int__(value)
    raise TypeError(f"{value!r} is not JSON")


def frozen_data(data: Mapping[str, JSON]) -> StateData:
    """将键为字符串的映射递归冻结为已校验持久化 Map；空映射返回 EMPTY_DATA，已校验持久化 Map O(1) 原样沿用"""
    kind = type(data)
    if _RUST_MAP is not None:
        if kind is _RUST_MAP:
            res: Any = data
            return res
        if not data:
            return EMPTY_DATA
        out: Any = _RUST_MAP(data)
        return out
    if kind is Map:
        raw: Any = data
        ref = _VERIFIED_MAPS.get(id(raw))
        if ref is not None and ref() is raw:
            return raw
        if not raw:
            return EMPTY_DATA
        mut: MapMutation[str, JSON] | None = None
        for key, item in raw.items():
            fixed_key = key if type(key) is str else _frozen_key(key)
            fixed = item if type(item) in _ATOMS else frozen(item)
            if fixed_key is not key or fixed is not item:
                mut = raw.mutate() if mut is None else mut
                if fixed_key is not key:
                    del mut[key]
                mut[fixed_key] = fixed
        return _mark_verified(raw if mut is None else mut.finish())
    if not data:
        return EMPTY_DATA
    if kind is dict and all(
        type(k) is str and type(v) in _ATOMS for k, v in data.items()
    ):
        return _mark_verified(Map(data))
    mut = EMPTY_DATA.mutate()
    for key, item in data.items():
        mut[key if type(key) is str else _frozen_key(key)] = (
            item if type(item) in _ATOMS else frozen(item)
        )
    return _mark_verified(mut.finish())


def map_set(base: Mapping[str, JSON], key: str, value: JSON) -> StateData:
    """返回更新持久化映射单键后的已校验 StateData"""
    verified = frozen_data(base)
    if _RUST_MAP is not None:
        return verified.set(key, value)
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
        if _RUST_MAP is not None:
            self._writable()[key] = value
            return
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
    if _RUST_ACTION is not None and type(act) is _RUST_ACTION:
        return cast(Action, cast(Any, act).frozen_copy())
    item = frozen(act.action_data)
    return act if item is act.action_data else replace(act, action_data=item)


def frozen_game(game: GameState) -> GameState:
    """将整份 GameState 的角色表、各角色行动与数据、全局数据与派生索引表冻结为持久化表示"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        return cast(GameState, cast(Any, game).frozen_copy())
    mut = EMPTY_CHARACTERS.mutate()
    for who, char in game.characters.items():
        act = frozen_action(char.action)
        data = frozen_data(char.data)
        mut[who] = (
            char
            if act is char.action and data is char.data
            else Character(act, data)
        )
    return GameState(
        game.clock,
        mut.finish(),
        frozen_data(game.data),
        frozen_data(game.index),
    )


def value(game: GameState, who: str | None, key: str) -> JSON:
    """读取全局（who 为 None）或角色数据中的指定键，缺失时为 None"""
    src = game.data if who is None else game.characters[who].data
    return src.get(key)


def index_value(game: GameState, key: str) -> JSON:
    """读取运行态派生索引表 GameState.index 中的指定键，缺失时为 None"""
    return game.index.get(key)


def with_index(game: GameState, key: str, new: JSON) -> GameState:
    """返回更新一项运行态派生索引后的新状态，仅冻结 new 并按路径共享更新 index 映射"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        return cast(GameState, cast(Any, game).with_index(key, new))
    fixed_key = _frozen_key(key)
    item = frozen(new)
    updated = _inherit_verified(game.index, game.index.set(fixed_key, item))
    return replace(game, index=updated)


def with_value(
    game: GameState, who: str | None, key: str, new: JSON
) -> GameState:
    """返回改了一项数据的新状态，仅冻结 new 并按路径共享更新持久化映射"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        rust_game: Any = game
        if who is not None and not rust_game.contains_character(who):
            raise KeyError(who)
        next_game = cast(GameState, rust_game.with_value(who, key, new))
        if who is not None and _data_only_frames:
            _record_data_only_chars(game.characters, next_game.characters)
        return next_game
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
    """返回更新单个角色当前行动的新状态，同步冻结行动载荷"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        rust_game: Any = game
        if not rust_game.contains_character(who):
            raise KeyError(who)
        return cast(GameState, rust_game.with_action(who, act))
    doer = game.characters[who]
    return replace(
        game,
        characters=game.characters.set(
            who, replace(doer, action=frozen_action(act))
        ),
    )


def with_data(game: GameState, updates: Mapping[str, JSON]) -> GameState:
    """以瞬态批量写入更新多项全局数据并返回新状态"""
    if not updates:
        return game
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        return cast(GameState, cast(Any, game).with_data(updates))
    mut = game.data.mutate()
    for key, item in updates.items():
        mut[_frozen_key(key)] = frozen(item)
    return replace(game, data=_inherit_verified(game.data, mut.finish()))


def apply_map_updates(
    current: JSON, updates: MapUpdate
) -> tuple[StateData, tuple[str, ...], bool]:
    """以 O(k log M) 对持久化映射做一层子键局部更新，返回 (新映射, 改动子键, 是否变更)"""
    if _rust is not None:
        return cast(
            tuple[StateData, tuple[str, ...], bool],
            _rust.apply_map_updates(current, updates, DELETE),
        )
    was_map = type(current) is Map
    base = frozen_data(current) if is_mapping(current) else EMPTY_DATA
    if not updates:
        return base, (), False
    mut: MapMutation[str, JSON] | None = None
    touched: list[str] = []
    for raw_sub, val in updates.items():
        sub = _frozen_key(raw_sub)
        if isinstance(val, _DeleteSentinel):
            if sub in (mut if mut is not None else base):
                mut = base.mutate() if mut is None else mut
                del mut[sub]
                touched.append(sub)
        else:
            item = frozen(val)
            mut = base.mutate() if mut is None else mut
            mut[sub] = item
            touched.append(sub)
    if was_map and mut is None:
        return base, (), False
    return (
        base if mut is None else _mark_verified(mut.finish()),
        tuple(touched),
        True,
    )


def _same_entry(before_val: object, after_val: object) -> bool:
    if before_val is after_val:
        return True
    if before_val is _MISSING or after_val is _MISSING:
        return False
    if type(before_val) is not type(after_val):
        return False
    if same_map(before_val, after_val):
        return True
    if isinstance(before_val, tuple) and isinstance(after_val, tuple):
        return len(before_val) == len(after_val) and all(
            _same_entry(a, b)
            for a, b in zip(before_val, after_val, strict=True)
        )
    return bool(before_val == after_val)


def diff_map_keys(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> tuple[str, ...]:
    """返回两份映射之间增删或值变更的顶层键元组，双方均为 Rust PersistentMap 时走原生快速路径"""
    if before is after:
        return ()
    if (
        _RUST_MAP is not None
        and _RUST_DIFF_MAP_KEYS is not None
        and type(before) is _RUST_MAP
        and type(after) is _RUST_MAP
    ):
        return cast(tuple[str, ...], _RUST_DIFF_MAP_KEYS(before, after))
    return tuple(
        key
        for key in set(before) | set(after)
        if not _same_entry(before.get(key, _MISSING), after.get(key, _MISSING))
    )


def with_map_updates(
    game: GameState, who: str | None, key: str, updates: MapUpdate
) -> GameState:
    """以 O(k log M) 对全局或角色数据中的一层持久化映射做子键局部更新"""
    if not updates:
        return game
    fixed_key = _frozen_key(key)
    current = (
        game.data.get(fixed_key)
        if who is None
        else game.characters[who].data.get(fixed_key)
    )
    updated_map, _, changed = apply_map_updates(current, updates)
    if not changed:
        return game
    return with_value(game, who, fixed_key, updated_map)
