# -*- coding: UTF-8 -*-
"""
静态检查系统 - H系统/群交/逆推/隐奸领域检查
实现 HGROUP-01 ~ HGROUP-31 共 31 条纯快照不变量检查，覆盖群交模板与人数、隐奸/露出双向一致、
逆推、催眠互斥、无意识 H、时停、装睡、自慰互斥、体位所有权与脱离 H 残留清理。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from Script.Core import num
from Script.Modules.domains import (
    abilities,
    activity,
    flags,
    h_state,
    h_state_codec,
    history,
    hypnosis,
    identity,
    modes,
    needs,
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

if TYPE_CHECKING:
    from types import ModuleType
    from Script.Config import config_def

game_config: ModuleType | None
try:
    from Script.Config import game_config as _game_config_module

    game_config = _game_config_module
except Exception:
    game_config = None

_WARN = Severity.WARNING
_VALID_SEX_POSITIONS = frozenset(range(1, 13)) | frozenset({-1})
_TEMPLATE_PARTS = frozenset({"mouth", "L_hand", "R_hand", "penis", "anal"})
_FLG = flags.KEY
_POS = activity.POSITION
_BEH = activity.BEHAVIOR
_HS = h_state.KEY
_HYP = hypnosis.KEY
_GS = modes.GROUP_SEX
_TS = modes.TIME_STOP
_LOG = history.LOG
_ID = identity.KEY


def _deps(
    scope: S,
    universe: U = U.LIVE,
    char: Iterable[str] = (),
    glob: Iterable[str] = (),
    *,
    clock: bool = False,
    roster: bool = False,
    player: Iterable[str] = (),
    ident: bool = False,
) -> CheckDeps:
    return CheckDeps(
        scope=scope,
        universe=universe,
        char_keys=frozenset(char),
        global_keys=frozenset(glob),
        reads_clock=clock,
        reads_roster=roster,
        reads_player_keys=frozenset(player),
        reads_identity_fields=ident,
    )


def _here(ctx: CheckContext, cid: int) -> bool:
    """判断角色与 0 号玩家同场景。"""
    return ctx.position_tuple(cid) == ctx.position_tuple(0)


def _behavior_id(ctx: CheckContext, cid: int) -> str | None:
    """防御式读取角色当前行为 id。"""
    return getattr(ctx.behavior(cid), "behavior_id", None)


def _pre_instr(ctx: CheckContext) -> list[str]:
    """获取最近 3 条玩家行为指令 id 列表。"""
    return list(ctx.history_recent()[-3:])


def _h_scalar(ctx: CheckContext, cid: int, field: str) -> Any:
    """零解码 O(1) 读取 h.state 标量字段。"""
    return ctx.h_state_raw(cid).get(field, h_state_codec.SCALAR_DEFAULTS[field])


def _hyp_get(ctx: CheckContext, cid: int, field: str) -> Any:
    """零解码 O(1) 读取 mind.hypnosis 字段。"""
    defaults: Any = hypnosis.DEFAULT
    val = ctx.hypnosis_raw(cid).get(field, defaults[field])
    return list(val) if field == "roleplay" else val


def _tpl_dict(ctx: CheckContext, cid: int = 0) -> dict[str, list[Any]] | None:
    """若存在非默认群交模板则解码返回，否则 O(1) 返回 None。"""
    if "group_sex_body_template_dict" not in ctx.h_state_raw(cid):
        return None
    tpls = ctx.h_state_view(cid).group_sex_body_template_dict
    return tpls if isinstance(tpls, dict) else None


def _group_sex_body_part_groups() -> tuple[
    dict[str, list[Any]] | None,
    dict[str, config_def.Behavior_Data] | None,
]:
    """获取 HGROUP-09 依赖的群交分组表与行为配置表，未加载时返回 (None, None)。"""
    if game_config is None:
        return None, None
    g = getattr(
        game_config, "config_behavior_id_list_of_group_sex_body_part", None
    )
    cb = getattr(game_config, "config_behavior", None)
    return (g, cb) if g and cb else (None, None)


def _check_hgroup_01_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not ctx.group_sex or ctx.flag(cid, "is_h"):
        return []
    same_scene_h = [
        npc_id
        for npc_id in ctx.active_cids
        if ctx.exists(npc_id)
        and _here(ctx, npc_id)
        and ctx.flag(npc_id, "is_h")
    ]
    msg = (
        f"mode.group_sex=True但玩家(cid=0,{ctx.char_name(cid)})sp_flag.is_h=False；behavior_id={_behavior_id(ctx, cid)} "
        f"state={ctx.state(cid)} 最近指令={_pre_instr(ctx)} "
        f"group_sex_body_template_dict={ctx.h_state_view(cid).group_sex_body_template_dict!r} "
        f"同场景在H角色id={same_scene_h}；"
        f"请同时查看HGROUP-02，确认同场景在H的NPC人数是否满足当前模式要求"
    )
    return [make_failure("HGROUP-01", "群交模式蕴含玩家在H", msg, [0])]


@register_check(
    "HGROUP-01",
    "群交模式蕴含玩家在H",
    deps=_deps(
        S.PER_CHARACTER,
        U.PLAYER,
        (_FLG, _BEH, activity.STATE, _POS, _HS),
        (_GS, _LOG, _ID),
        roster=True,
        ident=True,
    ),
    per_char=_check_hgroup_01_char,
)
def check_hgroup_01(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 modes.group_sex() 为真时玩家必然带 is_h 标记。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_01_char)


@register_check(
    "HGROUP-02",
    "群交模式需满足场内在H的NPC人数",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS, _BEH, needs.KEY, _HS),
        (_GS, _TS, modes.SEX_CLASS, _LOG, _ID),
        roster=True,
        ident=True,
    ),
)
def check_hgroup_02(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验非时停群交模式下同场景在 H 的 NPC 人数满足普通(>=2)或实操课(>=1)下限（warning）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0) or not c.group_sex or c.time_stop:
        return []
    in_h = [
        cid
        for cid in c.active_cids
        if c.exists(cid) and c.flag(cid, "is_h") and _here(c, cid)
    ]
    sex_class_mode = c.sex_class
    minimum = 1 if sex_class_mode else 2
    if len(in_h) >= minimum:
        return []
    detail = [
        (
            f"cid={cid} name={c.char_name(cid)} is_h={c.flag(cid, 'is_h')} behavior_id={_behavior_id(c, cid)} "
            f"hit_point={num.shown(c.needs_raw(cid).get('hit', 0))}"
        )
        for cid in in_h
    ]
    msg = (
        f"mode.group_sex=True但同场景在H的NPC数={len(in_h)}<{minimum}；"
        f"sex_class_mode={sex_class_mode!r}；明细={detail}；"
        f"group_sex_body_template_dict={c.h_state_view(0).group_sex_body_template_dict!r} "
        f"behavior_id={_behavior_id(c, 0)} 最近指令={_pre_instr(c)}"
    )
    return [
        make_failure(
            "HGROUP-02",
            "群交模式需满足场内在H的NPC人数",
            msg,
            [0] + in_h,
            severity=_WARN,
        )
    ]


def _check_hgroup_03_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.group_sex:
        return []
    tpls = _tpl_dict(ctx, cid)
    if tpls is None:
        return []
    failures: list[CheckFailure] = []
    for k in ("A", "B"):
        tpl = tpls.get(k)
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        slots, serve = tpl
        if not isinstance(slots, dict):
            continue
        dirty_slots = {p: v for p, v in slots.items() if v != [-1, -1]}
        if dirty_slots or serve != [[-1], -1]:
            msg = (
                f"mode.group_sex=False但玩家模板{k}未清空：单槽残留={dirty_slots} 侍奉={serve!r}；"
                f"完整模板={tpls!r} behavior_id={_behavior_id(ctx, cid)} 最近指令={_pre_instr(ctx)} "
                f"group_sex_lock_flag={_h_scalar(ctx, cid, 'group_sex_lock_flag')} "
                f"all_group_sex_temple_run={_h_scalar(ctx, cid, 'all_group_sex_temple_run')}"
            )
            failures.append(
                make_failure(
                    "HGROUP-03", "非群交时玩家群交模板必须为空", msg, [0]
                )
            )
    return failures


@register_check(
    "HGROUP-03",
    "非群交时玩家群交模板必须为空",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_HS, _BEH), (_GS, _LOG)),
    per_char=_check_hgroup_03_char,
)
def check_hgroup_03(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验群交模式关闭时玩家 A/B 两套群交模板均已清空。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_03_char)


def _check_hgroup_04_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if "group_sex_body_template_dict" not in ctx.h_state_raw(cid):
        return []
    tpls: object = ctx.h_state_view(cid).group_sex_body_template_dict
    if not isinstance(tpls, dict):
        return [
            make_failure(
                "HGROUP-04",
                "群交模板结构固定",
                f"玩家h_state.group_sex_body_template_dict不是dict: {type(tpls).__name__}",
                [0],
            )
        ]
    problems: list[str] = []
    if set(tpls) != {"A", "B"}:
        problems.append(f"键集={sorted(tpls)}应为['A','B']")
    for k, tpl in tpls.items():
        if not (isinstance(tpl, list) and len(tpl) == 2):
            problems.append(f"模板{k}不是长度2的list: {tpl!r}")
            continue
        slots, serve = tpl
        if not isinstance(slots, dict) or set(slots) != _TEMPLATE_PARTS:
            problems.append(f"模板{k}单槽字典键集异常: {slots!r}")
        else:
            for p, v in slots.items():
                if not (isinstance(v, list) and len(v) == 2):
                    problems.append(f"模板{k}部位{p}不是长度2的list: {v!r}")
        if not (
            isinstance(serve, list)
            and len(serve) == 2
            and isinstance(serve[0], list)
        ):
            problems.append(f"模板{k}侍奉项结构异常: {serve!r}")
    if not problems:
        return []
    return [
        make_failure(
            "HGROUP-04",
            "群交模板结构固定",
            "; ".join(problems) + f"；完整模板={tpls!r}",
            [0],
        )
    ]


@register_check(
    "HGROUP-04",
    "群交模板结构固定",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_HS,)),
    per_char=_check_hgroup_04_char,
)
def check_hgroup_04(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验玩家群交模板字典恰含 A/B 两键及固定的 5 单槽与侍奉项结构。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_04_char)


def _check_hgroup_05_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    tpls = _tpl_dict(ctx, cid)
    if tpls is None:
        return []
    run_all = _h_scalar(ctx, cid, "all_group_sex_temple_run")
    failures: list[CheckFailure] = []
    for k in ("A", "B") if run_all else ("A",):
        tpl = tpls.get(k)
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        slots, serve = tpl
        detail = f"group_sex_lock_flag={_h_scalar(ctx, cid, 'group_sex_lock_flag')} all_group_sex_temple_run={run_all}"
        if isinstance(slots, dict):
            for p, v in slots.items():
                if (
                    isinstance(v, list)
                    and len(v) == 2
                    and (v[0] == -1) != (v[1] == -1)
                ):
                    failures.append(
                        make_failure(
                            "HGROUP-05",
                            "模板槽位不得半填",
                            f"模板{k}部位{p}半填: {v!r}；{detail}",
                            [0],
                        )
                    )
        if (
            isinstance(serve, list)
            and len(serve) == 2
            and (serve[1] == -1) != (serve[0] == [-1])
        ):
            failures.append(
                make_failure(
                    "HGROUP-05",
                    "模板槽位不得半填",
                    f"模板{k}侍奉项半填: {serve!r}；{detail}",
                    [0],
                )
            )
    return failures


@register_check(
    "HGROUP-05",
    "模板槽位不得半填",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_HS,)),
    per_char=_check_hgroup_05_char,
)
def check_hgroup_05(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验启用中的群交模板单槽与侍奉槽不得半填。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_05_char)


def _check_hgroup_06_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    tpls = _tpl_dict(ctx, cid)
    if tpls is None:
        return []
    failures: list[CheckFailure] = []
    for k in ("A", "B"):
        tpl = tpls.get(k)
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        slots, serve = tpl
        if not isinstance(slots, dict) or not (
            isinstance(serve, list) and len(serve) == 2
        ):
            continue
        penis = slots.get("penis")
        if (
            isinstance(penis, list)
            and len(penis) == 2
            and penis[1] != -1
            and serve[1] != -1
        ):
            msg = (
                f"模板{k}同时占用penis={penis!r}与侍奉={serve!r}；behavior_id={_behavior_id(ctx, cid)} "
                f"group_sex_lock_flag={_h_scalar(ctx, cid, 'group_sex_lock_flag')}"
            )
            failures.append(
                make_failure("HGROUP-06", "阴茎插入与侍奉互斥", msg, [0])
            )
    return failures


@register_check(
    "HGROUP-06",
    "阴茎插入与侍奉互斥",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_HS, _BEH)),
    per_char=_check_hgroup_06_char,
)
def check_hgroup_06(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验同一模板内 penis 槽与侍奉槽不得同时被占用。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_06_char)


def _check_hgroup_07_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    tpls = _tpl_dict(ctx, cid)
    if tpls is None:
        return []
    keys = (
        ("A", "B")
        if _h_scalar(ctx, cid, "all_group_sex_temple_run")
        else ("A",)
    )
    failures: list[CheckFailure] = []
    for k in keys:
        tpl = tpls.get(k)
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        _, serve = tpl
        if not (
            isinstance(serve, list)
            and len(serve) == 2
            and isinstance(serve[0], list)
        ):
            continue
        ids, state = serve
        ok_empty = ids == [-1] and state == -1
        ok_filled = (
            len(ids) >= 1
            and -1 not in ids
            and len(ids) == len(set(ids))
            and state != -1
        )
        if not (ok_empty or ok_filled):
            msg = (
                f"模板{k}侍奉项非法: {serve!r}；mode.group_sex={ctx.group_sex} "
                f"npc_ai_type_in_group_sex={_h_scalar(ctx, cid, 'npc_ai_type_in_group_sex')} "
                f"group_sex_lock_flag={_h_scalar(ctx, cid, 'group_sex_lock_flag')}"
            )
            failures.append(
                make_failure(
                    "HGROUP-07", "侍奉槽结构与去重（不含人数上限）", msg, [0]
                )
            )
    return failures


@register_check(
    "HGROUP-07",
    "侍奉槽结构与去重（不含人数上限）",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_HS,), (_GS,)),
    per_char=_check_hgroup_07_char,
)
def check_hgroup_07(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验侍奉项为占位态 [[-1],-1] 或去重非 -1 角色列表配非 -1 指令。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_07_char)


@register_check(
    "HGROUP-08",
    "模板中的角色必须是已获得NPC、在H、且同场景",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS, _BEH),
        (_TS, _GS, _ID),
        roster=True,
        player=(_HS, _POS),
        ident=True,
    ),
)
def check_hgroup_08(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 A/B 模板引用的每个非 -1 角色均为已获得 NPC、在 H 且(非时停时)同场景。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    tpls = _tpl_dict(c, 0)
    if tpls is None:
        return []
    time_stop = c.time_stop
    ids: set[int] = set()
    for k in ("A", "B"):
        tpl = tpls.get(k)
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        slots, serve = tpl
        if isinstance(slots, dict):
            ids.update(
                v[0]
                for v in slots.values()
                if isinstance(v, list) and len(v) == 2 and v[0] != -1
            )
        if (
            isinstance(serve, list)
            and len(serve) == 2
            and isinstance(serve[0], list)
        ):
            ids.update(cid for cid in serve[0] if cid != -1)
    failures: list[CheckFailure] = []
    title = "模板中的角色必须是已获得NPC、在H、且同场景"
    for cid in ids:
        if cid == 0 or not c.in_roster(cid) or not c.exists(cid):
            msg = (
                f"模板引用角色id={cid}不是已获得的非玩家角色(npc_id_got成员={c.in_roster(cid)}, "
                f"character_data成员={c.exists(cid)})；完整模板={tpls!r} mode.group_sex={c.group_sex} "
                f"pl.position={c.position(0)}"
            )
            failures.append(
                make_failure(
                    "HGROUP-08", title, msg, [cid] if cid != 0 else [0]
                )
            )
            continue
        if not c.flag(cid, "is_h"):
            msg = (
                f"模板引用角色cid={cid}({c.char_name(cid)})不在H(is_h=False)；position={c.position(cid)} "
                f"behavior_id={_behavior_id(c, cid)}；完整模板={tpls!r} mode.group_sex={c.group_sex}"
            )
            failures.append(make_failure("HGROUP-08", title, msg, [cid]))
        if not time_stop and not _here(c, cid):
            msg = (
                f"模板引用角色cid={cid}({c.char_name(cid)})不与玩家同场景: position={c.position(cid)} "
                f"pl.position={c.position(0)}；is_h={c.flag(cid, 'is_h')} "
                f"behavior_id={_behavior_id(c, cid)}；完整模板={tpls!r} mode.group_sex={c.group_sex}"
            )
            failures.append(make_failure("HGROUP-08", title, msg, [cid]))
    return failures


def _check_hgroup_09_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    tpls = _tpl_dict(ctx, cid)
    if tpls is None:
        return []
    g, cb = _group_sex_body_part_groups()
    if g is None or cb is None:
        return []
    allowed = {
        "mouth": set(g.get("口", [])) | {"sixty_nine"},
        "L_hand": set(g.get("手", [])),
        "R_hand": set(g.get("手", [])),
        "penis": set(g.get("插入", [])),
        "anal": set(g.get("肛", [])),
    }
    serve_allowed = set(g.get("侍奉", []))
    failures: list[CheckFailure] = []
    title = "模板指令id必须存在且匹配所占部位"
    for k in ("A", "B"):
        tpl = tpls.get(k)
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        slots, serve = tpl
        if isinstance(slots, dict):
            for p, v in slots.items():
                if not (isinstance(v, list) and len(v) == 2) or v[1] == -1:
                    continue
                s = v[1]
                exists = s in cb
                if not (exists and s in allowed.get(p, set())):
                    tag = getattr(cb.get(s), "tag", None) if exists else None
                    name = getattr(cb.get(s), "name", None) if exists else None
                    msg = f"模板{k}部位{p}指令id={s!r}: 存在于config_behavior={exists}, tag={tag!r}, name={name!r}, 期望分组={p}；完整模板={tpls!r}"
                    failures.append(make_failure("HGROUP-09", title, msg, [0]))
        if isinstance(serve, list) and len(serve) == 2 and serve[1] != -1:
            s = serve[1]
            exists = s in cb
            if not (exists and s in serve_allowed):
                tag = getattr(cb.get(s), "tag", None) if exists else None
                name = getattr(cb.get(s), "name", None) if exists else None
                msg = f"模板{k}侍奉槽指令id={s!r}: 存在于config_behavior={exists}, tag={tag!r}, name={name!r}, 期望分组=侍奉；完整模板={tpls!r}"
                failures.append(make_failure("HGROUP-09", title, msg, [0]))
    return failures


@register_check(
    "HGROUP-09",
    "模板指令id必须存在且匹配所占部位",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_HS,)),
    per_char=_check_hgroup_09_char,
)
def check_hgroup_09(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验模板中每个非 -1 指令 id 存在于配置表且匹配槽位分组。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_09_char)


def _check_hgroup_10_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    raw = ctx.h_state_raw(cid)
    if not raw:
        return []
    ai = raw.get("npc_ai_type_in_group_sex", 0)
    lock = raw.get("group_sex_lock_flag", False)
    run = raw.get("all_group_sex_temple_run", False)
    failures: list[CheckFailure] = []
    title = "群交控制字段的值域与所有权"
    if cid == 0:
        if ai not in (0, 1, 2, 3):
            msg = f"玩家npc_ai_type_in_group_sex={ai!r}越界(应为0..3)；mode.group_sex={ctx.group_sex} behavior_id={_behavior_id(ctx, cid)}"
            failures.append(make_failure("HGROUP-10", title, msg, [0]))
        if type(lock) is not bool or type(run) is not bool:
            msg = f"玩家group_sex_lock_flag={lock!r}(type={type(lock).__name__})或all_group_sex_temple_run={run!r}(type={type(run).__name__})不是bool"
            failures.append(make_failure("HGROUP-10", title, msg, [0]))
        return failures
    bad: list[str] = []
    if ai != 0:
        bad.append(f"npc_ai_type_in_group_sex={ai!r}")
    if run is not False:
        bad.append(f"all_group_sex_temple_run={run!r}")
    if lock is not False:
        bad.append(f"group_sex_lock_flag={lock!r}")
    if bad:
        msg = f"NPC cid={cid}({ctx.char_name(cid)})的群交控制字段偏离默认值: {'; '.join(bad)}；mode.group_sex={ctx.group_sex}"
        failures.append(make_failure("HGROUP-10", title, msg, [cid]))
    return failures


@register_check(
    "HGROUP-10",
    "群交控制字段的值域与所有权",
    deps=_deps(S.PER_CHARACTER, U.LIVE, (_HS, _BEH), (_GS,), ident=True),
    per_char=_check_hgroup_10_char,
)
def check_hgroup_10(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验三个群交全局开关在玩家侧值域合法且在 NPC 侧保持默认值。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_10_char)


def _check_hgroup_11_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    tpls = _tpl_dict(ctx, cid)
    if tpls is None:
        return []
    failures: list[CheckFailure] = []
    for k, tpl in tpls.items():
        if not (isinstance(tpl, list) and len(tpl) == 2):
            continue
        slots, serve = tpl
        dirty_slots = isinstance(slots, dict) and any(
            v != [-1, -1] for v in slots.values()
        )
        if dirty_slots or serve != [[-1], -1]:
            msg = f"NPC cid={cid}({ctx.char_name(cid)})模板{k}非空: {tpl!r}；is_h={ctx.flag(cid, 'is_h')} mode.group_sex={ctx.group_sex}"
            failures.append(
                make_failure(
                    "HGROUP-11", "NPC自身的群交模板必须为空", msg, [cid]
                )
            )
    return failures


@register_check(
    "HGROUP-11",
    "NPC自身的群交模板必须为空",
    deps=_deps(S.PER_CHARACTER, U.ACTIVE_NPCS, (_HS, _FLG), (_GS,), ident=True),
    per_char=_check_hgroup_11_char,
)
def check_hgroup_11(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验所有在编 NPC 的群交模板均为空。"""
    return run_per_char_check(ctx, U.ACTIVE_NPCS, _check_hgroup_11_char)


