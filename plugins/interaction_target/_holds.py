"""
互动占位内部纯函数辅助（_holds）
==============================
承载多发起者互动占位（interaction_target.held_by）的纯快照查询、两步式效果构造、
规则归约辅助、陈旧占位判定与索引构建逻辑；所有内核钩子与规则装饰器均位于顶层包。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from Script.Kernel import core
from plugins.interaction_target._ops import (
    build_holding,
    compute_hold_duration,
    decode_holders_raw,
    holders_add,
    holders_remove,
    holders_remove_many,
    normalize_id,
    require_char_id,
)

HELD_BY_KEY = "interaction_target.held_by"
""" 角色数据中记录当前占位发起者集合的私有命名空间规则归属键 """
HOLDING_INDEX_KEY = "interaction_target.holding"
""" GameState.index 中维护的 initiator -> 被占位目标升序元组反向索引键 """
BUILD_HOLD_ACTION_HOOK = "interaction_target.BuildHoldAction"
""" 构造受占位角色被动等待行动的内核洋葱钩子点名 """
HOLD_ACTION_ID = "interaction_target.hold"
""" 默认被动等待行动标识（无 action_end，不污染行动历史） """
STALE_HOLD_EVENT = "interaction_target.ReleaseStaleHolds"
""" 占位发起者移除或无收尾行动结束时清理占位并按需打断的内核事件名 """


def holders_of(game: core.GameState, target: str) -> tuple[str, ...]:
    """在显式快照上以 O(1) 查询当前占位 target 的发起者升序元组。"""
    if not isinstance(target, str):
        return ()
    char = game.characters.get(target)
    if char is None:
        return ()
    return decode_holders_raw(char.data.get(HELD_BY_KEY))


def is_held(game: core.GameState, target: str) -> bool:
    """在显式快照上判断 target 当前是否被至少一名发起者占位。"""
    return bool(holders_of(game, target))


def holding_of(game: core.GameState, initiator: str) -> tuple[str, ...]:
    """在显式快照上查询 initiator 当前占位的全部目标角色升序元组。"""
    init_key = normalize_id(initiator)
    if init_key is None:
        return ()
    by_holder = core.index_value(game, HOLDING_INDEX_KEY)
    if isinstance(by_holder, Mapping):
        bucket = by_holder.get(init_key)
        if isinstance(bucket, tuple):
            return cast(tuple[str, ...], bucket)
        return ()
    return tuple(
        sorted(
            target
            for target, char in game.characters.items()
            if init_key in decode_holders_raw(char.data.get(HELD_BY_KEY))
        )
    )


def engage_hold(initiator: str, target: str) -> core.Effects:
    """构造两步式互动占位效果：记录 initiator 到 target 占位集并打断 target，不直接启行动。"""
    init_key = require_char_id(initiator, "initiator")
    target_key = require_char_id(target, "target")
    if init_key == target_key:
        raise ValueError("initiator cannot hold self")
    return (
        core.Change(target_key, HELD_BY_KEY, "add", init_key),
        core.Interrupt(target_key),
    )


def release_hold(
    game: core.GameState, initiator: str, target: str
) -> core.Effects:
    """基于快照显式释放 initiator 对 target 的占位；若成为最后一位占位者则同时打断 target。"""
    init_key = require_char_id(initiator, "initiator")
    target_key = require_char_id(target, "target")
    current = holders_of(game, target_key)
    if init_key not in current:
        return ()
    remaining = holders_remove(current, init_key)
    remove_change = core.Change(target_key, HELD_BY_KEY, "remove", init_key)
    if not remaining:
        return (remove_change, core.Interrupt(target_key))
    return (remove_change,)


def default_hold_action(
    game: core.GameState, who: str, holders: tuple[str, ...]
) -> core.Action:
    """按活跃占位者最大剩余时长构造默认被动等待行动。"""
    who_key = require_char_id(who, "who")
    end_times = [
        char.action.end_time
        for holder in holders
        if (char := game.characters.get(holder)) is not None
        and char.action.status is core.ActionStatus.IN_PROGRESS
    ]
    duration = compute_hold_duration(game.clock, end_times)
    return core.Action(who_key, HOLD_ACTION_ID, None, game.clock, duration)


def rebuild_holding_index(game: core.GameState) -> core.GameState:
    """基于活跃角色的私有占位集合重建 holding 反向索引。"""
    pairs = [
        (target, holders)
        for target, char in game.characters.items()
        if (holders := decode_holders_raw(char.data.get(HELD_BY_KEY)))
    ]
    return core.with_index(game, HOLDING_INDEX_KEY, build_holding(pairs))


def reduce_held_by_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """归约单条 interaction_target.held_by 规则变更并返回新快照。"""
    if change.who is None:
        raise ValueError(f"{HELD_BY_KEY} requires a character key")
    if change.who not in game.characters:
        return game
    raw = game.characters[change.who].data.get(HELD_BY_KEY)
    current = decode_holders_raw(raw)
    if change.op == "add":
        initiator = require_char_id(change.operand, "initiator")
        if initiator == change.who:
            raise ValueError("initiator cannot hold self")
        updated = holders_add(current, initiator)
    elif change.op == "remove":
        initiator = require_char_id(change.operand, "initiator")
        updated = holders_remove(current, initiator)
    elif change.op == "remove_many":
        if not isinstance(change.operand, tuple | list):
            raise TypeError("remove_many operand must be a sequence of str")
        rem = tuple(
            require_char_id(item, "initiator") for item in change.operand
        )
        updated = holders_remove_many(current, rem)
    elif change.op == "clear":
        updated = ()
    else:
        raise ValueError(f"unsupported {HELD_BY_KEY} op {change.op!r}")
    stored: core.JSON = updated if updated else None
    if raw == stored:
        return game
    return core.with_value(game, change.who, HELD_BY_KEY, stored)


def find_stale_holders(
    game: core.GameState, who: str
) -> tuple[str, tuple[str, ...]] | None:
    """检查 who 的占位者中已离场或已结束无收尾行动的发起者列表。"""
    holders = holders_of(game, who)
    if not holders:
        return None
    stale: list[str] = []
    for holder in holders:
        char = game.characters.get(holder)
        if char is None:
            stale.append(holder)
            continue
        act = char.action
        if act.status is core.ActionStatus.IN_PROGRESS:
            if act.start + act.duration <= game.clock and not core.has_end(act):
                stale.append(holder)
            continue
        if not act.end_settled and core.has_end(act):
            continue
        stale.append(holder)
    return (who, tuple(stale)) if stale else None


def build_end_action_release_effects(
    state: core.GameState,
    initiator: str,
    effects: core.Effects,
) -> core.Effects:
    """计算 initiator 结束行动后需要追加的占位清理与按需打断效果。"""
    needs_preview = any(
        isinstance(eff, core.RemoveCharacter)
        or (isinstance(eff, core.Change) and eff.key == HELD_BY_KEY)
        for eff in effects
    )
    effective = core.preview(state, effects) if needs_preview else state
    targets = holding_of(effective, initiator)
    if not targets:
        return effects
    extra: list[core.Effect] = []
    for target in targets:
        current = holders_of(effective, target)
        if initiator not in current:
            continue
        remaining = holders_remove(current, initiator)
        extra.append(core.Change(target, HELD_BY_KEY, "remove", initiator))
        if not remaining:
            extra.append(core.Interrupt(target))
    return (*effects, *extra) if extra else effects
