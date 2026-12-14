# -*- coding: UTF-8 -*-
"""
静态检查系统 - 补充盲点检查
===========================
本模块实现 SUPP-01 与 SUPP-03 到 SUPP-08 六条检查，纯读不可变 GameState 快照，
通过结构化 Severity 区分 error（状态损坏）与 warning（诊断参考）。
"""

from __future__ import annotations

from Script.Config import game_config
from Script.Core import constant
from Script.Design import map_handle
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    chara_life,
    facility,
    flags,
    modes,
    needs,
    power,
    warehouse,
)
from ..check_registry import (
    CharacterUniverse,
    CheckDeps,
    CheckFailure,
    CheckScope,
    Severity,
    make_failure,
    register_check,
)
from ..context import CheckContext, resolve_ctx, run_per_char_check

P = map_handle.get_map_system_path_str_for_list


def _all_current_effect_cids(game: core.GameState) -> list[int]:
    """按给定快照计算全部设施在其当前等级下对应的效果 cid 列表。"""
    result: list[int] = []
    facility_level = facility.levels(game)
    for facility_cid, facility_data in game_config.config_facility.items():
        try:
            level = facility_level.get(facility_cid)
            if type(level) is not int:
                continue
            effect_data = game_config.config_facility_effect_data.get(
                facility_data.name
            )
            if effect_data is None or not (0 <= level < len(effect_data)):
                continue
            result.append(effect_data[level])
        except Exception:
            continue
    return result


@register_check(
    "SUPP-01",
    "供电策略合法性",
    deps=CheckDeps(scope=CheckScope.GLOBAL, global_keys=frozenset({power.KEY})),
)
def check_power_supply_strategy_validity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """来源 IO-01：校验 base.power_strategy 的键为大区块设施 cid 且值为合法供电策略 id。"""
    resolved = resolve_ctx(ctx)
    strategy = power.strategies(resolved.game)
    valid_zone_cids = {
        cid
        for cid, fac in game_config.config_facility.items()
        if getattr(fac, "type", None) == -1
    }
    valid_strategy_ids = set(game_config.config_supply_strategy)
    failures: list[CheckFailure] = []
    for zone_cid, strategy_id in strategy.items():
        if zone_cid not in valid_zone_cids:
            failures.append(
                make_failure(
                    "SUPP-01",
                    "供电策略合法性",
                    f"base.power_strategy中的键zone_cid={zone_cid}不是当前配置中type==-1的大区块设施cid"
                    f"（合法区块集合={sorted(valid_zone_cids)}），basement.calc_facility_efficiency按此键折算子设施供电策略时会取到脏数据",
                    [],
                )
            )
        if strategy_id not in valid_strategy_ids:
            failures.append(
                make_failure(
                    "SUPP-01",
                    "供电策略合法性",
                    f"base.power_strategy[{zone_cid}]={strategy_id}不在合法策略id集合{sorted(valid_strategy_ids)}中，"
                    f"basement.calc_facility_efficiency会对game_config.config_supply_strategy[{strategy_id}]做无保护索引，直接KeyError",
                    [],
                )
            )
    return failures


