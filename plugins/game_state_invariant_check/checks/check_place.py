# -*- coding: UTF-8 -*-
"""
静态检查系统 - 位置/场景/跟随/助理/交互对象领域检查
实现 PLACE 组 25 条纯快照不变量检查（PLACE-02、PLACE-04、PLACE-08 ~ PLACE-25、PLACE-27 ~ PLACE-31），
覆盖角色位置、门锁、移动路径、收藏地点、宿舍、交互对象、助理、跟随、装袋搬运与教室索引的一致性。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import os
from typing import Any, cast

from Script.Core import constant
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    chara_life,
    education,
    facility,
    flags,
    growth,
    identity,
    location,
    modes,
    relations,
    scene_state,
    visitor,
    work,
)
from ..check_registry import (
    CharacterUniverse as U,
    CheckDeps,
    CheckFailure,
    CheckScope as S,
    Severity,
    make_failure,
    register_check,
)
from ..context import CheckContext, resolve_ctx, run_per_char_check

_ASSISTANT_SERVICE_MAX = {2: 1, 3: 1, 4: 3, 5: 3, 6: 3, 7: 1, 8: 1, 9: 4, 10: 1}
_ASSISTANT_SERVICE_KEYS = {2, 3, 4, 5, 6, 7, 8, 9, 10}
_WARN = Severity.WARNING
_POS = activity.POSITION
_BEH = activity.BEHAVIOR
_FLG = flags.KEY
_DORM = chara_life.dormitory.key
_PDORM = chara_life.permanent_dormitory.key
_WT = chara_life.work_type.key
_AID = relations.assistant_character_id.key
_ASVC = relations.assistant_services.key
_ID = identity.KEY
_BOOKMARKS = "map_bookmarks.places"


def _deps(
    scope: S,
    universe: U = U.ALL,
    char: Iterable[str] = (),
    glob: Iterable[str] = (),
    *,
    roster: bool = False,
    scene: bool = False,
    player: Iterable[str] = (),
    ident: bool = False,
) -> CheckDeps:
    return CheckDeps(
        scope=scope,
        universe=universe,
        char_keys=frozenset(char),
        global_keys=frozenset(glob),
        reads_roster=roster,
        reads_scene_index=scene,
        reads_player_keys=frozenset(player),
        reads_identity_fields=ident,
    )


def _valid_scene_path(value: object, scene_data: Mapping[str, Any]) -> bool:
    """校验路径字段为非空字符串序列且拼接后是 scene_data 合法键。"""
    return (
        isinstance(value, (list, tuple))
        and all(isinstance(p, str) for p in value)
        and os.sep.join(value) in scene_data
    )


def _valid_scene_path_or_empty(
    value: object, scene_data: Mapping[str, Any]
) -> bool:
    """校验路径字段为空或拼接后是 scene_data 合法键的字符串序列。"""
    return (
        isinstance(value, (list, tuple))
        and all(isinstance(p, str) for p in value)
        and (not value or os.sep.join(value) in scene_data)
    )


def _offline_flags(ctx: CheckContext, cid: int) -> bool:
    """判断角色是否带有装袋/外勤/逃跑三个明确离线标记之一。"""
    return bool(
        ctx.flag(cid, "be_bagged")
        or ctx.flag(cid, "field_commission")
        or ctx.flag(cid, "escaping")
    )


def _assistant_services(ctx: CheckContext, cid: int) -> dict[Any, Any]:
    """将 social.assistant_services 原始映射的十进制字符串键转为 int。"""
    out: dict[Any, Any] = {}
    for k, v in ctx.assistant_services_raw(cid).items():
        if isinstance(k, str) and (
            k.isdigit() or (len(k) > 1 and k[0] == "-" and k[1:].isdigit())
        ):
            out[int(k)] = v
        else:
            out[k] = v
    return out


@register_check("PLACE-02", "场景/地图自描述键一致", deps=_deps(S.STATIC))
def check_scene_and_map_self_key_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 constant.scene_data[k].scene_path == k 且 constant.map_data[k].map_path == k。"""
    _ = ctx
    failures: list[CheckFailure] = []
    for k, v in constant.scene_data.items():
        sp = getattr(v, "scene_path", None)
        if k != sp:
            msg = f"scene_data字典键={k}，但场景对象自身scene_path={sp}，scene_name={getattr(v, 'scene_name', '')}"
            failures.append(
                make_failure("PLACE-02", "场景/地图自描述键一致", msg)
            )
    for k, m in constant.map_data.items():
        mp = getattr(m, "map_path", None)
        if k != mp:
            msg = f"map_data字典键={k}，但地图对象自身map_path={mp}，map_name={getattr(m, 'map_name', '')}"
            failures.append(
                make_failure("PLACE-02", "场景/地图自描述键一致", msg)
            )
    return failures


