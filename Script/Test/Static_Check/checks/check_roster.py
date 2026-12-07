# -*- coding: UTF-8 -*-
"""
静态检查系统 - 监禁调教/访客/招募名册/外勤委托相关检查
实现 ROSTER 组 31 条纯快照不变式（ROSTER-01..ROSTER-23、ROSTER-25..ROSTER-30、ROSTER-32、ROSTER-33），
覆盖在编名册、场景成员关系、监禁与逃跑、监狱长、访客、邀请、招募、外勤委托、载具、外交官、助理与装袋自洽性。
"""

from __future__ import annotations

import collections
from collections.abc import Iterable, Mapping
import datetime
import math
import os

from Script.Config import game_config
from Script.Core import constant
from Script.Modules.domains import (
    abilities,
    activity,
    chara_life,
    commission,
    diplomacy,
    facility,
    flags,
    identity,
    location,
    modes,
    playthrough,
    prison,
    recruit,
    relations,
    roster,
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
from ..context import CheckContext, resolve_ctx

_ID = identity.KEY
_DBG = modes.DEBUG
_FLG = flags.KEY
_POS = activity.POSITION
_WT = chara_life.work_type.key
_DORM = chara_life.dormitory.key
_PDORM = chara_life.permanent_dormitory.key
_AID = relations.assistant_character_id.key


def _deps(
    scope: S,
    char: Iterable[str] = (),
    glob: Iterable[str] = (),
    *,
    clock: bool = False,
    ros: bool = False,
    scene: bool = False,
    player: Iterable[str] = (),
    ident: bool = False,
) -> CheckDeps:
    return CheckDeps(
        scope=scope,
        universe=U.ALL,
        char_keys=frozenset(char),
        global_keys=frozenset(glob),
        reads_clock=clock,
        reads_roster=ros,
        reads_scene_index=scene,
        reads_player_keys=frozenset(player),
        reads_identity_fields=ident,
    )


def _spath(pos: object) -> str:
    """将位置序列用 os.sep 拼接为场景路径，形状不合法时返回空串。"""
    if isinstance(pos, (list, tuple)) and all(isinstance(x, str) for x in pos):
        return os.sep.join(pos)
    return ""


def _prison_dorms() -> set[str]:
    """按 Prison 标签动态推导合法牢房场景路径集合。"""
    return {
        p
        for p, s in constant.scene_data.items()
        if "Prison" in getattr(s, "scene_tag", [])
    }


def _guest_rooms() -> set[str]:
    """按 Guest_Room 标签动态推导合法客房场景路径集合。"""
    return {
        p
        for p, s in constant.scene_data.items()
        if "Guest_Room" in getattr(s, "scene_tag", [])
    }


def _warden_dorm() -> str:
    """返回监狱长专属宿舍场景路径。"""
    return _spath(["关押", "休息室"])


def _invite_target(ctx: CheckContext) -> int:
    """读取邀请目标 id，非 int 时按 0 处理。"""
    target = visitor.invite(ctx.game)[0]
    return target if type(target) is int else 0


def _severity(ctx: CheckContext, always_warn: bool) -> Severity:
    """返回结构化严重级别：声明为 warning 或 debug 模式下均返回 WARNING。"""
    return Severity.WARNING if always_warn or ctx.debug_mode else Severity.ERROR


def _char_adv(ctx: CheckContext, cid: int) -> object:
    rec = ctx.char_record(cid)
    return rec.get("adv") if rec is not None else None


def _flag_detail(c: CheckContext, cid: int) -> str:
    return (
        f"field_commission={c.flag(cid, 'field_commission')}, "
        f"escaping={c.flag(cid, 'escaping')}, be_bagged={c.flag(cid, 'be_bagged')}, "
        f"in_diplomatic_visit={c.flag(cid, 'in_diplomatic_visit')}, vistor={c.flag(cid, 'vistor')}"
    )


def _fail(
    check_id: str,
    title: str,
    msg: str,
    ids: list[int],
    sev: Severity,
) -> CheckFailure:
    return make_failure(check_id, title, msg, ids, severity=sev)


@register_check(
    "ROSTER-01",
    "在编名册id自洽",
    deps=_deps(S.CROSS_CHARACTER, glob=(_ID, _DBG), ros=True),
)
def check_roster_id_self_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验在编名册中每个 id 都存在于身份表。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    return [
        _fail(
            "ROSTER-01",
            "在编名册id自洽",
            f"npc_id_got中的角色id={cid}在character_data中不存在，len(npc_id_got)={len(c.active_cids)}",
            [cid],
            sev,
        )
        for cid in c.active_cids
        if not c.exists(cid)
    ]


@register_check(
    "ROSTER-02",
    "玩家id不应出现在NPC名册里",
    deps=_deps(S.GLOBAL, glob=(playthrough.ROUND, _DBG), clock=True, ros=True),
)
def check_player_id_not_lingering_in_roster(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 0 号玩家不出现在在编 NPC 名册索引中。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    raw_idx = c.raw_roster_index
    in_raw = isinstance(raw_idx, (tuple, list, set, frozenset)) and 0 in raw_idx
    if not (in_raw or (c.live_mode and roster.has(0))):
        return []
    msg = (
        f"玩家id=0出现在roster.active()中(len={len(c.active_cids)})，game_time={c.now}，"
        f"game_round={c.game_round()}；该id绕过了roster边界校验或来自未清理的旧存档"
    )
    return [_fail("ROSTER-02", "玩家id不应出现在NPC名册里", msg, [0], sev)]


@register_check(
    "ROSTER-03",
    "在编干员与场景名册双向一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_POS, _FLG),
        (_ID, _DBG),
        ros=True,
        scene=True,
        ident=True,
    ),
)
def check_roster_scene_bidirectional_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验在编 NPC 恰好出现在 position 对应场景、离线角色不在任何场景且场景无幽灵 id。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "在编干员与场景名册双向一致"
    membership = c.scene_membership
    for path, room_map in c.scene_by_room.items():
        if not isinstance(room_map, Mapping):
            continue
        for cid in sorted(room_map.values()):
            if cid != 0 and not c.exists(cid):
                msg = f"场景{path}的在场角色（scene_state.occupants）中含幽灵角色id={cid}，character_data中不存在该id"
                failures.append(_fail("ROSTER-03", title, msg, [cid], sev))
    for cid in c.all_cids:
        if cid == 0:
            continue
        paths = membership.get(cid, ())
        if c.in_roster(cid):
            pos = c.position_tuple(cid)
            if not (
                isinstance(pos, (list, tuple))
                and pos
                and all(isinstance(x, str) for x in pos)
            ):
                msg = f"在编角色cid={cid} name={c.char_name(cid)!r} position={list(pos)!r}形状异常(应为非空且元素全为str的list)；{_flag_detail(c, cid)}"
                failures.append(_fail("ROSTER-03", title, msg, [cid], sev))
                continue
            expected = _spath(pos)
            if expected not in constant.scene_data:
                msg = f"在编角色cid={cid} name={c.char_name(cid)!r} position={list(pos)}对应路径{expected!r}不存在于scene_data中；{_flag_detail(c, cid)}"
                failures.append(_fail("ROSTER-03", title, msg, [cid], sev))
            elif paths != (expected,):
                msg = (
                    f"在编角色cid={cid} name={c.char_name(cid)!r} position={list(pos)}(期望仅出现在{expected!r})，"
                    f"实际出现在场景{list(paths)}中；{_flag_detail(c, cid)}"
                )
                failures.append(_fail("ROSTER-03", title, msg, [cid], sev))
        elif paths:
            msg = f"离线角色cid={cid} name={c.char_name(cid)!r} 不在npc_id_got中，却残留在场景{list(paths)}中；{_flag_detail(c, cid)}"
            failures.append(_fail("ROSTER-03", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-04",
    "离线来源flag必须对应真正的离线态",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS, activity.STATE, activity.BEHAVIOR),
        (_ID, _DBG),
        ros=True,
        scene=True,
        ident=True,
    ),
)
def check_offline_source_flag_matches_real_offline_state(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验带外勤/越狱/装袋标记的角色已退编、离场且坐标归零。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    membership = c.scene_membership
    off = ("field_commission", "escaping", "be_bagged")
    for cid in c.all_cids:
        if cid == 0 or not any(c.flag(cid, k) for k in off):
            continue
        problems: list[str] = []
        if c.in_roster(cid):
            problems.append("仍在npc_id_got在编名册中")
        hit = membership.get(cid, ())
        if hit:
            problems.append(f"仍残留在场景{list(hit)}中")
        pos = c.position(cid)
        if pos != ["0", "0"]:
            problems.append(f"position={pos!r}未归零")
        if problems:
            msg = (
                f"角色cid={cid} name={c.char_name(cid)!r} 三源flag("
                f"field_commission={c.flag(cid, 'field_commission')}, "
                f"escaping={c.flag(cid, 'escaping')}, be_bagged={c.flag(cid, 'be_bagged')})"
                f"指示应离线，但{'; '.join(problems)}；state={c.state(cid)}，"
                f"behavior.behavior_id={c.behavior(cid).behavior_id!r}"
            )
            failures.append(
                _fail(
                    "ROSTER-04",
                    "离线来源flag必须对应真正的离线态",
                    msg,
                    [cid],
                    sev,
                )
            )
    return failures


@register_check(
    "ROSTER-05",
    "监禁flag的来源分区完整",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS, _DORM, _PDORM),
        (prison.PRISONERS, _ID, _DBG),
        ident=True,
    ),
)
def check_imprisonment_flag_partition_completeness(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 imprisonment 集合恰为囚犯与逃犯的互斥并集。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "监禁flag的来源分区完整"
    imp = {
        cid for cid in c.all_cids if cid != 0 and c.flag(cid, "imprisonment")
    }
    esc = {cid for cid in c.all_cids if cid != 0 and c.flag(cid, "escaping")}
    pmap = prison.prisoners(c.game)
    prisoners = set(pmap)
    union = prisoners | esc
    for cid in imp - union:
        msg = (
            f"角色cid={cid} name={c.char_name(cid)!r} sp_flag.imprisonment为True，"
            f"但既不在base.prisoners也不escaping；position={c.position(cid)}，"
            f"dormitory={c.dormitory(cid)!r}，permanent_dormitory={c.permanent_dormitory(cid)!r}"
        )
        failures.append(_fail("ROSTER-05", title, msg, [cid], sev))
    for cid in union - imp:
        msg = (
            f"角色cid={cid} name={c.char_name(cid)!r} 在base.prisoners或escaping中，"
            f"但sp_flag.imprisonment为False；base.prisoners.get={pmap.get(cid)}"
        )
        failures.append(_fail("ROSTER-05", title, msg, [cid], sev))
    for cid in prisoners & esc:
        msg = (
            f"角色cid={cid} name={c.char_name(cid)!r} 同时在base.prisoners囚犯名册与escaping逃跑者集合中(应互斥)；"
            f"position={c.position(cid)}，dormitory={c.dormitory(cid)!r}"
        )
        failures.append(_fail("ROSTER-05", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-06",
    "囚犯名册条目结构合法且本人在编",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, abilities.ABILITY),
        (prison.PRISONERS, prison.SETTINGS, _ID, _DBG),
        clock=True,
        ros=True,
        ident=True,
    ),
)
def check_prisoner_record_shape_and_roster_membership(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.prisoners 记录形状、入狱时间、逃脱概率范围及本人在编与标记一致。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "囚犯名册条目结构合法且本人在编"
    now = c.now
    for cid, rec in prison.prisoners(c.game).items():
        if cid == 0 or not c.exists(cid):
            msg = f"囚犯名册键cid={cid}非法(0号玩家或character_data中不存在)，record={rec!r}"
            failures.append(_fail("ROSTER-06", title, msg, [cid], sev))
            continue
        problems: list[str] = []
        if not c.in_roster(cid):
            problems.append("不在npc_id_got在编名册中")
        if not (isinstance(rec, list) and len(rec) == 2):
            problems.append(f"record形状异常，期望长度2的list，实得{rec!r}")
        else:
            entry_time, prob = rec[0], rec[1]
            if not (
                isinstance(entry_time, datetime.datetime) and entry_time <= now
            ):
                problems.append(
                    f"入狱时间rec[0]={entry_time!r}不是<=game_time({now})的datetime"
                )
            if isinstance(prob, bool) or not isinstance(prob, (int, float)):
                problems.append(
                    f"逃脱概率rec[1]={prob!r}类型不是int/float或被bool污染"
                )
            elif not (math.isfinite(prob) and 0 <= prob <= 100):
                problems.append(
                    f"逃脱概率rec[1]={prob}超出[0,100]范围或非有限数"
                )
        if not c.flag(cid, "imprisonment"):
            problems.append("sp_flag.imprisonment为False")
        if c.flag(cid, "escaping"):
            problems.append("sp_flag.escaping为True(不应与在册囚犯并存)")
        if problems:
            ab = c.ability_raw(cid)
            msg = (
                f"囚犯cid={cid} name={c.char_name(cid)!r} 存在问题: {'; '.join(problems)}；record={rec!r}，"
                f"game_time={now}，ability[42]={ab.get('42')}，ability[45]={ab.get('45')}，"
                f"prison.setting(4)={prison.setting(4, game=c.game)}"
            )
            failures.append(_fail("ROSTER-06", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-07",
    "囚犯宿舍是互不重复的合法牢房",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_DORM, _PDORM, _POS),
        (prison.PRISONERS, _ID, _DBG),
        ident=True,
    ),
)
def check_prisoner_dormitory_uniqueness(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每名囚犯的宿舍均为互不重复的 Prison 标签牢房。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "囚犯宿舍是互不重复的合法牢房"
    prison_dorms = _prison_dorms()
    dorm_to_cids: dict[str, list[int]] = {}
    prisoners = prison.prisoner_ids(c.game)
    for cid in prisoners:
        if c.exists(cid):
            dorm_to_cids.setdefault(c.dormitory(cid), []).append(cid)
    for d, cids in dorm_to_cids.items():
        if d not in prison_dorms:
            for cid in cids:
                msg = (
                    f"囚犯cid={cid} name={c.char_name(cid)!r} 的宿舍dormitory={d!r}不在合法牢房集合PRISON_DORMS中；"
                    f"position={c.position(cid)}，permanent_dormitory={c.permanent_dormitory(cid)!r}，PRISON_DORMS={sorted(prison_dorms)}"
                )
                failures.append(_fail("ROSTER-07", title, msg, [cid], sev))
        if len(cids) > 1:
            names = [(cid, c.char_name(cid)) for cid in cids]
            msg = f"牢房{d!r}被多名囚犯共用: {names}，len(base.prisoners)={len(prisoners)}"
            failures.append(_fail("ROSTER-07", title, msg, list(cids), sev))
    return failures


@register_check(
    "ROSTER-08",
    "囚犯留在关押区且不得同时被装袋",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS, _DORM),
        (prison.PRISONERS, _ID, _DBG),
        player=(_POS,),
        ident=True,
    ),
)
def check_prisoner_stays_in_prison_area_and_not_bagged(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验囚犯不被装袋，且非 H 状态下位于关押区。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    for cid in prison.prisoner_ids(c.game):
        if not c.exists(cid):
            continue
        problems: list[str] = []
        if c.flag(cid, "be_bagged"):
            problems.append("同时被装袋(be_bagged=True)")
        if not c.flag(cid, "is_h"):
            pos = c.position_tuple(cid)
            if not (
                isinstance(pos, (list, tuple))
                and len(pos) >= 1
                and pos[0] == "关押"
            ):
                problems.append(
                    f"既不在H中也不在关押区，position={list(pos)!r}"
                )
        if problems:
            msg = (
                f"囚犯cid={cid} name={c.char_name(cid)!r} {'; '.join(problems)}；"
                f"position={c.position(cid)}，dormitory={c.dormitory(cid)!r}，"
                f"is_h={c.flag(cid, 'is_h')}，玩家position={c.position(0)}"
            )
            failures.append(
                _fail(
                    "ROSTER-08",
                    "囚犯留在关押区且不得同时被装袋",
                    msg,
                    [cid],
                    sev,
                )
            )
    return failures


@register_check(
    "ROSTER-09",
    "逃跑者处于完整离线态",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS),
        (prison.PRISONERS, _ID, _DBG),
        ros=True,
        scene=True,
        ident=True,
    ),
)
def check_escapee_full_offline_state(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验逃跑者保留 imprisonment、不在囚犯与在编名册、不在任何场景且未挂外勤。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    membership = c.scene_membership
    for cid in c.all_cids:
        if cid == 0 or not c.flag(cid, "escaping"):
            continue
        problems: list[str] = []
        if not c.flag(cid, "imprisonment"):
            problems.append("imprisonment应保留为True但为False")
        if prison.is_prisoner(cid, c.game):
            problems.append("仍残留在base.prisoners囚犯名册中")
        if c.in_roster(cid):
            problems.append("仍在npc_id_got在编名册中")
        hit = membership.get(cid, ())
        if hit:
            problems.append(f"仍残留在场景{list(hit)}中")
        pos = c.position(cid)
        if pos != ["0", "0"]:
            problems.append(f"position={pos!r}未归零")
        fc = c.flag(cid, "field_commission")
        if fc:
            problems.append(f"field_commission={fc}非零(逃犯不应挂外勤)")
        if problems:
            msg = f"逃跑者cid={cid} name={c.char_name(cid)!r} {'; '.join(problems)}"
            failures.append(
                _fail("ROSTER-09", "逃跑者处于完整离线态", msg, [cid], sev)
            )
    return failures


@register_check(
    "ROSTER-10",
    "逃跑者仍有一条可执行的追捕委托",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG,),
        (commission.KEY, prison.PRISONERS, _ID),
        ident=True,
    ),
)
def check_escapee_has_executable_capture_commission(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个 escaping 角色均存在未完成的追捕委托配置（warning）。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, True)
    failures: list[CheckFailure] = []
    if not game_config.config_commission:
        return failures
    finished = commission.finished(c.game)
    for cid in c.all_cids:
        if cid == 0 or not c.flag(cid, "escaping"):
            continue
        target_reward = f"追捕_{cid}_1"
        has_cap = any(
            getattr(com, "reward", "") == target_reward
            and com_id not in finished
            for com_id, com in game_config.config_commission.items()
        )
        if not has_cap:
            msg = (
                f"逃跑者cid={cid} name={c.char_name(cid)!r} 没有任何未完成的追捕委托(期望reward={target_reward!r})；"
                f"已完成的委托={sorted(finished)}，进行中的委托id列表={list(commission.ongoing(c.game))}，"
                f"当前囚犯数={len(prison.prisoner_ids(c.game))}"
            )
            failures.append(
                _fail(
                    "ROSTER-10",
                    "逃跑者仍有一条可执行的追捕委托",
                    msg,
                    [cid],
                    sev,
                )
            )
    return failures


