# -*- coding: UTF-8 -*-
"""
静态检查系统 - 基建/宿舍/岗位/资源/娱乐经营域检查
覆盖 ISLAND-01…ISLAND-33 共 27 条纯快照不变量检查，校验设施等级与开放表、资源仓储、
生产/农业/招募/交易线、宿舍管理员、图书借阅、派对排期、动力区、外勤委托、监狱、访客与外交官映射等一致性。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from Script.Config import game_config
from Script.Core import constant
from Script.Modules.domains import (
    abilities,
    chara_life,
    commission,
    diplomacy,
    dormitory,
    economy,
    entertainment,
    facility,
    flags,
    identity,
    library,
    location,
    maintenance,
    modes,
    power,
    prison,
    production,
    recruit,
    visitor,
    warehouse,
    work,
)
from .. import context_helpers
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

_WARN = Severity.WARNING
_ID = identity.KEY
_FLG = flags.KEY
_WT = chara_life.work_type.key
_DORM = chara_life.dormitory.key
_PDORM = chara_life.permanent_dormitory.key


def _deps(
    scope: S,
    universe: U = U.ALL,
    char: Iterable[str] = (),
    glob: Iterable[str] = (),
    *,
    clock: bool = False,
    roster: bool = False,
    ident: bool = False,
) -> CheckDeps:
    return CheckDeps(
        scope=scope,
        universe=universe,
        char_keys=frozenset(char),
        global_keys=frozenset(glob),
        reads_clock=clock,
        reads_roster=roster,
        reads_identity_fields=ident,
    )


def _eff(ctx: CheckContext, facility_cid: int) -> int | None:
    """防御式读取设施在当前快照等级下的效果数值，缺失或越界时返回 None。"""
    try:
        facility_data = game_config.config_facility.get(facility_cid)
        if facility_data is None:
            return None
        level = facility.levels(ctx.game).get(facility_cid)
        if type(level) is not int:
            return None
        effect_data = game_config.config_facility_effect_data.get(
            facility_data.name
        )
        if effect_data is None or not (0 <= level < len(effect_data)):
            return None
        effect = game_config.config_facility_effect.get(effect_data[level])
        return effect.effect if effect is not None else None
    except Exception:
        return None


def _chara_name(ctx: CheckContext, cid: Any) -> str:
    """安全获取角色名字，角色不存在时返回 '(不存在)'。"""
    return ctx.char_name(cid) if ctx.exists(cid) else "(不存在)"


def _sp_flag_brief(ctx: CheckContext, cid: Any) -> str:
    """提取四个离线来源标记的简要描述，供失败消息展示。"""
    if not ctx.exists(cid):
        return "field_commission=?,escaping=?,be_bagged=?,in_diplomatic_visit=?"
    return (
        f"field_commission={ctx.flag(cid, 'field_commission')},"
        f"escaping={ctx.flag(cid, 'escaping')},"
        f"be_bagged={ctx.flag(cid, 'be_bagged')},"
        f"in_diplomatic_visit={ctx.flag(cid, 'in_diplomatic_visit')}"
    )


@register_check(
    "ISLAND-01",
    "干员名单引用完整性",
    deps=_deps(S.CROSS_CHARACTER, U.ALL, glob=(_ID,), roster=True),
)
def check_island_01_npc_id_got_ref(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验在编名单中每个 id 均存在于身份表，且 0 号玩家存在。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    has_player = c.exists(0)
    if not has_player:
        failures.append(
            make_failure(
                "ISLAND-01",
                "干员名单引用完整性",
                "0号玩家角色在character_data中不存在",
                [],
            )
        )
    ghost_ids = [cid for cid in c.active_cids if not c.exists(cid)]
    if ghost_ids:
        msg = (
            f"npc_id_got中存在幽灵cid列表={ghost_ids}，len(npc_id_got)={len(c.active_cids)}，"
            f"len(character_data)={len(c.all_cids)}，0 in character_data={has_player}"
        )
        failures.append(
            make_failure("ISLAND-01", "干员名单引用完整性", msg, ghost_ids)
        )
    return failures


@register_check(
    "ISLAND-02",
    "设施等级键完整且落在配置区间",
    deps=_deps(S.GLOBAL, glob=(facility.LEVEL,)),
)
def check_island_02_facility_level_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验当前配置的每个设施在 facility_level 中有合法的整数等级。"""
    c = resolve_ctx(ctx)
    fl = facility.levels(c.game)
    missing = [fid for fid in game_config.config_facility if fid not in fl]
    violations = []
    for fid, fd in game_config.config_facility.items():
        if fid not in fl:
            continue
        lv = fl[fid]
        eff_data = game_config.config_facility_effect_data.get(fd.name, [])
        if type(lv) is not int or not (1 <= lv < len(eff_data)):
            violations.append((fid, fd.name, lv, len(eff_data) - 1))
    extra = sorted(set(fl) - set(game_config.config_facility))
    if not (missing or violations):
        return []
    msg = (
        f"缺失的fac_cid列表={missing}，违规(fac_cid,设施名,lv,该设施最高级)={violations}，"
        f"历史多余键={extra}"
    )
    return [make_failure("ISLAND-02", "设施等级键完整且落在配置区间", msg, [])]