@register_check(
    "HGROUP-12",
    "「群交自慰」标记的成立条件",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS, _BEH),
        (_GS, _TS),
        player=(_POS, _HS),
        ident=True,
    ),
)
def check_hgroup_12(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 sp_flag.masturebate==3 仅出现在群交开启、在 H 且(非时停时)同场景的 NPC 身上。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    time_stop, group_sex = c.time_stop, c.group_sex
    failures: list[CheckFailure] = []
    title = "「群交自慰」标记的成立条件"
    for cid in c.live_cids:
        if c.flag(cid, "masturebate") != 3:
            continue
        if cid == 0:
            msg = f"玩家(cid=0)自身masturebate=3，该值只应出现在NPC身上；mode.group_sex={group_sex}"
            failures.append(make_failure("HGROUP-12", title, msg, [0]))
            continue
        bad: list[str] = []
        if not group_sex:
            bad.append("mode.group_sex=False")
        if not c.flag(cid, "is_h"):
            bad.append("is_h=False")
        if not time_stop and not _here(c, cid):
            bad.append(
                f"position={c.position(cid)}!=pl.position={c.position(0)}"
            )
        if bad:
            msg = (
                f"NPC cid={cid}({c.char_name(cid)})masturebate=3但{'; '.join(bad)}；"
                f"npc_ai_type_in_group_sex={_h_scalar(c, 0, 'npc_ai_type_in_group_sex')} "
                f"behavior_id={_behavior_id(c, cid)}"
            )
            failures.append(make_failure("HGROUP-12", title, msg, [cid]))
    return failures


def _check_hgroup_13_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not ctx.flag(cid, "go_to_join_group_sex"):
        return []
    msg = (
        f"玩家(cid=0)sp_flag.go_to_join_group_sex=True；behavior_id={_behavior_id(ctx, cid)} "
        f"mode.group_sex={ctx.group_sex} 最近指令={_pre_instr(ctx)}"
    )
    return [
        make_failure("HGROUP-13", "玩家不得带有「前往参与群交」标记", msg, [0])
    ]


@register_check(
    "HGROUP-13",
    "玩家不得带有「前往参与群交」标记",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_FLG, _BEH), (_GS, _LOG)),
    per_char=_check_hgroup_13_char,
)
def check_hgroup_13(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 0 号玩家 sp_flag.go_to_join_group_sex 恒为 False。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_13_char)


