"""
内核状态读写槽追踪
==================
在不修改不可变 GameState 的前提下提供两项纯内核追踪原语：
1. TrackedGameState：只读代理视图，自动记录事件触发函数求值期间读过的时钟、全局键、
   角色存在性、角色行动与角色数据键；
2. 规则写入槽谱系栈与 TrackedStateBatch：在单条 Change 规则执行期间以 O(1) 记录经
   with_value/with_data/with_action/StateBatch 写入的全部状态槽，绕过标准接口时自动回退重建。
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from immutables import Map

from Script.Kernel.scheduler import run_rule_tracked
from Script.Kernel.state import (
    Action,
    Character,
    Characters,
    GameState,
    JSON,
    StateBatch as _StateBatch,
    StateData,
    with_action as _state_with_action,
    with_data as _state_with_data,
    with_value as _state_with_value,
)

type Slot = tuple[str, ...]

CLOCK: Slot = ("clock",)
""" 时钟槽 """
ROSTER: Slot = ("roster",)
""" 角色名册遍历或增删槽 """
GLOBAL_ALL: Slot = ("global_all",)
""" 全局数据表遍历槽 """
UNTRACKED: Slot = ("untracked",)
""" 触发求值发生未追踪读取时的兜底标记槽 """


class _WriteNode:
    """规则写入槽链节点，以 O(1) 链接单次或批量写入"""

    __slots__ = ("prev", "slots")

    def __init__(
        self, prev: "_WriteNode | None", slots: tuple[Slot, ...]
    ) -> None:
        self.prev = prev
        self.slots = slots


type _WriteFrame = dict[int, tuple[GameState, _WriteNode | None]]

_rule_frames: list[_WriteFrame] = []


def _collect_writes(node: _WriteNode | None) -> list[Slot]:
    out: list[Slot] = []
    while node is not None:
        out.extend(node.slots)
        node = node.prev
    return out


def run_rule_all(
    game: GameState,
    send: Callable[[str, tuple[object, ...]], object],
    hook_name: str,
    args: tuple[object, ...],
    track_sched: bool,
    track_writes: bool,
) -> tuple[object, bool, list[Slot] | None]:
    """执行单条 Change 规则并同时以 O(1) 收集调度谱系与写入状态槽"""
    wframe = begin_rule_writes(game) if track_writes else None
    try:
        result, rebuilt = run_rule_tracked(
            game, send, hook_name, args, track_sched
        )
    finally:
        if wframe is not None:
            end_rule_writes(wframe)
    if wframe is None:
        return result, rebuilt, None
    hit = wframe.get(id(result))
    return result, rebuilt, None if hit is None else _collect_writes(hit[1])


def begin_rule_writes(game: GameState) -> _WriteFrame:
    """开启规则写入槽谱系追踪作用域，记录以 game 为起点的状态演化与写入槽"""
    frame: _WriteFrame = {id(game): (game, None)}
    _rule_frames.append(frame)
    return frame


def end_rule_writes(frame: _WriteFrame) -> None:
    """结束并弹出对应的规则写入槽谱系追踪作用域"""
    if not _rule_frames or _rule_frames.pop() is not frame:
        raise RuntimeError("rule write tracking scope mismatch")


def has_rule_frames() -> bool:
    """当前是否处于规则写入槽谱系追踪作用域内"""
    return bool(_rule_frames)


def record_write(old: GameState, new: GameState, slot: Slot) -> None:
    """在所有包含 old 的规则追踪帧里以 O(1) 登记一次单槽写入产生的后继状态"""
    if new is old:
        return
    old_id = id(old)
    new_id = id(new)
    chunk = (slot,)
    for frame in _rule_frames:
        hit = frame.get(old_id)
        if hit is not None:
            frame[new_id] = (new, _WriteNode(hit[1], chunk))


def record_writes(
    old: GameState, new: GameState, slots: Iterable[Slot]
) -> None:
    """在所有包含 old 的规则追踪帧里以 O(1) 链接登记多槽写入产生的后继状态"""
    if new is old:
        return
    old_id = id(old)
    new_id = id(new)
    chunk = tuple(slots)
    for frame in _rule_frames:
        hit = frame.get(old_id)
        if hit is not None:
            frame[new_id] = (
                new,
                _WriteNode(hit[1], chunk) if chunk else hit[1],
            )


def unwrap_game(game: GameState) -> GameState:
    """若传入为只读追踪视图，标记本次求值含未追踪读取并返回底层 GameState"""
    raw: object = game
    if isinstance(raw, TrackedGameState):
        raw.mark_untracked()
        return raw._game
    return game


def with_value(
    game: GameState, who: str | None, key: str, new: JSON
) -> GameState:
    """更新一项状态数据；处于规则追踪期内时以 O(1) 记录对应写入槽"""
    raw = unwrap_game(game)
    result = _state_with_value(raw, who, key, new)
    if _rule_frames:
        record_write(
            raw, result, ("g", key) if who is None else ("c", who, key)
        )
    return result


def with_data(game: GameState, updates: Mapping[str, JSON]) -> GameState:
    """批量更新多项全局数据；处于规则追踪期内时记录全部对应写入槽"""
    raw = unwrap_game(game)
    result = _state_with_data(raw, updates)
    if _rule_frames and updates:
        record_writes(raw, result, (("g", key) for key in updates))
    return result


def with_action(game: GameState, who: str, act: Action) -> GameState:
    """更新单名角色当前行动；处于规则追踪期内时记录对应行动槽"""
    raw = unwrap_game(game)
    result = _state_with_action(raw, who, act)
    if _rule_frames:
        record_write(raw, result, ("a", who))
    return result


class TrackedStateBatch(_StateBatch):
    """兼容 state.StateBatch 的批量构建器，在规则追踪期内自动登记写入槽"""

    __slots__ = ("_tracked_base", "_tracked_slots", "_tracked_roster")

    def __init__(self, base: GameState) -> None:
        """以 base 为起点初始化批量构建器，处于规则追踪期内时开启写入槽记录"""
        raw = unwrap_game(base)
        super().__init__(raw)
        self._tracked_base: GameState = raw
        self._tracked_slots: list[Slot] | None = [] if _rule_frames else None
        self._tracked_roster: bool = False

    def set_value(self, who: str | None, key: str, new: JSON) -> None:
        """在批次内写入一项数据，并在追踪期内记录对应状态槽"""
        super().set_value(who, key, new)
        if self._tracked_slots is not None:
            self._tracked_slots.append(
                ("g", key) if who is None else ("c", who, key)
            )

    def set_action(self, who: str, act: Action) -> None:
        """在批次内更新角色行动，并在追踪期内记录行动槽"""
        super().set_action(who, act)
        if self._tracked_slots is not None:
            self._tracked_slots.append(("a", who))

    def add_character(
        self, who: str, act: Action, data: Mapping[str, JSON]
    ) -> None:
        """在批次内加入新角色并标记存在名册变更"""
        super().add_character(who, act, data)
        self._tracked_roster = True

    def remove_character(self, who: str) -> None:
        """在批次内移除角色并标记存在名册变更"""
        super().remove_character(who)
        self._tracked_roster = True

    def finish(self) -> GameState:
        """提交批次并在规则追踪期内把纯槽写入登记到追踪帧"""
        result = super().finish()
        if (
            self._tracked_slots is not None
            and not self._tracked_roster
            and _rule_frames
        ):
            record_writes(self._tracked_base, result, self._tracked_slots)
        return result


StateBatch = TrackedStateBatch


class _TrackedGlobalMap(Mapping[str, JSON]):
    """全局数据表的只读代理，自动记录读过的全局键与全表遍历"""

    __slots__ = ("_raw", "_reads")

    def __init__(self, raw: StateData, reads: set[Slot]) -> None:
        self._raw = raw
        self._reads = reads

    def __getitem__(self, key: str) -> JSON:
        self._reads.add(("g", key))
        return self._raw[key]

    def get(self, key: str, default: Any = None) -> Any:
        if isinstance(key, str):
            self._reads.add(("g", key))
        return self._raw.get(key, default)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            self._reads.add(("g", key))
        return key in self._raw

    def __iter__(self) -> Iterator[str]:
        self._reads.add(GLOBAL_ALL)
        return iter(self._raw)

    def __len__(self) -> int:
        self._reads.add(GLOBAL_ALL)
        return len(self._raw)

    def __bool__(self) -> bool:
        self._reads.add(GLOBAL_ALL)
        return bool(self._raw)


class _TrackedCharMap(Mapping[str, JSON]):
    """单名角色数据表的只读代理，自动记录读过的角色数据键与全表遍历"""

    __slots__ = ("_who", "_raw", "_reads")

    def __init__(self, who: str, raw: StateData, reads: set[Slot]) -> None:
        self._who = who
        self._raw = raw
        self._reads = reads

    def __getitem__(self, key: str) -> JSON:
        self._reads.add(("c", self._who, key))
        return self._raw[key]

    def get(self, key: str, default: Any = None) -> Any:
        if isinstance(key, str):
            self._reads.add(("c", self._who, key))
        return self._raw.get(key, default)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            self._reads.add(("c", self._who, key))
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

    __slots__ = ("_game", "_reads", "_data", "_characters")

    def __init__(self, game: GameState, reads: set[Slot]) -> None:
        """包装不可变游戏状态 game，将所有读取记录到 reads"""
        self._game = game
        self._reads = reads
        self._data: _TrackedGlobalMap | None = None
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


_FAST_RETURN_TYPES = frozenset((type(None), bool, int, float, str))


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
        val, _TrackedGlobalMap | _TrackedCharMap | _TrackedCharacters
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
    if isinstance(val, dict | Map) and cls in (dict, Map):
        pairs: list[tuple[object, object]] = []
        changed = False
        for k, v in val.items():
            uk = unwrap_value(k)
            uv = unwrap_value(v)
            if uk is not k or uv is not v:
                changed = True
            pairs.append((uk, uv))
        if not changed:
            return val
        return dict(pairs) if cls is dict else Map(pairs)
    return val
