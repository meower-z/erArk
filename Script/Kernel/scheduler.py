"""
内核离散事件最小堆调度器
========================
在内核运行时上下文里维护三个最小堆与角色版本号表，取代每步 O(N) 扫描全部角色：
- _future：按 (end_time, who, version) 排序，推进时钟时 O(1) 取堆顶；
- _ready_end：按 (who, version) 排序，存放已到期且登记了结束函数的角色；
- _ready_pick：按 (who, version) 排序，存放已到期且可直接选行动的角色。
所有平手顺序均严格按角色键字符串字典序；状态换入、读档或异常回滚时基于 GameState 重建，
从不写入不可变 GameState 快照或存档。存在原生扩展时委托给 Rust ActionSchedulerCore。
"""

from collections.abc import Callable
from dataclasses import replace
from heapq import heapify, heappop, heappush
from typing import Any

from Script.Kernel._native import load_native
from Script.Kernel.state import (
    Action,
    ActionStatus,
    GameState,
    begin_data_only_scope,
    end_data_only_scope,
    map_identity,
)

_rust = load_native()


def run_rule_tracked(
    game: GameState,
    send: Callable[[str, tuple[object, ...]], object],
    hook_name: str,
    args: tuple[object, ...],
    track: bool,
) -> tuple[object, bool]:
    """
    运行单条 Change 规则并以 O(1) 判定调度状态是否保持不变
    Keyword arguments:
    game -- 规则执行前的游戏状态
    send -- 内核钩子派发函数
    hook_name -- 规则钩子点名
    args -- 传给规则的参数元组
    track -- 是否启用纯数据角色表谱系追踪
    Return arguments:
    tuple -- (规则返回值, 需要整表重建调度器时为 True)
    """
    if not track:
        return send(hook_name, args), False
    frame = begin_data_only_scope(game.characters)
    try:
        result = send(hook_name, args)
    finally:
        end_data_only_scope(frame)
    preserved = isinstance(result, GameState) and (
        result is game
        or (
            result.clock == game.clock
            and map_identity(result.characters) in frame
        )
    )
    return result, not preserved


def finished_no_end(game: GameState, who: str, ends: set[str]) -> Action | None:
    """若角色持有自然到期的无结束函数进行中行动，返回其 FINISHED 副本"""
    char = game.characters.get(who)
    if char is None:
        return None
    act = char.action
    if (
        act.status is ActionStatus.IN_PROGRESS
        and act.action_id not in ends
        and act.end_time <= game.clock
    ):
        return replace(act, status=ActionStatus.FINISHED, end_settled=True)
    return None


def _scan_expired_no_end(
    before: GameState, after: GameState, ends: set[str]
) -> tuple[GameState, list[str]]:
    if after.clock <= before.clock:
        return after, []
    mut = None
    expired: list[str] = []
    for who, char in after.characters.items():
        act = char.action
        if (
            not act.end_settled
            and act.status is ActionStatus.IN_PROGRESS
            and act.action_id not in ends
            and before.clock < act.end_time <= after.clock
        ):
            if mut is None:
                mut = after.characters.mutate()
            mut[who] = replace(
                char,
                action=replace(
                    act, status=ActionStatus.FINISHED, end_settled=True
                ),
            )
            expired.append(who)
    if mut is not None:
        after = replace(after, characters=mut.finish())
    return after, expired


