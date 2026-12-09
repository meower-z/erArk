# -*- coding: UTF-8 -*-
"""
静态检查系统 - 纯快照领域派生计算与角色视图混入
将宿舍开放层/入住统计、岗位主负责人判定、最大储能、场景索引与角色域只读快捷方法从 CheckContext 拆出，
保持每个模块均低于 400 行且完全不触碰实时全局状态。
"""

from collections.abc import Mapping, Sequence
import os
import re
from typing import TYPE_CHECKING, Any, cast

from Script.Config import game_config
from Script.Core import constant, game_type
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    chara_life,
    dirty,
    facility,
    flags,
    growth,
    h_meters,
    h_state,
    hypnosis,
    needs,
    player_ability,
    player_collection,
    power,
    pregnancy,
    relations,
    wardrobe,
    work,
)
from Script.Modules.domains.activity_record import Behavior
from plugins import character_location, walking_movement
from .context_views import (
    decode_behavior,
    decode_cloth_view,
    decode_dirty_view,
    decode_h_state_view,
    decode_second_behaviors,
)

if TYPE_CHECKING:
    from .context import CheckContext


def dorm_room_no(scene_path: str) -> int:
    """解析宿舍场景路径末尾房号，非宿舍路径返回 0。"""
    if scene_path not in constant.scene_data:
        return 0
    if "Dormitory" not in constant.scene_data[scene_path].scene_tag:
        return 0
    tail = scene_path.split(os.sep)[-1]
    return int(tail) if tail.isdecimal() else 0


def build_scene_by_room_from_loc(
    by_loc: Mapping[str, Any],
) -> dict[str, dict[str, int]]:
    """将 character_location.by_location 的元组桶转换为 {场景路径: {角色键: cid}} 映射。"""
    out: dict[str, dict[str, int]] = {}
    for path, bucket in by_loc.items():
        if not isinstance(bucket, tuple):
            continue
        room_map: dict[str, int] = {}
        for who in bucket:
            if not isinstance(who, str):
                continue
            if who == "0":
                room_map["0"] = 0
            elif who and who[0] != "0" and who.isascii() and who.isdigit():
                room_map[who] = int(who)
        if room_map:
            out[path] = room_map
    return out


def build_scene_membership(
    by_room: Mapping[str, Mapping[str, int]],
) -> dict[int, tuple[str, ...]]:
    """单趟扫描 scene.by_room 构建 cid -> 所在场景路径元组映射。"""
    grouped: dict[int, list[str]] = {}
    for path, room_map in by_room.items():
        if not isinstance(room_map, Mapping):
            continue
        for cid in room_map.values():
            grouped.setdefault(cid, []).append(path)
    return {cid: tuple(paths) for cid, paths in grouped.items()}


def build_scene_name_index(
    scene_data: Mapping[str, Any],
) -> dict[str, tuple[str, ...]]:
    """按 constant.scene_data 预建 scene_name -> 路径元组索引。"""
    grouped: dict[str, list[str]] = {}
    for path, sc in scene_data.items():
        name = getattr(sc, "scene_name", None)
        if isinstance(name, str):
            grouped.setdefault(name, []).append(path)
    return {k: tuple(v) for k, v in grouped.items()}


def work_lead_state(
    ctx: "CheckContext", cid: Any, work_id: int
) -> work.LeadState:
    """基于不可变快照判定主负责人状态（ON_DUTY / AWAY / GONE）。"""
    if (
        type(cid) is not int
        or not ctx.exists(cid)
        or ctx.work_type(cid) != work_id
    ):
        return work.LeadState.GONE
    if ctx.in_roster(cid):
        return work.LeadState.ON_DUTY
    if (
        ctx.flag(cid, "field_commission")
        or ctx.flag(cid, "be_bagged")
        or ctx.flag(cid, "escaping")
        or ctx.flag(cid, "in_diplomatic_visit")
        not in (0, ctx.current_country())
    ):
        return work.LeadState.AWAY
    return work.LeadState.GONE