@register_check(
    "ROSTER-11",
    "监狱长缓存唯一且指向真实岗位",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_WT, _DORM),
        (work.WARDEN, _ID, _DBG),
        ros=True,
        ident=True,
    ),
)
def check_warden_cache_unique_and_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验在编 191 岗位最多一人且 work.warden 引用存在且不冲突。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "监狱长缓存唯一且指向真实岗位"
    wid = work.warden(c.game)
    if type(wid) is not int:
        return [
            _fail(
                "ROSTER-11",
                title,
                f"监狱长(work.warden)类型异常: {wid!r}",
                [],
                sev,
            )
        ]
    wardens = {
        cid
        for cid in c.active_cids
        if cid != 0 and c.exists(cid) and c.work_type(cid) == 191
    }
    if len(wardens) > 1:
        details = [(cid, c.char_name(cid), c.dormitory(cid)) for cid in wardens]
        msg = f"存在{len(wardens)}名在编工作类型191(监狱长)的角色，超过唯一上限: {details}，work.warden()={wid}"
        failures.append(_fail("ROSTER-11", title, msg, list(wardens), sev))
    if wid:
        if not c.exists(wid):
            failures.append(
                _fail(
                    "ROSTER-11",
                    title,
                    f"work.warden()={wid}指向的角色不存在于character_data中",
                    [wid],
                    sev,
                )
            )
        elif wardens - {wid}:
            others = sorted(wardens - {wid})
            msg = f"work.warden()={wid}与另外在编191岗位角色冲突: {[(cid, c.char_name(cid)) for cid in others]}"
            failures.append(_fail("ROSTER-11", title, msg, [wid] + others, sev))
    return failures