def _check_place_04_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    pos = ctx.position_tuple(cid)
    if _valid_scene_path(pos, constant.scene_data):
        return []
    b = ctx.behavior(cid)
    msg = (
        f"角色位置未指向现有场景；角色id={cid} name={ctx.char_name(cid)}，"
        f"position={list(pos)}，是否在npc_id_got中={ctx.in_roster(cid)}，"
        f"behavior_id={getattr(b, 'behavior_id', None)}，"
        f"move_src={getattr(b, 'move_src', None)}，"
        f"move_target={getattr(b, 'move_target', None)}，"
        f"move_final_target={getattr(b, 'move_final_target', None)}，"
        f"be_bagged={ctx.flag(cid, 'be_bagged')}，"
        f"field_commission={ctx.flag(cid, 'field_commission')}，"
        f"escaping={ctx.flag(cid, 'escaping')}"
    )
    return [
        make_failure(
            "PLACE-04", "角色位置必须是现有场景", msg, [cid], severity=_WARN
        )
    ]


@register_check(
    "PLACE-04",
    "角色位置必须是现有场景",
    deps=_deps(
        S.PER_CHARACTER, U.ALL, (_POS, _BEH, _FLG), roster=True, ident=True
    ),
    per_char=_check_place_04_char,
)
def check_character_position_is_existing_scene(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验身份表中每个角色的 position 拼成的路径是 scene_data 的键（warning）。"""
    return run_per_char_check(ctx, U.ALL, _check_place_04_char)


def _check_place_08_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not (_offline_flags(ctx, cid) and ctx.in_roster(cid)):
        return []
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}带有离线标记(be_bagged="
        f"{ctx.flag(cid, 'be_bagged')}，"
        f"field_commission={ctx.flag(cid, 'field_commission')}，"
        f"escaping={ctx.flag(cid, 'escaping')})，"
        f"但仍在npc_id_got中；position={ctx.position(cid)}，"
        f"vistor={ctx.flag(cid, 'vistor')}"
    )
    return [make_failure("PLACE-08", "离线角色必须退出在编名册", msg, [cid])]


@register_check(
    "PLACE-08",
    "离线角色必须退出在编名册",
    deps=_deps(S.PER_CHARACTER, U.ALL, (_FLG, _POS), roster=True, ident=True),
    per_char=_check_place_08_char,
)
def check_scene_roster_only_registered_and_offline_must_exit(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验带有明确离线标记的角色均不在在编名册中。"""
    return run_per_char_check(ctx, U.ALL, _check_place_08_char)


@register_check(
    "PLACE-09",
    "空房间不该锁着门",
    deps=_deps(
        S.CROSS_CHARACTER, U.LIVE, glob=(scene_state.CLOSED,), scene=True
    ),
)
def check_locked_room_not_empty(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 scene.closed 中每个已关门场景的在场角色均不为空。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for path, close_flag in c.scene_closed.items():
        if not close_flag or c.room_occupants(path):
            continue
        sc = constant.scene_data.get(path)
        msg = (
            f"场景{path}({getattr(sc, 'scene_name', '')})的close_flag={close_flag}非0，"
            f"但场景里没有角色，close_type={getattr(sc, 'close_type', None)}，"
            f"scene_tag={getattr(sc, 'scene_tag', None)}，room_area={getattr(sc, 'room_area', None)}"
        )
        failures.append(make_failure("PLACE-09", "空房间不该锁着门", msg))
    return failures


@register_check(
    "PLACE-10",
    "门类型与门状态枚举合法",
    deps=_deps(S.GLOBAL, glob=(scene_state.CLOSED,), scene=True),
)
def check_door_type_and_flag_enum_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 close_type ∈ {0,1,2} 且 close_flag 只能是 0 或本场景的 close_type。"""
    c = resolve_ctx(ctx)
    closed = c.scene_closed
    failures: list[CheckFailure] = []
    for sc in constant.scene_data.values():
        ct = getattr(sc, "close_type", 0)
        cf = closed.get(sc.scene_path, 0)
        if ct not in (0, 1, 2) or cf not in (0, ct):
            msg = (
                f"场景{getattr(sc, 'scene_path', '?')}({getattr(sc, 'scene_name', '')})的close_type={ct}，"
                f"close_flag={cf}不满足close_type∈{{0,1,2}}且close_flag∈{{0,close_type}}；"
                f"room_area={getattr(sc, 'room_area', None)}，occupants={c.room_occupants(sc.scene_path)}"
            )
            failures.append(
                make_failure("PLACE-10", "门类型与门状态枚举合法", msg)
            )
    return failures


@register_check(
    "PLACE-11",
    "房间容量档位枚举合法",
    deps=_deps(S.GLOBAL, scene=True),
)
def check_room_area_enum_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验静态场景 room_area 只能取 0/1/2/3 四档。"""
    failures: list[CheckFailure] = []
    resolved = ctx
    for sc in constant.scene_data.values():
        ra = getattr(sc, "room_area", 0)
        if ra not in (0, 1, 2, 3):
            if resolved is None:
                resolved = resolve_ctx(None)
            msg = (
                f"场景{getattr(sc, 'scene_path', '?')}({getattr(sc, 'scene_name', '')})的room_area={ra}"
                f"不在合法枚举{{0,1,2,3}}中；当前人数={len(resolved.room_occupants(sc.scene_path))}"
            )
            failures.append(
                make_failure("PLACE-11", "房间容量档位枚举合法", msg)
            )
    return failures


def _check_place_12_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not ctx.behavior_raw(cid):
        return []
    b = ctx.behavior(cid)
    sd = constant.scene_data
    failures: list[CheckFailure] = []
    for field in ("move_src", "move_target", "move_final_target"):
        val = getattr(b, field, [])
        if _valid_scene_path_or_empty(val, sd):
            continue
        msg = (
            f"角色id={cid} name={ctx.char_name(cid)}的behavior.{field}={val}既非空列表"
            f"也不是合法场景路径；position={ctx.position(cid)}，"
            f"behavior_id={getattr(b, 'behavior_id', None)}，"
            f"move_src={getattr(b, 'move_src', None)}，"
            f"move_target={getattr(b, 'move_target', None)}，"
            f"move_final_target={getattr(b, 'move_final_target', None)}，"
            f"start_time={getattr(b, 'start_time', None)}，"
            f"duration={getattr(b, 'duration', None)}"
        )
        failures.append(
            make_failure(
                "PLACE-12",
                "移动路径字段必须是现有场景",
                msg,
                [cid],
                severity=_WARN,
            )
        )
    return failures


@register_check(
    "PLACE-12",
    "移动路径字段必须是现有场景",
    deps=_deps(S.PER_CHARACTER, U.ALL, (_BEH, _POS), ident=True),
    per_char=_check_place_12_char,
)
def check_move_path_fields_are_existing_scenes(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 behavior.move_src/move_target/move_final_target 非空时为合法场景路径（warning）。"""
    return run_per_char_check(ctx, U.ALL, _check_place_12_char)


def _check_place_13_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    past = ctx.action_info_raw(cid).get("past_move_position_list", ())
    if not past:
        return []
    bad = [
        list(p) if isinstance(p, tuple) else p
        for p in past
        if not _valid_scene_path(p, constant.scene_data)
    ]
    if len(past) <= 10 and not bad:
        return []
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的action_info.past_move_position_list长度={len(past)}"
        f"（应≤10），其中非法项={bad}；position={ctx.position(cid)}"
    )
    return [make_failure("PLACE-13", "移动历史长度与内容合法", msg, [cid])]


@register_check(
    "PLACE-13",
    "移动历史长度与内容合法",
    deps=_deps(S.PER_CHARACTER, U.ALL, (action_info.KEY, _POS), ident=True),
    per_char=_check_place_13_char,
)
def check_past_move_position_list_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 action_info.past_move_position_list 最多 10 条且每条均为合法场景路径。"""
    return run_per_char_check(ctx, U.ALL, _check_place_13_char)


@register_check(
    "PLACE-14",
    "收藏地点必须是合法场景",
    deps=_deps(S.GLOBAL, glob=(_BOOKMARKS,), player=(_POS,)),
)
def check_collect_position_list_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验收藏地点 map_bookmarks.places 的每一项都是 constant.scene_data 中的合法场景路径。"""
    c = resolve_ctx(ctx)
    raw = cast(tuple[tuple[str, ...], ...], c.global_stored(_BOOKMARKS) or ())
    collect = [list(p) for p in raw]
    bad = [p for p in collect if not _valid_scene_path(p, constant.scene_data)]
    if not bad:
        return []
    msg = f"map_bookmarks.places中存在非法场景路径: {bad}；完整列表长度={len(collect)}，玩家当前position={c.position(0)}"
    return [make_failure("PLACE-14", "收藏地点必须是合法场景", msg)]


def _check_place_15_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    dorm = ctx.dormitory(cid)
    if dorm in ("", "无") or dorm in constant.scene_data:
        return []
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的dormitory={dorm!r}既不是合法场景键也不是哨兵值('' / '无')；"
        f"permanent_dormitory={ctx.permanent_dormitory(cid)!r}，"
        f"position={ctx.position(cid)}，work_type={ctx.work_type(cid)}，"
        f"是否为访客={visitor.is_visitor(cid, ctx.game)}"
    )
    return [
        make_failure("PLACE-15", "宿舍字段必须是合法场景或哨兵值", msg, [cid])
    ]


@register_check(
    "PLACE-15",
    "宿舍字段必须是合法场景或哨兵值",
    deps=_deps(
        S.PER_CHARACTER,
        U.LIVE,
        (_DORM, _PDORM, _POS, _WT),
        (visitor.KEY,),
        ident=True,
    ),
    per_char=_check_place_15_char,
)
def check_dormitory_field_valid_or_sentinel(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 LIVE 域角色的 dormitory 为合法场景键或未分配哨兵 ''/'无'。"""
    return run_per_char_check(ctx, U.LIVE, _check_place_15_char)


@register_check(
    "PLACE-16",
    "交互对象id必须存在",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (activity.TARGET, _BEH, _FLG, _POS),
        (_ID,),
        ident=True,
    ),
)
def check_target_character_id_exists(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的交互对象 id 必须存在于身份表中。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for cid in c.all_cids:
        tid = c.target(cid)
        if not c.exists(tid):
            b = c.behavior(cid)
            msg = (
                f"角色id={cid} name={c.char_name(cid)}的target_character_id={tid}在character_data中不存在"
                f"（自指=无交互对象、0=以玩家为交互对象均合法，此处既非自指也非现存id）；"
                f"behavior_id={getattr(b, 'behavior_id', None)}，is_h={c.flag(cid, 'is_h')}，position={c.position(cid)}"
            )
            failures.append(
                make_failure("PLACE-16", "交互对象id必须存在", msg, [cid])
            )
    return failures


@register_check(
    "PLACE-17",
    "H状态角色的交互对象必须同场",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_FLG, activity.TARGET, _POS, _BEH),
        (_ID,),
        player=(_FLG,),
        ident=True,
    ),
)
def check_h_state_target_same_scene(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 LIVE 域处于 is_h 的角色其交互对象存在且同场（warning）。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    bagging_id = c.flag(0, "bagging_chara_id") if c.exists(0) else None
    for cid in c.live_cids:
        if not c.flag(cid, "is_h"):
            continue
        tid = c.target(cid)
        has_t = c.exists(tid)
        if has_t and c.position_tuple(tid) == c.position_tuple(cid):
            continue
        b = c.behavior(cid)
        tdesc = (
            f"（目标name={c.char_name(tid)}，target.position={c.position(tid)}）"
            if has_t
            else "，目标在character_data中不存在"
        )
        msg = (
            f"角色id={cid} name={c.char_name(cid)}处于sp_flag.is_h=True，"
            f"其target_character_id={tid}{tdesc}，自身position={c.position(cid)}；"
            f"behavior_id={getattr(b, 'behavior_id', None)}，"
            f"unconscious_h={c.flag(cid, 'unconscious_h')}，pl.sp_flag.bagging_chara_id={bagging_id}"
        )
        failures.append(
            make_failure(
                "PLACE-17",
                "H状态角色的交互对象必须同场",
                msg,
                [cid] + ([tid] if has_t else []),
                severity=_WARN,
            )
        )
    return failures


def _check_place_18_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if cid == 0:
        return []
    aid = ctx.assistant_id(cid)
    if aid == 0:
        return []
    pl_aid = ctx.assistant_id(0) if ctx.exists(0) else None
    msg = (
        f"非玩家角色id={cid} name={ctx.char_name(cid)}的assistant_character_id={aid}非0（该字段仅玩家使用）；"
        f"玩家自身assistant_character_id={pl_aid}"
    )
    return [make_failure("PLACE-18", "助理字段只属于玩家", msg, [cid])]


@register_check(
    "PLACE-18",
    "助理字段只属于玩家",
    deps=_deps(S.PER_CHARACTER, U.ALL, (_AID,), player=(_AID,), ident=True),
    per_char=_check_place_18_char,
)
def check_assistant_field_only_for_player(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验仅 0 号玩家可持有非零 assistant_character_id。"""
    return run_per_char_check(ctx, U.ALL, _check_place_18_char)


@register_check(
    "PLACE-19",
    "当前助理必须有效且在线",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (activity.DEAD, _FLG, _POS),
        (_ID,),
        roster=True,
        player=(_AID, _POS),
        ident=True,
    ),
)
def check_current_assistant_valid_and_online(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验玩家非零助理 id 存在、在编、未死亡且不带离线标记。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    aid = c.assistant_id(0)
    if aid == 0:
        return []
    if not c.exists(aid):
        msg = f"玩家assistant_character_id={aid}指向的角色不在character_data中；玩家position={c.position(0)}"
        return [make_failure("PLACE-19", "当前助理必须有效且在线", msg, [aid])]
    in_got, dead, offline = (
        c.in_roster(aid),
        c.dead(aid),
        _offline_flags(c, aid),
    )
    if in_got and not dead and not offline:
        return []
    msg = (
        f"玩家当前助理id={aid} name={c.char_name(aid)} position={c.position(aid)}，"
        f"是否在npc_id_got中={in_got}，dead={dead}，be_bagged={c.flag(aid, 'be_bagged')}，"
        f"field_commission={c.flag(aid, 'field_commission')}，"
        f"escaping={c.flag(aid, 'escaping')}，玩家position={c.position(0)}"
    )
    return [make_failure("PLACE-19", "当前助理必须有效且在线", msg, [aid])]


def _check_place_20_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not ctx.assistant_services_raw(cid):
        return []
    services = _assistant_services(ctx, cid)
    bad = {
        k: v
        for k, v in services.items()
        if k in _ASSISTANT_SERVICE_MAX
        and not (0 <= v <= _ASSISTANT_SERVICE_MAX[k])
    }
    if not bad:
        return []
    pl_aid = ctx.assistant_id(0) if ctx.exists(0) else None
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的assistant_services中以下键值超出合法范围: {bad}"
        f"（上界表{_ASSISTANT_SERVICE_MAX}），完整assistant_services={services}，"
        f"是否为当前助理={cid == pl_aid}"
    )
    return [make_failure("PLACE-20", "助理服务值域合法", msg, [cid])]


@register_check(
    "PLACE-20",
    "助理服务值域合法",
    deps=_deps(S.PER_CHARACTER, U.ALL, (_ASVC,), player=(_AID,), ident=True),
    per_char=_check_place_20_char,
)
def check_assistant_services_value_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 assistant_services 中每个已知服务键的值在合法下标范围内。"""
    return run_per_char_check(ctx, U.ALL, _check_place_20_char)


def _check_place_21_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    services = _assistant_services(ctx, cid)
    keys = set(services)
    if keys == _ASSISTANT_SERVICE_KEYS:
        return []
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的assistant_services键集合与期望不符："
        f"缺失键={sorted(_ASSISTANT_SERVICE_KEYS - keys)}，"
        f"多余键={sorted(keys - _ASSISTANT_SERVICE_KEYS)}，完整assistant_services={services}"
    )
    return [
        make_failure("PLACE-21", "助理服务键集完整", msg, [cid], severity=_WARN)
    ]


@register_check(
    "PLACE-21",
    "助理服务键集完整",
    deps=_deps(S.PER_CHARACTER, U.ALL, (_ASVC,), ident=True),
    per_char=_check_place_21_char,
)
def check_assistant_services_key_set_complete(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的 assistant_services 恰好包含服务键 2..10（warning）。"""
    return run_per_char_check(ctx, U.ALL, _check_place_21_char)


@register_check(
    "PLACE-22",
    "同居服务与宿舍一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_ASVC, _WT, _DORM, _PDORM),
        (_ID, work.WARDEN),
        player=(_AID,),
        ident=True,
    ),
)
def check_cohabitation_service_matches_dormitory(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验当前助理开启同居服务(7)且非监狱长时，其宿舍为中枢/博士房间（warning）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    aid = c.assistant_id(0)
    if aid == 0 or not c.exists(aid):
        return []
    if _assistant_services(c, aid).get(7, 0) != 1 or c.work_type(aid) == 191:
        return []
    expected = os.sep.join(["中枢", "博士房间"])
    dorm = c.dormitory(aid)
    if dorm == expected:
        return []
    msg = (
        f"当前助理id={aid} name={c.char_name(aid)}已开启同居服务(assistant_services[7]=1)，"
        f"但dormitory={dorm}（期望{expected}），permanent_dormitory={c.permanent_dormitory(aid)}，"
        f"work_type={c.work_type(aid)}，work.warden()={work.warden(c.game)}"
    )
    return [
        make_failure(
            "PLACE-22", "同居服务与宿舍一致", msg, [aid], severity=_WARN
        )
    ]


def _check_place_23_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    is_follow = ctx.flag(cid, "is_follow")
    if is_follow in (0, 1, 2, 3, 4):
        return []
    b = ctx.behavior(cid)
    services = _assistant_services(ctx, cid)
    pl_aid = ctx.assistant_id(0) if ctx.exists(0) else 0
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的sp_flag.is_follow={is_follow}超出合法范围[0,4]；"
        f"是否为当前助理={cid == pl_aid}，assistant_services[2]={services.get(2)}，"
        f"behavior_id={getattr(b, 'behavior_id', None)}"
    )
    return [make_failure("PLACE-23", "跟随模式取值合法", msg, [cid])]


@register_check(
    "PLACE-23",
    "跟随模式取值合法",
    deps=_deps(
        S.PER_CHARACTER,
        U.ALL,
        (_FLG, _ASVC, _BEH),
        (modes.DEBUG,),
        player=(_AID,),
        ident=True,
    ),
    per_char=_check_place_23_char,
)
def check_follow_mode_value_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非调试模式下 sp_flag.is_follow 只能取 0..4。"""
    return run_per_char_check(ctx, U.ALL, _check_place_23_char)


def _check_place_24_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    is_follow = ctx.flag(cid, "is_follow")
    if is_follow == 0:
        return []
    dbg = ctx.debug_mode
    prefix = "（调试模式下降级，疑似debug面板写入）" if dbg else ""
    b = ctx.behavior(cid)
    msg = (
        f"{prefix}玩家(id 0)的sp_flag.is_follow={is_follow}，应恒为0；"
        f"position={ctx.position(cid)}，behavior_id={getattr(b, 'behavior_id', None)}，"
        f"move_target={getattr(b, 'move_target', None)}，debug_mode={dbg}"
    )
    sev = _WARN if dbg else Severity.ERROR
    return [make_failure("PLACE-24", "玩家不跟随自己", msg, [0], severity=sev)]


@register_check(
    "PLACE-24",
    "玩家不跟随自己",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_FLG, _POS, _BEH), (modes.DEBUG,)),
    per_char=_check_place_24_char,
)
def check_player_not_following_self(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 0 号玩家的 sp_flag.is_follow 恒为 0（调试模式下动态降级为 warning）。"""
    return run_per_char_check(ctx, U.PLAYER, _check_place_24_char)


def _check_place_25_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    is_follow = ctx.flag(cid, "is_follow")
    if is_follow == 0:
        return []
    dead, offline, in_got = (
        ctx.dead(cid),
        _offline_flags(ctx, cid),
        ctx.in_roster(cid),
    )
    if cid != 0 and in_got and not dead and not offline:
        return []
    vistor = ctx.flag(cid, "vistor")
    note = (
        "；已知缺陷：访客到期离开(visitor_service.visitor_leave)未清is_follow，若vistor==2大概率是该已知路径"
        if vistor == 2
        else ""
    )
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的sp_flag.is_follow={is_follow}非0，"
        f"但是否为玩家自身={cid == 0}，是否在npc_id_got中={in_got}，dead={dead}，"
        f"position={ctx.position(cid)}，be_bagged={ctx.flag(cid, 'be_bagged')}，"
        f"field_commission={ctx.flag(cid, 'field_commission')}，"
        f"escaping={ctx.flag(cid, 'escaping')}，vistor={vistor}，"
        f"是否在访客名册中={visitor.is_visitor(cid, ctx.game)}{note}"
    )
    return [
        make_failure(
            "PLACE-25", "跟随者必须在册、活着、在线", msg, [cid], severity=_WARN
        )
    ]


@register_check(
    "PLACE-25",
    "跟随者必须在册、活着、在线",
    deps=_deps(
        S.PER_CHARACTER,
        U.ALL,
        (_FLG, activity.DEAD, _POS),
        (visitor.KEY,),
        roster=True,
        ident=True,
    ),
    per_char=_check_place_25_char,
)
def check_follower_must_be_registered_alive_online(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 is_follow != 0 的角色非玩家、在编、存活且不带离线标记（warning）。"""
    return run_per_char_check(ctx, U.ALL, _check_place_25_char)


@register_check(
    "PLACE-27",
    "装袋搬运双向一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_FLG, _POS),
        (_ID,),
        roster=True,
        scene=True,
        ident=True,
    ),
)
def check_bagging_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验装袋搬走状态的双向一致性与被装袋者离线三件套（含 scene.by_room 残留检查）。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    if not c.exists(0):
        return failures
    for cid in c.all_cids:
        if cid == 0:
            continue
        bag_id = c.flag(cid, "bagging_chara_id")
        if bag_id != 0:
            msg = f"非玩家角色id={cid} name={c.char_name(cid)}的sp_flag.bagging_chara_id={bag_id}非0，只有玩家可持有该字段"
            failures.append(
                make_failure("PLACE-27", "装袋搬运双向一致", msg, [cid])
            )
    pl_bag = c.flag(0, "bagging_chara_id") or 0
    bagged = {cid for cid in c.all_cids if c.flag(cid, "be_bagged")}
    expected = {pl_bag} if pl_bag else set()
    if bagged != expected:
        names = [(cid, c.char_name(cid)) for cid in sorted(bagged)]
        msg = (
            f"玩家sp_flag.bagging_chara_id={pl_bag}，理论被搬者集合应为{sorted(expected)}，"
            f"但实际be_bagged=True的角色集合为{sorted(bagged)}（name: {names}）"
        )
        failures.append(
            make_failure(
                "PLACE-27", "装袋搬运双向一致", msg, sorted(bagged | expected)
            )
        )
    if pl_bag:
        bid = pl_bag
        if not c.exists(bid):
            msg = f"玩家sp_flag.bagging_chara_id={bid}指向的角色不在character_data中，pl.position={c.position(0)}"
            failures.append(
                make_failure("PLACE-27", "装袋搬运双向一致", msg, [bid])
            )
        else:
            be_bag = c.flag(bid, "be_bagged")
            in_got = c.in_roster(bid)
            pos = c.position(bid)
            scenes_with_bid = [
                path
                for path, rm in c.scene_by_room.items()
                if isinstance(rm, Mapping) and bid in rm.values()
            ]
            if not (
                be_bag
                and not in_got
                and pos == ["0", "0"]
                and not scenes_with_bid
            ):
                msg = (
                    f"被装袋角色id={bid} name={c.char_name(bid)}未完成离线三件套："
                    f"be_bagged={be_bag}，是否仍在npc_id_got中={in_got}，position={pos}，"
                    f"仍出现在场景={scenes_with_bid}"
                    f"（已知隐患：Script/Settle/default.py的handle_t_be_bagged效果id "
                    f"451在Behavior_Effect.csv中无引用，是死代码）"
                )
                failures.append(
                    make_failure("PLACE-27", "装袋搬运双向一致", msg, [bid])
                )
    return failures


def _check_place_28_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    perm = ctx.permanent_dormitory(cid)
    if perm == "" or perm != ctx.dormitory(cid):
        return []
    msg = (
        f"角色id={cid} name={ctx.char_name(cid)}的登记宿舍(permanent_dormitory)"
        f"={perm!r}与当前dormitory相同，说明离开特殊房间时的恢复点未清空该字段；"
        f"position={ctx.position(cid)}"
    )
    return [
        make_failure(
            "PLACE-28",
            "登记宿舍不得停留在与当前宿舍相同的值",
            msg,
            [cid],
            severity=_WARN,
        )
    ]


@register_check(
    "PLACE-28",
    "登记宿舍不得停留在与当前宿舍相同的值",
    deps=_deps(S.PER_CHARACTER, U.LIVE, (_PDORM, _DORM, _POS), ident=True),
    per_char=_check_place_28_char,
)
def check_permanent_dormitory_not_equal_to_dormitory(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 LIVE 域角色非空登记宿舍不等于当前宿舍（warning）。"""
    return run_per_char_check(ctx, U.LIVE, _check_place_28_char)


@register_check(
    "PLACE-29",
    "登记宿舍非空时必须是合法的普通宿舍房间",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_DORM, _PDORM, _FLG, abilities.TALENT, _POS),
        (facility.LEVEL, facility.OPEN, _ID, location.KEY),
        roster=True,
        ident=True,
    ),
)
def check_permanent_dormitory_is_valid_normal_room(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 LIVE 域角色非空且不同于当前宿舍的登记宿舍是开放的普通宿舍（warning）。"""
    c = resolve_ctx(ctx)
    normal_rooms = set(c.open_dormitory_room_occupancy())
    failures: list[CheckFailure] = []
    for cid in c.live_cids:
        perm = c.permanent_dormitory(cid)
        dorm = c.dormitory(cid)
        if perm == "" or perm == dorm or perm in normal_rooms:
            continue
        msg = (
            f"角色id={cid} name={c.char_name(cid)}的登记宿舍(permanent_dormitory)"
            f"={perm!r}不在开放普通宿舍房间池中(len={len(normal_rooms)})，当前dormitory={dorm!r}，"
            f"position={c.position(cid)}"
        )
        failures.append(
            make_failure(
                "PLACE-29",
                "登记宿舍非空时必须是合法的普通宿舍房间",
                msg,
                [cid],
                severity=_WARN,
            )
        )
    return failures


def _education_tags() -> set[str]:
    """从教育常量取班级教室与体育场地标签。"""
    from Script.System.Education_System import education_constant

    return set(education_constant.CLASSROOM_TAG_BY_COURSE_TYPE.values()) | {
        data[0] for data in education_constant.PE_PLACE_DATA.values()
    }


def _has_scene_tag(scene: object, tag: str) -> bool:
    """防御式读取场景标签列表。"""
    tags = getattr(scene, "scene_tag", None)
    return isinstance(tags, (list, tuple, set)) and tag in tags


@register_check("PLACE-30", "教室标签索引", deps=_deps(S.STATIC))
def check_place_30(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验教育标签索引内路径存在且带该标签，且带标签场景均在索引中。"""
    _ = ctx
    scenes = constant.scene_data
    places = getattr(constant, "place_data", None)
    if not isinstance(places, dict):
        return []
    failures: list[CheckFailure] = []
    for tag in sorted(_education_tags()):
        paths = places.get(tag, [])
        if not isinstance(paths, (list, tuple, set)):
            continue
        path_set = set(paths)
        for index, path in enumerate(paths):
            if (
                not isinstance(path, str)
                or path not in scenes
                or not _has_scene_tag(scenes[path], tag)
            ):
                msg = f"cid=None key=place_data[{tag!r}][{index}] value={path!r}；路径不存在或场景未带{tag!r}标签"
                failures.append(
                    make_failure("PLACE-30", "教室标签索引", msg, [])
                )
        for path, scene in scenes.items():
            if _has_scene_tag(scene, tag) and path not in path_set:
                msg = (
                    f"cid=None key=scene_data[{path!r}].scene_tag value={getattr(scene, 'scene_tag', None)!r}；"
                    f"place_data[{tag!r}]漏列此路径"
                )
                failures.append(
                    make_failure("PLACE-30", "教室标签索引", msg, [])
                )
    return failures


def _check_room_name(
    name_index: Mapping[str, tuple[str, ...]],
    scenes: Mapping[str, Any],
    tags: set[str],
    name: object,
    cid: int | None,
    key: str,
    failures: list[CheckFailure],
) -> None:
    """通过预建 scene_name_index 在 O(1) 内检查一次名称引用是否唯一解析。"""
    candidates = name_index.get(name, ()) if isinstance(name, str) else ()
    paths = [
        path
        for path in candidates
        if path in scenes and any(_has_scene_tag(scenes[path], t) for t in tags)
    ]
    if len(paths) != 1:
        msg = f"cid={cid!r} key={key} value={name!r}；匹配场景数={len(paths)}，路径={paths!r}，标签={sorted(tags)!r}"
        failures.append(
            make_failure(
                "PLACE-31",
                "教室名称无歧义",
                msg,
                [cid] if type(cid) is int else [],
            )
        )


@register_check(
    "PLACE-31",
    "教室名称无歧义",
    deps=_deps(
        S.CROSS_CHARACTER, U.ALL, (growth.KEY,), (education.SCHEDULE, _ID)
    ),
)
def check_place_31(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验全局课表与个人 0–3 课型的场景名唯一对应匹配教育标签的场景。"""
    from Script.System.Education_System import education_constant

    c = resolve_ctx(ctx)
    scenes = constant.scene_data
    name_index = c.scene_name_index
    failures: list[CheckFailure] = []
    classroom_tags = set(
        education_constant.CLASSROOM_TAG_BY_COURSE_TYPE.values()
    )
    for name in education.class_schedule(c.game):
        _check_room_name(
            name_index,
            scenes,
            classroom_tags,
            name,
            None,
            f"base.class_schedule[{name!r}]",
            failures,
        )
    for cid in c.all_cids:
        if c.growth_raw(cid) is None:
            continue
        selected = getattr(c.growth_view(cid), "selected_course", None)
        if not isinstance(selected, dict):
            continue
        for day, periods in selected.items():
            if not isinstance(periods, dict):
                continue
            for period, cell in periods.items():
                if not isinstance(cell, list) or len(cell) != 2:
                    continue
                course_type, target = cell
                if (
                    type(course_type) is not int
                    or course_type not in (0, 1, 2, 3)
                    or not isinstance(target, str)
                ):
                    continue
                if course_type == education_constant.COURSE_TYPE_PE:
                    data = education_constant.PE_PLACE_DATA.get(target)
                    tags = {data[0]} if data is not None else set()
                else:
                    tags = {
                        education_constant.CLASSROOM_TAG_BY_COURSE_TYPE[
                            course_type
                        ]
                    }
                _check_room_name(
                    name_index,
                    scenes,
                    tags,
                    target,
                    cid,
                    f"selected_course[{day!r}][{period!r}]",
                    failures,
                )
    return failures