def power_storage_max(ctx: "CheckContext") -> int:
    """基于不可变快照计算最大储能上限。"""
    caps = power.storage_levels("电池容量", int, 0)
    plant = cast(Mapping[str, Any], ctx.global_raw(power.PLANT))
    batteries = cast(Sequence[int], plant.get("batteries", (0, 0, 0)))
    return sum(cap * cnt for cap, cnt in zip(caps, batteries, strict=False))


def dormitory_max_open_layer(ctx: "CheckContext") -> int:
    """基于不可变快照计算宿舍区理论开放层上限。"""
    dorm_level = int(facility.level(4, 1, ctx.game))
    facility_name = game_config.config_facility[4].name
    effect_cid = 0
    if facility_name in game_config.config_facility_effect_data:
        level_data = game_config.config_facility_effect_data[facility_name]
        if 0 <= dorm_level < len(level_data):
            effect_cid = int(level_data[dorm_level])
    if effect_cid in game_config.config_facility_effect:
        info = str(game_config.config_facility_effect[effect_cid].info)
        m = re.search(r"开放至(\d)区", info)
        if m:
            return int(m.group(1))
    fallback = {1: 1, 2: 1, 3: 3, 4: 6, 5: 9}
    return int(fallback.get(dorm_level, 9))


def is_normal_7_offline(ctx: "CheckContext", cid: int) -> bool:
    """纯快照等价实现 handle_normal_7 离岛离线判定。"""
    if cid == 0:
        return False
    if (
        ctx.flag(cid, "be_bagged")
        or ctx.flag(cid, "field_commission")
        or ctx.talent_int(cid, 101)
        or ctx.talent_int(cid, 102)
        or ctx.flag(cid, "escaping")
    ):
        return True
    dip = ctx.flag(cid, "in_diplomatic_visit")
    return bool(dip) and dip != ctx.current_country()


def dormitory_resident_ids(ctx: "CheckContext") -> frozenset[int]:
    """基于不可变快照计算纳入宿舍统计的角色 id 集合。"""
    residents = set(ctx.active_cids)
    residents.discard(0)
    for cid in ctx.all_cids:
        if cid == 0 or cid in residents:
            continue
        if is_normal_7_offline(ctx, cid):
            residents.add(cid)
    return frozenset(residents)


def open_dormitory_room_occupancy(ctx: "CheckContext") -> dict[str, int]:
    """基于不可变快照计算开放普通宿舍占用表 {房间路径: 入住人数}。"""
    max_layer = dormitory_max_open_layer(ctx)
    dorm_level = int(facility.level(4, 1, ctx.game))
    base_upper = 106
    fac_name = game_config.config_facility[4].name
    lv_data = game_config.config_facility_effect_data.get(fac_name, {})
    lv1_cid = 0
    if isinstance(lv_data, dict):
        lv1_cid = int(lv_data.get(1, 0))
    elif isinstance(lv_data, list) and len(lv_data) > 1:
        lv1_cid = int(lv_data[1])
    if lv1_cid in game_config.config_facility_effect:
        info = str(game_config.config_facility_effect[lv1_cid].info)
        m = re.search(r"1区的(\d{3})室", info)
        if m:
            base_upper = int(m.group(1))
    open_names = {
        od.name
        for ocid, od in game_config.config_facility_open.items()
        if facility.is_open(ocid, False, ctx.game)
    }
    occupancy: dict[str, int] = {}
    rooms = sorted(constant.place_data.get("Dormitory", []), key=dorm_room_no)
    for path in rooms:
        rno = dorm_room_no(path)
        layer = rno // 100
        if layer <= 0 or layer > max_layer:
            continue
        rname = constant.scene_data[path].scene_name
        is_base = dorm_level >= 1 and 101 <= rno <= base_upper
        if is_base or rname in open_names:
            occupancy[path] = 0
    for rid in ctx.dormitory_resident_ids():
        dorm = ctx.dormitory(rid)
        if dorm in occupancy:
            occupancy[dorm] += 1
    return occupancy