@register_check(
    "ROSTER-12",
    "监狱长身份软约束",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_WT, _DORM, _PDORM, _FLG),
        (work.WARDEN, prison.PRISONERS, _ID),
        ros=True,
        player=(_FLG,),
        ident=True,
    ),
)
def check_warden_identity_soft_constraints(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非零监狱长在编、住关押休息室且非囚犯/访客/外勤/被装袋（warning）。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, True)
    wid = work.warden(c.game)
    if not wid or not c.exists(wid):
        return []
    warden_dorm = _warden_dorm()
    problems: list[str] = []
    if not c.in_roster(wid):
        problems.append("不在npc_id_got在编名册中")
    if c.work_type(wid) != 191:
        problems.append(f"work.work_type={c.work_type(wid)}不是191")
    if c.dormitory(wid) != warden_dorm:
        problems.append(
            f"dormitory={c.dormitory(wid)!r}不是关押/休息室({warden_dorm!r})"
        )
    if prison.is_prisoner(wid, c.game):
        problems.append("是当前囚犯(在base.prisoners中)")
    if c.flag(wid, "vistor") == 1:
        problems.append("当前是在岛访客(vistor==1)")
    fc = c.flag(wid, "field_commission")
    if fc:
        problems.append(f"field_commission={fc}非零(在外勤中)")
    if c.flag(wid, "be_bagged"):
        problems.append("被装袋(be_bagged=True)")
    if not problems:
        return []
    bag_id = c.flag(0, "bagging_chara_id") if c.exists(0) else None
    msg = (
        f"监狱长wid={wid} name={c.char_name(wid)!r} 偏离期望状态: {'; '.join(problems)}；"
        f"permanent_dormitory={c.permanent_dormitory(wid)!r}，玩家bagging_chara_id={bag_id}"
    )
    return [_fail("ROSTER-12", "监狱长身份软约束", msg, [wid], sev)]


