# -*- coding: UTF-8 -*-
"""
静态检查系统 - 不可变 GameState 对象标识差分
通过 O(1) Map 指针比对识别两份 GameState 间实际变动的全局键、角色键与名册成员，
供方向 A 增量契约引擎精确裁剪重跑范围。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import activity, identity, roster, scene_state
from plugins import (
    character_location,
    walking_movement,
    working_buffer as working,
)
from .check_registry import CharacterUniverse
from .context import CheckContext

_EMPTY_MAP: Mapping[str, core.JSON] = kernel_state.EMPTY_DATA


def _diff_map_keys(
    prev_map: Mapping[str, core.JSON] | None,
    curr_map: Mapping[str, core.JSON] | None,
) -> set[str]:
    if kernel_state.same_map(prev_map, curr_map):
        return set()
    pm = prev_map if prev_map is not None else _EMPTY_MAP
    cm = curr_map if curr_map is not None else _EMPTY_MAP
    return set(kernel_state.diff_map_keys(pm, cm))


def _extract_offstage(
    game: core.GameState,
) -> Mapping[str, Mapping[str, core.JSON]]:
    raw = game.data.get(working.OFFSTAGE)
    if isinstance(raw, Mapping):
        return cast(Mapping[str, Mapping[str, core.JSON]], raw)
    return cast(Mapping[str, Mapping[str, core.JSON]], _EMPTY_MAP)


def _extract_identity(game: core.GameState) -> Mapping[str, core.JSON]:
    raw = game.data.get(identity.KEY)
    if isinstance(raw, Mapping):
        return cast(Mapping[str, core.JSON], raw)
    return _EMPTY_MAP


def _parse_int_key(who: str) -> int | None:
    try:
        return int(who)
    except ValueError:
        return None


@dataclass(slots=True)
class StateDiff:
    """两份不可变 GameState 之间的精确对象标识差分结果。"""

    clock_changed: bool
    roster_changed: bool
    roster_index_changed: bool
    scene_index_changed: bool
    identity_map_changed: bool
    dirty_identity_cids: frozenset[int]
    dirty_global_keys: frozenset[str]
    dirty_char_keys: dict[int, frozenset[str]]
    all_dirty_char_keys: frozenset[str]
    player_dirty_keys: frozenset[str]
    added_all: frozenset[int]
    removed_all: frozenset[int]
    added_active: frozenset[int]
    removed_active: frozenset[int]
    added_live: frozenset[int]
    removed_live: frozenset[int]

    def universe_membership_changed(self, universe: CharacterUniverse) -> bool:
        """指定角色集合是否发生增删。"""
        if universe is CharacterUniverse.ALL:
            return bool(self.added_all or self.removed_all)
        if universe is CharacterUniverse.LIVE:
            return bool(self.added_live or self.removed_live)
        if universe is CharacterUniverse.ACTIVE_NPCS:
            return bool(self.added_active or self.removed_active)
        return (0 in self.added_all) or (0 in self.removed_all)

    def universe_added(self, universe: CharacterUniverse) -> frozenset[int]:
        """新进入指定角色集合的 id 集合。"""
        if universe is CharacterUniverse.ALL:
            return self.added_all
        if universe is CharacterUniverse.LIVE:
            return self.added_live
        if universe is CharacterUniverse.ACTIVE_NPCS:
            return self.added_active
        return frozenset({0}) if 0 in self.added_all else frozenset()

    def universe_removed(self, universe: CharacterUniverse) -> frozenset[int]:
        """离开指定角色集合的 id 集合。"""
        if universe is CharacterUniverse.ALL:
            return self.removed_all
        if universe is CharacterUniverse.LIVE:
            return self.removed_live
        if universe is CharacterUniverse.ACTIVE_NPCS:
            return self.removed_active
        return frozenset({0}) if 0 in self.removed_all else frozenset()


def compute_diff(
    prev: core.GameState,
    curr: core.GameState,
    prev_all: frozenset[int],
    prev_active: frozenset[int],
    prev_live: frozenset[int],
    curr_ctx: CheckContext,
) -> StateDiff:
    """以 O(变更条目数) 计算两份不可变 GameState 之间的精准差分。"""
    clock_changed = prev.clock != curr.clock
    diff_index = _diff_map_keys(prev.index, curr.index)
    curr_ros_idx = curr.index.get(roster.ACTIVE_INDEX)
    roster_index_changed = (roster.ACTIVE_INDEX in diff_index) or (
        curr_ros_idx is None
        and not kernel_state.same_map(prev.characters, curr.characters)
    )
    prev_off = _extract_offstage(prev)
    curr_off = _extract_offstage(curr)
    curr_sc_idx = curr.index.get(scene_state.BY_ROOM)
    curr_loc_idx = curr.index.get(character_location.INDEX_KEY)
    scene_index_changed = (
        (character_location.INDEX_KEY in diff_index)
        or (scene_state.BY_ROOM in diff_index)
        or (
            curr_sc_idx is None
            and curr_loc_idx is None
            and (
                not kernel_state.same_map(prev.characters, curr.characters)
                or roster_index_changed
                or not kernel_state.same_map(prev_off, curr_off)
            )
        )
    )
    dirty_global = frozenset(_diff_map_keys(prev.data, curr.data))

    prev_ident = _extract_identity(prev)
    curr_ident = _extract_identity(curr)
    identity_map_changed = not kernel_state.same_map(prev_ident, curr_ident)
    dirty_ident_cids: set[int] = set()
    if identity_map_changed:
        for who in _diff_map_keys(prev_ident, curr_ident):
            cid = _parse_int_key(who)
            if cid is not None:
                dirty_ident_cids.add(cid)

    curr_all = curr_ctx.identity_set
    curr_active = curr_ctx.active_set
    curr_live = frozenset(curr_ctx.live_cids)
    added_all = curr_all - prev_all
    removed_all = prev_all - curr_all
    added_active = curr_active - prev_active
    removed_active = prev_active - curr_active
    added_live = curr_live - prev_live
    removed_live = prev_live - curr_live
    roster_changed = bool(added_active or removed_active)

    prev_chars = prev.characters
    curr_chars = curr.characters

    dirty_char_keys: dict[int, frozenset[str]] = {}
    all_dirty_keys: set[str] = set()
    handled_whos: set[str] = set()

    if not kernel_state.same_map(prev_chars, curr_chars):
        for who, char in curr_chars.items():
            old_char = prev_chars.get(who)
            if kernel_state.same_character(old_char, char):
                continue
            handled_whos.add(who)
            old_data = (
                old_char.data if old_char is not None else prev_off.get(who)
            )
            changed = (
                set()
                if kernel_state.same_map(old_data, char.data)
                else _diff_map_keys(old_data, char.data)
            )
            if character_location.LOCATION_KEY in changed:
                changed.add(activity.POSITION)
            if walking_movement.DESTINATION_KEY in changed:
                changed.add(activity.BEHAVIOR)
            old_act = old_char.action if old_char is not None else None
            if (old_act is None or old_act != char.action) and (
                char.action.action_id == walking_movement.WALK_ACTION_ID
                or (
                    old_act is not None
                    and old_act.action_id == walking_movement.WALK_ACTION_ID
                )
            ):
                changed.add(activity.BEHAVIOR)
                changed.add(activity.STATE)
            if changed:
                cid = _parse_int_key(who)
                if cid is not None:
                    dirty_char_keys[cid] = frozenset(changed)
                    all_dirty_keys.update(changed)
        for who, old_char in prev_chars.items():
            if who in curr_chars:
                continue
            handled_whos.add(who)
            new_data = curr_off.get(who)
            if kernel_state.same_map(old_char.data, new_data):
                continue
            changed = _diff_map_keys(old_char.data, new_data)
            if changed:
                cid = _parse_int_key(who)
                if cid is not None:
                    dirty_char_keys[cid] = frozenset(changed)
                    all_dirty_keys.update(changed)

    if not kernel_state.same_map(prev_off, curr_off):
        for who, new_data in curr_off.items():
            if who in handled_whos or who in curr_chars:
                continue
            old_data = prev_off.get(who)
            if kernel_state.same_map(old_data, new_data):
                continue
            changed = _diff_map_keys(old_data, new_data)
            if changed:
                cid = _parse_int_key(who)
                if cid is not None:
                    dirty_char_keys[cid] = frozenset(changed)
                    all_dirty_keys.update(changed)
        for who, old_data in prev_off.items():
            if who in handled_whos or who in curr_off or who in curr_chars:
                continue
            changed = _diff_map_keys(old_data, None)
            if changed:
                cid = _parse_int_key(who)
                if cid is not None:
                    dirty_char_keys[cid] = frozenset(changed)
                    all_dirty_keys.update(changed)

    return StateDiff(
        clock_changed=clock_changed,
        roster_changed=roster_changed,
        roster_index_changed=roster_index_changed,
        scene_index_changed=scene_index_changed,
        identity_map_changed=identity_map_changed,
        dirty_identity_cids=frozenset(dirty_ident_cids),
        dirty_global_keys=dirty_global,
        dirty_char_keys=dirty_char_keys,
        all_dirty_char_keys=frozenset(all_dirty_keys),
        player_dirty_keys=dirty_char_keys.get(0, frozenset()),
        added_all=added_all,
        removed_all=removed_all,
        added_active=added_active,
        removed_active=removed_active,
        added_live=added_live,
        removed_live=removed_live,
    )