@register_check(
    "SUPP-03",
    "设施开放派生单调覆盖",
    deps=CheckDeps(
        scope=CheckScope.GLOBAL,
        global_keys=frozenset({facility.LEVEL, facility.OPEN}),
    ),
)
def check_facility_open_monotonic_coverage(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """来源 IO-05：已由设施等级效果覆盖的待开放项在 facility_open 中应为真（warning 级）。"""
    resolved = resolve_ctx(ctx)
    effect_cids = _all_current_effect_cids(resolved.game)
    if not effect_cids:
        return []
    facility_open = facility.opens(resolved.game)

    def _covered(zone_cid: int) -> bool:
        return any(
            ec == zone_cid
            or (ec // 10 == zone_cid // 10 and ec % 10 >= zone_cid % 10)
            for ec in effect_cids
        )

    failures: list[CheckFailure] = []
    for open_cid, room in game_config.config_facility_open.items():
        zone_cid = getattr(room, "zone_cid", None)
        if type(zone_cid) is not int:
            continue
        if _covered(zone_cid) and not facility_open.get(open_cid, False):
            failures.append(
                make_failure(
                    "SUPP-03",
                    "设施开放派生单调覆盖",
                    f"待开放项open_cid={open_cid}({getattr(room, 'name', '')})要求的zone_cid={zone_cid}已"
                    f"被当前设施等级效果覆盖，但facility_open.get({open_cid})={facility_open.get(open_cid, False)}，"
                    f"疑似开放派生表未刷新或facility.open_by_level()漏项",
                    [],
                    severity=Severity.WARNING,
                )
            )
    return failures


def _check_supp_04_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.time_stop or ctx.flag(cid, "unconscious_h") != 3:
        return []
    return [
        make_failure(
            "SUPP-04",
            "时停无意识值跨名单残留",
            f"角色id={cid} name={ctx.char_name(cid)}的sp_flag.unconscious_h=3，但当前time_stop_mode=False；"
            f"是否在npc_id_got中={cid in ctx.active_set}，"
            f"field_commission={ctx.flag(cid, 'field_commission')}，"
            f"escaping={ctx.flag(cid, 'escaping')}，be_bagged={ctx.flag(cid, 'be_bagged')}，"
            f"vistor={ctx.flag(cid, 'vistor')}，position={ctx.position(cid)}，"
            f"疑似TIME_STOP_OFF清理范围漏掉了时停中已离开名单的角色",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "SUPP-04",
    "时停无意识值跨名单残留",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.ALL,
        char_keys=frozenset({flags.KEY, activity.POSITION}),
        global_keys=frozenset({modes.TIME_STOP}),
        reads_roster=True,
        reads_identity_fields=True,
    ),
    per_char=_check_supp_04_char,
)
def check_time_stop_unconscious_survives_off_list(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """非时停时，身份表中任何角色都不应残留时停无意识值 unconscious_h==3（warning 级）。"""
    return run_per_char_check(ctx, CharacterUniverse.ALL, _check_supp_04_char)


def _check_supp_05_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    angry_point = ctx.needs_raw(cid)["angry"]
    if type(angry_point) is int and angry_point >= 0:
        return []
    return [
        make_failure(
            "SUPP-05",
            "愤怒值下界",
            f"角色id={cid} name={ctx.char_name(cid)}的angry_point={angry_point}，类型或值不满足type是int且>=0",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "SUPP-05",
    "愤怒值下界",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.ALL,
        char_keys=frozenset({needs.KEYS["angry"]}),
        reads_identity_fields=True,
    ),
    per_char=_check_supp_05_char,
)
def check_angry_point_lower_bound(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """来源 NO-01：校验每个角色的愤怒值（body.needs["angry"]）为非负 int（warning 级）。"""
    return run_per_char_check(ctx, CharacterUniverse.ALL, _check_supp_05_char)


@register_check(
    "SUPP-07",
    "仓储扩展模块使用数非负",
    deps=CheckDeps(
        scope=CheckScope.GLOBAL,
        global_keys=frozenset({warehouse.MODULES, facility.LEVEL}),
    ),
)
def check_used_extra_warehouse_capacity_module_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """来源 NO-05：校验 base.warehouse_modules 为非负 int（排除 bool）。"""
    resolved = resolve_ctx(ctx)
    used = warehouse.extra_modules(resolved.game)
    if type(used) is not int or used < 0:
        return [
            make_failure(
                "SUPP-07",
                "仓储扩展模块使用数非负",
                f"base.warehouse_modules={used}，类型或值不满足type是int且>=0；"
                f"facility_level[3]={facility.levels(resolved.game).get(3)}",
                [],
            )
        ]
    return []


def _check_supp_08_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    officeroom = ctx.char_raw(cid, chara_life.officeroom.key)
    if not officeroom:
        return []
    if (
        isinstance(officeroom, (list, tuple))
        and all(isinstance(p, str) for p in officeroom)
        and P(list(officeroom)) in constant.scene_data
    ):
        return []
    shown = list(officeroom) if isinstance(officeroom, tuple) else officeroom
    return [
        make_failure(
            "SUPP-08",
            "办公室场景引用合法",
            f"角色id={cid} name={ctx.char_name(cid)}的officeroom={shown}非空但不是"
            f"constant.scene_data的合法键，打开该角色信息面板时get_scene_path_text会索引失败；"
            f"position={ctx.position(cid)}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "SUPP-08",
    "办公室场景引用合法",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.ALL,
        char_keys=frozenset({chara_life.officeroom.key, activity.POSITION}),
        reads_identity_fields=True,
    ),
    per_char=_check_supp_08_char,
)
def check_officeroom_reference_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色 officeroom 为空或 constant.scene_data 的合法键（warning 级）。"""
    return run_per_char_check(ctx, CharacterUniverse.ALL, _check_supp_08_char)