class CharViewsMixin:
    """角色域零拷贝与实例私有缓存只读访问混入，供 CheckContext 继承。"""

    __slots__ = ()

    def cloth_raw(self: Any, cid: int) -> Mapping[str, core.JSON]:
        return cast(Mapping[str, core.JSON], self.char_raw(cid, wardrobe.KEY))

    def cloth_view(self: Any, cid: int) -> wardrobe.ClothView:
        raw = self.char_raw(cid, wardrobe.KEY)
        return self._cache.get_or_build(
            "cloth_view", raw, lambda: decode_cloth_view(raw)
        )

    def dirty_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, dirty.KEY)

    def dirty_view(self: Any, cid: int) -> game_type.DIRTY:
        raw = self.dirty_raw(cid)
        return self._cache.get_or_build(
            "dirty_view", raw, lambda: decode_dirty_view(raw)
        )

    def ability_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, abilities.ABILITY)

    def experience_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, abilities.EXPERIENCE)

    def juel_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, abilities.JUEL)

    def talent_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, abilities.TALENT)

    def talent_int(self: Any, cid: int, tid: int, default: int = 0) -> int:
        val = self.talent_raw(cid).get(str(tid), default)
        return val if type(val) is int else default

    def needs_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.char_raw(cid, needs.KEY))

    def h_meters_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.char_raw(cid, h_meters.KEY))

    def flags_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, flags.KEY)

    def flag(self: Any, cid: int, name: str) -> Any:
        raw = self.flags_raw(cid)
        return raw[name] if name in raw else flags.DEFAULTS[name]

    def position_tuple(self: Any, cid: int) -> tuple[str, ...]:
        loc = self.char_stored(cid, character_location.LOCATION_KEY)
        if isinstance(loc, str) and loc:
            return activity._split_loc(loc)
        return cast(tuple[str, ...], self.char_raw(cid, activity.POSITION))

    def position(self: Any, cid: int) -> list[str]:
        return list(self.position_tuple(cid))

    def target(self: Any, cid: int) -> int:
        return cast(int, self.char_raw(cid, activity.TARGET))

    def behavior_raw(self: Any, cid: int) -> Mapping[str, Any]:
        stored = self._char_mapping(cid, activity.BEHAVIOR)
        who = str(cid)
        ch = self.game.characters.get(who)
        if (
            ch is not None
            and ch.action.action_id == walking_movement.WALK_ACTION_ID
        ):
            act = ch.action
            overlaid = dict(stored)
            overlaid["behavior_id"] = constant.Behavior.MOVE
            overlaid["start_time"] = act.start
            overlaid["duration"] = act.duration
            act_data = act.action_data
            to_raw = (
                act_data.get("to") if isinstance(act_data, Mapping) else None
            )
            if isinstance(to_raw, str) and to_raw:
                overlaid["move_target"] = activity._split_loc(to_raw)
            else:
                overlaid.pop("move_target", None)
            dest = walking_movement.destination_of(self.game, who)
            if dest is not None:
                overlaid["move_final_target"] = activity._split_loc(dest)
            else:
                overlaid.pop("move_final_target", None)
            return overlaid
        return stored

    def behavior(self: Any, cid: int) -> Behavior:
        who = str(cid)
        ch = self.game.characters.get(who)
        if (
            ch is not None
            and ch.action.action_id == walking_movement.WALK_ACTION_ID
        ):
            return decode_behavior(self.behavior_raw(cid))
        raw = self._char_mapping(cid, activity.BEHAVIOR)
        return self._cache.get_or_build(
            "behavior", raw, lambda: decode_behavior(raw)
        )

    def second_behaviors(self: Any, cid: int) -> Mapping[str, int]:
        raw = self.char_raw(cid, activity.SECOND)
        return self._cache.get_or_build(
            "second_behaviors", raw, lambda: decode_second_behaviors(raw)
        )

    def must_settle(self: Any, cid: int) -> tuple[str, ...]:
        return cast(tuple[str, ...], self.char_raw(cid, activity.MUST_SETTLE))

    def must_show(self: Any, cid: int) -> tuple[str, ...]:
        return cast(tuple[str, ...], self.char_raw(cid, activity.MUST_SHOW))

    def last_behaviors(self: Any, cid: int) -> tuple[Any, ...]:
        return cast(tuple[Any, ...], self.char_raw(cid, activity.LAST))

    def dead(self: Any, cid: int) -> bool:
        return bool(self.char_raw(cid, activity.DEAD))

    def state(self: Any, cid: int) -> int | str:
        ch = self.game.characters.get(str(cid))
        if (
            ch is not None
            and ch.action.action_id == walking_movement.WALK_ACTION_ID
        ):
            act = ch.action
            if (
                act.status is core.ActionStatus.IN_PROGRESS
                and act.end_time > self.clock
            ):
                return constant.CharacterStatus.STATUS_MOVE
            return constant.CharacterStatus.STATUS_ARDER
        return cast(int | str, self.char_raw(cid, activity.STATE))

    def action_info_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, action_info.KEY)

    def h_state_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, h_state.KEY)

    def h_state_view(self: Any, cid: int) -> game_type.BODY_H_STATE:
        raw = self.h_state_raw(cid)
        return self._cache.get_or_build(
            "h_state_view", raw, lambda: decode_h_state_view(raw)
        )

    def hypnosis_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, hypnosis.KEY)

    def hypnosis_view(self: Any, cid: int) -> game_type.HYPNOSIS:
        raw = self.hypnosis_raw(cid)
        return self._cache.get_or_build(
            "hypnosis_view", raw, lambda: hypnosis.view(cid, self.game)
        )

    def pregnancy_raw(self: Any, cid: int) -> Mapping[str, core.JSON]:
        return cast(Mapping[str, core.JSON], self.char_raw(cid, pregnancy.KEY))

    def pregnancy_view(self: Any, cid: int) -> game_type.PREGNANCY:
        raw = self.pregnancy_raw(cid)
        return self._cache.get_or_build(
            "pregnancy_view", raw, lambda: pregnancy.of(cid, self.game)
        )

    def growth_raw(self: Any, cid: int) -> core.JSON:
        return self.char_stored(cid, growth.KEY)

    def growth_view(self: Any, cid: int) -> game_type.CHILD_GROWTH | None:
        raw = self.growth_raw(cid)
        if raw is None:
            return None
        return self._cache.get_or_build(
            "growth_view", raw, lambda: growth.of(cid, self.game)
        )

    def favorability_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, relations.favorability.key)

    def trust(self: Any, cid: int) -> Any:
        return self.char_raw(cid, relations.trust.key)

    def father_id(self: Any, cid: int) -> int:
        return cast(int, self.char_raw(cid, relations.father_id.key))

    def child_ids(self: Any, cid: int) -> tuple[int, ...]:
        return cast(
            tuple[int, ...], self.char_raw(cid, relations.child_id_list.key)
        )

    def assistant_id(self: Any, cid: int) -> int:
        return cast(
            int, self.char_raw(cid, relations.assistant_character_id.key)
        )

    def assistant_services_raw(self: Any, cid: int) -> Mapping[str, Any]:
        return self._char_mapping(cid, relations.assistant_services.key)

    def dormitory(self: Any, cid: int) -> str:
        return cast(str, self.char_raw(cid, chara_life.dormitory.key))

    def permanent_dormitory(self: Any, cid: int) -> str:
        return cast(str, self.char_raw(cid, chara_life.permanent_dormitory.key))

    def work_type(self: Any, cid: int) -> int:
        return cast(int, self.char_raw(cid, chara_life.work_type.key))

    def officeroom(self: Any, cid: int) -> tuple[str, ...]:
        return cast(
            tuple[str, ...], self.char_raw(cid, chara_life.officeroom.key)
        )

    def borrow_books(self: Any, cid: int) -> frozenset[int]:
        raw = self.char_stored(cid, chara_life.borrow_book_id_set.key)
        if not raw:
            return frozenset()
        return self._cache.get_or_build(
            "borrow_books", raw, lambda: frozenset(cast(Sequence[int], raw))
        )

    def entertainment_type(self: Any, cid: int) -> tuple[Any, ...]:
        return cast(
            tuple[Any, ...],
            self.char_raw(cid, chara_life.entertainment_type.key),
        )

    def player_ability_raw(self: Any) -> Mapping[str, Any]:
        return self._char_mapping(0, player_ability.KEY)

    def player_ability_get(self: Any, name: str) -> Any:
        return player_ability.get(0, cast(Any, name), self.game)

    def player_collection_raw(self: Any) -> Mapping[str, Any]:
        return self._char_mapping(0, player_collection.KEY)