@register_check(
    "HGROUP-14",
    "「前往参与群交」标记的生命周期",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS, _BEH, activity.STATE, activity.SECOND),
        (_GS, _TS, _ID),
        clock=True,
        player=(_POS,),
        ident=True,
    ),
)
def check_hgroup_14(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验带 go_to_join_group_sex 的 NPC 处于群交中、未进 H 且未到达玩家场景（warning）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    time_stop, group_sex = c.time_stop, c.group_sex
    failures: list[CheckFailure] = []
    for cid in c.active_cids:
        if not c.exists(cid) or not c.flag(cid, "go_to_join_group_sex"):
            continue
        bad: list[str] = []
        if not group_sex:
            bad.append(
                "mode.group_sex=False(已知bug: group_sex_end的407只清玩家所在场景成员，途中受邀NPC残留标记)"
            )
        if c.flag(cid, "is_h"):
            bad.append("is_h=True")
        if not time_stop and _here(c, cid):
            bad.append("position==pl.position(已到场未清)")
        if bad:
            invited = c.second_behaviors(cid).get(
                "be_invited_join_group_sex", 0
            )
            msg = (
                f"NPC cid={cid}({c.char_name(cid)})go_to_join_group_sex=True但{'; '.join(bad)}；"
                f"position={c.position(cid)} pl.position={c.position(0)} "
                f"behavior_id={_behavior_id(c, cid)} state={c.state(cid)} "
                f"be_invited_join_group_sex={invited} game_time={c.now}"
            )
            failures.append(
                make_failure(
                    "HGROUP-14",
                    "「前往参与群交」标记的生命周期",
                    msg,
                    [cid],
                    severity=_WARN,
                )
            )
    return failures


@register_check(
    "HGROUP-15",
    "隐奸模式必须双向一致且至多一对",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS, _BEH),
        (_TS, _LOG, _ID),
        player=(_FLG, _POS, _BEH, _HS),
        ident=True,
    ),
)
def check_hgroup_15(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验隐奸模式在玩家与至多一名同场景 NPC 间双向一致（warning）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    m = c.flag(0, "hidden_sex_mode")
    hidden = [
        cid
        for cid in c.active_cids
        if c.exists(cid) and c.flag(cid, "hidden_sex_mode") > 0
    ]
    title = "隐奸模式必须双向一致且至多一对"

    def _detail() -> str:
        items = [
            f"cid={cid} name={c.char_name(cid)} position={c.position(cid)} mode={c.flag(cid, 'hidden_sex_mode')} is_h={c.flag(cid, 'is_h')} behavior_id={_behavior_id(c, cid)}"
            for cid in hidden
        ]
        return (
            f"pl.hidden_sex_mode={m} 明细={items} pl.position={c.position(0)} "
            f"hidden_sex_discovery_dregree={_h_scalar(c, 0, 'hidden_sex_discovery_dregree')} "
            f"behavior_id={_behavior_id(c, 0)} 最近指令={_pre_instr(c)}；"
            "可观察后果：玩家模式为3/4（男隐/双隐）且场内无任何隐奸对象时，"
            "指令面板对每个指令类型执行continue；当前对象非隐奸对象时整类指令被跳过"
        )

    failures: list[CheckFailure] = []
    known_bug = "已知bug探测(settle_discovered只清玩家一侧hidden_sex_mode，『用花言巧语支开对方』分支未收口NPC侧)"
    if len(hidden) > 1:
        msg = f"{known_bug}：同时有{len(hidden)}名NPC带hidden_sex_mode>0，应至多1名；{_detail()}"
        return [make_failure("HGROUP-15", title, msg, hidden, severity=_WARN)]
    if m > 0:
        if len(hidden) != 1:
            msg = f"{known_bug}：玩家hidden_sex_mode={m}>0但同场景带对应模式的NPC数={len(hidden)}!=1；{_detail()}"
            failures.append(
                make_failure("HGROUP-15", title, msg, [0], severity=_WARN)
            )
        else:
            tid = hidden[0]
            tmode = c.flag(tid, "hidden_sex_mode")
            if tmode != m:
                msg = f"隐奸模式不对称：玩家={m} NPC cid={tid}({c.char_name(tid)})={tmode}；{_detail()}"
                failures.append(
                    make_failure(
                        "HGROUP-15", title, msg, [0, tid], severity=_WARN
                    )
                )
            if not c.time_stop and not _here(c, tid):
                msg = f"隐奸对象不同场景：cid={tid}({c.char_name(tid)}) position={c.position(tid)} pl.position={c.position(0)}；{_detail()}"
                failures.append(
                    make_failure(
                        "HGROUP-15", title, msg, [0, tid], severity=_WARN
                    )
                )
    elif hidden:
        msg = f"{known_bug}：玩家hidden_sex_mode=0但存在带该模式的NPC；{_detail()}"
        failures.append(
            make_failure("HGROUP-15", title, msg, hidden, severity=_WARN)
        )
    return failures


@register_check(
    "HGROUP-16",
    "隐奸对象在H；模式1/2时玩家不在H",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _BEH),
        (_LOG, _ID),
        player=(_FLG, _BEH, activity.TARGET),
        ident=True,
    ),
)
def check_hgroup_16(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验隐奸对象均处于 H 且模式 1/2 时玩家不带 is_h。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    m = c.flag(0, "hidden_sex_mode")
    if m <= 0:
        return []
    failures: list[CheckFailure] = []
    title = "隐奸对象在H；模式1/2时玩家不在H"
    for cid in c.active_cids:
        if not c.exists(cid):
            continue
        hm = c.flag(cid, "hidden_sex_mode")
        if hm > 0 and not c.flag(cid, "is_h"):
            msg = (
                f"隐奸模式={m}下NPC cid={cid}({c.char_name(cid)})hidden_sex_mode={hm}"
                f"但is_h=False；behavior_id={_behavior_id(c, cid)} 最近指令={_pre_instr(c)}"
            )
            failures.append(make_failure("HGROUP-16", title, msg, [cid]))
    if m in (1, 2) and c.flag(0, "is_h"):
        msg = (
            f"隐奸模式={m}(博士不隐藏)下玩家is_h=True，应已被清空；"
            f"exhibitionism_sex_mode={c.flag(0, 'exhibitionism_sex_mode')}(若非0，疑为切换对象后走"
            f"ask_exhibitionism_sex重新进H，属已知可达误报路径，非本条描述的泄漏)；"
            f"behavior_id={_behavior_id(c, 0)} target_character_id={c.target(0)} 最近指令={_pre_instr(c)}"
        )
        failures.append(make_failure("HGROUP-16", title, msg, [0]))
    return failures


def _check_hgroup_17_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    m = ctx.flag(cid, "hidden_sex_mode")
    if not (m > 0 and ctx.group_sex):
        return []
    scene_hidden = {
        nid: ctx.flag(nid, "hidden_sex_mode")
        for nid in ctx.active_cids
        if ctx.exists(nid) and ctx.flag(nid, "hidden_sex_mode") > 0
    }
    msg = (
        f"玩家同时hidden_sex_mode={m}>0且mode.group_sex=True；behavior_id={_behavior_id(ctx, cid)} "
        f"最近指令={_pre_instr(ctx)} 场景各角色hidden_sex_mode={scene_hidden}"
    )
    return [make_failure("HGROUP-17", "隐奸与群交互斥（玩家侧）", msg, [0])]


@register_check(
    "HGROUP-17",
    "隐奸与群交互斥（玩家侧）",
    deps=_deps(
        S.PER_CHARACTER, U.PLAYER, (_FLG, _BEH), (_GS, _LOG, _ID), roster=True
    ),
    per_char=_check_hgroup_17_char,
)
def check_hgroup_17(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验玩家不能同时处于隐奸与群交。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_17_char)


@register_check(
    "HGROUP-18",
    "隐奸发现度：0..100，且只有玩家可能非0",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_HS, _FLG, abilities.ABILITY, _BEH),
        (_ID,),
        ident=True,
    ),
)
def check_hgroup_18(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验隐奸发现度在玩家侧为 0..100，在所有在编 NPC 侧恒为 0。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    failures: list[CheckFailure] = []
    title = "隐奸发现度：0..100，且只有玩家可能非0"
    d = _h_scalar(c, 0, "hidden_sex_discovery_dregree")
    if not (
        isinstance(d, (int, float))
        and not isinstance(d, bool)
        and 0 <= d <= 100
    ):
        msg = (
            f"玩家hidden_sex_discovery_dregree={d!r}越界(应为0..100)；"
            f"hidden_sex_mode={c.flag(0, 'hidden_sex_mode')} is_h={c.flag(0, 'is_h')}"
        )
        failures.append(make_failure("HGROUP-18", title, msg, [0]))
    for cid in c.active_cids:
        if not c.exists(cid):
            continue
        raw = c.h_state_raw(cid)
        if not raw:
            continue
        v = raw.get("hidden_sex_discovery_dregree", 0)
        if v != 0:
            b = c.behavior(cid)
            msg = (
                f"NPC cid={cid}({c.char_name(cid)})hidden_sex_discovery_dregree={v!r}应为0；"
                f"hidden_sex_mode={c.flag(cid, 'hidden_sex_mode')} is_h={c.flag(cid, 'is_h')} "
                f"ability[90]={c.ability_raw(cid).get('90')} "
                f"behavior_id={getattr(b, 'behavior_id', None)} duration={getattr(b, 'duration', None)}"
            )
            failures.append(make_failure("HGROUP-18", title, msg, [cid]))
    return failures


@register_check(
    "HGROUP-19",
    "露出模式必须双向一致且至多一对",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS),
        (_TS, _ID),
        player=(_FLG, _POS, _BEH),
        ident=True,
    ),
)
def check_hgroup_19(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验露出模式在玩家与至多一名同场景 NPC 间双向一致且双方在 H。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    e = c.flag(0, "exhibitionism_sex_mode")
    ex = [
        cid
        for cid in c.active_cids
        if c.exists(cid) and c.flag(cid, "exhibitionism_sex_mode") > 0
    ]
    title = "露出模式必须双向一致且至多一对"

    def _detail() -> str:
        items = [
            f"cid={cid} name={c.char_name(cid)} position={c.position(cid)} mode={c.flag(cid, 'exhibitionism_sex_mode')} is_h={c.flag(cid, 'is_h')}"
            for cid in ex
        ]
        return (
            f"pl.exhibitionism_sex_mode={e} 明细={items} pl.position={c.position(0)} "
            f"hidden_sex_mode={c.flag(0, 'hidden_sex_mode')} behavior_id={_behavior_id(c, 0)}"
        )

    if len(ex) > 1:
        return [
            make_failure(
                "HGROUP-19",
                title,
                f"同时有{len(ex)}名NPC带exhibitionism_sex_mode>0，应至多1名；{_detail()}",
                ex,
            )
        ]
    if e > 0:
        if len(ex) != 1:
            return [
                make_failure(
                    "HGROUP-19",
                    title,
                    f"玩家exhibitionism_sex_mode={e}>0但同场景带对应模式的NPC数={len(ex)}!=1；{_detail()}",
                    [0],
                )
            ]
        tid = ex[0]
        probs: list[str] = []
        tmode = c.flag(tid, "exhibitionism_sex_mode")
        if tmode != e:
            probs.append(f"NPC模式{tmode}!=玩家模式{e}")
        if not c.flag(tid, "is_h"):
            probs.append("NPC is_h=False")
        if not c.flag(0, "is_h"):
            probs.append("玩家is_h=False")
        if not c.time_stop and not _here(c, tid):
            probs.append(
                f"position不同场景: {c.position(tid)}!={c.position(0)}"
            )
        if probs:
            return [
                make_failure(
                    "HGROUP-19",
                    title,
                    f"NPC cid={tid}({c.char_name(tid)})：{'; '.join(probs)}；{_detail()}",
                    [0, tid],
                )
            ]
    elif ex:
        return [
            make_failure(
                "HGROUP-19",
                title,
                f"玩家exhibitionism_sex_mode=0但存在带该模式的NPC；{_detail()}",
                ex,
            )
        ]
    return []


def _check_hgroup_20_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    e = ctx.flag(cid, "exhibitionism_sex_mode")
    if not (ctx.group_sex and e > 0):
        return []
    msg = f"玩家同时mode.group_sex=True且exhibitionism_sex_mode={e}>0；behavior_id={_behavior_id(ctx, cid)} 最近指令={_pre_instr(ctx)}"
    return [make_failure("HGROUP-20", "露出与群交互斥（玩家侧）", msg, [0])]


@register_check(
    "HGROUP-20",
    "露出与群交互斥（玩家侧）",
    deps=_deps(S.PER_CHARACTER, U.PLAYER, (_FLG, _BEH), (_GS, _LOG)),
    per_char=_check_hgroup_20_char,
)
def check_hgroup_20(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验玩家不能同时处于露出与群交。"""
    return run_per_char_check(ctx, U.PLAYER, _check_hgroup_20_char)


def _check_hgroup_21_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    hm = ctx.flag(cid, "hidden_sex_mode")
    em = ctx.flag(cid, "exhibitionism_sex_mode")
    bad: list[str] = []
    if hm not in (0, 1, 2, 3, 4):
        bad.append(f"hidden_sex_mode={hm!r}")
    if em not in (0, 1, 2, 3, 4):
        bad.append(f"exhibitionism_sex_mode={em!r}")
    if not bad:
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)}) {'; '.join(bad)}越界(应为0..4)；"
        f"is_h={ctx.flag(cid, 'is_h')} position={ctx.position(cid)} behavior_id={_behavior_id(ctx, cid)}"
    )
    return [make_failure("HGROUP-21", "隐奸/露出模式值域", msg, [cid])]


@register_check(
    "HGROUP-21",
    "隐奸/露出模式值域",
    deps=_deps(S.PER_CHARACTER, U.LIVE, (_FLG, _POS, _BEH), ident=True),
    per_char=_check_hgroup_21_char,
)
def check_hgroup_21(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 LIVE 域角色 hidden_sex_mode 与 exhibitionism_sex_mode 均落在 0..4。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_21_char)


@register_check(
    "HGROUP-22",
    "在H的NPC必须与玩家同场景",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS, _BEH, activity.STATE),
        (_TS, _GS, _ID),
        player=(_POS,),
        ident=True,
    ),
)
def check_hgroup_22(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验非时停回合在 H 的在编 NPC 必须与玩家同场景。"""
    c = resolve_ctx(ctx)
    if not c.exists(0) or c.time_stop:
        return []
    failures: list[CheckFailure] = []
    for cid in c.active_cids:
        if c.exists(cid) and c.flag(cid, "is_h") and not _here(c, cid):
            msg = (
                f"NPC cid={cid}({c.char_name(cid)})is_h=True但position={c.position(cid)}!=pl.position={c.position(0)}；"
                f"behavior_id={_behavior_id(c, cid)} state={c.state(cid)} "
                f"unconscious_h={c.flag(cid, 'unconscious_h')} "
                f"hidden_sex_mode={c.flag(cid, 'hidden_sex_mode')} "
                f"exhibitionism_sex_mode={c.flag(cid, 'exhibitionism_sex_mode')} "
                f"mode.group_sex={c.group_sex} mode.time_stop={c.time_stop}"
            )
            failures.append(
                make_failure(
                    "HGROUP-22", "在H的NPC必须与玩家同场景", msg, [cid]
                )
            )
    return failures


@register_check(
    "HGROUP-23",
    "玩家在H时场内必须有在H的NPC",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_FLG, _POS),
        (_GS, _TS, _LOG, _ID),
        player=(_FLG, _POS, _BEH, activity.TARGET),
    ),
)
def check_hgroup_23(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验普通 H(非群交/非隐奸/非时停)下玩家在 H 时同场景必有在 H 的 NPC。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    if not (
        c.flag(0, "is_h")
        and not c.group_sex
        and c.flag(0, "hidden_sex_mode") == 0
        and not c.time_stop
    ):
        return []
    pl_pos = c.position_tuple(0)
    scene_list: list[int] = []
    for cid in c.active_cids:
        if c.exists(cid) and c.position_tuple(cid) == pl_pos:
            scene_list.append(cid)
            if c.flag(cid, "is_h"):
                return []
    target = c.target(0)
    tinfo = (
        f"cid={target} is_h={c.flag(target, 'is_h')} position={c.position(target)}"
        if target and c.exists(target)
        else "无"
    )
    msg = (
        f"玩家is_h=True(非群交/非隐奸/非时停)但同场景无任何在H的NPC；pl.position={c.position(0)} "
        f"behavior_id={_behavior_id(c, 0)} "
        f"exhibitionism_sex_mode={c.flag(0, 'exhibitionism_sex_mode')} "
        f"unconscious_h={c.flag(0, 'unconscious_h')} "
        f"target_character_id线索={tinfo} 同场景NPC列表={scene_list} 最近指令={_pre_instr(c)}"
    )
    return [make_failure("HGROUP-23", "玩家在H时场内必须有在H的NPC", msg, [0])]


@register_check(
    "HGROUP-24",
    "逆推标记必须在H、同场景、且不在群交中",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.LIVE,
        (_HS, _FLG, _POS, _BEH, _HYP),
        (_GS, _TS, _ID),
        player=(_POS, activity.TARGET),
        ident=True,
    ),
)
def check_hgroup_24(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 h_state.npc_active_h 只出现在非玩家、在 H、非群交且(非时停时)同场景的角色。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    time_stop, group_sex = c.time_stop, c.group_sex
    failures: list[CheckFailure] = []
    for cid in c.live_cids:
        raw = c.h_state_raw(cid)
        if not raw or not raw.get("npc_active_h", False):
            continue
        bad: list[str] = []
        if cid == 0:
            bad.append("cid==0(玩家不应带此标记)")
        if not c.flag(cid, "is_h"):
            bad.append("is_h=False")
        if group_sex:
            bad.append("mode.group_sex=True")
        if not time_stop and not _here(c, cid):
            bad.append(
                f"position={c.position(cid)}!=pl.position={c.position(0)}"
            )
        if bad:
            msg = (
                f"角色cid={cid}({c.char_name(cid)})npc_active_h=True但{'; '.join(bad)}；"
                f"hypnosis.active_h={_hyp_get(c, cid, 'active_h')} "
                f"hypnosis.blockhead={_hyp_get(c, cid, 'blockhead')} "
                f"unconscious_h={c.flag(cid, 'unconscious_h')} "
                f"target_character_id(玩家)={c.target(0)} behavior_id={_behavior_id(c, cid)}"
            )
            failures.append(
                make_failure(
                    "HGROUP-24",
                    "逆推标记必须在H、同场景、且不在群交中",
                    msg,
                    [cid],
                )
            )
    return failures


def _check_hgroup_25_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    raw = ctx.hypnosis_raw(cid)
    if not raw or not (
        raw.get("blockhead", False) and raw.get("active_h", False)
    ):
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})hypnosis.blockhead与hypnosis.active_h同时为True；"
        f"roleplay={_hyp_get(ctx, cid, 'roleplay')} "
        f"unconscious_h={ctx.flag(cid, 'unconscious_h')} is_h={ctx.flag(cid, 'is_h')}"
    )
    return [
        make_failure("HGROUP-25", "催眠行为模式互斥（木头人/逆推）", msg, [cid])
    ]