@register_check(
    "ISLAND-03",
    "非控制中枢设施等级不超过中枢等级+1",
    deps=_deps(S.GLOBAL, glob=(facility.LEVEL,)),
)
def check_island_03_facility_level_vs_core(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验除控制中枢(cid 0)外，任一设施等级不得高于控制中枢等级+1。"""
    c = resolve_ctx(ctx)
    fl = facility.levels(c.game)
    if 0 not in fl:
        return []
    core_lv = fl[0]
    violations = [
        (fid, game_config.config_facility[fid].name, fl[fid])
        for fid in game_config.config_facility
        if fid != 0 and fid in fl and fl[fid] > core_lv + 1
    ]
    if not violations:
        return []
    msg = f"控制中枢等级facility_level[0]={core_lv}，违规(fac_cid,设施名,lv)={violations}"
    return [
        make_failure("ISLAND-03", "非控制中枢设施等级不超过中枢等级+1", msg, [])
    ]


@register_check(
    "ISLAND-04",
    "设施开放表键完整、值为0/1语义",
    deps=_deps(S.GLOBAL, glob=(facility.OPEN,)),
)
def check_island_04_facility_open_values(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个可开放设施在 facility_open 中均有 True/False/1/0 语义值。"""
    c = resolve_ctx(ctx)
    fo = facility.opens(c.game)
    missing = [oid for oid in game_config.config_facility_open if oid not in fo]
    illegal = [
        (
            oid,
            game_config.config_facility_open[oid].name,
            repr(fo[oid]),
            type(fo[oid]).__name__,
        )
        for oid in game_config.config_facility_open
        if oid in fo and fo[oid] not in (True, False, 0, 1)
    ]
    if not (missing or illegal):
        return []
    msg = f"缺失的open_cid列表={missing}，非法值的(open_cid,设施名,repr(value),type)={illegal}"
    return [make_failure("ISLAND-04", "设施开放表键完整、值为0/1语义", msg, [])]


@register_check(
    "ISLAND-05",
    "资源表键完整且库存为非负整数",
    deps=_deps(S.GLOBAL, glob=(warehouse.KEY, modes.DEBUG)),
)
def check_island_05_resource_stock(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验当前 Resource.csv 的每种资源在 base.stock 中为非负整数。"""
    c = resolve_ctx(ctx)
    materials = warehouse.stock(c.game)
    missing = [
        rid for rid in game_config.config_resouce if rid not in materials
    ]
    violations = [
        (
            rid,
            game_config.config_resouce[rid].name,
            materials[rid],
            type(materials[rid]).__name__,
        )
        for rid in game_config.config_resouce
        if rid in materials
        and not (type(materials[rid]) is int and materials[rid] >= 0)
    ]
    extra = sorted(set(materials) - set(game_config.config_resouce))
    if not (missing or violations):
        return []
    msg = (
        f"缺失的rid列表={missing}，违规(rid,资源名,数量,type)={violations}，"
        f"历史多余键={extra}，mode.debug={c.debug_mode}"
    )
    return [make_failure("ISLAND-05", "资源表键完整且库存为非负整数", msg, [])]


def _check_island_07_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if cid == 0 or not ctx.exists(cid):
        return []
    wt = ctx.work_type(cid)
    if wt in game_config.config_work_type:
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})的work.work_type={wt}不在合法岗位集合"
        f"{sorted(game_config.config_work_type)}中"
    )
    return [make_failure("ISLAND-07", "已招募干员的岗位id必须合法", msg, [cid])]


@register_check(
    "ISLAND-07",
    "已招募干员的岗位id必须合法",
    deps=_deps(S.PER_CHARACTER, U.ACTIVE_NPCS, (_WT,), (_ID,), ident=True),
    per_char=_check_island_07_char,
)
def check_island_07_work_type_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个在编非玩家干员的 work.work_type 存在于 WorkType.csv。"""
    return run_per_char_check(ctx, U.ACTIVE_NPCS, _check_island_07_char)


@register_check(
    "ISLAND-13",
    "流水线结构、数量与配方id合法",
    deps=_deps(S.GLOBAL, glob=(production.KEY, facility.LEVEL)),
)
def check_island_13_assembly_line(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验制造加工区等级 N 恰好开放 0..N-1 号流水线且配方与结算小时合法。"""
    c = resolve_ctx(ctx)
    assembly_line = production.lines("assembly", c.game)
    fl = facility.levels(c.game)
    if 12 not in fl:
        return []
    failures: list[CheckFailure] = []
    expected = set(range(fl[12]))
    actual = set(assembly_line)
    if expected != actual:
        msg = f"facility_level[12]={fl[12]}，实际线号集合={sorted(actual)}，期望线号集合={sorted(expected)}"
        failures.append(
            make_failure("ISLAND-13", "流水线结构、数量与配方id合法", msg, [])
        )
    violations = []
    for line_id, v in assembly_line.items():
        if v["product"] not in game_config.config_productformula:
            violations.append((line_id, dict(v)))
        elif type(v["hour"]) is not int or not (0 <= v["hour"] <= 23):
            violations.append((line_id, dict(v)))
    if violations:
        failures.append(
            make_failure(
                "ISLAND-13",
                "流水线结构、数量与配方id合法",
                f"违规line_id与整条记录={violations}",
                [],
            )
        )
    return failures


@register_check(
    "ISLAND-14",
    "农业线结构、种植类型合法",
    deps=_deps(S.GLOBAL, glob=(production.KEY,)),
)
def check_island_14_agriculture_line_structure(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验药田线与温室线的种植类型为停种(0)或该线允许的资源 id。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for field, allowed in (("herb_garden", (0, 11)), ("green_house", (0, 16))):
        violations = [
            (lid, dict(v))
            for lid, v in production.lines(field, c.game).items()
            if v["product"] not in allowed
        ]
        if violations:
            msg = f"线{field}：违规line_id与整条记录={violations}，允许的种植类型v[0]={allowed}"
            failures.append(
                make_failure("ISLAND-14", "农业线结构、种植类型合法", msg, [])
            )
    return failures


@register_check(
    "ISLAND-15",
    "各生产/招募/交易线主负责人有效、岗位匹配、同类不重复",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_WT, _FLG),
        (production.KEY, recruit.LINES, economy.TRADERS, _ID, location.KEY),
        roster=True,
        ident=True,
    ),
)
def check_island_15_line_main_operator(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验生产/招募/交易线主负责人非 GONE 且同类线内不重复占用。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    title = "各生产/招募/交易线主负责人有效、岗位匹配、同类不重复"
    slots = {
        kind: (
            wid,
            [(i, v["main"]) for i, v in production.lines(kind, c.game).items()],
        )
        for kind, wid in production.KINDS.items()
    }
    slots["recruit_line"] = (
        71,
        [(i, v["main"]) for i, v in recruit.lines(c.game).items()],
    )
    for line_name, (wid, pairs) in slots.items():
        mains = [(lid, m) for lid, m in pairs if m]
        dup = {
            m for m, cnt in Counter(m for _lid, m in mains).items() if cnt > 1
        }
        illegal = [
            (lid, m)
            for lid, m in mains
            if c.work_lead_state(m, wid) is work.LeadState.GONE
        ]
        if dup or illegal:
            dup_lines = sorted(lid for lid, m in mains if m in dup)
            roster_list = (
                work.roster(work.HR_WORK, c.game)
                if wid == 71
                else production.workers(line_name, c.game)
            )
            detail = [
                f"line_id={lid},m={m},{_chara_name(c, m)},work_type={c.work_type(m) if c.exists(m) else None},{_sp_flag_brief(c, m)}"
                for lid, m in illegal
            ]
            msg = (
                f"线{line_name}：重复占用的line_id列表={dup_lines}，非法槽位明细(line_id,槽位值)={illegal}，"
                f"详情={detail}，岗位列表={roster_list}"
            )
            failures.append(
                make_failure(
                    "ISLAND-15",
                    title,
                    msg,
                    [m for _lid, m in illegal if type(m) is int],
                )
            )
    illegal_traders = [
        (rt, m)
        for rt, m in economy.main_traders(c.game).items()
        if m
        and c.work_lead_state(m, economy.TRADER_WORK) is work.LeadState.GONE
    ]
    if illegal_traders:
        detail = [
            f"type={t},m={m},{_chara_name(c, m)},work_type={c.work_type(m) if c.exists(m) else None}"
            for t, m in illegal_traders
        ]
        msg = f"{economy.TRADERS}非法槽位={illegal_traders}，详情={detail}"
        failures.append(
            make_failure(
                "ISLAND-15",
                title,
                msg,
                [m for _t, m in illegal_traders if type(m) is int],
            )
        )
    return failures


@register_check(
    "ISLAND-16",
    "宿舍管理员表结构与引用合法",
    deps=_deps(S.CROSS_CHARACTER, U.ALL, glob=(dormitory.KEY, _ID)),
)
def check_island_16_dormitory_managers_structure(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 dormitory.managers() 键为 1..9 层、值为 0 或现存角色且不重复兼管。"""
    c = resolve_ctx(ctx)
    dm = dormitory.managers(c.game)
    bad_layers = [layer for layer in dm if layer not in range(1, 10)]
    bad_vals = [
        (layer, m) for layer, m in dm.items() if not (type(m) is int and m >= 0)
    ]
    non_zero = [(layer, m) for layer, m in dm.items() if m]
    mids = [m for _l, m in non_zero]
    dups = [m for m, cnt in Counter(mids).items() if cnt > 1]
    ghosts = [(layer, m) for layer, m in non_zero if not c.exists(m)]
    if not (bad_layers or bad_vals or dups or ghosts):
        return []
    dup_info = [(m, [n for n, mm in non_zero if mm == m]) for m in dups]
    msg = (
        f"dormitory_managers全量={dm}，非法层键={bad_layers}，非法值={bad_vals}，"
        f"重复管理员及其层号={dup_info}，不存在的cid={ghosts}"
    )
    ids = [m for m in mids if m in dups] + [
        m for _l, m in ghosts if type(m) is int
    ]
    return [make_failure("ISLAND-16", "宿舍管理员表结构与引用合法", msg, ids)]


@register_check(
    "ISLAND-17",
    "宿舍管理员岗位联动与层键覆盖",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_WT,),
        (dormitory.KEY, _ID),
        roster=True,
        ident=True,
    ),
)
def check_island_17_dormitory_manager_work_type_and_layers(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验被任命管理员的岗位为 31 且 1..9 层键齐全（warning）。"""
    c = resolve_ctx(ctx)
    dm = dormitory.managers(c.game)
    failures: list[CheckFailure] = []
    missing_layers = sorted(set(range(1, 10)) - set(dm))
    if missing_layers:
        failures.append(
            make_failure(
                "ISLAND-17",
                "宿舍管理员岗位联动与层键覆盖",
                f"dormitory_managers缺失的层键={missing_layers}",
                [],
                severity=_WARN,
            )
        )
    mismatched = [
        (layer, m, _chara_name(c, m), c.work_type(m))
        for layer, m in dm.items()
        if m and c.exists(m) and c.work_type(m) != 31
    ]
    if mismatched:
        msg = (
            f"管理员岗位不为31的(layer,manager_id,name,实际work_type)={mismatched}，"
            f"work.roster(31)={work.roster(31, c.game)}"
        )
        failures.append(
            make_failure(
                "ISLAND-17",
                "宿舍管理员岗位联动与层键覆盖",
                msg,
                [m for _l, m, _n, _w in mismatched],
                severity=_WARN,
            )
        )
    return failures


@register_check(
    "ISLAND-18",
    "已关闭楼层不得保留管理员",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        glob=(dormitory.KEY, facility.LEVEL, _ID),
        ident=True,
    ),
)
def check_island_18_closed_layer_no_manager(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验层号高于宿舍区理论开放上限的楼层管理员必须为 0。"""
    c = resolve_ctx(ctx)
    dm = dormitory.managers(c.game)
    try:
        max_layer = c.dormitory_max_open_layer()
    except Exception:
        return []
    violations = [
        (layer, mid, _chara_name(c, mid))
        for layer, mid in dm.items()
        if not (layer <= max_layer or mid == 0)
    ]
    if not violations:
        return []
    msg = (
        f"facility_level[4]={facility.levels(c.game).get(4)}，"
        f"get_dormitory_max_open_layer()={max_layer}，违规(layer,manager_id,name)={violations}"
    )
    return [
        make_failure(
            "ISLAND-18",
            "已关闭楼层不得保留管理员",
            msg,
            [v[1] for v in violations],
        )
    ]


def _check_island_19_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if cid == 0 or not ctx.exists(cid):
        return []
    dorm = ctx.dormitory(cid)
    if dorm and dorm in constant.scene_data:
        return []
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})的dormitory={dorm!r}非法（务必区分''/'无'/其他非法路径），"
        f"permanent_dormitory={ctx.permanent_dormitory(cid)!r}，work.work_type={ctx.work_type(cid)}"
    )
    return [
        make_failure(
            "ISLAND-19", "已招募干员的宿舍路径必须是合法场景", msg, [cid]
        )
    ]


