"""
角色在场/激活状态底层纯函数与双后端辅助
======================================
提供规范角色键排序、增量活跃名单更新、离场档案字段校验更新与单点存留不变量检查，
原生扩展可用时委托 Rust character_activation_status 桥接函数，缺失时透明回退纯 Python。
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any, cast

from Script.Kernel import core
from Script.Kernel._native import load_native
from Script.Kernel.state import (
    apply_map_updates,
    is_persistent_map,
    map_set,
    same_character,
    same_map,
)

_rust = load_native()
_EMPTY_PROBE = core.GameState(0)

OFFSTAGE_KEY = "character_activation_status.offstage"
""" 全局 GameState.data 中存放休眠角色冻结数据表的键名 """
ACTIVE_INDEX_KEY = "character_activation_status.active_index"
""" 运行态派生索引 GameState.index 中缓存规范升序活跃角色键元组的键名 """


class ActivationStatus(StrEnum):
    """单个角色在给定 GameState 快照中的存留状态。"""

    ACTIVE = "active"
    HIBERNATED = "hibernated"
    ABSENT = "absent"


class SingleLocationError(RuntimeError):
    """角色数据同时出现在内核活跃表与全局离场档案中时抛出。"""


def validate_character_key(who: object) -> str:
    """校验角色键必须为非空字符串并返回原键。"""
    if type(who) is not str:
        raise TypeError(f"character key must be str, got {type(who).__name__}")
    if not who:
        raise ValueError("character key must be non-empty")
    return who


def validate_field_key(key: object) -> str:
    """校验数据字段键必须为字符串并返回原键。"""
    if type(key) is not str:
        raise TypeError(f"field key must be str, got {type(key).__name__}")
    return key


def character_sort_key(who: str) -> tuple[int, int, str, str]:
    """生成与 Rust 完全等价的规范排序键：纯数字键按数值升序排在非数字键之前。"""
    if who.isascii() and who.isdigit():
        trimmed = who.lstrip("0")
        return (0, len(trimmed), trimmed, who)
    return (1, 0, "", who)


def _sort_keys_py(keys: Iterable[str]) -> tuple[str, ...]:
    """纯 Python 规范去重升序排序角色键。"""
    items: list[str] = []
    seen: set[str] = set()
    for raw in keys:
        if type(raw) is not str:
            raise TypeError("character key must be an exact str")
        if raw not in seen:
            seen.add(raw)
            items.append(raw)
    items.sort(key=character_sort_key)
    return tuple(items)


def sort_character_keys(keys: Iterable[str]) -> tuple[str, ...]:
    """将角色键序列去重并按规范升序返回不可变元组。"""
    if _rust is not None:
        return cast(tuple[str, ...], _rust.cas_sort_character_keys(keys))
    return _sort_keys_py(keys)


def _apply_delta_py(
    base: tuple[str, ...],
    added: tuple[str, ...],
    removed: tuple[str, ...],
) -> tuple[str, ...]:
    """纯 Python 增量更新规范升序活跃角色键元组。"""
    if not added and not removed:
        return base
    if len(added) == 1 and not removed:
        key = added[0]
        target = character_sort_key(key)
        keys = [character_sort_key(item) for item in base]
        pos = bisect.bisect_left(keys, target)
        if pos < len(base) and base[pos] == key:
            return base
        return (*base[:pos], key, *base[pos:])
    if len(removed) == 1 and not added:
        key = removed[0]
        target = character_sort_key(key)
        keys = [character_sort_key(item) for item in base]
        pos = bisect.bisect_left(keys, target)
        if pos >= len(base) or base[pos] != key:
            return base
        return (*base[:pos], *base[pos + 1 :])
    remove_set = set(removed)
    kept = [item for item in base if item not in remove_set]
    if added:
        existing = set(kept)
        extras = [
            item
            for item in added
            if item not in remove_set and item not in existing
        ]
        if extras:
            kept.extend(dict.fromkeys(extras))
            kept.sort(key=character_sort_key)
    updated = tuple(kept)
    return base if updated == base else updated


def apply_active_delta(
    base: tuple[str, ...],
    added: tuple[str, ...],
    removed: tuple[str, ...],
) -> tuple[str, ...]:
    """增量应用活跃名册增删差量并返回规范升序元组，无变化时原样返回 base。"""
    if not added and not removed:
        return base
    if _rust is not None:
        updated = cast(
            tuple[str, ...], _rust.cas_apply_active_delta(base, added, removed)
        )
        return base if updated == base else updated
    return _apply_delta_py(base, added, removed)


def _update_archived_field_py(
    char_data: Mapping[str, core.JSON],
    who: str,
    key: str,
    old: core.JSON,
    new: core.JSON,
) -> core.StateData:
    """纯 Python 校验旧值并更新休眠角色持久化数据表的单个字段。"""
    current = char_data.get(key)
    if current != old and (
        not isinstance(old, Mapping)
        or is_persistent_map(old)
        or current != core.frozen(old)
    ):
        raise RuntimeError(
            f"offstage field {key!r} of {who!r} does not follow {current!r}"
        )
    return map_set(char_data, key, new)


def update_archived_field(
    char_data: Mapping[str, core.JSON],
    who: str,
    key: str,
    old: core.JSON,
    new: core.JSON,
) -> core.StateData:
    """校验期望旧值并更新休眠角色持久化数据表的单个字段，返回新持久化表。"""
    if _rust is not None:
        return cast(
            core.StateData,
            _rust.cas_update_archived_field(char_data, who, key, old, new),
        )
    return _update_archived_field_py(char_data, who, key, old, new)


def offstage_table(
    state: core.GameState,
) -> Mapping[str, core.StateData] | None:
    """读取状态中的全局离场档案表，未初始化时返回 None，类型非法时抛 RuntimeError。"""
    raw = state.data.get(OFFSTAGE_KEY)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise RuntimeError(
            "invalid offstage archive: expected Mapping or None, "
            f"got {type(raw).__name__}"
        )
    return cast(Mapping[str, core.StateData], raw)


def check_single_location_raw(
    active_keys: Iterable[str],
    offstage: Mapping[str, Any] | None,
) -> None:
    """全量校验活跃表与离场档案无交集且离场条目均为映射，违规时抛 SingleLocationError。"""
    if offstage is None:
        return
    if _rust is not None and is_persistent_map(offstage):
        try:
            _rust.cas_check_single_location(active_keys, offstage)
        except RuntimeError as exc:
            msg = str(exc)
            if "both active table and offstage archive" in msg:
                raise SingleLocationError(msg) from exc
            raise
        return
    active_set = set(active_keys)
    for who, entry in offstage.items():
        if not isinstance(entry, Mapping):
            raise RuntimeError(
                f"invalid offstage archive: entry for {who!r} must be a Mapping"
            )
        if who in active_set:
            raise SingleLocationError(
                f"character {who!r} exists in both active table "
                "and offstage archive"
            )


def require_archived_entry(
    offstage: Mapping[str, core.StateData], who: str
) -> core.StateData:
    """从离场档案中读取指定角色的持久化数据表，缺失或类型非法时抛 RuntimeError。"""
    entry = offstage.get(who)
    if entry is None:
        raise RuntimeError(f"character {who!r} is not in offstage archive")
    if not isinstance(entry, Mapping):
        raise RuntimeError(
            f"invalid offstage archive: entry for {who!r} must be a Mapping"
        )
    return entry


def apply_offstage_park(
    game: core.GameState, operand: core.JSON
) -> core.GameState:
    """将已离场角色的冻结数据写入离场档案，校验单点存留不变量与防覆盖。"""
    if not isinstance(operand, tuple) or len(operand) != 2:
        raise RuntimeError("offstage park operand must be (who, data)")
    who = validate_character_key(operand[0])
    raw_data = operand[1]
    if not isinstance(raw_data, Mapping):
        raise RuntimeError("offstage park data must be a Mapping")
    if who in game.characters:
        raise SingleLocationError(
            f"character {who!r} is still active and cannot be parked"
        )
    offstage = offstage_table(game)
    if offstage is not None and who in offstage:
        raise RuntimeError(
            f"character {who!r} already exists in offstage archive"
        )
    return core.with_map_updates(
        game, None, OFFSTAGE_KEY, {who: core.frozen_data(raw_data)}
    )


def apply_offstage_unpark(
    game: core.GameState, operand: core.JSON
) -> core.GameState:
    """从离场档案移除待激活角色条目，校验单点存留不变量与存在性。"""
    who = validate_character_key(operand)
    if who in game.characters:
        raise SingleLocationError(
            f"character {who!r} exists in both active table "
            "and offstage archive"
        )
    offstage = offstage_table(game)
    if offstage is None or who not in offstage:
        raise RuntimeError(f"character {who!r} is not in offstage archive")
    return core.with_map_updates(game, None, OFFSTAGE_KEY, {who: core.DELETE})


def _ensure_not_rule_owned(key: str) -> None:
    """借助内核 StateChange 校验路径确认 key 未被 @core.rule 独占拥有。"""
    try:
        core.preview(_EMPTY_PROBE, (core.StateChange(None, key, False, False),))
    except RuntimeError as exc:
        if "changes only by its owner's rule" in str(exc):
            raise


def apply_offstage_set_field(
    game: core.GameState, operand: core.JSON
) -> core.GameState:
    """校验规则归属与期望旧值，并原地细粒度更新离场档案中单个角色的字段。"""
    if not isinstance(operand, tuple) or len(operand) != 4:
        raise RuntimeError(
            "offstage set_field operand must be (who, key, old, new)"
        )
    who = validate_character_key(operand[0])
    key = validate_field_key(operand[1])
    old, new = operand[2], operand[3]
    _ensure_not_rule_owned(key)
    if who in game.characters:
        raise SingleLocationError(
            f"character {who!r} exists in both active table "
            "and offstage archive"
        )
    offstage = offstage_table(game)
    if offstage is None:
        raise RuntimeError(f"character {who!r} is not in offstage archive")
    char_data = require_archived_entry(offstage, who)
    updated_char = update_archived_field(char_data, who, key, old, new)
    return core.with_map_updates(game, None, OFFSTAGE_KEY, {who: updated_char})


def _same_other_characters(
    before: core.Characters, after: core.Characters, skip: str
) -> bool:
    if len(after) != len(before) + 1:
        return False
    for who, char in before.items():
        if who != skip and not same_character(after.get(who), char):
            return False
    return True


def apply_offstage_change(
    game: core.GameState, operand: core.JSON
) -> core.GameState:
    """在满足单点存留不变量的临时快照上执行目标键归属规则，并无损合回全部状态更新。"""
    if not isinstance(operand, tuple) or len(operand) != 5:
        raise RuntimeError(
            "offstage apply_change operand must be "
            "(who, key, op, operand, reason)"
        )
    who = validate_character_key(operand[0])
    key = validate_field_key(operand[1])
    inner_op = operand[2]
    if type(inner_op) is not str or not inner_op:
        raise RuntimeError("offstage apply_change op must be a non-empty str")
    if key == OFFSTAGE_KEY:
        raise RuntimeError(
            "cannot apply_change recursively to the offstage archive"
        )
    if who in game.characters:
        raise SingleLocationError(
            f"character {who!r} exists in both active table "
            "and offstage archive"
        )
    offstage = offstage_table(game)
    if offstage is None:
        raise RuntimeError(f"character {who!r} is not in offstage archive")
    char_data = core.frozen_data(require_archived_entry(offstage, who))
    placeholder = core.Action(
        who,
        core.idle.name,
        None,
        game.clock,
        0,
        status=core.ActionStatus.FINISHED,
        interrupted_at=None,
        end_settled=True,
    )
    unparked_archive, _, _ = apply_map_updates(
        game.data.get(OFFSTAGE_KEY), {who: core.DELETE}
    )
    temp_data = map_set(game.data, OFFSTAGE_KEY, unparked_archive)
    temp_chars = game.characters.set(
        who, core.Character(placeholder, char_data)
    )
    temp_game = core.GameState(game.clock, temp_chars, temp_data, game.index)
    after_temp = core.preview(
        temp_game,
        (core.Change(who, key, inner_op, operand[3], operand[4]),),
    )
    if who not in after_temp.characters:
        raise RuntimeError(
            f"offstage rule for {key!r} removed character {who!r}"
        )
    updated_char = after_temp.characters[who].data
    fast_path = (
        same_map(after_temp.data, temp_data)
        and same_map(after_temp.index, game.index)
        and _same_other_characters(game.characters, after_temp.characters, who)
    )
    if fast_path:
        if same_map(updated_char, char_data):
            return game
        return core.with_map_updates(
            game, None, OFFSTAGE_KEY, {who: updated_char}
        )
    restored_chars = after_temp.characters.delete(who)
    restored_archive, _, _ = apply_map_updates(
        after_temp.data.get(OFFSTAGE_KEY), {who: updated_char}
    )
    restored_data = map_set(after_temp.data, OFFSTAGE_KEY, restored_archive)
    return core.GameState(
        after_temp.clock, restored_chars, restored_data, after_temp.index
    )
