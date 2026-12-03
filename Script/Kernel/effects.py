"""
内核效果与钩子句柄类型
======================
定义内核的不可变效果值类型（StateChange、Change、Interrupt、AddCharacter、RemoveCharacter、Notice）、
输入钩子拦截包装（Intercept）与只由内核循环调用的钩子点句柄（HookOnly）。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from Script.Kernel.read_track import Slot, TrackedStateBatch, run_rule_all
from Script.Kernel.state import EMPTY_DATA, JSON, Action, GameState


@dataclass(frozen=True)
class StateChange:
    """
    直接改一项数据的效果：把 who 的 key 从 old 改为 new，who 为 None 时改全局数据
    old 必须等于当前值，key 不能归某条规则所有
    """

    who: str | None
    key: str
    old: JSON
    new: JSON


@dataclass(frozen=True)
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


@dataclass(frozen=True)
class Intercept[R]:
    """输入钩子返回它时，跳过本体与更里层的钩子，value 代替本体的结果交给外层的输出钩子"""

    value: R


@dataclass(frozen=True)
class AddCharacter:
    """
    加入角色的效果：who 为角色键，data 为初始数据
    新角色的行动是从当前分钟开始、持续 0 分钟的 kernel.Idle
    """

    who: str
    data: Mapping[str, JSON] = EMPTY_DATA


@dataclass(frozen=True)
class RemoveCharacter:
    """移除角色 who 的效果"""

    who: str


@dataclass(frozen=True)
class HookOnly[*Ts, R]:
    """钩子点的句柄，name 为钩子点名：句柄本身不能调用，钩子点由内核循环调用，插件给它挂钩子"""

    name: str


@dataclass(frozen=True)
class Interrupt:
    """打断角色 who 当前行动的效果：行动在当前分钟结束，不晚于原定的结束"""

    who: str


@dataclass(frozen=True)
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


def apply_round(
    game: GameState,
    effects: Effects,
    owners: Mapping[str, str],
    idle_name: str,
    send: Callable[[str, tuple[object, ...]], object],
    track: bool = False,
) -> tuple[GameState, set[str], bool, set[Slot], set[str], bool]:
    """将一批效果应用到不可变 GameState 上，并按需收集调度器与触发器追踪增量"""
    if not effects:
        return game, set(), False, set(), set(), False
    batch = TrackedStateBatch(game)
    touched: set[str] = set()
    needs_rebuild = False
    changed_slots: set[Slot] = set()
    roster_touched: set[str] = set()
    trig_needs_rebuild = False
    for e in effects:
        if isinstance(e, StateChange):
            if e.key in owners:
                raise RuntimeError(f"{e.key} changes only by its owner's rule")
            current = batch.value(e.who, e.key)
            if current != e.old:
                raise RuntimeError(f"{e} does not follow {current!r}")
            batch.set_value(e.who, e.key, e.new)
            if track:
                changed_slots.add(
                    ("g", e.key) if e.who is None else ("c", e.who, e.key)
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
                track and not trig_needs_rebuild,
            )
            if not isinstance(new, GameState):
                raise RuntimeError(f"{e.key}'s rule returned {new!r}")
            needs_rebuild = needs_rebuild or rebuilt
            if track and not trig_needs_rebuild:
                if written is None:
                    trig_needs_rebuild = True
                else:
                    changed_slots.update(written)
            game = new
            batch = TrackedStateBatch(game)
        elif isinstance(e, Interrupt):
            act = batch.action_of(e.who)
            end = min(act.duration, game.clock - act.start)
            batch.set_action(e.who, replace(act, duration=end))
            touched.add(e.who)
            if track:
                changed_slots.add(("a", e.who))
        elif isinstance(e, AddCharacter):
            act = Action(e.who, idle_name, None, game.clock, 0)
            batch.add_character(e.who, act, e.data)
            touched.add(e.who)
            if track:
                roster_touched.add(e.who)
        elif isinstance(e, RemoveCharacter):
            batch.remove_character(e.who)
            touched.add(e.who)
            if track:
                roster_touched.add(e.who)
    return (
        batch.finish(),
        touched,
        needs_rebuild,
        changed_slots,
        roster_touched,
        trig_needs_rebuild,
    )