@register_check(
    "ISLAND-19",
    "已招募干员的宿舍路径必须是合法场景",
    deps=_deps(
        S.PER_CHARACTER, U.ACTIVE_NPCS, (_DORM, _PDORM, _WT), (_ID,), ident=True
    ),
    per_char=_check_island_19_char,
)
def check_island_19_dormitory_path_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个在编非玩家干员的 dormitory 非空且是 constant.scene_data 合法键。"""
    return run_per_char_check(ctx, U.ACTIVE_NPCS, _check_island_19_char)


@register_check(
    "ISLAND-20",
    "普通宿舍房间不超过2人",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_DORM, _PDORM, _WT, _FLG, abilities.TALENT),
        (facility.LEVEL, facility.OPEN, _ID, location.KEY),
        roster=True,
        ident=True,
    ),
)
def check_island_20_dormitory_room_capacity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验普通宿舍房间入住人数不超过设计容量 2 人（warning）。"""
    c = resolve_ctx(ctx)
    try:
        resident_ids = c.dormitory_resident_ids()
    except Exception:
        return []
    occ: dict[str, list[int]] = {}
    for cid in sorted(resident_ids):
        if c.exists(cid):
            occ.setdefault(c.dormitory(cid), []).append(cid)
    failures: list[CheckFailure] = []
    for path, cids in occ.items():
        layer = context_helpers.dorm_room_no(path) // 100
        if not layer or len(cids) <= 2:
            continue
        residents = [(cid, c.char_name(cid), c.work_type(cid)) for cid in cids]
        sname = (
            getattr(constant.scene_data.get(path), "name", path)
            if path in constant.scene_data
            else path
        )
        msg = (
            f"房间路径={path}(场景名={sname})，层号={layer}，人数={len(cids)}，住户={residents}，"
            f"materials_resouce仅供参考不代表空床数"
        )
        failures.append(
            make_failure(
                "ISLAND-20", "普通宿舍房间不超过2人", msg, cids, severity=_WARN
            )
        )
    return failures