@register_check(
    "HGROUP-25",
    "催眠行为模式互斥（木头人/逆推）",
    deps=_deps(S.PER_CHARACTER, U.LIVE, (_HYP, _FLG), ident=True),
    per_char=_check_hgroup_25_char,
)
def check_hgroup_25(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验催眠行为模式木头人与逆推不得同时为真。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_25_char)


def _check_hgroup_26_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    v = ctx.flag(cid, "unconscious_h")
    if v in range(0, 8):
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})unconscious_h={v!r}越界(应为0..7)；"
        f"hypnosis.blockhead={_hyp_get(ctx, cid, 'blockhead')} "
        f"hypnosis.active_h={_hyp_get(ctx, cid, 'active_h')} "
        f"is_h={ctx.flag(cid, 'is_h')} behavior_id={_behavior_id(ctx, cid)}"
    )
    return [make_failure("HGROUP-26", "无意识H档位值域", msg, [cid])]


@register_check(
    "HGROUP-26",
    "无意识H档位值域",
    deps=_deps(S.PER_CHARACTER, U.LIVE, (_FLG, _HYP, _BEH), ident=True),
    per_char=_check_hgroup_26_char,
)
def check_hgroup_26(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 LIVE 域角色 unconscious_h 落在 0..7。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_26_char)


