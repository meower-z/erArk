"""
内核状态写入槽谱系追踪与追踪批量构建器
======================================
在规则或派生维护钩子执行期间以 O(1) 链式记录经 with_value、with_data、with_action、
with_map_updates 与 TrackedStateBatch 写入的全部状态槽，绕过标准接口时自动回退重建；
并重导出只读追踪代理视图（read_views）供触发器与内核使用。
"""

from collections.abc import Callable, Iterable, Mapping

from Script.Kernel.read_views import (
    CLOCK as CLOCK,
    GLOBAL_ALL as GLOBAL_ALL,
    INDEX_ALL as INDEX_ALL,
    ROSTER as ROSTER,
    UNTRACKED as UNTRACKED,
    Slot as Slot,
    TrackedGameState as TrackedGameState,
    _TrackedCharacter as _TrackedCharacter,
    _TrackedCharacters as _TrackedCharacters,
    _TrackedCharMap as _TrackedCharMap,
    _TrackedGlobalMap as _TrackedGlobalMap,
    _TrackedSubMap as _TrackedSubMap,
    unwrap_game as unwrap_game,
    unwrap_value as unwrap_value,
)
from Script.Kernel.scheduler import run_rule_tracked
from Script.Kernel.state import (
    JSON,
    Action,
    GameState,
    MapUpdate,
    _frozen_key,
    apply_map_updates as _apply_map_updates,
    is_persistent_map,
    with_action as _state_with_action,
    with_data as _state_with_data,
    with_index as _state_with_index,
    with_value as _state_with_value,
)
from Script.Kernel.state_batch import StateBatch as _StateBatch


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


def with_value(
    game: GameState, who: str | None, key: str, new: JSON
) -> GameState:
    """更新一项状态数据；处于规则追踪期内时以 O(1) 记录对应写入槽"""
    raw = unwrap_game(game)
    fixed_key = _frozen_key(key)
    result = _state_with_value(raw, who, fixed_key, new)
    if _rule_frames:
        record_write(
            raw,
            result,
            ("g", fixed_key) if who is None else ("c", who, fixed_key),
        )
    return result


def with_data(game: GameState, updates: Mapping[str, JSON]) -> GameState:
    """批量更新多项全局数据；处于规则追踪期内时记录全部对应写入槽"""
    raw = unwrap_game(game)
    result = _state_with_data(raw, updates)
    if _rule_frames and updates:
        record_writes(raw, result, (("g", _frozen_key(key)) for key in updates))
    return result


def with_action(game: GameState, who: str, act: Action) -> GameState:
    """更新单名角色当前行动；处于规则追踪期内时记录对应行动槽"""
    raw = unwrap_game(game)
    result = _state_with_action(raw, who, act)
    if _rule_frames:
        record_write(raw, result, ("a", who))
    return result


def with_map_updates(
    game: GameState, who: str | None, key: str, updates: MapUpdate
) -> GameState:
    """以 O(k log M) 对一层持久化映射做子键局部更新，并在追踪期内记录细槽或粗槽"""
    raw = unwrap_game(game)
    if not updates:
        return raw
    fixed_key = _frozen_key(key)
    current = (
        raw.data.get(fixed_key)
        if who is None
        else raw.characters[who].data.get(fixed_key)
    )
    was_map = is_persistent_map(current)
    updated_map, subkeys, changed = _apply_map_updates(current, updates)
    if not changed:
        return raw
    result = _state_with_value(raw, who, fixed_key, updated_map)
    if _rule_frames:
        if who is None and was_map:
            record_writes(
                raw, result, (("gs", fixed_key, sub) for sub in subkeys)
            )
        else:
            record_write(
                raw,
                result,
                ("g", fixed_key) if who is None else ("c", who, fixed_key),
            )
    return result


def with_index(game: GameState, key: str, new: JSON) -> GameState:
    """更新一项运行态派生索引；处于规则追踪期内时以 O(1) 记录对应索引写入槽"""
    raw = unwrap_game(game)
    fixed_key = _frozen_key(key)
    result = _state_with_index(raw, fixed_key, new)
    if _rule_frames:
        record_write(raw, result, ("i", fixed_key))
    return result


def with_index_updates(
    game: GameState, key: str, updates: MapUpdate
) -> GameState:
    """以 O(k log M) 对派生索引表的一层持久化映射做子键局部更新，并在追踪期内记录细槽或粗槽"""
    raw = unwrap_game(game)
    if not updates:
        return raw
    fixed_key = _frozen_key(key)
    current = raw.index.get(fixed_key)
    was_map = is_persistent_map(current)
    updated_map, subkeys, changed = _apply_map_updates(current, updates)
    if not changed:
        return raw
    result = _state_with_index(raw, fixed_key, updated_map)
    if _rule_frames:
        if was_map:
            record_writes(
                raw, result, (("is", fixed_key, sub) for sub in subkeys)
            )
        else:
            record_write(raw, result, ("i", fixed_key))
    return result


class TrackedStateBatch(_StateBatch):
    """兼容 state_batch.StateBatch 的批量构建器，在规则追踪期内自动登记写入槽"""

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
        fixed_key = _frozen_key(key)
        super().set_value(who, fixed_key, new)
        if self._tracked_slots is not None:
            self._tracked_slots.append(
                ("g", fixed_key) if who is None else ("c", who, fixed_key)
            )

    def update_map(self, who: str | None, key: str, updates: MapUpdate) -> None:
        """在批次内对一层持久化映射做子键局部更新，并在追踪期内记录细槽或粗槽"""
        fixed_key, changed, was_map, subkeys = self._update_map(
            who, key, updates
        )
        if changed and self._tracked_slots is not None:
            if who is None and was_map:
                self._tracked_slots.extend(
                    ("gs", fixed_key, sub) for sub in subkeys
                )
            else:
                self._tracked_slots.append(
                    ("g", fixed_key) if who is None else ("c", who, fixed_key)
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