@register_check(
    "ISLAND-21",
    "借书记录双向一致且不超借阅上限",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (chara_life.borrow_book_id_set.key,),
        (library.HOLDERS, _ID),
        ident=True,
    ),
)
def check_island_21_book_borrow_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 library.holders 与角色 borrow_book_id_set 双向一致、书籍合法且单人不超过 3 本。"""
    c = resolve_ctx(ctx)
    holders = library.holders(c.game)
    failures: list[CheckFailure] = []
    title = "借书记录双向一致且不超借阅上限"
    for book, holder in holders.items():
        if book not in game_config.config_book:
            failures.append(
                make_failure(
                    "ISLAND-21",
                    title,
                    f"book_id={book}不在config_book中，holder={holder}",
                    [],
                )
            )
            continue
        if holder == -1:
            continue
        has_h = c.exists(holder)
        if not has_h or book not in c.borrow_books(holder):
            hbooks = set(c.borrow_books(holder)) if has_h else "(角色不存在)"
            bname = game_config.config_book[book].name
            msg = (
                f"book_id={book}({bname})记录holder={holder}({_chara_name(c, holder)})，"
                f"但其borrow_book_id_set={hbooks}中不含该书"
            )
            failures.append(
                make_failure("ISLAND-21", title, msg, [holder] if has_h else [])
            )
    for cid in c.all_cids:
        bset = c.borrow_books(cid)
        if not bset:
            continue
        if len(bset) > 3:
            msg = f"角色cid={cid}({c.char_name(cid)})持书数={len(bset)}超过上限3，borrow_book_id_set={set(bset)}"
            failures.append(make_failure("ISLAND-21", title, msg, [cid]))
        mismatched = [b for b in bset if holders.get(b) != cid]
        if mismatched:
            msg = (
                f"角色cid={cid}({c.char_name(cid)})的borrow_book_id_set中book_id={mismatched}在book_borrow_dict里未指回该角色，"
                f"反向不一致明细={[(b, holders.get(b)) for b in mismatched]}"
            )
            failures.append(make_failure("ISLAND-21", title, msg, [cid]))
    return failures


@register_check(
    "ISLAND-22",
    "一周派对排期键值合法且同一娱乐不占两天",
    deps=_deps(S.GLOBAL, glob=(entertainment.PARTY,), clock=True),
)
def check_island_22_party_day_of_week(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验一周派对排期键为 0..6、值为合法娱乐 id 且非零娱乐不重复占两天。"""
    c = resolve_ctx(ctx)
    party = entertainment.party_days(c.game)
    failures: list[CheckFailure] = []
    title = "一周派对排期键值合法且同一娱乐不占两天"
    key_set = set(party)
    if key_set != set(range(7)):
        msg = (
            f"party_day_of_week全量={party}，缺失键={sorted(set(range(7)) - key_set)}，"
            f"多余键={sorted(key_set - set(range(7)))}"
        )
        failures.append(make_failure("ISLAND-22", title, msg, []))
    bad_vals = [
        (d, v)
        for d, v in party.items()
        if not (type(v) is int and v in game_config.config_entertainment)
    ]
    if bad_vals:
        failures.append(
            make_failure(
                "ISLAND-22", title, f"非法娱乐id的(day,v)={bad_vals}", []
            )
        )
    nz = [v for v in party.values() if type(v) is int and v]
    dups = {v for v, cnt in Counter(nz).items() if cnt > 1}
    if dups:
        dup_days = {v: [d for d, vv in party.items() if vv == v] for v in dups}
        msg = f"重复出现的娱乐id与对应天={dup_days}，当前weekday={c.now.weekday()}"
        failures.append(make_failure("ISLAND-22", title, msg, []))
    return failures