def _check_hgroup_27_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    ts = ctx.time_stop
    v = ctx.flag(cid, "unconscious_h")
    if (ts and v == 3) or (not ts and v != 3):
        return []
    pl_bid = _behavior_id(ctx, 0) if ctx.exists(0) else None
    head = (
        f"mode.time_stop=True但角色cid={cid}({ctx.char_name(cid)})unconscious_h={v!r}!=3；"
        if ts
        else f"mode.time_stop=False但角色cid={cid}({ctx.char_name(cid)})unconscious_h=3(未随时停关闭写回)；"
    )
    msg = f"{head}position={ctx.position(cid)} is_h={ctx.flag(cid, 'is_h')} game_time={ctx.now} pl.behavior_id={pl_bid}"
    return [
        make_failure(
            "HGROUP-27", "时停开关与unconscious_h==3双向一致", msg, [cid]
        )
    ]


@register_check(
    "HGROUP-27",
    "时停开关与unconscious_h==3双向一致",
    deps=_deps(
        S.PER_CHARACTER,
        U.LIVE,
        (_FLG, _POS),
        (_TS,),
        clock=True,
        player=(_BEH,),
        ident=True,
    ),
    per_char=_check_hgroup_27_char,
)
def check_hgroup_27(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 mode.time_stop 与 LIVE 域全员 unconscious_h==3 双向一致。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_27_char)