@register_check(
    "ROSTER-13",
    "监禁调教设置键齐全且取值在选项范围内",
    deps=_deps(S.GLOBAL, glob=(prison.SETTINGS, _DBG)),
)
def check_confinement_training_setting_keys_and_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.prison_settings 键齐全且取值为合法选项下标整数。"""
    c = resolve_ctx(ctx)
    settings = prison.settings(c.game)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "监禁调教设置键齐全且取值在选项范围内"
    for cid in game_config.config_confinement_training_setting:
        option = game_config.config_confinement_training_setting_option.get(
            cid, []
        )
        if cid not in settings:
            failures.append(
                _fail(
                    "ROSTER-13",
                    title,
                    f"设置项cid={cid}缺失于base.prison_settings，option长度={len(option)}",
                    [],
                    sev,
                )
            )
            continue
        v = settings[cid]
        if type(v) is not int:
            failures.append(
                _fail(
                    "ROSTER-13",
                    title,
                    f"设置项cid={cid}取值v={v!r}类型不是int(可能被bool污染)",
                    [],
                    sev,
                )
            )
        elif not (0 <= v < len(option)):
            msg = f"设置项cid={cid}取值v={v}越界，option长度={len(option)}，完整设置={dict(settings)}"
            failures.append(_fail("ROSTER-13", title, msg, [], sev))
    return failures


@register_check(
    "ROSTER-14",
    "访客名册与访客flag完全等价",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _DORM),
        (visitor.KEY, _ID, _DBG),
        ros=True,
        ident=True,
    ),
)
def check_visitor_registry_and_flag_equivalence(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.visitor 与 sp_flag.vistor==1 等价且全部当前访客在编。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "访客名册与访客flag完全等价"
    vis_flag = {
        cid for cid in c.all_cids if cid != 0 and c.flag(cid, "vistor") == 1
    }
    vis_reg = set(visitor.visitors(c.game))
    for cid in vis_reg - vis_flag:
        v = c.flag(cid, "vistor") if c.exists(cid) else None
        failures.append(
            _fail(
                "ROSTER-14",
                title,
                f"cid={cid}在访客名册中，但sp_flag.vistor={v}不为1",
                [cid],
                sev,
            )
        )
    for cid in vis_flag - vis_reg:
        msg = f"cid={cid} name={c.char_name(cid)!r} sp_flag.vistor==1，但不在访客名册中，dormitory={c.dormitory(cid)!r}"
        failures.append(_fail("ROSTER-14", title, msg, [cid], sev))
    for cid in vis_reg - c.active_set:
        msg = f"访客cid={cid} name={c.char_name(cid)!r} 不在cache.npc_id_got在编名册中"
        failures.append(_fail("ROSTER-14", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-15",
    "访客住在互不重复的客房",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_DORM, _POS),
        (visitor.KEY, facility.OPEN, _ID, _DBG),
        ident=True,
    ),
)
def check_visitor_room_uniqueness(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每名访客住在互不重复的 Guest_Room 客房中。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "访客住在互不重复的客房"
    guest_rooms = _guest_rooms()
    room_to_cids: dict[str, list[int]] = {}
    for cid in visitor.visitors(c.game):
        if not c.exists(cid):
            failures.append(
                _fail(
                    "ROSTER-15",
                    title,
                    f"访客cid={cid}不在character_data中",
                    [cid],
                    sev,
                )
            )
            continue
        d = c.dormitory(cid)
        room_to_cids.setdefault(d, []).append(cid)
        if d not in guest_rooms:
            open_2000 = {
                k: v
                for k, v in facility.opens(c.game).items()
                if 2000 < k < 2100
            }
            msg = (
                f"访客cid={cid} name={c.char_name(cid)!r} 的dormitory={d!r}不在合法客房集合GUEST_ROOMS中；"
                f"position={c.position(cid)}，访客上限={visitor.capacity(c.game)}，facility_open(2000-2099)={open_2000}"
            )
            failures.append(_fail("ROSTER-15", title, msg, [cid], sev))
    for d, cids in room_to_cids.items():
        if len(cids) > 1:
            names = [(cid, c.char_name(cid)) for cid in cids]
            failures.append(
                _fail(
                    "ROSTER-15",
                    title,
                    f"客房{d!r}被多名访客共用: {names}",
                    list(cids),
                    sev,
                )
            )
    return failures


@register_check(
    "ROSTER-16",
    "访客人数不超过客房上限",
    deps=_deps(S.GLOBAL, glob=(visitor.KEY, facility.OPEN, facility.LEVEL)),
)
def check_visitor_count_within_capacity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验访客人数不超过已开放客房上限（warning）。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, True)
    visitors = visitor.visitors(c.game)
    cap = visitor.capacity(c.game)
    if len(visitors) <= cap:
        return []
    open_2000 = {
        k: v for k, v in facility.opens(c.game).items() if 2000 < k < 2100
    }
    msg = (
        f"当前访客数={len(visitors)}超过访客上限={cap}；"
        f"facility_open(2000-2099)={open_2000}，facility_level[13]={facility.levels(c.game).get(13)}"
    )
    return [
        _fail("ROSTER-16", "访客人数不超过客房上限", msg, list(visitors), sev)
    ]


@register_check(
    "ROSTER-17",
    "没有严重逾期未结算的访客",
    deps=_deps(S.GLOBAL, glob=(visitor.KEY,), clock=True),
)
def check_no_severely_overdue_visitors(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.visitor 中没有离开时刻已逾期一整天以上的访客（warning）。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, True)
    failures: list[CheckFailure] = []
    now = c.now
    for cid, end in visitor.visitors(c.game).items():
        delta = now - end
        if delta.days >= 1:
            msg = (
                f"访客cid={cid}到期时间{end}已逾期{delta}，超过一整天未结算(可能日结算漏跑或该访客被卡住)；"
                f"game_time={now}，上次随机来访={visitor.last_arrival(c.game)}，罗德岛抵达过别处={visitor.moved(c.game)}"
            )
            failures.append(
                _fail("ROSTER-17", "没有严重逾期未结算的访客", msg, [cid], sev)
            )
    return failures


@register_check(
    "ROSTER-18",
    "邀请栏结构完整、空目标必归零",
    deps=_deps(
        S.GLOBAL, glob=(visitor.KEY, facility.LEVEL, _ID, _DBG), clock=True
    ),
)
def check_invite_visitor_shape_integrity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验邀请栏 (目标id, 进度) 类型与空目标归零约束。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    raw = visitor.invite(c.game)
    problems: list[str] = []
    if type(raw[0]) is not int:
        problems.append(f"目标={raw[0]!r}类型不是int")
    x = raw[1]
    if (
        isinstance(x, bool)
        or not isinstance(x, (int, float))
        or not math.isfinite(x)
        or x < 0
    ):
        problems.append(f"进度={x!r}不是非负有限数")
    elif type(raw[0]) is int and raw[0] == 0 and x != 0:
        problems.append(f"目标为0但进度={x!r}未归零")
    if not problems:
        return []
    target = raw[0] if type(raw[0]) is int else None
    exists = c.exists(target) if target else None
    msg = (
        f"邀请(目标, 进度)={raw!r}存在问题: {'; '.join(problems)}；"
        f"facility_level[13]={facility.levels(c.game).get(13)}，"
        f"game_time={c.now}，目标是否存在于character_data={exists}"
    )
    return [
        _fail(
            "ROSTER-18",
            "邀请栏结构完整、空目标必归零",
            msg,
            [target] if target else [],
            sev,
        )
    ]


@register_check(
    "ROSTER-19",
    "邀请目标仍是合法的未入编候选",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS),
        (
            visitor.KEY,
            facility.OPEN,
            recruit.PENDING,
            prison.PRISONERS,
            _ID,
            _DBG,
        ),
        ros=True,
        ident=True,
    ),
)
def check_invite_target_still_valid_candidate(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非零邀请目标存在且仍是合法的未入编候选。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    title = "邀请目标仍是合法的未入编候选"
    t = _invite_target(c)
    if not t:
        return []
    if not c.exists(t):
        msg = f"邀请目标t={t}不存在于character_data中，邀请(目标, 进度)={visitor.invite(c.game)!r}"
        return [_fail("ROSTER-19", title, msg, [t], sev)]
    problems: list[str] = []
    if c.in_roster(t):
        problems.append("已在npc_id_got在编名册中")
    if visitor.is_visitor(t, c.game):
        problems.append("已在访客名册中")
    if t in recruit.pending(c.game):
        problems.append("已在recruit.pending()待确认招募名单中")
    if prison.is_prisoner(t, c.game):
        problems.append("已在base.prisoners囚犯名册中")
    if c.flag(t, "vistor") == 1:
        problems.append("当前是在岛访客(vistor==1)")
    if c.flag(t, "imprisonment"):
        problems.append("sp_flag.imprisonment为True")
    if c.flag(t, "escaping"):
        problems.append("sp_flag.escaping为True")
    fc = c.flag(t, "field_commission")
    if fc:
        problems.append(f"sp_flag.field_commission={fc}非零")
    where = c.position(t)
    if where != ["0", "0"]:
        problems.append(f"position={where!r}未归零(未入编角色的必要属性)")
    if not problems:
        return []
    msg = (
        f"邀请目标t={t} name={c.char_name(t)!r} adv={_char_adv(c, t)} 不再是合法候选: {'; '.join(problems)}；"
        f"访客数={len(visitor.visitors(c.game))}，访客上限={visitor.capacity(c.game)}"
    )
    return [_fail("ROSTER-19", title, msg, [t], sev)]


@register_check(
    "ROSTER-20",
    "待确认招募名单合法",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS),
        (recruit.PENDING, visitor.KEY, facility.LEVEL, _ID, _DBG),
        ros=True,
        ident=True,
    ),
)
def check_recruited_id_pool_validity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验待确认招募名单不含 0 或不存在 id，且成员均不在编、无身份冲突。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "待确认招募名单合法"
    pending = recruit.pending(c.game)
    for cid in pending:
        if cid == 0 or not c.exists(cid):
            msg = f"recruited_id中的cid={cid}非法(0号玩家或不存在于character_data)，全量recruited_id={sorted(pending)}"
            failures.append(_fail("ROSTER-20", title, msg, [cid], sev))
            continue
        problems: list[str] = []
        if c.in_roster(cid):
            problems.append("已在npc_id_got在编名册中")
        if visitor.is_visitor(cid, c.game):
            problems.append("已在访客名册中")
        if c.flag(cid, "vistor") == 1:
            problems.append("当前是在岛访客(vistor==1)")
        if c.flag(cid, "imprisonment"):
            problems.append("sp_flag.imprisonment为True")
        if c.flag(cid, "escaping"):
            problems.append("sp_flag.escaping为True")
        fc = c.flag(cid, "field_commission")
        if fc:
            problems.append(f"sp_flag.field_commission={fc}非零")
        pos = c.position(cid)
        if pos != ["0", "0"]:
            problems.append(f"position={pos!r}未归零")
        if problems:
            msg = (
                f"待确认招募cid={cid} name={c.char_name(cid)!r} adv={_char_adv(c, cid)} {'; '.join(problems)}；"
                f"len(npc_id_got)={len(c.active_cids)}，people_max={facility.people_max(c.game)}"
            )
            failures.append(_fail("ROSTER-20", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-21",
    "当前访客与其它名册身份互斥",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG,),
        (
            visitor.KEY,
            recruit.PENDING,
            commission.KEY,
            prison.PRISONERS,
            _ID,
            _DBG,
        ),
        ros=True,
        ident=True,
    ),
)
def check_visitor_identity_mutual_exclusion(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验当前访客不与待确认招募、邀请目标、外勤、囚犯或逃犯集合相交。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    vis_ids = set(visitor.visitors(c.game))
    pending = recruit.pending(c.game)
    t = _invite_target(c)
    comm_ids: set[int] = set()
    for r in commission.ongoing(c.game).values():
        comm_ids |= set(r.team)
    named = {
        "待确认招募(recruited_id)": pending,
        "邀请目标(invite_visitor)": {t} if t else set(),
        "外勤中(base.commission)": comm_ids,
        "囚犯(base.prisoners)": set(prison.prisoner_ids(c.game)),
        "逃跑者(escaping)": {
            cid for cid in c.all_cids if cid != 0 and c.flag(cid, "escaping")
        },
    }
    for cid in vis_ids:
        hit = [label for label, s in named.items() if cid in s]
        if hit:
            msg = (
                f"访客cid={cid} name={c.char_name(cid)!r} 同时命中身份集合: {hit}；"
                f"vistor={c.flag(cid, 'vistor') if c.exists(cid) else None}，recruited_id={sorted(pending)}，"
                f"邀请(目标, 进度)={visitor.invite(c.game)!r}，cid in npc_id_got={c.in_roster(cid)}"
            )
            failures.append(
                _fail(
                    "ROSTER-21", "当前访客与其它名册身份互斥", msg, [cid], sev
                )
            )
    return failures


@register_check(
    "ROSTER-22",
    "招募线记录形状与进度范围",
    deps=_deps(
        S.GLOBAL, glob=(recruit.LINES, facility.LEVEL, _DBG), clock=True
    ),
)
def check_recruit_line_shape_and_progress_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验招募线进度落在 [0, 100) 且策略与主专员字段类型合法。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    sids = set(game_config.config_recruitment_strategy)
    for lid, rec in recruit.lines(c.game).items():
        problems: list[str] = []
        progress, strategy, main_hr = (
            rec["progress"],
            rec["strategy"],
            rec["main"],
        )
        if (
            isinstance(progress, bool)
            or not isinstance(progress, (int, float))
            or not math.isfinite(progress)
            or not (0 <= progress < 100)
        ):
            problems.append(
                f"进度progress={progress!r}不在[0,100)内、非有限数或被bool污染"
            )
        if type(strategy) is not int:
            problems.append(f"策略id strategy={strategy!r}类型不是int")
        elif sids and strategy not in sids:
            problems.append(
                f"策略id strategy={strategy}不在game_config.config_recruitment_strategy中"
            )
        if type(main_hr) is not int:
            problems.append(f"主专员id main={main_hr!r}类型不是int")
        if problems:
            msg = (
                f"招募线lid={lid} record={rec!r} {'; '.join(problems)}；"
                f"facility_level[7]={facility.levels(c.game).get(7)}，game_time={c.now}"
            )
            failures.append(
                _fail("ROSTER-22", "招募线记录形状与进度范围", msg, [], sev)
            )
    return failures


@register_check(
    "ROSTER-23",
    "招募线主专员真实可用且不重复",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_WT, _FLG),
        (recruit.LINES, _ID, location.KEY, _DBG),
        ros=True,
        ident=True,
    ),
)
def check_recruit_line_main_hr_validity_and_uniqueness(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验招募线主专员存在、岗位为 71、lead_state 不为 GONE 且不重复主理。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "招募线主专员真实可用且不重复"
    lines = recruit.lines(c.game)
    mains = [rec["main"] for rec in lines.values() if rec["main"]]
    dup = {cid for cid in mains if mains.count(cid) > 1}
    if dup:
        msg = f"以下角色同时是多条招募线的主专员(重复): {sorted(dup)}；完整recruit_line={lines}"
        failures.append(_fail("ROSTER-23", title, msg, sorted(dup), sev))
    for cid in set(mains):
        problems: list[str] = []
        exists = c.exists(cid)
        if not exists:
            problems.append("不存在于character_data")
        else:
            wt = c.work_type(cid)
            if wt != 71:
                problems.append(f"work.work_type={wt}不是71")
            elif c.work_lead_state(cid, work.HR_WORK) is work.LeadState.GONE:
                problems.append("不在npc_id_got且无可返舰离舰标记")
        if problems:
            msg = (
                f"主专员cid={cid} name={c.char_name(cid)!r} {'; '.join(problems)}；"
                f"field_commission={c.flag(cid, 'field_commission') if exists else None}，"
                f"cid in npc_id_got={c.in_roster(cid)}，work.roster(71)={work.roster(work.HR_WORK, c.game)}"
            )
            failures.append(_fail("ROSTER-23", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-25",
    "进行中委托记录结构合法、人员全局唯一",
    deps=_deps(S.GLOBAL, glob=(commission.KEY, _DBG), clock=True),
)
def check_ongoing_commission_shape_and_member_uniqueness(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验进行中委托 id 非零且同一干员不重复出现在同委托或跨委托队伍中。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    seen: dict[int, int] = {}
    for mid, r in commission.ongoing(c.game).items():
        problems: list[str] = []
        if mid == 0:
            problems.append(f"委托id={mid!r}非法(应为非零int)")
        members = list(r.team)
        if len(members) != len(set(members)):
            problems.append(f"队伍内部有重复干员id: {members}")
        dup_across = set(members) & set(seen)
        if dup_across:
            problems.append(
                f"以下干员同时出现在别的委托中: {[(cid, seen[cid]) for cid in dup_across]}"
            )
        for cid in members:
            seen.setdefault(cid, mid)
        if problems:
            msg = f"委托mid={mid} {'; '.join(problems)}；完整record={r!r}，game_time={c.now}"
            failures.append(
                _fail(
                    "ROSTER-25",
                    "进行中委托记录结构合法、人员全局唯一",
                    msg,
                    members,
                    sev,
                )
            )
    return failures


@register_check(
    "ROSTER-26",
    "外勤名单与角色外勤flag双向一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS),
        (commission.KEY, _ID, _DBG),
        ros=True,
        scene=True,
        ident=True,
    ),
)
def check_field_commission_membership_flag_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验进行中委托队伍名单与角色 sp_flag.field_commission 双向一致。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "外勤名单与角色外勤flag双向一致"
    mem_scene = c.scene_membership
    membership: dict[int, int] = {}
    for mid, r in commission.ongoing(c.game).items():
        for cid in r.team:
            if cid == 0 or not c.exists(cid):
                failures.append(
                    _fail(
                        "ROSTER-26",
                        title,
                        f"委托mid={mid}人员列表含非法cid={cid}",
                        [cid] if isinstance(cid, int) else [],
                        sev,
                    )
                )
                continue
            fc = c.flag(cid, "field_commission")
            if fc != mid:
                msg = (
                    f"委托mid={mid}人员cid={cid} name={c.char_name(cid)!r} 的sp_flag.field_commission={fc}"
                    f"与所属委托不一致；cid in npc_id_got={c.in_roster(cid)}，"
                    f"position={c.position(cid)}，命中场景={list(mem_scene.get(cid, ()))}"
                )
                failures.append(_fail("ROSTER-26", title, msg, [cid], sev))
            membership[cid] = mid
    flagged = {
        cid
        for cid in c.all_cids
        if cid != 0 and c.flag(cid, "field_commission")
    }
    for cid in flagged - set(membership):
        msg = (
            f"角色cid={cid} name={c.char_name(cid)!r} sp_flag.field_commission={c.flag(cid, 'field_commission')}非零，"
            f"但未出现在任何委托记录的人员列表中；cid in npc_id_got={c.in_roster(cid)}，"
            f"position={c.position(cid)}，命中场景={list(mem_scene.get(cid, ()))}"
        )
        failures.append(_fail("ROSTER-26", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-27",
    "外勤人员不得兼任访客/囚犯/助理/监狱长/招募目标",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _WT, _DORM),
        (
            commission.KEY,
            visitor.KEY,
            recruit.PENDING,
            prison.PRISONERS,
            work.WARDEN,
            _ID,
            _DBG,
        ),
        player=(_AID,),
        ident=True,
    ),
)
def check_field_commission_member_identity_exclusion(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验外勤队员不兼任访客、待确认招募、囚犯、邀请目标、监狱长、逃跑者或助理。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "外勤人员不得兼任访客/囚犯/助理/监狱长/招募目标"
    comm_ids: set[int] = set()
    comm_of: dict[int, int] = {}
    for mid, r in commission.ongoing(c.game).items():
        for cid in r.team:
            comm_ids.add(cid)
            comm_of.setdefault(cid, mid)
    t = _invite_target(c)
    assistant = c.assistant_id(0) if c.exists(0) else 0
    wid = work.warden(c.game)
    forbidden = {
        "访客(base.visitor)": set(visitor.visitors(c.game)),
        "待确认招募(recruited_id)": recruit.pending(c.game),
        "囚犯(base.prisoners)": set(prison.prisoner_ids(c.game)),
        "邀请目标(invite_visitor)": {t} if t else set(),
        "监狱长(work.warden)": {wid} if wid else set(),
        "逃跑者(escaping)": {
            cid for cid in c.all_cids if cid != 0 and c.flag(cid, "escaping")
        },
        "助理(assistant_character_id)": {assistant} if assistant else set(),
    }
    for cid in comm_ids:
        exists = c.exists(cid)
        hit = [label for label, s in forbidden.items() if cid in s]
        if hit:
            msg = (
                f"外勤中cid={cid} name={c.char_name(cid)!r}(委托mid={comm_of.get(cid)}) 同时命中身份集合: {hit}；"
                f"work.work_type={c.work_type(cid) if exists else None}，work.warden()={wid}，"
                f"assistant_character_id={assistant}，dormitory={c.dormitory(cid) if exists else None}"
            )
            failures.append(_fail("ROSTER-27", title, msg, [cid], sev))
        if exists:
            if c.flag(cid, "vistor") == 1:
                msg = f"外勤中cid={cid} name={c.char_name(cid)!r}(委托mid={comm_of.get(cid)}) sp_flag.vistor==1(当前在岛访客)"
                failures.append(_fail("ROSTER-27", title, msg, [cid], sev))
            if c.flag(cid, "imprisonment"):
                msg = f"外勤中cid={cid} name={c.char_name(cid)!r}(委托mid={comm_of.get(cid)}) sp_flag.imprisonment为True"
                failures.append(_fail("ROSTER-27", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-28",
    "载具外勤中数与委托明细守恒",
    deps=_deps(S.GLOBAL, glob=(commission.KEY, commission.VEHICLES, _DBG)),
)
def check_vehicle_busy_count_conservation(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验载具外勤中数量与进行中委托明细载具占用守恒。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "载具外勤中数与委托明细守恒"
    used: collections.Counter[int] = collections.Counter()
    ongoing = commission.ongoing(c.game)
    for r in ongoing.values():
        used.update(r.vehicles)
    vehicles = commission.vehicles(c.game)
    for vid in set(used) - set(vehicles):
        failures.append(
            _fail(
                "ROSTER-28",
                title,
                f"委托明细中出现的载具vid={vid}未在载具表中登记，使用次数={used[vid]}",
                [],
                sev,
            )
        )
    for vid, v in vehicles.items():
        if not all(type(x) is int for x in v):
            failures.append(
                _fail(
                    "ROSTER-28",
                    title,
                    f"载具表[{vid}]类型异常，期望(拥有数,外勤中数)两个int，实得{v!r}",
                    [],
                    sev,
                )
            )
            continue
        own, busy = v[0], v[1]
        u = used.get(vid, 0)
        if not (0 <= busy <= own):
            failures.append(
                _fail(
                    "ROSTER-28",
                    title,
                    f"载具vid={vid} 外勤中数busy={busy}不在[0,拥有数own={own}]范围内",
                    [],
                    sev,
                )
            )
        if busy != u:
            detail = {mid: r.vehicles for mid, r in ongoing.items()}
            msg = f"载具vid={vid} 缓存外勤中数busy={busy}与委托明细实际出现次数{u}不一致，vehicles[{vid}]={v}，委托载具明细={detail}"
            failures.append(_fail("ROSTER-28", title, msg, [], sev))
    return failures


@register_check(
    "ROSTER-29",
    "进行中委托id有效且未逾期",
    deps=_deps(
        S.GLOBAL, glob=(commission.KEY, _DBG, modes.TIME_STOP), clock=True
    ),
)
def check_ongoing_commission_id_valid_and_not_overdue(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验进行中委托 id 有效且非调试/非时停模式下未逾期。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "进行中委托id有效且未逾期"
    cfg_loaded = bool(game_config.config_commission)
    now = c.now
    for mid, r in commission.ongoing(c.game).items():
        if cfg_loaded and mid not in game_config.config_commission:
            failures.append(
                _fail(
                    "ROSTER-29",
                    title,
                    f"进行中委托mid={mid}在game_config.config_commission中查不到配置",
                    [],
                    sev,
                )
            )
        if not c.debug_mode and not c.time_stop and not (r.end > now):
            members = list(r.team)
            msg = (
                f"委托mid={mid}已到期或逾期，end_time={r.end}，game_time={now}，逾期时长={now - r.end}；"
                f"人员={members}，已完成的委托={sorted(commission.finished(c.game))}"
            )
            failures.append(_fail("ROSTER-29", title, msg, members, sev))
    return failures


@register_check(
    "ROSTER-30",
    "外交官表与角色外派flag双向一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _WT, _POS),
        (diplomacy.KEY, location.KEY, _ID, _DBG),
        ros=True,
        ident=True,
    ),
)
def check_diplomat_registry_and_flag_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验外交官表、角色外派 flag 与在编状态双向一致。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "外交官表与角色外派flag双向一致"
    cur_country = c.current_country()
    posts = diplomacy.table(c.game)
    for country, post in posts.items():
        did = post["diplomat"]
        if not did:
            continue
        if not c.exists(did):
            failures.append(
                _fail(
                    "ROSTER-30",
                    title,
                    f"国家{country}的外交官did={did}不存在于character_data中",
                    [did],
                    sev,
                )
            )
            continue
        problems: list[str] = []
        visit = c.flag(did, "in_diplomatic_visit")
        if visit != country:
            problems.append(
                f"sp_flag.in_diplomatic_visit={visit}与所属国家{country}不一致"
            )
        if country != cur_country:
            if c.in_roster(did):
                problems.append(
                    f"外派到非当前所在国({country}!={cur_country})但仍在npc_id_got在编名册中"
                )
        elif not c.in_roster(did):
            problems.append(
                f"外派国家与当前所在国一致({country})但不在npc_id_got在编名册中"
            )
        if problems:
            msg = (
                f"国家{country}外交官did={did} name={c.char_name(did)!r} {'; '.join(problems)}；"
                f"work.work_type={c.work_type(did)}，所在国家={cur_country}，position={c.position(did)}"
            )
            failures.append(_fail("ROSTER-30", title, msg, [did], sev))
    for cid in c.all_cids:
        if cid == 0:
            continue
        visit = c.flag(cid, "in_diplomatic_visit")
        if visit and posts.get(visit, diplomacy.VACANT)["diplomat"] != cid:
            slot = posts.get(visit, diplomacy.VACANT)
            msg = (
                f"角色cid={cid} name={c.char_name(cid)!r} sp_flag.in_diplomatic_visit={visit}，"
                f"但diplomacy[{visit}]={slot!r}的外交官不指回该角色"
            )
            failures.append(_fail("ROSTER-30", title, msg, [cid], sev))
    return failures


@register_check(
    "ROSTER-32",
    "助理身份互斥",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG,),
        (visitor.KEY, work.WARDEN, prison.PRISONERS, _ID, _DBG),
        ros=True,
        player=(_AID,),
        ident=True,
    ),
)
def check_assistant_identity_exclusion(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验当前助理存在、在编且不兼任访客、监狱长、囚犯、外勤、逃跑者或被装袋。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    title = "助理身份互斥"
    if not c.exists(0):
        return []
    a = c.assistant_id(0)
    if type(a) is not int:
        return [
            _fail(
                "ROSTER-32",
                title,
                f"cd[0].assistant_character_id类型异常: {a!r}",
                [],
                sev,
            )
        ]
    if not a:
        return []
    if not c.exists(a):
        return [
            _fail(
                "ROSTER-32",
                title,
                f"助理a={a}不存在于character_data中",
                [a],
                sev,
            )
        ]
    problems: list[str] = []
    if not c.in_roster(a):
        problems.append("不在npc_id_got在编名册中")
    is_vis, vflag = visitor.is_visitor(a, c.game), c.flag(a, "vistor")
    if is_vis or vflag == 1:
        problems.append(f"当前是访客(在访客名册={is_vis}, vistor={vflag})")
    if a == work.warden(c.game):
        problems.append("同时是监狱长(work.warden)")
    if prison.is_prisoner(a, c.game) or c.flag(a, "imprisonment"):
        problems.append("同时是囚犯(在base.prisoners中或imprisonment为True)")
    fc = c.flag(a, "field_commission")
    if fc:
        problems.append(f"field_commission={fc}非零(外勤中)")
    if c.flag(a, "escaping"):
        problems.append("sp_flag.escaping为True")
    if c.flag(a, "be_bagged"):
        problems.append("sp_flag.be_bagged为True")
    if not problems:
        return []
    return [
        _fail(
            "ROSTER-32",
            title,
            f"助理a={a} name={c.char_name(a)!r} {'; '.join(problems)}",
            [a],
            sev,
        )
    ]


@register_check(
    "ROSTER-33",
    "装袋双方记录双向一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        (_FLG, _POS),
        (prison.PRISONERS, visitor.KEY, _ID, _DBG),
        ros=True,
        scene=True,
        player=(_FLG, _POS),
        ident=True,
    ),
)
def check_bagging_pair_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验玩家 bagging_chara_id 与目标 be_bagged 双向互指，且被装袋者完整离线无身份冲突。"""
    c = resolve_ctx(ctx)
    sev = _severity(c, False)
    failures: list[CheckFailure] = []
    title = "装袋双方记录双向一致"
    if not c.exists(0):
        return failures
    b = c.flag(0, "bagging_chara_id")
    if type(b) is not int:
        return [
            _fail(
                "ROSTER-33",
                title,
                f"cd[0].sp_flag.bagging_chara_id类型异常: {b!r}",
                [],
                sev,
            )
        ]
    bagged = {
        cid for cid in c.all_cids if cid != 0 and c.flag(cid, "be_bagged")
    }
    expected = {b} if b else set()
    for cid in bagged - expected:
        msg = f"角色cid={cid} name={c.char_name(cid)!r} sp_flag.be_bagged=True，但玩家bagging_chara_id={b}未指向它"
        failures.append(_fail("ROSTER-33", title, msg, [cid], sev))
    for cid in expected - bagged:
        msg = f"玩家bagging_chara_id={b}指向cid={cid}，但该角色sp_flag.be_bagged不为True；name={c.char_name(cid)!r}"
        failures.append(_fail("ROSTER-33", title, msg, [cid], sev))
    if b and c.exists(b):
        problems: list[str] = []
        if c.in_roster(b):
            problems.append("仍在npc_id_got在编名册中")
        hit = c.scene_membership.get(b, ())
        if hit:
            problems.append(f"仍残留在场景{list(hit)}中")
        pos = c.position(b)
        if pos != ["0", "0"]:
            problems.append(f"position={pos!r}未归零")
        if prison.is_prisoner(b, c.game) or c.flag(b, "imprisonment"):
            problems.append("同时是囚犯(base.prisoners或imprisonment)")
        if visitor.is_visitor(b, c.game) or c.flag(b, "vistor") == 1:
            problems.append("同时是访客(访客名册或vistor==1)")
        fc = c.flag(b, "field_commission")
        if fc:
            problems.append(f"field_commission={fc}非零")
        if c.flag(b, "escaping"):
            problems.append("sp_flag.escaping为True")
        if problems:
            msg = f"被装袋者b={b} name={c.char_name(b)!r} {'; '.join(problems)}；玩家position={c.position(0)}"
            failures.append(_fail("ROSTER-33", title, msg, [b], sev))
    return failures
