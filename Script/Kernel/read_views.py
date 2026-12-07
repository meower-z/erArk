"""
内核事件触发器只读追踪代理视图
==============================
提供 TrackedGameState 及其子代理（全局表、一层持久化子表、角色表、角色对象与角色数据表），
在事件触发函数求值期间自动收集时钟、存在性、细粒度子键、粗粒度整键与整表遍历依赖，
并在求值返回时把代理对象递归解包为底层不可变内核对象。
"""

from collections.abc import Iterator, Mapping
from typing import Any, cast

from immutables import Map

from Script.Kernel.state import (
    JSON,
    PERSISTENT_MAP_TYPES,
    Action,
    Character,
    Characters,
    GameState,
    StateData,
    is_persistent_map,
)

type Slot = tuple[str, ...]

CLOCK: Slot = ("clock",)
""" 时钟槽 """
ROSTER: Slot = ("roster",)
""" 角色名册遍历或增删槽 """
GLOBAL_ALL: Slot = ("global_all",)
""" 全局数据表遍历槽 """
INDEX_ALL: Slot = ("index_all",)
""" 派生索引表遍历槽 """
UNTRACKED: Slot = ("untracked",)
""" 触发求值发生未追踪读取时的兜底标记槽 """

_MISSING = object()
_FAST_RETURN_TYPES = frozenset((type(None), bool, int, float, str))


def _norm_key(key: str) -> str:
    return key if type(key) is str else str.__str__(key)


class _TrackedSubMap(Mapping[str, JSON]):
    """一层持久化 Map（全局数据或派生索引）的只读追踪代理，子键读取仅记细槽，整表操作升级记粗槽"""

    __slots__ = ("_key", "_raw", "_reads", "_coarse_tag", "_sub_tag")

    def __init__(
        self,
        key: str,
        raw: StateData,
        reads: set[Slot],
        coarse_tag: str = "g",
        sub_tag: str = "gs",
    ) -> None:
        self._key = key
        self._raw = raw
        self._reads = reads
        self._coarse_tag = coarse_tag
        self._sub_tag = sub_tag

    def __getitem__(self, sub: str) -> JSON:
        fixed = _norm_key(sub)
        self._reads.add((self._sub_tag, self._key, fixed))
        return self._raw[fixed]

    def get(self, sub: str, default: Any = None) -> Any:
        if isinstance(sub, str):
            fixed = _norm_key(sub)
            self._reads.add((self._sub_tag, self._key, fixed))
            return self._raw.get(fixed, default)
        return self._raw.get(sub, default)

    def __contains__(self, sub: object) -> bool:
        if isinstance(sub, str):
            fixed = _norm_key(sub)
            self._reads.add((self._sub_tag, self._key, fixed))
            return fixed in self._raw
        return sub in self._raw

    def __iter__(self) -> Iterator[str]:
        self._reads.add((self._coarse_tag, self._key))
        return iter(self._raw)

    def __len__(self) -> int:
        self._reads.add((self._coarse_tag, self._key))
        return len(self._raw)

    def __bool__(self) -> bool:
        self._reads.add((self._coarse_tag, self._key))
        return bool(self._raw)

    def __eq__(self, other: object) -> bool:
        self._reads.add((self._coarse_tag, self._key))
        if isinstance(other, _TrackedSubMap):
            other._reads.add((other._coarse_tag, other._key))
            return self._raw == other._raw
        if isinstance(other, PERSISTENT_MAP_TYPES):
            return self._raw == other
        return NotImplemented

    def __hash__(self) -> int:
        self._reads.add((self._coarse_tag, self._key))
        return hash(self._raw)

    def __repr__(self) -> str:
        self._reads.add((self._coarse_tag, self._key))
        return repr(self._raw)