def _check_hgroup_28_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    raw = ctx.h_state_raw(cid)
    if not raw or not raw.get("pretend_sleep", False):
        return []
    awake, uh, ih = (
        ctx.flag(cid, "sleep_h_awake"),
        ctx.flag(cid, "unconscious_h"),
        ctx.flag(cid, "is_h"),
    )
    if awake and uh == 1 and ih:
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})pretend_sleep=True但sleep_h_awake={awake} "
        f"unconscious_h={uh!r}(应为1) is_h={ih}；"
        f"behavior_id={_behavior_id(ctx, cid)} sleep_point={num.shown(ctx.needs_raw(cid).get('sleep', 0))} "
        f"mode.time_stop={ctx.time_stop}(若为True，已知会因HGROUP-27的时停覆写而误报，请先排除)"
    )
    return [
        make_failure("HGROUP-28", "装睡必须建立在睡奸醒来状态上", msg, [cid])
    ]


@register_check(
    "HGROUP-28",
    "装睡必须建立在睡奸醒来状态上",
    deps=_deps(
        S.PER_CHARACTER,
        U.LIVE,
        (_HS, _FLG, _BEH, needs.KEY),
        (_TS,),
        ident=True,
    ),
    per_char=_check_hgroup_28_char,
)
def check_hgroup_28(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 pretend_sleep=True 时同时满足 sleep_h_awake、unconscious_h==1 与 is_h。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_28_char)


