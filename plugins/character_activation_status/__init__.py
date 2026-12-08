"""
角色在场/激活状态插件
====================
硬依赖仅限事件内核（Script.Kernel.core），不依赖 working_buffer 或任何领域玩法。
守卫“已知角色数据仅存留于内核活跃表或全局离场档案之一”的单点存留不变量，
通过标准内核洋葱钩子点暴露原子 activate/hibernate 操作、显式快照透明读写翻译
与提交期增量维护的规范升序活跃角色查询。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from Script.Kernel import core
from plugins.character_activation_status._ops import (
    ACTIVE_INDEX_KEY as ACTIVE_INDEX_KEY,
    OFFSTAGE_KEY as OFFSTAGE_KEY,
    ActivationStatus as ActivationStatus,
    SingleLocationError as SingleLocationError,
    apply_active_delta,
    apply_offstage_change,
    apply_offstage_park,
    apply_offstage_set_field,
    apply_offstage_unpark,
    check_single_location_raw,
    offstage_table,
    require_archived_entry,
    sort_character_keys,
    validate_character_key,
    validate_field_key,
)


def status_of(state: core.GameState, who: str) -> ActivationStatus:
    """查询角色在给定快照中的激活状态，并守卫单点存留不变量。"""
    key = validate_character_key(who)
    in_active = key in state.characters
    offstage = offstage_table(state)
    in_offstage = offstage is not None and key in offstage
    if in_active and in_offstage:
        raise SingleLocationError(
            f"character {key!r} exists in both active table "
            "and offstage archive"
        )
    if in_active:
        return ActivationStatus.ACTIVE
    if in_offstage:
        return ActivationStatus.HIBERNATED
    return ActivationStatus.ABSENT


def is_active(state: core.GameState, who: str) -> bool:
    """判断角色在给定快照中是否处于内核活跃角色表。"""
    return status_of(state, who) is ActivationStatus.ACTIVE


def is_hibernated(state: core.GameState, who: str) -> bool:
    """判断角色在给定快照中是否处于全局离场休眠档案。"""
    return status_of(state, who) is ActivationStatus.HIBERNATED


def exists(state: core.GameState, who: str) -> bool:
    """判断角色在给定快照中是否存在（活跃或休眠均视为存在）。"""
    return status_of(state, who) is not ActivationStatus.ABSENT


def check_single_location_invariant(state: core.GameState) -> None:
    """校验整份快照满足单点存留不变量，任何角色同时出现在两处时抛出 SingleLocationError。"""
    check_single_location_raw(state.characters, offstage_table(state))


def read_character(state: core.GameState, who: str) -> core.StateData:
    """透明读取角色在给定快照中的完整数据表，无论其处于活跃表还是离场档案。"""
    key = validate_character_key(who)
    status = status_of(state, key)
    if status is ActivationStatus.ACTIVE:
        return state.characters[key].data
    if status is ActivationStatus.HIBERNATED:
        offstage = offstage_table(state)
        assert offstage is not None
        return require_archived_entry(offstage, key)
    raise KeyError(key)


def read_field(
    state: core.GameState,
    who: str,
    key: str,
    default: core.JSON = None,
) -> core.JSON:
    """透明读取角色在给定快照中的单个字段值，缺失时返回 default。"""
    field_key = validate_field_key(key)
    return read_character(state, who).get(field_key, default)


def active_characters(state: core.GameState) -> tuple[str, ...]:
    """返回给定快照中按规范升序排列的活跃角色键元组，优先 O(1) 读取派生索引。"""
    raw = core.index_value(state, ACTIVE_INDEX_KEY)
    if type(raw) is tuple:
        return cast(tuple[str, ...], raw)
    return sort_character_keys(state.characters)


def hibernated_characters(state: core.GameState) -> tuple[str, ...]:
    """返回给定快照中按规范升序排列的休眠角色键元组。"""
    offstage = offstage_table(state)
    if offstage is None:
        return ()
    for who, entry in offstage.items():
        if not isinstance(entry, Mapping):
            raise RuntimeError(
                f"invalid offstage archive: entry for {who!r} must be a Mapping"
            )
    return sort_character_keys(offstage)


def rebuild_active_index(state: core.GameState) -> core.GameState:
    """基于给定快照的活跃角色表重建 GameState.index 升序索引并返回新状态。"""
    return core.with_index(
        state, ACTIVE_INDEX_KEY, sort_character_keys(state.characters)
    )


def translate_write(
    state: core.GameState,
    who: str,
    key: str,
    old: core.JSON,
    new: core.JSON,
) -> core.Effects:
    """按快照将角色字段直写翻译为标准内核效果，对调用方屏蔽活跃/休眠存储位置差异。"""
    char_key = validate_character_key(who)
    field_key = validate_field_key(key)
    status = status_of(state, char_key)
    if status is ActivationStatus.ACTIVE:
        return (core.StateChange(char_key, field_key, old, new),)
    if status is ActivationStatus.HIBERNATED:
        return (
            core.Change(
                None,
                OFFSTAGE_KEY,
                "set_field",
                (char_key, field_key, old, new),
            ),
        )
    raise KeyError(char_key)


def translate_change(
    state: core.GameState,
    who: str,
    key: str,
    op: str,
    operand: core.JSON,
    reason: core.JSON = None,
) -> core.Effects:
    """按快照将规则归属字段的 Change 翻译为标准内核效果，活跃与休眠角色均经归属规则归约。"""
    char_key = validate_character_key(who)
    field_key = validate_field_key(key)
    if type(op) is not str or not op:
        raise TypeError("change op must be a non-empty str")
    if field_key == OFFSTAGE_KEY:
        raise RuntimeError(
            "cannot translate_change targeting the offstage archive key"
        )
    status = status_of(state, char_key)
    if status is ActivationStatus.ACTIVE:
        return (core.Change(char_key, field_key, op, operand, reason),)
    if status is ActivationStatus.HIBERNATED:
        return (
            core.Change(
                None,
                OFFSTAGE_KEY,
                "apply_change",
                (char_key, field_key, op, operand, reason),
            ),
        )
    raise KeyError(char_key)


@core.export("character_activation_status.activate")
def activate(state: core.GameState, who: str) -> core.Effects:
    """标准洋葱钩子点：产出将休眠角色无损迁入内核活跃表的原子效果，已活跃时幂等返回空元组。"""
    char_key = validate_character_key(who)
    status = status_of(state, char_key)
    if status is ActivationStatus.ACTIVE:
        return ()
    if status is ActivationStatus.HIBERNATED:
        offstage = offstage_table(state)
        assert offstage is not None
        char_data = core.frozen_data(require_archived_entry(offstage, char_key))
        return (
            core.Change(None, OFFSTAGE_KEY, "unpark", char_key),
            core.AddCharacter(char_key, char_data),
        )
    raise KeyError(char_key)


@core.export("character_activation_status.hibernate")
def hibernate(state: core.GameState, who: str) -> core.Effects:
    """标准洋葱钩子点：产出将活跃角色无损迁入离场档案的原子效果，已休眠时幂等返回空元组。"""
    char_key = validate_character_key(who)
    status = status_of(state, char_key)
    if status is ActivationStatus.HIBERNATED:
        return ()
    if status is ActivationStatus.ACTIVE:
        char_data = core.frozen_data(state.characters[char_key].data)
        return (
            core.RemoveCharacter(char_key),
            core.Change(None, OFFSTAGE_KEY, "park", (char_key, char_data)),
        )
    raise KeyError(char_key)


@core.rule(OFFSTAGE_KEY)
def apply_offstage(game: core.GameState, change: core.Change) -> core.GameState:
    """离场档案键唯一所有者规则：原子执行 park、unpark、set_field 与 apply_change。"""
    if change.who is not None:
        raise RuntimeError(f"{OFFSTAGE_KEY} is a global key")
    if change.op == "park":
        return apply_offstage_park(game, change.operand)
    if change.op == "unpark":
        return apply_offstage_unpark(game, change.operand)
    if change.op == "set_field":
        return apply_offstage_set_field(game, change.operand)
    if change.op == "apply_change":
        return apply_offstage_change(game, change.operand)
    raise RuntimeError(f"unsupported offstage op {change.op!r}")


@core.on_commit(roster=True)
def maintain_active_index(
    _before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    """提交期守卫变动角色的单点存留不变量并增量维护升序活跃角色索引。"""
    if not delta.roster_touched:
        return after
    offstage = offstage_table(after)
    added: list[str] = []
    removed: list[str] = []
    for who in delta.roster_touched:
        in_active = who in after.characters
        if in_active and offstage is not None and who in offstage:
            raise SingleLocationError(
                f"character {who!r} exists in both active table "
                "and offstage archive"
            )
        if in_active:
            added.append(who)
        else:
            removed.append(who)
    raw = after.index.get(ACTIVE_INDEX_KEY)
    if type(raw) is not tuple:
        return rebuild_active_index(after)
    current = cast(tuple[str, ...], raw)
    updated = apply_active_delta(current, tuple(added), tuple(removed))
    if updated is current:
        return after
    return core.with_index(after, ACTIVE_INDEX_KEY, updated)


@core.output_hook(core.reset)
def rebuild_index_on_reset(game: core.GameState) -> core.GameState:
    """换入新状态时校验单点存留不变量并预热升序活跃角色索引。"""
    check_single_location_invariant(game)
    return rebuild_active_index(game)


__all__ = [
    "ACTIVE_INDEX_KEY",
    "ActivationStatus",
    "OFFSTAGE_KEY",
    "SingleLocationError",
    "activate",
    "active_characters",
    "apply_offstage",
    "check_single_location_invariant",
    "exists",
    "hibernate",
    "hibernated_characters",
    "is_active",
    "is_hibernated",
    "maintain_active_index",
    "read_character",
    "read_field",
    "rebuild_active_index",
    "rebuild_index_on_reset",
    "status_of",
    "translate_change",
    "translate_write",
]