class _TrackedGlobalMap(Mapping[str, JSON]):
    """顶层持久化映射（全局数据或派生索引）的只读代理，持久化 Map 值返回细粒度子表代理，其余值记录粗槽"""

    __slots__ = (
        "_raw",
        "_reads",
        "_coarse_tag",
        "_present_tag",
        "_sub_tag",
        "_all_slot",
    )

    def __init__(
        self,
        raw: StateData,
        reads: set[Slot],
        coarse_tag: str = "g",
        present_tag: str = "gp",
        sub_tag: str = "gs",
        all_slot: Slot = GLOBAL_ALL,
    ) -> None:
        self._raw = raw
        self._reads = reads
        self._coarse_tag = coarse_tag
        self._present_tag = present_tag
        self._sub_tag = sub_tag
        self._all_slot = all_slot

    def __getitem__(self, key: str) -> JSON:
        fixed = _norm_key(key)
        val = self._raw.get(fixed, _MISSING)
        if val is _MISSING:
            self._reads.add((self._coarse_tag, fixed))
            raise KeyError(key)
        if is_persistent_map(val):
            self._reads.add((self._present_tag, fixed))
            return _TrackedSubMap(
                fixed,
                val,
                self._reads,
                self._coarse_tag,
                self._sub_tag,
            )
        self._reads.add((self._coarse_tag, fixed))
        return cast(JSON, val)

    def get(self, key: str, default: Any = None) -> Any:
        if not isinstance(key, str):
            return self._raw.get(key, default)
        fixed = _norm_key(key)
        val = self._raw.get(fixed, _MISSING)
        if val is _MISSING:
            self._reads.add((self._coarse_tag, fixed))
            return default
        if is_persistent_map(val):
            self._reads.add((self._present_tag, fixed))
            return _TrackedSubMap(
                fixed,
                val,
                self._reads,
                self._coarse_tag,
                self._sub_tag,
            )
        self._reads.add((self._coarse_tag, fixed))
        return val

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return key in self._raw
        fixed = _norm_key(key)
        val = self._raw.get(fixed, _MISSING)
        if val is _MISSING:
            self._reads.add((self._coarse_tag, fixed))
            return False
        self._reads.add(
            (self._present_tag, fixed)
            if is_persistent_map(val)
            else (self._coarse_tag, fixed)
        )
        return True

    def __iter__(self) -> Iterator[str]:
        self._reads.add(self._all_slot)
        return iter(self._raw)

    def __len__(self) -> int:
        self._reads.add(self._all_slot)
        return len(self._raw)

    def __bool__(self) -> bool:
        self._reads.add(self._all_slot)
        return bool(self._raw)


class _TrackedCharMap(Mapping[str, JSON]):
    """单名角色数据表的只读代理，自动记录读过的角色数据键与全表遍历"""

    __slots__ = ("_who", "_raw", "_reads")

    def __init__(self, who: str, raw: StateData, reads: set[Slot]) -> None:
        self._who = who
        self._raw = raw
        self._reads = reads

    def __getitem__(self, key: str) -> JSON:
        self._reads.add(("c", self._who, _norm_key(key)))
        return self._raw[key]

    def get(self, key: str, default: Any = None) -> Any:
        if isinstance(key, str):
            self._reads.add(("c", self._who, _norm_key(key)))
        return self._raw.get(key, default)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            self._reads.add(("c", self._who, _norm_key(key)))
        return key in self._raw

    def __iter__(self) -> Iterator[str]:
        self._reads.add(("ca", self._who))
        return iter(self._raw)

    def __len__(self) -> int:
        self._reads.add(("ca", self._who))
        return len(self._raw)

    def __bool__(self) -> bool:
        self._reads.add(("ca", self._who))
        return bool(self._raw)


class _TrackedCharacter:
    """单名角色的只读代理，自动记录行动与角色数据读取"""

    __slots__ = ("_who", "_raw", "_reads", "_data")

    def __init__(self, who: str, raw: Character, reads: set[Slot]) -> None:
        self._who = who
        self._raw = raw
        self._reads = reads
        self._data: _TrackedCharMap | None = None

    @property
    def action(self) -> Action:
        """读取角色当前行动并记录行动槽"""
        self._reads.add(("a", self._who))
        return self._raw.action

    @property
    def data(self) -> _TrackedCharMap:
        """返回角色数据表的读追踪代理"""
        if self._data is None:
            self._data = _TrackedCharMap(self._who, self._raw.data, self._reads)
        return self._data

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _TrackedCharacter):
            self._reads.add(("a", self._who))
            self._reads.add(("ca", self._who))
            other._reads.add(("a", other._who))
            other._reads.add(("ca", other._who))
            return self._raw == other._raw
        if isinstance(other, Character):
            self._reads.add(("a", self._who))
            self._reads.add(("ca", self._who))
            return self._raw == other
        return NotImplemented

    def __hash__(self) -> int:
        self._reads.add(("a", self._who))
        self._reads.add(("ca", self._who))
        return hash(self._raw)

    def __repr__(self) -> str:
        self._reads.add(("a", self._who))
        self._reads.add(("ca", self._who))
        return repr(self._raw)