def _check_hgroup_29_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not ctx.flag(cid, "npc_masturebate_for_player"):
        return []
    mb = ctx.flag(cid, "masturebate")
    if mb not in (1, 2):
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})npc_masturebate_for_player=True且masturebate={mb}(应二选一)；"
        f"target_character_id={ctx.target(cid)} behavior_id={_behavior_id(ctx, cid)} "
        f"follow_wait_time=None mode.group_sex={ctx.group_sex}"
    )
    return [
        make_failure(
            "HGROUP-29",
            "「为玩家逆推而自慰」与去洗手间/宿舍自慰互斥",
            msg,
            [cid],
        )
    ]


@register_check(
    "HGROUP-29",
    "「为玩家逆推而自慰」与去洗手间/宿舍自慰互斥",
    deps=_deps(
        S.PER_CHARACTER,
        U.LIVE,
        (_FLG, activity.TARGET, _BEH),
        (_GS,),
        ident=True,
    ),
    per_char=_check_hgroup_29_char,
)
def check_hgroup_29(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验 npc_masturebate_for_player 与 masturebate in (1, 2) 互斥。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_29_char)


def _check_hgroup_30_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    raw = ctx.h_state_raw(cid)
    if not raw:
        return []
    cur = raw.get("current_sex_position", -1)
    pre = raw.get("pre_sex_position", -1)
    womb = raw.get("current_womb_sex_position", 0)
    failures: list[CheckFailure] = []
    title = "体位字段的值域与「仅博士持有」"
    if cid == 0:
        if cur not in _VALID_SEX_POSITIONS:
            msg = f"玩家current_sex_position={cur!r}越界(应为-1或1..12)；target_character_id={ctx.target(0)} behavior_id={_behavior_id(ctx, 0)}"
            failures.append(make_failure("HGROUP-30", title, msg, [0]))
        if pre not in _VALID_SEX_POSITIONS:
            msg = f"玩家pre_sex_position={pre!r}越界(应为-1或1..12)；target_character_id={ctx.target(0)} behavior_id={_behavior_id(ctx, 0)}"
            failures.append(make_failure("HGROUP-30", title, msg, [0]))
        if womb not in (0, 1, 2):
            msg = f"玩家current_womb_sex_position={womb!r}越界(应为0..2)；target_character_id={ctx.target(0)} behavior_id={_behavior_id(ctx, 0)}"
            failures.append(make_failure("HGROUP-30", title, msg, [0]))
        return failures
    vals = (cur, pre, womb)
    if vals != (-1, -1, 0):
        tid = ctx.target(cid)
        ins = (
            _h_scalar(ctx, tid, "insert_position") if ctx.exists(tid) else None
        )
        msg = (
            f"NPC cid={cid}({ctx.char_name(cid)})(current_sex_position,pre_sex_position,"
            f"current_womb_sex_position)={vals}应为(-1,-1,0)；"
            f"target_character_id={tid} 其insert_position={ins} "
            f"behavior_id={_behavior_id(ctx, cid)} last_behavior_id_list={list(ctx.last_behaviors(cid))}"
        )
        failures.append(make_failure("HGROUP-30", title, msg, [cid]))
    return failures


