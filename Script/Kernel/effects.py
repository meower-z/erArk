"""
内核效果与钩子句柄类型
======================
定义内核的不可变效果值类型（StateChange、Change、Interrupt、AddCharacter、RemoveCharacter、Notice）、
输入钩子拦截包装（Intercept）与只由内核循环调用的钩子点句柄（HookOnly）。
"""

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any

from Script.Kernel._world_boundary import Boundary, State

from Script.Kernel.commit_hooks import (
    CommitCause,
    CommitHookTable,
    transition_snapshot,
)
from Script.Kernel.read_track import Slot, TrackedStateBatch, run_rule_all
from Script.Kernel.state import (
    EMPTY_DATA,
    JSON,
    Action,
    ActionStatus,
    GameState,
    _frozen_key,
    frozen,
    frozen_game,
    frozen_data,
    is_persistent_map,
)


@dataclass(frozen=True, slots=True)
class StateChange:
    """
    直接改一项数据的效果：把 who 的 key 从 old 改为 new，who 为 None 时改全局数据
    old 必须等于当前值，key 不能归某条规则所有
    """

    who: str | None
    key: str
    old: JSON
    new: JSON


@dataclass(frozen=True, slots=True)
class Change:
    """
    经 key 的所有者规则（rule）应用的效果，who 为 None 时作用于全局数据
    op、operand 与 reason 由那条规则解释
    """

    who: str | None
    key: str
    op: str
    operand: JSON
    reason: JSON = None


@dataclass(frozen=True, slots=True)
class Intercept[R]:
    """输入钩子返回它时，跳过本体与更里层的钩子，value 代替本体的结果交给外层的输出钩子"""

    value: R


@dataclass(frozen=True, slots=True)
class AddCharacter:
    """
    加入角色的效果：who 为角色键，data 为初始数据
    新角色的行动为当前分钟已收尾的 0 分钟 kernel.Idle
    """

    who: str
    data: Mapping[str, JSON] = EMPTY_DATA


@dataclass(frozen=True, slots=True)
class RemoveCharacter:
    """移除角色 who 的效果"""

    who: str


@dataclass(frozen=True)
class HookOnly[*Ts, R]:
    """钩子点的句柄，name 为钩子点名：句柄本身不能调用，钩子点由内核循环调用，插件给它挂钩子"""

    name: str


@dataclass(frozen=True, slots=True)
class Interrupt:
    """打断角色 who 当前进行中的行动：标记为 INTERRUPTED 并记录打断分钟，重复或非进行中时幂等无操作"""

    who: str


@dataclass(frozen=True, slots=True)
class Notice[*Ts]:
    """通知的效果：效果应用之后，内核以 args 调用钩子点 port"""

    port: HookOnly[*Ts, None]
    args: tuple[*Ts]


type Effect = (
    StateChange
    | Change
    | Interrupt
    | AddCharacter
    | RemoveCharacter
    | Notice[*tuple[Any, ...]]
)
type Effects = tuple[Effect, ...]


def is_effect(value: object) -> bool:
    """判断给定对象是否为内核六种效果类型之一"""
    return isinstance(
        value,
        StateChange
        | Change
        | Interrupt
        | AddCharacter
        | RemoveCharacter
        | Notice,
    )


def check_game(game: GameState, actions: Collection[str]) -> GameState:
    """校验换入的 GameState 合法性（整型时钟、已登记行动与合法行动状态）并冻结返回"""
    if not isinstance(game, GameState) or type(game.clock) is not int:
        raise RuntimeError(f"{game!r} is not a GameState with an int clock")
    for who, c in game.characters.items():
        act = c.action
        if (
            not isinstance(who, str)
            or not isinstance(act, Action)
            or act.who != who
        ):
            raise RuntimeError(f"{who!r} holds an action of {act!r}")
        if act.action_id not in actions:
            raise RuntimeError(f"{act.action_id} is not a registered action")
        try:
            act.__post_init__()
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"{who}'s action is invalid: {exc}") from exc
    return frozen_game(game)


def _check_change(
    e: StateChange, owners: Mapping[str, str], current: JSON
) -> None:
    if e.key in owners:
        raise RuntimeError(f"{e.key} changes only by its owner's rule")
    if current != e.old and (
        not isinstance(e.old, Mapping)
        or is_persistent_map(e.old)
        or current != frozen(e.old)
    ):
        raise RuntimeError(f"{e} does not follow {current!r}")


def _interrupted(act: Action, clock: int) -> Action | None:
    if (
        act.status is ActionStatus.IN_PROGRESS
        and act.start <= clock < act.start + act.duration
    ):
        return replace(
            act, status=ActionStatus.INTERRUPTED, interrupted_at=clock
        )
    return None