class _TrackedCharacters(Mapping[str, _TrackedCharacter]):
    """角色表的只读代理，自动记录单角色存在查询与名册遍历"""

    __slots__ = ("_raw", "_reads")

    def __init__(self, raw: Characters, reads: set[Slot]) -> None:
        self._raw = raw
        self._reads = reads

    def __getitem__(self, who: str) -> _TrackedCharacter:
        self._reads.add(("e", who))
        return _TrackedCharacter(who, self._raw[who], self._reads)

    def get(self, who: str, default: Any = None) -> Any:
        if isinstance(who, str):
            self._reads.add(("e", who))
        raw = self._raw.get(who)
        if raw is None:
            return default
        return _TrackedCharacter(who, raw, self._reads)

    def __contains__(self, who: object) -> bool:
        if isinstance(who, str):
            self._reads.add(("e", who))
        return who in self._raw

    def __iter__(self) -> Iterator[str]:
        self._reads.add(ROSTER)
        return iter(self._raw)

    def __len__(self) -> int:
        self._reads.add(ROSTER)
        return len(self._raw)

    def __bool__(self) -> bool:
        self._reads.add(ROSTER)
        return bool(self._raw)


class TrackedGameState:
    """GameState 的只读追踪视图，供触发函数求值时自动收集全部已读状态槽"""

    __slots__ = ("_game", "_reads", "_data", "_index", "_characters")

    def __init__(self, game: GameState, reads: set[Slot]) -> None:
        """包装不可变游戏状态 game，将所有读取记录到 reads"""
        self._game = game
        self._reads = reads
        self._data: _TrackedGlobalMap | None = None
        self._index: _TrackedGlobalMap | None = None
        self._characters: _TrackedCharacters | None = None

    @property
    def clock(self) -> int:
        """读取游戏时钟并记录时钟槽"""
        self._reads.add(CLOCK)
        return self._game.clock

    @property
    def data(self) -> _TrackedGlobalMap:
        """返回全局数据表的读追踪代理"""
        if self._data is None:
            self._data = _TrackedGlobalMap(self._game.data, self._reads)
        return self._data

    @property
    def index(self) -> _TrackedGlobalMap:
        """返回运行态派生索引表的读追踪代理"""
        if self._index is None:
            self._index = _TrackedGlobalMap(
                self._game.index,
                self._reads,
                coarse_tag="i",
                present_tag="ip",
                sub_tag="is",
                all_slot=INDEX_ALL,
            )
        return self._index

    def mark_untracked(self) -> None:
        """标记本次触发求值含未追踪读取，令该检查项回退为每步重评"""
        self._reads.add(UNTRACKED)

    @property
    def characters(self) -> _TrackedCharacters:
        """返回角色表的读追踪代理"""
        if self._characters is None:
            self._characters = _TrackedCharacters(
                self._game.characters, self._reads
            )
        return self._characters

    def __eq__(self, other: object) -> bool:
        if isinstance(other, TrackedGameState):
            self.mark_untracked()
            other.mark_untracked()
            return self._game == other._game
        if isinstance(other, GameState):
            self.mark_untracked()
            return self._game == other
        return NotImplemented

    def __hash__(self) -> int:
        self.mark_untracked()
        return hash(self._game)


def unwrap_game(game: GameState) -> GameState:
    """若传入为只读追踪视图，标记本次求值含未追踪读取并返回底层 GameState"""
    raw: object = game
    if isinstance(raw, TrackedGameState):
        raw.mark_untracked()
        return raw._game
    return game


def unwrap_value(val: object) -> object:
    """将触发函数返回值中的只读追踪代理还原为底层不可变内核对象"""
    cls = type(val)
    if cls in _FAST_RETURN_TYPES:
        return val
    if isinstance(val, _TrackedCharacter):
        return val._raw
    if isinstance(val, TrackedGameState):
        return val._game
    if isinstance(
        val,
        _TrackedGlobalMap
        | _TrackedSubMap
        | _TrackedCharMap
        | _TrackedCharacters,
    ):
        return val._raw
    if isinstance(val, tuple | list | frozenset) and cls in (
        tuple,
        list,
        frozenset,
    ):
        out: list[object] = []
        changed = False
        for part in val:
            unwrapped = unwrap_value(part)
            if unwrapped is not part:
                changed = True
            out.append(unwrapped)
        if not changed:
            return val
        if cls is list:
            return out
        return tuple(out) if cls is tuple else frozenset(out)
    if is_persistent_map(val):
        if cls is not Map:
            return val
        pairs: list[tuple[object, object]] = []
        changed = False
        for k, v in val.items():
            uk = unwrap_value(k)
            uv = unwrap_value(v)
            if uk is not k or uv is not v:
                changed = True
            pairs.append((uk, uv))
        return val if not changed else Map(pairs)
    if cls is dict and isinstance(val, dict):
        pairs = []
        changed = False
        for k, v in val.items():
            uk = unwrap_value(k)
            uv = unwrap_value(v)
            if uk is not k or uv is not v:
                changed = True
            pairs.append((uk, uv))
        return val if not changed else dict(pairs)
    return val