def _check_island_23_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    et = ctx.entertainment_type(cid)
    if (
        isinstance(et, (list, tuple))
        and len(et) == 3
        and all(
            type(e) is int and e in game_config.config_entertainment for e in et
        )
    ):
        return []
    et_shown = list(et) if isinstance(et, tuple) else et
    bad = (
        [
            e
            for e in et
            if not (type(e) is int and e in game_config.config_entertainment)
        ]
        if isinstance(et, (list, tuple))
        else et
    )
    msg = (
        f"角色cid={cid}({ctx.char_name(cid)})的entertainment_type={et_shown!r}不合法，非法项={bad}，"
        f"mode.debug={ctx.debug_mode}"
    )
    return [
        make_failure("ISLAND-23", "干员娱乐安排固定三项且id合法", msg, [cid])
    ]


@register_check(
    "ISLAND-23",
    "干员娱乐安排固定三项且id合法",
    deps=_deps(
        S.PER_CHARACTER,
        U.ALL,
        (chara_life.entertainment_type.key,),
        (modes.DEBUG,),
        ident=True,
    ),
    per_char=_check_island_23_char,
)
def check_island_23_entertainment_type(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的 entertainment_type 为长度 3 且每项均为合法娱乐配置 id。"""
    return run_per_char_check(ctx, U.ALL, _check_island_23_char)


@register_check(
    "ISLAND-24",
    "自动交易设置键与阈值合法",
    deps=_deps(
        S.GLOBAL, glob=(economy.AUTO_TRADE, facility.LEVEL, warehouse.MODULES)
    ),
)
def check_island_24_auto_trade_setting(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.auto_trade 中自动交易设置的资源 id、标准键、开关与阈值范围。"""
    c = resolve_ctx(ctx)
    req = set(economy.AUTO_TRADE_KEYS)
    cap = warehouse.capacity(c.game)
    failures: list[CheckFailure] = []
    title = "自动交易设置键与阈值合法"
    for rid, s in economy.auto_trade_table(c.game).items():
        if (
            rid not in game_config.config_resouce
            or not isinstance(s, dict)
            or not (req <= set(s))
        ):
            rname = (
                game_config.config_resouce[rid].name
                if rid in game_config.config_resouce
                else "不存在"
            )
            miss = sorted(req - set(s)) if isinstance(s, dict) else "(非dict)"
            msg = f"resource_id={rid}({rname})，完整setting字典={s}，缺失的键={miss}"
            failures.append(make_failure("ISLAND-24", title, msg, []))
            continue
        oor = []
        for k in ("buy_on", "sell_on"):
            if s[k] not in (True, False, 0, 1):
                oor.append((k, s[k]))
        for k in ("buy_stock", "sell_stock"):
            if not (0 <= s[k] <= cap):
                oor.append((k, s[k]))
        for k in ("buy_price_percent", "sell_price_percent"):
            if not (0 <= s[k] <= 300):
                oor.append((k, s[k]))
        if oor:
            msg = (
                f"resource_id={rid}({game_config.config_resouce[rid].name})，完整setting字典={s}，"
                f"warehouse.capacity()={cap}，越界字段={oor}"
            )
            failures.append(make_failure("ISLAND-24", title, msg, []))
    return failures


@register_check(
    "ISLAND-25",
    "载具在外数量与进行中委托占用一致",
    deps=_deps(S.GLOBAL, glob=(commission.VEHICLES, commission.KEY)),
)
def check_island_25_vehicle_usage_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.vehicles 外勤中数量与进行中委托派出的载具总数严格守恒。"""
    c = resolve_ctx(ctx)
    vehicles = commission.vehicles(c.game)
    failures: list[CheckFailure] = []
    title = "载具在外数量与进行中委托占用一致"
    used: Counter[int] = Counter()
    used_by: dict[int, list[int]] = {}
    for com_id, rec in commission.ongoing(c.game).items():
        for vid in rec.vehicles:
            if vid not in game_config.config_vehicle or vid not in vehicles:
                failures.append(
                    make_failure(
                        "ISLAND-25",
                        title,
                        f"委托com_id={com_id}引用的载具vid={vid}不在config_vehicle或vehicles中",
                        [],
                    )
                )
                continue
            used[vid] += 1
            used_by.setdefault(vid, []).append(com_id)
    for vid, v in vehicles.items():
        vname = (
            game_config.config_vehicle[vid].name
            if vid in game_config.config_vehicle
            else "?"
        )
        if not all(type(x) is int for x in v):
            failures.append(
                make_failure(
                    "ISLAND-25",
                    title,
                    f"vid={vid}({vname})的记录类型非法：{v!r}",
                    [],
                )
            )
            continue
        total, out = v
        ucnt = used.get(vid, 0)
        if not (0 <= out <= total) or out != ucnt:
            msg = (
                f"vid={vid}({vname})，total={total}，out={out}，实际委托占用used={ucnt}，"
                f"占用该载具的委托id列表={used_by.get(vid, [])}"
            )
            failures.append(make_failure("ISLAND-25", title, msg, []))
    return failures


@register_check(
    "ISLAND-26",
    "外勤派遣名单与干员外勤标记一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_FLG,),
        (commission.KEY, _ID),
        roster=True,
        ident=True,
    ),
)
def check_island_26_field_commission_flag_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验进行中委托名单与角色 sp_flag.field_commission 双向一致且成员不重复。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    title = "外勤派遣名单与干员外勤标记一致"
    seen: set[int] = set()
    for com_id, rec in commission.ongoing(c.game).items():
        if com_id not in game_config.config_commission:
            failures.append(
                make_failure(
                    "ISLAND-26",
                    title,
                    f"委托com_id={com_id}不在config_commission中",
                    [],
                )
            )
            continue
        cname = game_config.config_commission[com_id].name
        for cid in rec.team:
            if not c.exists(cid):
                failures.append(
                    make_failure(
                        "ISLAND-26",
                        title,
                        f"委托com_id={com_id}({cname})名单中的cid={cid}在character_data中不存在",
                        [],
                    )
                )
                continue
            if cid in seen:
                failures.append(
                    make_failure(
                        "ISLAND-26",
                        title,
                        f"重复派遣的cid={cid}({c.char_name(cid)})同时出现在多个委托名单中",
                        [cid],
                    )
                )
                continue
            seen.add(cid)
            fc = c.flag(cid, "field_commission")
            if fc != com_id:
                msg = (
                    f"委托com_id={com_id}({cname})名单含cid={cid}({c.char_name(cid)})，但其"
                    f"sp_flag.field_commission={fc}，与委托id不符，roster.has(cid)={c.in_roster(cid)}"
                )
                failures.append(make_failure("ISLAND-26", title, msg, [cid]))
    for cid in c.all_cids:
        if cid == 0:
            continue
        fc = c.flag(cid, "field_commission")
        if fc != 0 and cid not in seen:
            msg = (
                f"角色cid={cid}({c.char_name(cid)})的sp_flag.field_commission={fc}(悬空标记)，"
                f"但未出现在任何进行中委托名单里"
            )
            failures.append(make_failure("ISLAND-26", title, msg, [cid]))
    return failures


@register_check(
    "ISLAND-27",
    "储能与供能设施结构、绝对范围合法",
    deps=_deps(S.GLOBAL, glob=(power.PLANT, power.STORAGE)),
)
def check_island_27_power_structure_and_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.power_storage 在 [0, 最大储能] 内且供能设施计数均为非负整数。"""
    c = resolve_ctx(ctx)
    plant = power.plant(c.game)
    stored, top = power.storage(c.game), c.power_storage_max()
    problems: list[str] = []
    if not 0 <= stored <= top:
        problems.append(
            f"base.power_storage={stored}，最大储能={top}，超出[0, max]范围"
        )
    for name in ("clean", "batteries"):
        if len(plant[name]) != 3:
            problems.append(
                f"base.power.{name}结构非法：{plant[name]!r}，期望长度3"
            )
    counts = [plant["aux_reactors"], *plant["clean"], *plant["batteries"]]
    bad = [n for n in counts if type(n) is not int or n < 0]
    if bad:
        problems.append(
            f"供能设施中存在非法数量={bad}，base.power={dict(plant)}"
        )
    return [
        make_failure("ISLAND-27", "储能与供能设施结构、绝对范围合法", t, [])
        for t in problems
    ]


@register_check(
    "ISLAND-28",
    "主供能调控员槽位有效且不重复",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_WT, _FLG),
        (power.PLANT, _ID),
        roster=True,
        ident=True,
    ),
)
def check_island_28_main_power_operator_slots(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.power.main_operators 为 4 槽、非零槽位岗位为 11 且互不重复。"""
    c = resolve_ctx(ctx)
    slots = power.plant(c.game)["main_operators"]
    if len(slots) != 4:
        return [
            make_failure(
                "ISLAND-28",
                "主供能调控员槽位有效且不重复",
                f"base.power.main_operators结构非法：{slots!r}，期望长度4",
                [],
            )
        ]
    nz = [m for m in slots if m]
    dup = {m for m, cnt in Counter(nz).items() if cnt > 1}
    illegal = [m for m in nz if not (c.exists(m) and c.work_type(m) == 11)]
    if not (dup or illegal):
        return []
    affected = sorted(set(dup) | set(illegal))
    detail = [
        f"cid={m},{_chara_name(c, m)},work_type={c.work_type(m) if c.exists(m) else None},{_sp_flag_brief(c, m)}"
        for m in affected
    ]
    msg = (
        f"四槽全量={slots}，重复占用cid={sorted(dup)}，非法槽位cid={illegal}，明细={detail}，"
        f"work.roster(11)={work.roster(11, c.game)}"
    )
    return [
        make_failure("ISLAND-28", "主供能调控员槽位有效且不重复", msg, affected)
    ]


@register_check(
    "ISLAND-29",
    "监狱长引用与囚犯数据自洽",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_WT, _FLG),
        (work.WARDEN, prison.PRISONERS, _ID),
        ident=True,
    ),
)
def check_island_29_warden_and_prisoners(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验监狱长引用岗位为 191 且囚犯记录中角色存在、逃脱概率落在 0..100。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    title = "监狱长引用与囚犯数据自洽"
    wid = work.warden(c.game)
    if wid != 0 and not (c.exists(wid) and c.work_type(wid) == 191):
        actual = [cid for cid in c.all_cids if c.work_type(cid) == 191]
        msg = (
            f"work.warden()={wid}({_chara_name(c, wid)})不是合法监狱长引用，"
            f"实际work_type={c.work_type(wid) if c.exists(wid) else None}，{_sp_flag_brief(c, wid)}，"
            f"实际work_type==191的角色列表={actual}"
        )
        failures.append(
            make_failure(
                "ISLAND-29", title, msg, [wid] if type(wid) is int else []
            )
        )
    illegal = [
        (p, v)
        for p, v in prison.prisoners(c.game).items()
        if not (
            c.exists(p)
            and isinstance(v, list)
            and len(v) >= 2
            and 0 <= v[1] <= 100
        )
    ]
    if illegal:
        failures.append(
            make_failure(
                "ISLAND-29",
                title,
                f"base.prisoners中的违规(囚犯id,记录)={illegal}",
                [p for p, _v in illegal if c.exists(p)],
            )
        )
    return failures


@register_check(
    "ISLAND-30",
    "设施损坏数据与检修分派自洽",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_WT, _FLG),
        (maintenance.DAMAGE, maintenance.PLACES, _ID),
        ident=True,
    ),
)
def check_island_30_facility_damage_and_maintenance(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验设施损坏表与检修分派表键路径、数量与检修工程师岗位(21)自洽。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    title = "设施损坏数据与检修分派自洽"
    bad_dmg = [
        (p, v)
        for p, v in maintenance.damage(c.game).items()
        if not (p in constant.scene_data and type(v) is int and v >= 1)
    ]
    if bad_dmg:
        failures.append(
            make_failure(
                "ISLAND-30",
                title,
                f"facility_damage_data非法键/值明细={bad_dmg}",
                [],
            )
        )
    bad_mnt = [
        (cid, place)
        for cid, place in maintenance.places(c.game).items()
        if not (
            c.exists(cid)
            and c.work_type(cid) == 21
            and place in constant.scene_data
        )
    ]
    if bad_mnt:
        detail = [
            f"cid={cid},{_chara_name(c, cid)},work_type={c.work_type(cid) if c.exists(cid) else None},"
            f"{_sp_flag_brief(c, cid)},place_in_scene_data={place in constant.scene_data}"
            for cid, place in bad_mnt
        ]
        msg = f"maintenance_place非法明细={bad_mnt}，涉及角色详情={detail}"
        failures.append(
            make_failure(
                "ISLAND-30",
                title,
                msg,
                [cid for cid, _p in bad_mnt if c.exists(cid)],
            )
        )
    return failures


@register_check(
    "ISLAND-31",
    "访客集合与待确认招募集合合法",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        glob=(visitor.KEY, facility.OPEN, recruit.PENDING, _ID),
        roster=True,
        ident=True,
    ),
)
def check_island_31_visitor_and_recruited_id(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验访客集合存在且不超客房上限，待确认招募不含 0、成员存在且与在编名单不相交。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    title = "访客集合与待确认招募集合合法"
    visitors = visitor.visitors(c.game)
    cap = visitor.capacity(c.game)
    ghost_v = [v for v in visitors if not c.exists(v)]
    if ghost_v or len(visitors) > cap:
        msg = f"访客数={len(visitors)}，访客上限={cap}，幽灵访客id={ghost_v}"
        failures.append(make_failure("ISLAND-31", title, msg, ghost_v))
    recruited = recruit.pending(c.game)
    conflict = recruited & c.active_set
    ghost_r = [r for r in recruited if not c.exists(r)]
    if 0 in recruited or ghost_r or conflict:
        detail = [(r, _chara_name(c, r)) for r in conflict]
        msg = f"recruited_id含0={0 in recruited}，幽灵成员={ghost_r}，recruited_id与npc_id_got交集={detail}"
        failures.append(
            make_failure("ISLAND-31", title, msg, list(conflict) + ghost_r)
        )
    return failures


@register_check(
    "ISLAND-32",
    "贸易子设施列表与开放表一致、不超上限、无重复",
    deps=_deps(S.GLOBAL, glob=(economy.SHOPS, facility.LEVEL, facility.OPEN)),
)
def check_island_32_shop_open_list(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验已开放商店名无重名、不超贸易区等级效果上限且均在开放表中已开放。"""
    c = resolve_ctx(ctx)
    shops = economy.shops_open(c.game)
    eff11 = _eff(c, 11)
    trade_open = {
        o.name: oid
        for oid, o in game_config.config_facility_open.items()
        if 111 <= o.zone_cid <= 115
    }
    fo = facility.opens(c.game)
    failures: list[CheckFailure] = []
    title = "贸易子设施列表与开放表一致、不超上限、无重复"
    dups = [n for n, cnt in Counter(shops).items() if cnt > 1]
    if dups:
        failures.append(
            make_failure(
                "ISLAND-32",
                title,
                f"shop_open_list重复名={dups}，全量={shops}",
                [],
            )
        )
    if eff11 is not None and len(shops) > eff11:
        msg = f"len(shop_open_list)={len(shops)}超过_eff(11)={eff11}，facility_level[11]={facility.levels(c.game).get(11)}"
        failures.append(make_failure("ISLAND-32", title, msg, []))
    unmatched = [
        (name, trade_open.get(name))
        for name in shops
        if name not in trade_open or not fo.get(trade_open[name], False)
    ]
    if unmatched:
        failures.append(
            make_failure(
                "ISLAND-32",
                title,
                f"在列表中但facility_open为假(或未匹配到设施)的设施名与open_cid={unmatched}",
                [],
            )
        )
    return failures


@register_check(
    "ISLAND-33",
    "外交官映射、岗位与外派标记三方一致",
    deps=_deps(
        S.CROSS_CHARACTER,
        U.ALL,
        (_FLG, _WT),
        (diplomacy.KEY, _ID, location.KEY),
        ident=True,
    ),
)
def check_island_33_diplomat_mapping_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验外交官映射、岗位(131)与 sp_flag.in_diplomatic_visit 三方一致（warning）。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    title = "外交官映射、岗位与外派标记三方一致"
    seen: dict[int, int] = {}
    for country, post in diplomacy.table(c.game).items():
        did = post["diplomat"]
        if not did:
            continue
        if not c.exists(did):
            failures.append(
                make_failure(
                    "ISLAND-33",
                    title,
                    f"country_id={country}指向的diplomat_id={did}在character_data中不存在",
                    [],
                    severity=_WARN,
                )
            )
            continue
        if did in seen:
            msg = (
                f"diplomat_id={did}({c.char_name(did)})同时被country_id={seen[did]}与country_id={country}"
                f"两国映射引用，一人负责的全部国家列表={[seen[did], country]}"
            )
            failures.append(
                make_failure("ISLAND-33", title, msg, [did], severity=_WARN)
            )
            continue
        seen[did] = country
        visit, wtype = c.flag(did, "in_diplomatic_visit"), c.work_type(did)
        if visit != country or wtype != 131:
            msg = (
                f"country_id={country}，diplomat_id={did}({c.char_name(did)})，"
                f"实际work.work_type={wtype}(期望131)，"
                f"实际sp_flag.in_diplomatic_visit={visit}(期望{country})，所在国家={c.current_country()}"
            )
            failures.append(
                make_failure("ISLAND-33", title, msg, [did], severity=_WARN)
            )
    for cid in c.all_cids:
        if not cid:
            continue
        visit = c.flag(cid, "in_diplomatic_visit")
        if visit and seen.get(cid) != visit:
            msg = (
                f"角色cid={cid}({c.char_name(cid)})的sp_flag.in_diplomatic_visit={visit}，"
                f"但diplomacy.table()[{visit}]未指回该角色(实际映射到seen.get(cid)={seen.get(cid)})"
            )
            failures.append(
                make_failure("ISLAND-33", title, msg, [cid], severity=_WARN)
            )
    return failures
