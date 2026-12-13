"""
内核事件触发器三表惰性自动读追踪引擎
====================================
在内核运行时上下文里维护三张表，实现全局（global）与按主角（per-protagonist）两类事件触发器的
自动读依赖追踪与按需惰性求值，消除每步对全员角色的 O(N) 重复扫描：
1. _deps：检查项 (事件序号, 主角键或 None) -> 该检查项上次求值读过的状态槽集合；
2. _subs：状态槽 -> 订阅了该槽的检查项集合，字段变动时 O(1) 标脏受影响检查项；
3. _candidates：统一的待查候选集（配最小堆按事件登记序与主角序出队），无独立已触发缓存表。
所有追踪结构均只存在于运行时上下文，绝不写入不可变 GameState 快照或存档。
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from typing import Any, Literal, cast, overload

from Script.Kernel._world_boundary import Boundary, State, has_character
from Script.Kernel.state import GameState
from Script.Kernel.world_views import (
    CLOCK,
    GLOBAL_ALL,
    INDEX_ALL,
    ROSTER,
    UNTRACKED,
    Slot,
    WorldReader,
)

type SendFn = Callable[[str, tuple[object, ...]], object]
type EventScope = Literal["global", "per-protagonist"]
type CheckId = tuple[int, str | None]

ACTIONS_ALL: Slot = ("aa",)
""" 任意角色行动变动槽，供声明 read_actions=True 的全局事件触发器订阅 """


def eval_event(
    name: str,
    spec: "EventSpec | None",
    game: GameState | WorldReader,
    send: SendFn,
) -> object:
    """按事件元数据直接求值整条事件（global 求一次，per-protagonist 按序找首个成立主角）"""
    if spec is None or spec.scope == "global":
        data = send(f"{name}.trigger", (game,))
        if data is False:
            raise RuntimeError(f"{name}'s trigger returned False, not None")
        return data
    chars = (
        cast(Any, game).character_keys()
        if isinstance(game, WorldReader)
        else game.characters
    )
    key_fn = spec.order_key
    ordered = (
        sorted(chars)
        if key_fn is None
        else sorted(chars, key=lambda who: (key_fn(who), who))
    )
    for who in ordered:
        data = send(f"{name}.trigger", (game, who))
        if data is False:
            raise RuntimeError(f"{name}'s trigger returned False, not None")
        if data is not None:
            return data
    return None


@dataclass(frozen=True, slots=True)
class EventSpec:
    """单条内核事件的元数据：事件名、作用域、排序键、优先级与触发函数声明"""

    name: str
    scope: EventScope
    order_key: Callable[[str], Any] | None = None
    priority: int = 0
    trigger: Callable[..., Any] | None = None
    read_tables: tuple[str, ...] = ()
    read_clock: bool = False
    read_actions: bool = False
    read_roster: bool = False

    def __post_init__(self) -> None:
        """校验作用域、平手排序键、精确整数优先级与触发函数声明"""
        if self.scope not in ("global", "per-protagonist"):
            raise ValueError(f"unknown event scope {self.scope!r}")
        if self.order_key is not None and self.scope != "per-protagonist":
            raise ValueError(
                "order_key is only valid for per-protagonist events"
            )
        if type(self.priority) is not int:
            raise TypeError(
                f"event priority must be int, got {type(self.priority).__name__}"
            )
        if self.trigger is not None and not callable(self.trigger):
            raise TypeError("trigger must be callable or None")
        if not isinstance(self.read_tables, tuple) or any(
            type(tbl) is not str for tbl in self.read_tables
        ):
            raise TypeError("read_tables must be a tuple of str")
        if not all(
            isinstance(flag, bool)
            for flag in (self.read_clock, self.read_actions, self.read_roster)
        ):
            raise TypeError(
                "read_clock, read_actions, and read_roster must be bool"
            )


@dataclass(slots=True)
class ActiveEvents(Sequence[str]):
    _names: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self._names)

    @overload
    def __getitem__(self, index: int) -> str: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[str, ...]: ...

    def __getitem__(self, index: int | slice) -> str | tuple[str, ...]:
        return self._names[index]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (list, ActiveEvents)):
            return self._names == tuple(other)
        return NotImplemented


class TriggerTracker:
    """三表惰性自动读追踪事件触发器引擎，仅存于内核运行时上下文"""

    __slots__ = (
        "_deps",
        "_subs",
        "_sub_slots",
        "_index_sub_slots",
        "_ct_keys",
        "_candidates",
        "_heap",
        "_always",
        "_synced_state",
        "_events_snapshot",
        "_specs",
        "_per_protagonist",
    )

    def __init__(self) -> None:
        """初始化空的三表追踪器，待首次找事件时按当前状态与事件表构建"""
        self._deps: dict[CheckId, set[Slot]] = {}
        self._subs: dict[Slot, set[CheckId]] = {}
        self._sub_slots: dict[str, set[Slot]] = {}
        self._index_sub_slots: dict[str, set[Slot]] = {}
        self._ct_keys: set[str] = set()
        self._candidates: set[CheckId] = set()
        self._heap: list[tuple[int, int, Any, str, CheckId]] = []
        self._always: set[CheckId] = set()
        self._synced_state: State | None = None
        self._events_snapshot: tuple[str, ...] = ()
        self._specs: tuple[EventSpec, ...] = ()
        self._per_protagonist: tuple[int, ...] = ()

    def invalidate(self) -> None:
        """清空三表与同步标记，强制下次求值按当前状态重建"""
        self._deps.clear()
        self._subs.clear()
        self._sub_slots.clear()
        self._index_sub_slots.clear()
        self._ct_keys.clear()
        self._candidates.clear()
        self._heap.clear()
        self._always.clear()
        self._synced_state = None
        self._events_snapshot = ()
        self._specs = ()
        self._per_protagonist = ()

    def _is_synced(self, game: State, events: Sequence[str]) -> bool:
        if self._synced_state is not game:
            return False
        if isinstance(events, ActiveEvents):
            return self._events_snapshot is events._names
        return self._events_snapshot == tuple(events)

    def _sort_key(self, event_idx: int, who: str | None) -> Any:
        if who is None:
            return 0
        key_fn = self._specs[event_idx].order_key
        return who if key_fn is None else key_fn(who)

    def _enqueue(self, check_id: CheckId) -> None:
        if check_id in self._candidates:
            return
        self._candidates.add(check_id)
        event_idx, who = check_id
        heappush(
            self._heap,
            (
                -self._specs[event_idx].priority,
                event_idx,
                self._sort_key(event_idx, who),
                "" if who is None else who,
                check_id,
            ),
        )

    def _pop_candidate(self) -> CheckId | None:
        heap = self._heap
        candidates = self._candidates
        while heap:
            _, _, _, _, check_id = heappop(heap)
            if check_id in candidates:
                candidates.remove(check_id)
                return check_id
        return None

    def _maybe_compact(self) -> None:
        if len(self._heap) > max(64, len(self._candidates) * 4):
            self._heap = [
                (
                    -self._specs[cid[0]].priority,
                    cid[0],
                    self._sort_key(cid[0], cid[1]),
                    "" if cid[1] is None else cid[1],
                    cid,
                )
                for cid in self._candidates
            ]
            heapify(self._heap)

    def _mark_slot(self, slot: Slot) -> None:
        subs = self._subs.get(slot)
        if not subs:
            return
        for check_id in subs:
            self._enqueue(check_id)

    def _unsub_slot(self, slot: Slot, check_id: CheckId) -> None:
        bucket = self._subs.get(slot)
        if bucket is None:
            return
        bucket.discard(check_id)
        if not bucket:
            del self._subs[slot]
            if slot[0] == "gs":
                group = self._sub_slots.get(slot[1])
                if group is not None:
                    group.discard(slot)
                    if not group:
                        del self._sub_slots[slot[1]]
            elif slot[0] == "is":
                group = self._index_sub_slots.get(slot[1])
                if group is not None:
                    group.discard(slot)
                    if not group:
                        del self._index_sub_slots[slot[1]]
            elif slot[0] == "ct":
                self._ct_keys.discard(slot[1])

    def _drop_check(self, check_id: CheckId) -> None:
        self._candidates.discard(check_id)
        self._always.discard(check_id)
        old = self._deps.pop(check_id, None)
        if old is None:
            return
        for slot in old:
            self._unsub_slot(slot, check_id)

    def _update_deps(
        self, check_id: CheckId, scope: EventScope, new_reads: set[Slot]
    ) -> None:
        untracked = UNTRACKED in new_reads
        if untracked or (scope == "global" and not new_reads):
            self._always.add(check_id)
            if untracked:
                new_reads = set()
        else:
            self._always.discard(check_id)
        old = self._deps.get(check_id)
        if old == new_reads:
            return
        subs = self._subs
        if old is not None:
            for slot in old - new_reads:
                self._unsub_slot(slot, check_id)
            added = new_reads - old
        else:
            added = new_reads
        for slot in added:
            bucket = subs.get(slot)
            if bucket is None:
                subs[slot] = {check_id}
                if slot[0] == "gs":
                    key = slot[1]
                    group = self._sub_slots.get(key)
                    if group is None:
                        self._sub_slots[key] = {slot}
                    else:
                        group.add(slot)
                elif slot[0] == "is":
                    key = slot[1]
                    group = self._index_sub_slots.get(key)
                    if group is None:
                        self._index_sub_slots[key] = {slot}
                    else:
                        group.add(slot)
                elif slot[0] == "ct":
                    self._ct_keys.add(slot[1])
            else:
                bucket.add(check_id)
        self._deps[check_id] = set(new_reads)

    def rebuild(
        self,
        game: State,
        events: Sequence[str],
        specs: Mapping[str, EventSpec],
    ) -> None:
        """从完整状态与当前事件表重建三表并将全部检查项置入候选集"""
        self._deps.clear()
        self._subs.clear()
        self._sub_slots.clear()
        self._index_sub_slots.clear()
        self._ct_keys.clear()
        self._candidates.clear()
        self._always.clear()
        snapshot = (
            events._names if isinstance(events, ActiveEvents) else tuple(events)
        )
        resolved = tuple(
            specs.get(name, EventSpec(name, "global")) for name in snapshot
        )
        per_p = tuple(
            idx
            for idx, spec in enumerate(resolved)
            if spec.scope == "per-protagonist"
        )
        self._events_snapshot = snapshot
        self._specs = resolved
        self._per_protagonist = per_p
        chars = (
            game.world.character_keys()
            if isinstance(game, Boundary)
            else game.characters
        )
        heap: list[tuple[int, int, Any, str, CheckId]] = []
        candidates = self._candidates
        for idx, spec in enumerate(resolved):
            neg_prio = -spec.priority
            if spec.scope == "global":
                cid: CheckId = (idx, None)
                candidates.add(cid)
                heap.append((neg_prio, idx, 0, "", cid))
            else:
                key_fn = spec.order_key
                for who in chars:
                    cid = (idx, who)
                    candidates.add(cid)
                    heap.append(
                        (
                            neg_prio,
                            idx,
                            who if key_fn is None else key_fn(who),
                            who,
                            cid,
                        )
                    )
        if heap:
            heapify(heap)
        self._heap = heap
        self._synced_state = game

    def on_clock_change(self, before: State, after: State) -> None:
        """时钟变化时仅唤醒订阅了时钟槽的检查项"""
        if self._synced_state is not before:
            self._synced_state = None
            return
        if after.clock != before.clock:
            self._mark_slot(CLOCK)
        self._synced_state = after

    def on_action_change(self, before: State, after: State, who: str) -> None:
        """单角色行动变更时仅唤醒订阅了该角色行动槽的检查项"""
        if self._synced_state is not before:
            self._synced_state = None
            return
        self._mark_slot(("a", who))
        self._mark_slot(ACTIONS_ALL)
        self._synced_state = after

    def apply_delta(
        self,
        before: State,
        after: State,
        changed_slots: set[Slot],
        roster_touched: set[str],
        needs_rebuild: bool,
    ) -> None:
        """按改动槽增量更新候选集。回滚后旧名册可能已失效，变动角色先移除旧检查再按现有名册登记"""
        if needs_rebuild or self._synced_state is not before:
            self._synced_state = None
            return
        if not changed_slots and not roster_touched:
            self._synced_state = after
            return
        global_dirty = False
        index_dirty = False
        char_all_dirty: set[str] = set()
        for slot in changed_slots:
            self._mark_slot(slot)
            tag = slot[0]
            if tag == "g":
                key = slot[1]
                global_dirty = True
                self._mark_slot(("gp", key))
                sub_slots = self._sub_slots.get(key)
                if sub_slots:
                    for sub_slot in sub_slots:
                        self._mark_slot(sub_slot)
            elif tag == "gs":
                global_dirty = True
                self._mark_slot(("g", slot[1]))
            elif tag == "i":
                key = slot[1]
                index_dirty = True
                self._mark_slot(("ip", key))
                sub_slots = self._index_sub_slots.get(key)
                if sub_slots:
                    for sub_slot in sub_slots:
                        self._mark_slot(sub_slot)
            elif tag == "is":
                index_dirty = True
                self._mark_slot(("i", slot[1]))
            elif tag == "c":
                char_all_dirty.add(slot[1])
                self._mark_slot(("ct", slot[2]))
            elif tag == "a":
                self._mark_slot(ACTIONS_ALL)
        if global_dirty:
            self._mark_slot(GLOBAL_ALL)
        if index_dirty:
            self._mark_slot(INDEX_ALL)
        for who in char_all_dirty:
            self._mark_slot(("ca", who))
        if roster_touched:
            self._mark_slot(ROSTER)
            self._mark_slot(ACTIONS_ALL)
            for k in self._ct_keys:
                self._mark_slot(("ct", k))
            for who in roster_touched:
                self._mark_slot(("e", who))
                self._mark_slot(("a", who))
                self._mark_slot(("ca", who))
                for idx in self._per_protagonist:
                    self._drop_check((idx, who))
                if has_character(after, who):
                    for idx in self._per_protagonist:
                        self._enqueue((idx, who))
        self._synced_state = after
        self._maybe_compact()

    def next_firing[S: State](
        self,
        game: S,
        events: Sequence[str],
        specs: Mapping[str, EventSpec],
        eval_check: Callable[
            [EventSpec, str | None, S], tuple[object, set[Slot]]
        ],
    ) -> tuple[CheckId, EventSpec, object] | None:
        """按优先级逐个惰性求值候选集；假则移出，真则立刻停手返回待触发事件"""
        if not self._is_synced(game, events):
            self.rebuild(game, events, specs)
        if self._always:
            for check_id in tuple(self._always):
                self._enqueue(check_id)
        while True:
            check_id = self._pop_candidate()
            if check_id is None:
                return None
            event_idx, who = check_id
            spec = self._specs[event_idx]
            data, reads = eval_check(spec, who, game)
            self._update_deps(check_id, spec.scope, reads)
            if data is not None:
                return check_id, spec, data

    def after_fire(
        self,
        check_id: CheckId,
        spec: EventSpec,
        post_game: State,
        post_data: object,
        post_reads: set[Slot],
    ) -> None:
        """事件结算并完成 EventStillTrue 复查后，用最新状态刷新该检查项的依赖与候选状态"""
        if self._synced_state is not post_game:
            return
        if spec.scope == "per-protagonist" and not has_character(
            post_game, check_id[1]
        ):
            return
        self._update_deps(check_id, spec.scope, post_reads)
        if post_data is None:
            self._candidates.discard(check_id)
        else:
            self._enqueue(check_id)
