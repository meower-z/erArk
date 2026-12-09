"""
交互对象与互动占位外环插件（interaction_target）
==============================================
维护全体角色在不可变 GameState 中的当前交互对象（interaction_target.target）、
基于 character_location 的同地与活跃有效性校验、可豁免的 TargetLeft 自动解绑打断，
并内聚私有命名空间的多发起者互动占位（interaction_target.held_by）、
发起者结束/打断/离场即时释放与被动等待行动构造助手。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native
from plugins import character_location
from plugins.interaction_target._holds import (
    BUILD_HOLD_ACTION_HOOK as BUILD_HOLD_ACTION_HOOK,
    HELD_BY_KEY as HELD_BY_KEY,
    HOLD_ACTION_ID as HOLD_ACTION_ID,
    HOLDING_INDEX_KEY as HOLDING_INDEX_KEY,
    STALE_HOLD_EVENT as STALE_HOLD_EVENT,
    build_end_action_release_effects,
    default_hold_action,
    engage_hold as engage_hold,
    find_stale_holders,
    holders_of as holders_of,
    holding_of as holding_of,
    is_held as is_held,
    rebuild_holding_index as rebuild_holding_index,
    reduce_held_by_change,
    release_hold as release_hold,
)
from plugins.interaction_target._ops import (
    apply_holding_delta,
    apply_targeted_by_delta,
    build_targeted_by,
    holders_remove_many,
    normalize_id,
    normalize_optional_char_id,
    require_char_id,
)

PLUGIN_ID = "interaction_target"
""" 插件逻辑标识 """
TARGET_KEY = "interaction_target.target"
""" 角色数据中记录当前交互对象标识的规则归属键 """
TARGETED_BY_INDEX_KEY = "interaction_target.targeted_by"
""" GameState.index 中维护的 target -> 发起角色升序元组反向索引键 """
IS_COLOCATION_EXEMPT_HOOK = "interaction_target.IsCoLocationExempt"
""" 判定交互双方是否豁免同地约束的内核洋葱钩子点名 """
TARGET_LEFT_EVENT = "interaction_target.TargetLeft"
""" 非自身交互对象离场或失效时自动清目标并打断的内核事件名 """

_rust = load_native()
_RUST_GAME_STATE = _rust.GameState if _rust is not None else None
_pending_ended: list[core.Action] = []


def _is_active_character(game: core.GameState, who: str) -> bool:
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        return game.contains_character(who)
    return who in game.characters


def target_of(game: core.GameState, who: str) -> str | None:
    """在显式快照上以 O(1) 查询角色当前的交互对象标识，缺席或无目标时返回 None。"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        if type(who) is str:
            raw = game.char_value(who, TARGET_KEY)
            return raw if type(raw) is str and raw else normalize_id(raw)
        if not isinstance(who, str):
            return None
        return normalize_id(game.char_value(str.__str__(who), TARGET_KEY))
    if not isinstance(who, str):
        return None
    char = game.characters.get(who)
    if char is None:
        return None
    return normalize_id(char.data.get(TARGET_KEY))


def targeted_by(game: core.GameState, target: str) -> tuple[str, ...]:
    """在显式快照上查询以 target 为交互对象的活跃角色升序元组，未建索引时回退扫描。"""
    norm_target = normalize_id(target)
    if norm_target is None:
        return ()
    by_target = core.index_value(game, TARGETED_BY_INDEX_KEY)
    if isinstance(by_target, Mapping):
        bucket = by_target.get(norm_target)
        if isinstance(bucket, tuple):
            return cast(tuple[str, ...], bucket)
        return ()
    return tuple(
        sorted(
            who
            for who, char in game.characters.items()
            if normalize_id(char.data.get(TARGET_KEY)) == norm_target
        )
    )


def set_target(who: str, target: str | None) -> core.Change:
    """构造将角色 who 的交互对象设为 target（或 None 清空）的规则变更效果。"""
    who_key = require_char_id(who, "who")
    target_key = normalize_optional_char_id(target, "target")
    return core.Change(who_key, TARGET_KEY, "set", target_key)


def clear_target(who: str) -> core.Change:
    """构造清空角色 who 当前交互对象的规则变更效果。"""
    who_key = require_char_id(who, "who")
    return core.Change(who_key, TARGET_KEY, "clear", None)