@register_check(
    "HGROUP-30",
    "体位字段的值域与「仅博士持有」",
    deps=_deps(
        S.PER_CHARACTER,
        U.LIVE,
        (_HS, activity.TARGET, _BEH, activity.LAST),
        (_ID,),
        ident=True,
    ),
    per_char=_check_hgroup_30_char,
)
def check_hgroup_30(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验体位三字段在玩家侧值域合法且在所有在编 NPC 侧保持默认值 (-1,-1,0)。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_30_char)


def _check_hgroup_31_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    raw = ctx.h_state_raw(cid)
    if not raw:
        return []
    if (
        ctx.flag(cid, "is_h")
        or ctx.flag(cid, "hidden_sex_mode") != 0
        or ctx.flag(cid, "exhibitionism_sex_mode") != 0
        or ctx.flag(cid, "unconscious_h") != 0
    ):
        return []
    bad: list[str] = []
    for field, default in (
        ("insert_position", -1),
        ("npc_active_h", False),
        ("sex_assist", False),
        ("pretend_sleep", False),
        ("orgasm_edge", 0),
        ("bondage", 0),
    ):
        val = raw.get(field, default)
        if isinstance(default, bool):
            if val is not default:
                bad.append(f"{field}={val!r}")
        elif val != default:
            bad.append(f"{field}={val!r}")
    if not bad:
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)}, position={ctx.position(cid)})已完全脱离H但残留: {'; '.join(bad)}；"
        f"behavior_id={_behavior_id(ctx, cid)} last_behavior_id_list={list(ctx.last_behaviors(cid))} "
        f"mode.group_sex={ctx.group_sex} mode.time_stop={ctx.time_stop} "
        f"hypnosis.active_h={_hyp_get(ctx, cid, 'active_h')}"
    )
    return [
        make_failure(
            "HGROUP-31", "完全脱离H的角色不应残留H局部状态", msg, [cid]
        )
    ]


@register_check(
    "HGROUP-31",
    "完全脱离H的角色不应残留H局部状态",
    deps=_deps(
        S.PER_CHARACTER,
        U.LIVE,
        (_HS, _FLG, _POS, _BEH, activity.LAST, _HYP),
        (_GS, _TS),
        ident=True,
    ),
    per_char=_check_hgroup_31_char,
)
def check_hgroup_31(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验完全脱离 H 的 LIVE 域角色不残留插入/逆推/助手/装睡/寸止/绳缚等局部状态。"""
    return run_per_char_check(ctx, U.LIVE, _check_hgroup_31_char)