def _idle(who: str, name: str, clock: int) -> Action:
    return Action(who, name, None, clock, 0, ActionStatus.FINISHED, None, True)


def apply_world_effects(
    current: State, effects: Effects, owners: Mapping[str, str], idle_name: str
) -> bool:
    if (
        not isinstance(current, Boundary)
        or current.world.journal.position() != current.position
        or any(isinstance(e, Change) for e in effects)
    ):
        return False
    with current.world.transaction() as w:
        for e in effects:
            if isinstance(e, Notice):
                continue
            if isinstance(e, AddCharacter):
                if w.has_character(e.who):
                    raise RuntimeError(f"{e.who} is already in the game")
                w.add_character(e.who, _idle(e.who, idle_name, w.clock))
                for key, item in frozen_data(e.data).items():
                    w.set_table(e.who, key, item)
                continue
            if e.who is not None and not w.has_character(e.who):
                raise RuntimeError(f"{e.who} is not in the game")
            if isinstance(e, StateChange):
                value = (
                    w.get_table(e.who, e.key)
                    if w.has_table(e.who, e.key)
                    else None
                )
                _check_change(e, owners, value)
                w.set_table(e.who, _frozen_key(e.key), frozen(e.new))
            elif isinstance(e, Interrupt):
                act = _interrupted(w.action(e.who), w.clock)
                if act is not None:
                    w.set_action(e.who, act)
            elif isinstance(e, RemoveCharacter):
                w.remove_character(e.who)
    return True


def apply_round(
    game: GameState,
    effects: Effects,
    owners: Mapping[str, str],
    idle_name: str,
    send: Callable[[str, tuple[object, ...]], object],
    track: bool = False,
    commit_hooks: CommitHookTable | None = None,
    *,
    cause: CommitCause = "direct",
) -> tuple[GameState, set[str], bool, set[Slot], set[str], bool]:
    """将一批效果应用到不可变 GameState 上，执行命中的提交期维护钩子并收集追踪增量"""
    if not effects:
        return game, set(), False, set(), set(), False
    round_before = game
    has_maintainers = commit_hooks is not None and commit_hooks.has_loaded()
    collect_delta = track or has_maintainers
    batch = TrackedStateBatch(game)
    touched: set[str] = set()
    needs_rebuild = False
    changed_slots: set[Slot] = set()
    roster_touched: set[str] = set()
    trig_needs_rebuild = False
    for e in effects:
        if isinstance(e, StateChange):
            _check_change(e, owners, batch.value(e.who, e.key))
            fixed_key = _frozen_key(e.key)
            batch.set_value(e.who, fixed_key, e.new)
            if collect_delta:
                changed_slots.add(
                    ("g", fixed_key)
                    if e.who is None
                    else ("c", e.who, fixed_key)
                )
        elif isinstance(e, Change):
            if e.key not in owners:
                raise RuntimeError(f"{e.key} has no owner's rule")
            game = batch.finish()
            new, rebuilt, written = run_rule_all(
                game,
                send,
                f"apply {e.key}",
                (game, e),
                track and not needs_rebuild,
                collect_delta and not trig_needs_rebuild,
            )
            if not isinstance(new, GameState):
                raise RuntimeError(f"{e.key}'s rule returned {new!r}")
            needs_rebuild = needs_rebuild or rebuilt
            if collect_delta and not trig_needs_rebuild:
                if written is None:
                    trig_needs_rebuild = True
                else:
                    changed_slots.update(written)
            game = new
            batch = TrackedStateBatch(game)
        elif isinstance(e, Interrupt):
            act = batch.action_of(e.who)
            if (updated := _interrupted(act, game.clock)) is not None:
                batch.set_action(e.who, updated)
                touched.add(e.who)
                if track:
                    changed_slots.add(("a", e.who))
        elif isinstance(e, AddCharacter):
            act = _idle(e.who, idle_name, game.clock)
            batch.add_character(e.who, act, e.data)
            touched.add(e.who)
            if collect_delta:
                roster_touched.add(e.who)
        elif isinstance(e, RemoveCharacter):
            batch.remove_character(e.who)
            touched.add(e.who)
            if collect_delta:
                roster_touched.add(e.who)
    after = batch.finish()
    after, needs_rebuild, trig_needs_rebuild = transition_snapshot(
        commit_hooks,
        round_before,
        after,
        changed_slots,
        roster_touched,
        needs_rebuild=needs_rebuild,
        trig_needs_rebuild=trig_needs_rebuild,
        track_sched=track,
        track_writes=track,
        cause=cause,
    )
    return (
        after,
        touched,
        needs_rebuild,
        changed_slots,
        roster_touched,
        trig_needs_rebuild,
    )