@core.export(IS_COLOCATION_EXEMPT_HOOK)
def is_colocation_exempt(game: core.GameState, who: str, target: str) -> bool:
    """洋葱钩子点：判定 (who, target) 是否豁免同地约束，默认返回 False。"""
    _ = (game, who, target)
    return False


def validate_target(game: core.GameState, who: str, target: str | None) -> bool:
    """校验 target 对 who 是否为合法交互对象：双方活跃且自身目标、同地或获同地豁免。"""
    who_key = normalize_id(who)
    target_key = normalize_id(target)
    if who_key is None or target_key is None:
        return False
    who_active = _is_active_character(game, who_key)
    if not who_active:
        return False
    target_active = _is_active_character(game, target_key)
    if not target_active:
        return False
    if who_key == target_key:
        return True
    who_loc = character_location.location_of(game, who_key)
    target_loc = character_location.location_of(game, target_key)
    if who_loc is not None and who_loc == target_loc:
        return True
    return bool(is_colocation_exempt(game, who_key, target_key))


@core.action(HOLD_ACTION_ID, native_id="interaction_target.hold")
def hold_action(act: core.Action) -> core.Effects:
    """默认被动等待行动本体：无副作用且无收尾函数。"""
    _ = act
    return ()


@core.export(BUILD_HOLD_ACTION_HOOK)
def build_hold_action(
    game: core.GameState, who: str, holders: tuple[str, ...]
) -> core.Action:
    """洋葱钩子点：为被占位的 who 构造被动等待行动，默认取活跃占位者最大剩余时长。"""
    return default_hold_action(game, who, holders)


def hold_action_for(game: core.GameState, who: str) -> core.Action | None:
    """供 PickNextAction 闸门调用的纯查询助手：角色被占位时构造等待行动，否则返回 None。"""
    holders = holders_of(game, who)
    if not holders:
        return None
    return build_hold_action(game, who, holders)


def rebuild_targeted_by_index(game: core.GameState) -> core.GameState:
    """基于活跃角色的正向交互对象映射重建 targeted_by 反向索引。"""
    pairs = [
        (who, target)
        for who, char in game.characters.items()
        if (target := normalize_id(char.data.get(TARGET_KEY))) is not None
    ]
    return core.with_index(
        game, TARGETED_BY_INDEX_KEY, build_targeted_by(pairs)
    )


def rebuild_indices(game: core.GameState) -> core.GameState:
    """重建 interaction_target 维护的全部非持久化派生索引。"""
    return rebuild_holding_index(rebuild_targeted_by_index(game))


@core.rule(TARGET_KEY, native_id="interaction_target.apply_target")
def apply_target_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """interaction_target.target 所有者规则：处理按角色的 set 与 clear 操作。"""
    if change.who is None:
        raise ValueError(f"{TARGET_KEY} requires a character key")
    if change.who not in game.characters:
        return game
    raw = game.characters[change.who].data.get(TARGET_KEY)
    current = normalize_id(raw)
    if change.op == "clear":
        if raw is None:
            return game
        return core.with_value(game, change.who, TARGET_KEY, None)
    if change.op == "set":
        new_target = normalize_optional_char_id(change.operand, "target")
        if new_target == current and (new_target is not None or raw is None):
            return game
        return core.with_value(game, change.who, TARGET_KEY, new_target)
    raise ValueError(f"unsupported {TARGET_KEY} op {change.op!r}")


@core.rule(HELD_BY_KEY, native_id="interaction_target.apply_held_by")
def apply_held_by_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """interaction_target.held_by 所有者规则：维护受占位角色的升序发起者集合。"""
    return reduce_held_by_change(game, change)


def _target_left_trigger(
    game: core.GameState, who: str
) -> tuple[str, str] | None:
    target = target_of(game, who)
    if target is None or target == who:
        return None
    if validate_target(game, who, target):
        return None
    return (who, target)


@core.event(
    TARGET_LEFT_EVENT,
    _target_left_trigger,
    scope="per-protagonist",
    trigger_native_id="interaction_target.target_left_trigger",
)
def on_target_left(payload: tuple[str, str]) -> core.Effects:
    """非自身交互对象离场、休眠、移除或不再同地且未豁免时，清空目标并打断行动。"""
    who, _target = payload
    return (clear_target(who), core.Interrupt(who))


def _stale_hold_trigger(
    game: core.GameState, who: str
) -> tuple[str, tuple[str, ...]] | None:
    return find_stale_holders(game, who)