class ActionScheduler:
    """基于最小堆与版本号懒删除的纯内核行动调度器，仅存于运行时上下文"""

    __slots__ = (
        "_core",
        "_py_future",
        "_py_ready_end",
        "_py_ready_pick",
        "_versions",
        "_seq",
        "_py_clock",
        "_py_synced_state",
        "_py_ends_ref",
        "_py_ends_len",
    )

    def __init__(self) -> None:
        """初始化空的调度器，待首次查询或换入状态时从 GameState 构建"""
        self._core: Any = None if _rust is None else _rust.ActionSchedulerCore()
        self._py_future: list[tuple[int, str, int]] = []
        self._py_ready_end: list[tuple[str, int]] = []
        self._py_ready_pick: list[tuple[str, int]] = []
        self._versions: dict[str, int] = {}
        self._seq: int = 0
        self._py_clock: int = 0
        self._py_synced_state: GameState | None = None
        self._py_ends_ref: set[str] | None = None
        self._py_ends_len: int = 0

    @property
    def _clock(self) -> int:
        if self._core is not None:
            return int(self._core.clock)
        return self._py_clock

    @_clock.setter
    def _clock(self, value: int) -> None:
        self._py_clock = value

    @property
    def _synced_state(self) -> GameState | None:
        if self._core is not None:
            return self._core.synced_state
        return self._py_synced_state

    @_synced_state.setter
    def _synced_state(self, value: GameState | None) -> None:
        if self._core is not None:
            self._core.synced_state = value
        else:
            self._py_synced_state = value

    @property
    def _ends_ref(self) -> set[str] | None:
        if self._core is not None:
            return self._core.ends_ref
        return self._py_ends_ref

    @_ends_ref.setter
    def _ends_ref(self, value: set[str] | None) -> None:
        if self._core is not None:
            self._core.ends_ref = value
        else:
            self._py_ends_ref = value

    @property
    def _ends_len(self) -> int:
        if self._core is not None:
            return int(self._core.ends_len)
        return self._py_ends_len

    @_ends_len.setter
    def _ends_len(self, value: int) -> None:
        if self._core is not None:
            self._core.ends_len = value
        else:
            self._py_ends_len = value

    @property
    def _future(self) -> list[tuple[int, str, int]]:
        """返回未来堆条目快照，供调试与压缩断言使用"""
        if self._core is not None:
            return self._core.future_entries()
        return self._py_future

    @property
    def _ready_end(self) -> list[tuple[str, int]]:
        """返回待收尾堆条目快照，供调试与压缩断言使用"""
        if self._core is not None:
            return self._core.ready_end_entries()
        return self._py_ready_end

    @property
    def _ready_pick(self) -> list[tuple[str, int]]:
        """返回待选行动堆条目快照，供调试与压缩断言使用"""
        if self._core is not None:
            return self._core.ready_pick_entries()
        return self._py_ready_pick

    def invalidate(self) -> None:
        """清空堆与同步标记，强制下次查询按当前 GameState 重新构建"""
        if self._core is not None:
            self._core.invalidate()
        self._py_future.clear()
        self._py_ready_end.clear()
        self._py_ready_pick.clear()
        self._versions.clear()
        self._seq = 0
        self._synced_state = None
        self._ends_ref = None
        self._ends_len = 0

    def rebuild(self, game: GameState, ends: set[str]) -> None:
        """
        从完整的不可变 GameState 在 O(N) 时间内重建三个最小堆与版本号表
        Keyword arguments:
        game -- 当前游戏状态
        ends -- 已登记结束函数的行动名集合
        """
        clock = game.clock
        if self._core is not None:
            actions = [
                (
                    who,
                    character.action.action_id,
                    character.action.end_time,
                    character.action.end_settled,
                    character.action.status is ActionStatus.IN_PROGRESS,
                )
                for who, character in game.characters.items()
            ]
            self._core.rebuild(clock, ends, actions)
            self._clock = clock
            self._synced_state = game
            self._ends_ref = ends
            self._ends_len = len(ends)
            return
        future: list[tuple[int, str, int]] = []
        ready_end: list[tuple[str, int]] = []
        ready_pick: list[tuple[str, int]] = []
        versions: dict[str, int] = {}
        for who, character in game.characters.items():
            act = character.action
            versions[who] = 1
            if act.end_settled:
                ready_pick.append((who, 1))
            elif act.end_time > clock:
                future.append((act.end_time, who, 1))
            elif act.action_id in ends:
                ready_end.append((who, 1))
            else:
                ready_pick.append((who, 1))
        if future:
            heapify(future)
        if ready_end:
            heapify(ready_end)
        if ready_pick:
            heapify(ready_pick)
        self._py_future = future
        self._py_ready_end = ready_end
        self._py_ready_pick = ready_pick
        self._versions = versions
        self._seq = 1
        self._clock = clock
        self._synced_state = game
        self._ends_ref = ends
        self._ends_len = len(ends)

    def _is_synced(self, game: GameState, ends: set[str]) -> bool:
        return (
            self._synced_state is game
            and self._ends_ref is ends
            and self._ends_len == len(ends)
        )

    def _ensure(self, game: GameState, ends: set[str]) -> None:
        if not self._is_synced(game, ends):
            self.rebuild(game, ends)

    def _push(self, who: str, act: Action, ends: set[str]) -> None:
        ver = self._seq + 1
        self._seq = ver
        self._versions[who] = ver
        if act.end_settled:
            heappush(self._py_ready_pick, (who, ver))
        elif act.end_time > self._clock:
            heappush(self._py_future, (act.end_time, who, ver))
        elif act.action_id in ends:
            heappush(self._py_ready_end, (who, ver))
        else:
            heappush(self._py_ready_pick, (who, ver))

    def _maybe_compact(self, game: GameState, ends: set[str]) -> None:
        total = (
            len(self._py_future)
            + len(self._py_ready_end)
            + len(self._py_ready_pick)
        )
        if total > max(64, len(self._versions) * 4):
            self.rebuild(game, ends)

    def peek_ready_end(self, game: GameState, ends: set[str]) -> str | None:
        """
        返回已到期且需要执行结束函数的角色中字典序最小的角色键，无则返回 None
        Keyword arguments:
        game -- 当前游戏状态
        ends -- 已登记结束函数的行动名集合
        Return arguments:
        str | None -- 字典序最小的待收尾角色键，或 None
        """
        self._ensure(game, ends)
        if self._core is not None:
            return self._core.peek_ready_end()
        heap = self._py_ready_end
        versions = self._versions
        while heap:
            who, ver = heap[0]
            if versions.get(who) == ver:
                return who
            heappop(heap)
        return None

    def peek_ready_pick(self, game: GameState, ends: set[str]) -> str | None:
        """
        返回已到期且可直接选行动的角色中字典序最小的角色键，无则返回 None
        Keyword arguments:
        game -- 当前游戏状态
        ends -- 已登记结束函数的行动名集合
        Return arguments:
        str | None -- 字典序最小的待选行动角色键，或 None
        """
        self._ensure(game, ends)
        if self._core is not None:
            return self._core.peek_ready_pick()
        heap = self._py_ready_pick
        versions = self._versions
        while heap:
            who, ver = heap[0]
            if versions.get(who) == ver:
                return who
            heappop(heap)
        return None

    def next_end(self, game: GameState, ends: set[str]) -> int:
        """
        返回未来堆中最早结束行动的分钟数，角色表为空时抛 ValueError
        Keyword arguments:
        game -- 当前游戏状态
        ends -- 已登记结束函数的行动名集合
        Return arguments:
        int -- 最早结束分钟数
        """
        self._ensure(game, ends)
        if self._core is not None:
            nxt = self._core.next_end()
            if nxt is None:
                raise ValueError("min() iterable argument is empty")
            return int(nxt)
        heap = self._py_future
        versions = self._versions
        while heap:
            end_time, who, ver = heap[0]
            if versions.get(who) == ver:
                return end_time
            heappop(heap)
        raise ValueError("min() iterable argument is empty")

    def on_action_change(
        self,
        before: GameState,
        after: GameState,
        who: str,
        act: Action,
        ends: set[str],
    ) -> None:
        """
        单个角色的当前行动被替换时增量更新版本号与对应最小堆
        Keyword arguments:
        before -- 更新前的游戏状态
        after -- 更新后的游戏状态
        who -- 行动变化的角色键
        act -- 新行动
        ends -- 已登记结束函数的行动名集合
        """
        if not self._is_synced(before, ends):
            self._synced_state = None
            return
        if self._core is not None:
            self._core.on_action_change(
                who,
                act.action_id,
                act.end_time,
                act.end_settled,
                act.status is ActionStatus.IN_PROGRESS,
            )
            self._synced_state = after
            return
        if self._py_ready_end and self._py_ready_end[0][0] == who:
            heappop(self._py_ready_end)
        elif self._py_ready_pick and self._py_ready_pick[0][0] == who:
            heappop(self._py_ready_pick)
        self._push(who, act, ends)
        self._synced_state = after
        self._maybe_compact(after, ends)

    def on_clock_change(
        self, before: GameState, after: GameState, ends: set[str]
    ) -> tuple[GameState, list[str]]:
        """
        时钟变化时将未来堆中所有已到期条目迁入就绪堆，批量收尾自然到期的无结束函数行动；时钟回退时整表重建
        Keyword arguments:
        before -- 时钟变化前的游戏状态
        after -- 时钟变化后的游戏状态
        ends -- 已登记结束函数的行动名集合
        Return arguments:
        tuple[GameState, list[str]] -- (更新后的游戏状态, 本次自然到期的无结束函数角色键列表)
        """
        if not self._is_synced(before, ends):
            self._synced_state = None
            return _scan_expired_no_end(before, after, ends)
        end = after.clock
        if end < self._clock:
            self.rebuild(after, ends)
            return after, []
        self._clock = end
        if self._core is not None:
            expired_no_end: list[str] = self._core.on_clock_change(end)
            if expired_no_end:
                chars = after.characters
                mut = chars.mutate()
                for who in expired_no_end:
                    char = chars[who]
                    mut[who] = replace(
                        char,
                        action=replace(
                            char.action,
                            status=ActionStatus.FINISHED,
                            end_settled=True,
                        ),
                    )
                after = replace(after, characters=mut.finish())
            self._synced_state = after
            return after, expired_no_end
        future = self._py_future
        ready_end = self._py_ready_end
        ready_pick = self._py_ready_pick
        versions = self._versions
        chars = after.characters
        mut = None
        expired_no_end = []
        while future and future[0][0] <= end:
            _, who, ver = heappop(future)
            if versions.get(who) != ver:
                continue
            char = chars[who]
            act = char.action
            if not act.end_settled and act.action_id in ends:
                heappush(ready_end, (who, ver))
            else:
                heappush(ready_pick, (who, ver))
                if (
                    not act.end_settled
                    and act.status is ActionStatus.IN_PROGRESS
                ):
                    if mut is None:
                        mut = chars.mutate()
                    mut[who] = replace(
                        char,
                        action=replace(
                            act,
                            status=ActionStatus.FINISHED,
                            end_settled=True,
                        ),
                    )
                    expired_no_end.append(who)
        if mut is not None:
            after = replace(after, characters=mut.finish())
        self._synced_state = after
        return after, expired_no_end

    def apply_delta(
        self,
        before: GameState,
        after: GameState,
        touched: set[str],
        needs_rebuild: bool,
        ends: set[str],
    ) -> None:
        """
        根据单批效果记录的角色变动与重建标记增量更新调度器
        Keyword arguments:
        before -- 应用效果前的游戏状态
        after -- 应用效果后的游戏状态
        touched -- 受影响的角色键集合，空集合表示仅数据字段变化
        needs_rebuild -- 是否必须放弃增量同步并整表重建
        ends -- 已登记结束函数的行动名集合
        """
        if needs_rebuild or not self._is_synced(before, ends):
            self._synced_state = None
            return
        if not touched:
            self._synced_state = after
            return
        chars = after.characters
        if self._core is not None:
            changed: list[tuple[str, str, int, bool, bool]] = []
            removed: list[str] = []
            for who in touched:
                character = chars.get(who)
                if character is None:
                    removed.append(who)
                else:
                    act = character.action
                    changed.append(
                        (
                            who,
                            act.action_id,
                            act.end_time,
                            act.end_settled,
                            act.status is ActionStatus.IN_PROGRESS,
                        )
                    )
            self._core.apply_delta(changed, removed, None)
            self._synced_state = after
            return
        versions = self._versions
        for who in touched:
            character = chars.get(who)
            if character is None:
                versions.pop(who, None)
            else:
                self._push(who, character.action, ends)
        self._synced_state = after
        self._maybe_compact(after, ends)