@core.event(
    STALE_HOLD_EVENT,
    _stale_hold_trigger,
    scope="per-protagonist",
    trigger_native_id="interaction_target.stale_hold_trigger",
)
def on_release_stale_holds(
    payload: tuple[str, tuple[str, ...]],
) -> core.Effects:
    """清理已移除或已结束无收尾行动的占位发起者，最后一位退出时立即打断受占位角色。"""
    who, stale = payload
    current = holders_of(core.state(), who)
    remaining = holders_remove_many(current, stale)
    change = core.Change(who, HELD_BY_KEY, "remove_many", stale)
    if not remaining:
        return (change, core.Interrupt(who))
    return (change,)


@core.input_hook(
    core.end_action, native_id="interaction_target.capture_ended_action"
)
def _capture_ended_action(act: core.Action) -> tuple[core.Action]:
    _pending_ended.append(act)
    return (act,)


@core.output_hook(
    core.end_action, native_id="interaction_target.release_holds_on_end_action"
)
def _release_holds_on_end_action(effects: core.Effects) -> core.Effects:
    if not _pending_ended:
        return effects
    act = _pending_ended.pop()
    return build_end_action_release_effects(core.state(), act.who, effects)


@core.on_commit(
    char_keys=(TARGET_KEY,),
    roster=True,
    native_id="interaction_target.maintain_targeted_by",
)
def _maintain_targeted_by(
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    touched = set(delta.char_keys.get(TARGET_KEY, ())) | set(
        delta.roster_touched
    )
    if not touched:
        return after
    raw = after.index.get(TARGETED_BY_INDEX_KEY)
    if not kernel_state.is_persistent_map(raw):
        return rebuild_targeted_by_index(after)
    transitions = [
        (who, target_of(before, who), target_of(after, who)) for who in touched
    ]
    updates = apply_targeted_by_delta(raw, transitions)
    if not updates:
        return after
    return core.with_index_updates(after, TARGETED_BY_INDEX_KEY, updates)


@core.on_commit(
    char_keys=(HELD_BY_KEY,),
    roster=True,
    native_id="interaction_target.maintain_holding",
)
def _maintain_holding(
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    touched = set(delta.char_keys.get(HELD_BY_KEY, ())) | set(
        delta.roster_touched
    )
    if not touched:
        return after
    raw = after.index.get(HOLDING_INDEX_KEY)
    if not kernel_state.is_persistent_map(raw):
        return rebuild_holding_index(after)
    transitions = [
        (target, holders_of(before, target), holders_of(after, target))
        for target in touched
    ]
    updates = apply_holding_delta(raw, transitions)
    if not updates:
        return after
    return core.with_index_updates(after, HOLDING_INDEX_KEY, updates)


@core.input_hook(
    core.step_failed, native_id="interaction_target.clear_pending_on_failure"
)
def _clear_pending_on_failure() -> tuple[()]:
    _pending_ended.clear()
    return ()


@core.output_hook(core.reset, native_id="interaction_target.rebuild_on_reset")
def _on_reset(game: core.GameState) -> core.GameState:
    _pending_ended.clear()
    return rebuild_indices(game)


@core.on_unload
def _clear_pending_on_unload() -> None:
    _pending_ended.clear()
    if _rust is not None:
        _rust.interaction_target_clear_pending()


__all__ = [
    "BUILD_HOLD_ACTION_HOOK",
    "HELD_BY_KEY",
    "HOLDING_INDEX_KEY",
    "HOLD_ACTION_ID",
    "IS_COLOCATION_EXEMPT_HOOK",
    "PLUGIN_ID",
    "STALE_HOLD_EVENT",
    "TARGETED_BY_INDEX_KEY",
    "TARGET_KEY",
    "TARGET_LEFT_EVENT",
    "apply_held_by_change",
    "apply_target_change",
    "build_hold_action",
    "clear_target",
    "engage_hold",
    "hold_action",
    "hold_action_for",
    "holders_of",
    "holding_of",
    "is_colocation_exempt",
    "is_held",
    "on_release_stale_holds",
    "on_target_left",
    "rebuild_holding_index",
    "rebuild_indices",
    "rebuild_targeted_by_index",
    "release_hold",
    "set_target",
    "target_of",
    "targeted_by",
    "validate_target",
]
