# -*- coding: UTF-8 -*-
"""
静态检查系统 - 意识域（时停/催眠/无意识/睡眠）领域检查
实现 MIND 组 28 条不变量检查（MIND-01~25、MIND-28~30），覆盖时停、催眠深度/类型/子项、
角色扮演列表、睡眠/装睡与熟睡值等意识状态一致性约束。

约定：
1. mode.debug 开启时跳过依赖合法结算路径的检查，纯结构检查（MIND-22/28/29）不豁免。
2. 场景 key 统一用 map_handle.get_map_system_path_str_for_list 生成。
3. 全部读取基于纯 CheckContext 不可变快照，缺失字段防御性取默认。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from fractions import Fraction
import functools
from typing import Any, Protocol, TypeGuard, cast

from Script.Core import constant, num
from Script.Design import game_time, map_handle
from Script.Modules.domains import (
    abilities,
    achievement,
    action_info,
    activity,
    flags,
    h_state as h_state_domain,
    hypnosis as hypnosis_domain,
    identity,
    modes,
    needs,
    player_ability,
    scene_state,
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

_PL = CharacterUniverse.PLAYER
_LIVE = CharacterUniverse.LIVE
_NPC = CharacterUniverse.ACTIVE_NPCS
_ALL = CharacterUniverse.ALL
_HYP_THRESHOLDS = {4: 50, 5: 100, 6: 200, 7: 200}


class _CheckFn(Protocol):
    """兼容无参实时入口与纯 CheckContext 入口的检查函数协议。"""

    def __call__(
        self, ctx: CheckContext | None = None
    ) -> list[CheckFailure]: ...


def _per_char_check(
    check_id: str,
    check_name: str,
    universe: CharacterUniverse,
    char_keys: Iterable[str],
    global_keys: Iterable[str] = (),
    *,
    player_keys: Iterable[str] = (),
    identity_fields: bool = False,
) -> Callable[[Callable[[CheckContext, int], list[CheckFailure]]], _CheckFn]:
    """将单角色检查函数包装为可无参/带参调用并注册 PER_CHARACTER 依赖元数据。"""
    deps = CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=universe,
        char_keys=frozenset(char_keys),
        global_keys=frozenset(global_keys),
        reads_player_keys=frozenset(player_keys),
        reads_identity_fields=identity_fields,
    )

    def decorator(
        fn: Callable[[CheckContext, int], list[CheckFailure]],
    ) -> _CheckFn:
        @functools.wraps(fn)
        def wrapper(ctx: CheckContext | None = None) -> list[CheckFailure]:
            return run_per_char_check(ctx, universe, fn)

        register_check(check_id, check_name, deps=deps, per_char=fn)(wrapper)
        return wrapper

    return decorator


def _warn(
    check_id: str, check_name: str, message: str, ids: list[int]
) -> list[CheckFailure]:
    """构造单条 Severity.WARNING 失败列表。"""
    return [
        make_failure(
            check_id, check_name, message, ids, severity=Severity.WARNING
        )
    ]


def _u(ctx: CheckContext, cid: int) -> Any:
    """读取角色的 sp_flag.unconscious_h 取值。"""
    return ctx.flag(cid, "unconscious_h")


def _behavior_id(ctx: CheckContext, cid: int) -> Any:
    """O(1) 读取角色当前 behavior_id。"""
    return ctx.behavior_raw(cid).get("behavior_id", "share_blankly")


def _scene_key(position: object) -> str | None:
    """使用 map_handle 路径助手将合法字符串位置列表转为场景 key。"""
    if (
        not isinstance(position, list)
        or not position
        or not all(isinstance(x, str) for x in position)
    ):
        return None
    return map_handle.get_map_system_path_str_for_list(position)


def _num(x: object) -> TypeGuard[int | float | Fraction]:
    """判断 x 是否为非 bool 的 int/float/Fraction 数值。"""
    return isinstance(x, (int, float, Fraction)) and not isinstance(x, bool)


def _is_int_key(k: object) -> bool:
    """判断映射键是否为整数或可转为整数的字符串。"""
    if type(k) is int:
        return True
    if isinstance(k, str):
        try:
            int(k)
            return True
        except ValueError:
            return False
    return False


def _decode_action_time(raw: object) -> object:
    """还原 action_info 中的时间戳分钟数，缺失返回占位时间。"""
    if raw is None:
        return action_info.SENTINEL
    if type(raw) is int:
        return game_time.at(raw)
    return raw


def _time_hm_ok(t: object) -> bool:
    """判断睡眠计划 [时, 分] 字段是否为合法二元整数序列。"""
    return (
        isinstance(t, (list, tuple))
        and len(t) == 2
        and type(t[0]) is int
        and type(t[1]) is int
        and 0 <= t[0] <= 23
        and 0 <= t[1] <= 59
    )


@_per_char_check(
    "MIND-01",
    "时停开启时玩家处于时停无意识",
    _PL,
    (flags.KEY, activity.BEHAVIOR),
    (modes.TIME_STOP, achievement.KEY),
)
def check_time_stop_player_unconscious(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验时停开启时 0 号玩家的 unconscious_h 必为 3。"""
    if not ctx.time_stop:
        return []
    u = _u(ctx, cid)
    if u == 3:
        return []
    ach = cast(Mapping[str, Any], ctx.global_raw(achievement.KEY))
    return [
        make_failure(
            "MIND-01",
            "时停开启时玩家处于时停无意识",
            (
                f"时停开启(time_stop_mode=True)但玩家sp_flag.unconscious_h={u}(应为3)，"
                f"behavior_id={_behavior_id(ctx, cid)}，"
                f"累计时停时长={ach.get('time_stop_duration', 0)}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-02",
    "时停开启时已登场干员处于时停无意识",
    _NPC,
    (flags.KEY, activity.BEHAVIOR, activity.POSITION),
    (modes.TIME_STOP,),
    identity_fields=True,
)
def check_time_stop_npc_unconscious(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验时停开启时全体已登场干员的 unconscious_h 均为 3（warning 级）。"""
    if not ctx.time_stop:
        return []
    u = _u(ctx, cid)
    if u == 3:
        return []
    return _warn(
        "MIND-02",
        "时停开启时已登场干员处于时停无意识",
        (
            f"时停开启但已登场干员unconscious_h≠3(已知合法例外:时停中上线未补写3): "
            f"cid={cid}({ctx.char_name(cid)}) unconscious_h={u} "
            f"behavior={_behavior_id(ctx, cid)} position={ctx.position(cid)}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-03",
    "时停关闭后不得残留时停无意识",
    _LIVE,
    (flags.KEY, activity.BEHAVIOR),
    (modes.TIME_STOP,),
    identity_fields=True,
)
def check_time_stop_off_no_residual(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验时停关闭后玩家与在编干员不得残留 unconscious_h==3。"""
    if ctx.time_stop or _u(ctx, cid) != 3:
        return []
    return [
        make_failure(
            "MIND-03",
            "时停关闭后不得残留时停无意识",
            (
                f"时停已关闭(time_stop_mode=False)但角色unconscious_h仍为3"
                f"(会被判为完全无意识永不行动): "
                f"cid={cid}({ctx.char_name(cid)}) behavior={_behavior_id(ctx, cid)}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-04",
    "时停开启需要玩家持有窄域时停素质",
    _PL,
    (abilities.TALENT,),
    (modes.DEBUG, modes.TIME_STOP),
)
def check_time_stop_requires_talent_316(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下时停开启时玩家持有素质 316（warning 级）。"""
    if ctx.debug_mode or not ctx.time_stop or ctx.talent_int(cid, 316):
        return []
    talents = {tid: ctx.talent_int(cid, tid) for tid in (316, 317, 318)}
    return _warn(
        "MIND-04",
        "时停开启需要玩家持有窄域时停素质",
        f"时停开启(time_stop_mode=True)但玩家未持有素质316: talent[316/317/318]={talents}",
        [cid],
    )


@_per_char_check(
    "MIND-05",
    "时停搬运/自由活动字段在正常游戏中恒为零",
    _PL,
    (player_ability.KEY, action_info.KEY),
    (modes.DEBUG, modes.TIME_STOP),
)
def check_time_stop_carry_free_fields_zero(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下废弃时停搬运与自由活动字段恒为 0（warning 级）。"""
    if ctx.debug_mode:
        return []
    carry = ctx.player_ability_get("carry_chara_id_in_time_stop")
    free = ctx.player_ability_get("free_in_time_stop_chara_id")
    if carry == 0 and free == 0:
        return []
    return _warn(
        "MIND-05",
        "时停搬运/自由活动字段在正常游戏中恒为零",
        f"迁移/脏状态: carry_chara_id_in_time_stop={carry!r} free_in_time_stop_chara_id={free!r} "
        f"(均应恒为0，当前版本正常路径写不出非零值)，time_stop_mode={ctx.time_stop}，"
        f"action_info.carry_chara_id={ctx.action_info_raw(cid).get('carry_chara_id', 0)}",
        [cid],
    )


@_per_char_check(
    "MIND-06",
    "时停开启时不应残留时停解放标记",
    _NPC,
    (activity.DEAD, h_state_domain.KEY),
    (modes.TIME_STOP,),
    identity_fields=True,
)
def check_time_stop_no_residual_release_flag(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验时停开启时存活的已登场干员 h_state.time_stop_release 为 False（warning 级）。"""
    if not ctx.time_stop or ctx.dead(cid):
        return []
    raw = ctx.h_state_raw(cid)
    if not raw.get("time_stop_release", False):
        return []
    count = raw.get("time_stop_orgasm_count", {})
    nonzero = (
        {
            int(k) if isinstance(k, str) and k.isdigit() else k: v
            for k, v in count.items()
            if v
        }
        if isinstance(count, Mapping)
        else count
    )
    return _warn(
        "MIND-06",
        "时停开启时不应残留时停解放标记",
        (
            f"时停重新开启但存活干员h_state.time_stop_release仍为True(上一轮解放结算未走完): "
            f"cid={cid}({ctx.char_name(cid)}) time_stop_orgasm_count非零项={nonzero!r}"
        ),
        [cid],
    )


@register_check(
    "MIND-07",
    "被搬运的干员必须存在且与玩家同地点",
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=_ALL,
        char_keys=frozenset({activity.DEAD, activity.POSITION, flags.KEY}),
        global_keys=frozenset({identity.KEY}),
        reads_player_keys=frozenset({action_info.KEY, activity.POSITION}),
    ),
)
def check_carry_target_valid_and_colocated(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验玩家 action_info.carry_chara_id 指向的角色存在、未死亡且与玩家同地点。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    cid = c.action_info_raw(0).get("carry_chara_id", 0)
    if cid == 0:
        return []
    exists = c.exists(cid)
    target_pos: object = c.position(cid) if exists else "?"
    pl_pos = c.position(0)
    if exists and not c.dead(cid) and target_pos == pl_pos:
        return []
    if not exists:
        reason = "不存在"
    elif c.dead(cid):
        reason = "已死亡"
    else:
        reason = f"position={target_pos}与玩家position={pl_pos}不同"
    return [
        make_failure(
            "MIND-07",
            "被搬运的干员必须存在且与玩家同地点",
            f"玩家action_info.carry_chara_id={cid}指向的角色{reason}，"
            f"该角色unconscious_h={_u(c, cid) if exists else '?'}",
            [0, cid] if type(cid) is int else [0],
        )
    ]


@_per_char_check(
    "MIND-08",
    "催眠深度值域",
    _NPC,
    (hypnosis_domain.KEY, abilities.TALENT),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_hypnosis_degree_bound(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下已登场干员催眠深度为非 bool 数值且落在 [0, 200] 内（warning 级）。"""
    if ctx.debug_mode:
        return []
    raw = ctx.hypnosis_raw(cid)
    if "hypnosis_degree" not in raw:
        return []
    degree = raw["hypnosis_degree"]
    if _num(degree) and 0 <= degree <= 200:
        return []
    talents = {tid: ctx.talent_int(cid, tid) for tid in (331, 332, 333, 334)}
    return _warn(
        "MIND-08",
        "催眠深度值域",
        (
            f"角色id={cid}({ctx.char_name(cid)})的hypnosis.hypnosis_degree越界: "
            f"{degree!r}(类型{type(degree).__name__}，合法范围[0,200])，玩家talent[331-334]={talents}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-09",
    "催眠类无意识状态需要对应的催眠深度",
    _NPC,
    (flags.KEY, hypnosis_domain.KEY, abilities.TALENT),
    (modes.DEBUG, identity.KEY),
    player_keys=(player_ability.KEY,),
    identity_fields=True,
)
def check_hypnosis_type_degree_threshold(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下 unconscious_h∈{4,5,6,7} 时催眠深度达到对应门槛（warning 级）。"""
    if ctx.debug_mode:
        return []
    u = _u(ctx, cid)
    if u not in _HYP_THRESHOLDS:
        return []
    degree = ctx.hypnosis_raw(cid).get("hypnosis_degree", 0)
    if _num(degree) and degree >= _HYP_THRESHOLDS[u]:
        return []
    pl_hyp_type = (
        ctx.player_ability_get("hypnosis_type") if ctx.exists(0) else "?"
    )
    talents = {tid: ctx.talent_int(cid, tid) for tid in (71, 72, 73)}
    return _warn(
        "MIND-09",
        "催眠类无意识状态需要对应的催眠深度",
        (
            f"角色id={cid}({ctx.char_name(cid)})unconscious_h={u}但hypnosis_degree={degree!r}未达门槛"
            f"{_HYP_THRESHOLDS[u]}，玩家hypnosis_type={pl_hyp_type}，talent[71/72/73]={talents}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-10",
    "被催眠素质不早于深度阈值",
    _NPC,
    (hypnosis_domain.KEY, abilities.TALENT),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_hypnosis_talent_degree_order(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下干员被催眠素质 71/72/73 与深度门槛 50/100/200 一致（warning 级）。"""
    if ctx.debug_mode:
        return []
    talents = {tid: ctx.talent_int(cid, tid) for tid in (71, 72, 73)}
    if not (talents[71] or talents[72] or talents[73]):
        return []
    raw_d = ctx.hypnosis_raw(cid).get("hypnosis_degree", 0)
    d = raw_d if _num(raw_d) else 0
    ok = (
        (not talents[71] or d >= 50)
        and (not talents[72] or d >= 100)
        and (not talents[73] or d >= 200)
    )
    if ok:
        return []
    return _warn(
        "MIND-10",
        "被催眠素质不早于深度阈值",
        (
            f"角色id={cid}({ctx.char_name(cid)})的被催眠素质与深度失序: "
            f"talent[71/72/73]={talents} hypnosis_degree={d!r}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-11",
    "被催眠素质需要玩家持有对应前置素质",
    _NPC,
    (abilities.TALENT,),
    (modes.DEBUG, identity.KEY),
    player_keys=(abilities.TALENT,),
    identity_fields=True,
)
def check_hypnosis_talent_requires_pl_prereq(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下干员被催眠素质 71/72/73 有玩家前置素质 331/332/334 支撑（warning 级）。"""
    if ctx.debug_mode:
        return []
    talents = {tid: ctx.talent_int(cid, tid) for tid in (71, 72, 73)}
    if not (talents[71] or talents[72] or talents[73]):
        return []
    pl_talents = (
        {tid: ctx.talent_int(0, tid) for tid in (331, 332, 334)}
        if ctx.exists(0)
        else {331: 0, 332: 0, 334: 0}
    )
    ok = (
        (not talents[71] or pl_talents[331])
        and (not talents[72] or pl_talents[332])
        and (not talents[73] or pl_talents[334])
    )
    if ok:
        return []
    return _warn(
        "MIND-11",
        "被催眠素质需要玩家持有对应前置素质",
        (
            f"角色id={cid}({ctx.char_name(cid)})的talent[71/72/73]={talents}"
            f"但玩家talent[331/332/334]={pl_talents}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-12",
    "玩家催眠/时停素质链自洽",
    _PL,
    (abilities.TALENT,),
    (modes.DEBUG,),
)
def check_pl_talent_chain_consistency(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下玩家催眠与时停素质链无跳级持有（warning 级）。"""
    if ctx.debug_mode:
        return []
    pairs = ((332, 331), (333, 332), (334, 333), (317, 316), (318, 317))
    bad = [
        (hi, lo)
        for hi, lo in pairs
        if ctx.talent_int(cid, hi) and not ctx.talent_int(cid, lo)
    ]
    if not bad:
        return []
    talents = {
        tid: ctx.talent_int(cid, tid)
        for tid in (316, 317, 318, 331, 332, 333, 334)
    }
    return _warn(
        "MIND-12",
        "玩家催眠/时停素质链自洽",
        f"玩家素质链跳级持有: {bad}(要求hi蕴含lo)，talent[316-318,331-334]={talents}",
        [cid],
    )


@_per_char_check(
    "MIND-13",
    "三种催眠行为模式互斥",
    _NPC,
    (hypnosis_domain.KEY, flags.KEY, activity.BEHAVIOR),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_hypnosis_behavior_mode_exclusive(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下木头人、逆推、角色扮演三种催眠主模式至多生效其一（warning 级）。"""
    if ctx.debug_mode:
        return []
    raw = ctx.hypnosis_raw(cid)
    if not raw:
        return []
    on = (
        bool(raw.get("blockhead", False)),
        bool(raw.get("active_h", False)),
        bool(raw.get("roleplay", ())),
    )
    if sum(on) <= 1:
        return []
    return _warn(
        "MIND-13",
        "三种催眠行为模式互斥",
        (
            f"角色id={cid}({ctx.char_name(cid)})同时命中多个催眠行为模式: blockhead={on[0]} "
            f"active_h={on[1]} roleplay非空={on[2]}，"
            f"unconscious_h={_u(ctx, cid)} behavior_id={_behavior_id(ctx, cid)}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-14",
    "体控无意识必须由木头人或逆推支撑",
    _NPC,
    (flags.KEY, hypnosis_domain.KEY, h_state_domain.KEY, activity.BEHAVIOR),
    (modes.DEBUG, modes.TIME_STOP),
    identity_fields=True,
)
def check_body_control_unconscious_needs_mode(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下 unconscious_h==6 时 blockhead 或 active_h 至少一项为真。"""
    if ctx.debug_mode or _u(ctx, cid) != 6:
        return []
    raw = ctx.hypnosis_raw(cid)
    blockhead = raw.get("blockhead", False)
    active_h = raw.get("active_h", False)
    if blockhead or active_h:
        return []
    rp = raw.get("roleplay", ())
    rp_shown = list(rp) if isinstance(rp, tuple) else rp
    return [
        make_failure(
            "MIND-14",
            "体控无意识必须由木头人或逆推支撑",
            (
                f"角色id={cid}({ctx.char_name(cid)})unconscious_h=6但blockhead={blockhead} "
                f"active_h={active_h} roleplay={rp_shown} "
                f"h_state.npc_active_h={ctx.h_state_raw(cid).get('npc_active_h', False)} "
                f"sp_flag.is_h={ctx.flag(cid, 'is_h')} "
                f"time_stop_mode={ctx.time_stop} "
                f"behavior_id={_behavior_id(ctx, cid)}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-15",
    "心控无意识必须有角色扮演项",
    _NPC,
    (flags.KEY, hypnosis_domain.KEY),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_mind_control_unconscious_needs_roleplay(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下 unconscious_h==7 时 hypnosis.roleplay 非空。"""
    if ctx.debug_mode or _u(ctx, cid) != 7:
        return []
    raw = ctx.hypnosis_raw(cid)
    rp = raw.get("roleplay", ())
    if rp:
        return []
    rp_shown = list(rp) if isinstance(rp, tuple) else rp
    return [
        make_failure(
            "MIND-15",
            "心控无意识必须有角色扮演项",
            (
                f"角色id={cid}({ctx.char_name(cid)})unconscious_h=7但hypnosis.roleplay={rp_shown!r}(应非空)，"
                f"blockhead={raw.get('blockhead', False)} active_h={raw.get('active_h', False)}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-16",
    "角色扮演列表的形状与内容合法",
    _NPC,
    (hypnosis_domain.KEY, flags.KEY),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_roleplay_list_shape(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下 hypnosis.roleplay 形状为无重复合法正整数列表（warning 级）。"""
    if ctx.debug_mode:
        return []
    raw = ctx.hypnosis_raw(cid)
    if "roleplay" not in raw:
        return []
    try:
        from Script.Config import game_config
    except Exception:
        return []
    roleplay_config = getattr(game_config, "config_roleplay", None)
    if not roleplay_config:
        return []
    rp: object = raw["roleplay"]
    if not isinstance(rp, (list, tuple)):
        return _warn(
            "MIND-16",
            "角色扮演列表的形状与内容合法",
            f"角色id={cid}({ctx.char_name(cid)})的hypnosis.roleplay不是list: {type(rp).__name__}",
            [cid],
        )
    bad_type = [x for x in rp if type(x) is not int or x <= 0]
    dup = sorted({x for x in rp if type(x) is int and rp.count(x) > 1})
    bad_id = [
        x for x in rp if type(x) is int and x > 0 and x not in roleplay_config
    ]
    if not (bad_type or dup or bad_id):
        return []
    return _warn(
        "MIND-16",
        "角色扮演列表的形状与内容合法",
        (
            f"角色id={cid}({ctx.char_name(cid)})的roleplay含非法内容: 非正整数项{bad_type} 重复项{dup} "
            f"不在config_roleplay中的编号{bad_id}，unconscious_h={_u(ctx, cid)}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-17",
    "体控/心控子项需要「被完全催眠」素质",
    _NPC,
    (hypnosis_domain.KEY, abilities.TALENT),
    (modes.DEBUG, identity.KEY),
    player_keys=(player_ability.KEY,),
    identity_fields=True,
)
def check_body_mind_control_sub_item_requires_talent_73(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下任一体控/心控子项开启时角色持有素质 73（被完全催眠）。"""
    if ctx.debug_mode:
        return []
    raw = ctx.hypnosis_raw(cid)
    if not raw:
        return []
    sub_items = {
        "increase_body_sensitivity": bool(
            raw.get("increase_body_sensitivity", False)
        ),
        "force_ovulation": bool(raw.get("force_ovulation", False)),
        "blockhead": bool(raw.get("blockhead", False)),
        "active_h": bool(raw.get("active_h", False)),
        "roleplay": bool(raw.get("roleplay", ())),
        "pain_as_pleasure": bool(raw.get("pain_as_pleasure", False)),
    }
    if not any(sub_items.values()) or ctx.talent_int(cid, 73):
        return []
    pl_hyp_type = (
        ctx.player_ability_get("hypnosis_type") if ctx.exists(0) else "?"
    )
    talents = {tid: ctx.talent_int(cid, tid) for tid in (71, 72, 73)}
    return [
        make_failure(
            "MIND-17",
            "体控/心控子项需要「被完全催眠」素质",
            (
                f"角色id={cid}({ctx.char_name(cid)})缺素质73但已开启子项{[k for k, v in sub_items.items() if v]}，"
                f"talent[71/72/73]={talents}，"
                f"hypnosis_degree={raw.get('hypnosis_degree', 0)}，"
                f"玩家hypnosis_type={pl_hyp_type}"
            ),
            [cid],
        )
    ]


@register_check(
    "MIND-18",
    "空气催眠者必须与玩家同处已记录的催眠地点",
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=_ALL,
        char_keys=frozenset({flags.KEY, activity.POSITION}),
        global_keys=frozenset({identity.KEY}),
        reads_player_keys=frozenset({player_ability.KEY, activity.POSITION}),
        reads_identity_fields=True,
    ),
)
def check_air_hypnosis_colocated_with_anchor(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验全体 unconscious_h==5 的角色与玩家同处 air_hypnosis_position（warning 级）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    air = c.player_ability_get("air_hypnosis_position")
    pl_pos = c.position(0)
    hits: list[tuple[int, str, list[str]]] = []
    for cid in c.all_cids:
        if _u(c, cid) != 5:
            continue
        pos = c.position(cid)
        if isinstance(air, list) and bool(air) and pos == air == pl_pos:
            continue
        hits.append((cid, c.char_name(cid), pos))
    if not hits:
        return []
    sample = "; ".join(f"cid={h[0]}({h[1]}) position={h[2]}" for h in hits[:5])
    return _warn(
        "MIND-18",
        "空气催眠者必须与玩家同处已记录的催眠地点",
        (
            f"玩家position={pl_pos} air_hypnosis_position={air!r}，共{len(hits)}名unconscious_h=5的角色锚"
            f"点/位置不一致"
            f"(已知成因:集体催眠+单体解除清空共享锚点): {sample}{' ...' if len(hits) > 5 else ''}"
        ),
        [h[0] for h in hits],
    )


@register_check(
    "MIND-19",
    "空气催眠地点必须处于锁门状态",
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=_ALL,
        char_keys=frozenset({flags.KEY, activity.POSITION}),
        global_keys=frozenset({scene_state.CLOSED, identity.KEY}),
        reads_player_keys=frozenset({player_ability.KEY, activity.POSITION}),
        reads_identity_fields=True,
    ),
)
def check_air_hypnosis_scene_locked(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 unconscious_h==5 的角色所在场景可锁门且处于锁门状态（warning 级）。"""
    c = resolve_ctx(ctx)
    scene_data = constant.scene_data
    closed = c.scene_closed
    has_pl = c.exists(0)
    failures: list[CheckFailure] = []
    for cid in c.all_cids:
        if _u(c, cid) != 5:
            continue
        key = _scene_key(c.position(cid))
        scene = scene_data.get(key) if key is not None else None
        if (
            scene is not None
            and getattr(scene, "close_type", 0) == 1
            and closed.get(scene.scene_path, 0) != 0
        ):
            continue
        air_position = (
            c.player_ability_get("air_hypnosis_position") if has_pl else "?"
        )
        pl_pos: object = c.position(0) if has_pl else "?"
        failures.append(
            make_failure(
                "MIND-19",
                "空气催眠地点必须处于锁门状态",
                f"角色id={cid}({c.char_name(cid)})unconscious_h=5但所在场景{key!r}未处于锁门状态: "
                f"close_type={getattr(scene, 'close_type', '?') if scene is not None else '场景不存在'} "
                f"close_flag={closed.get(scene.scene_path, 0) if scene is not None else '?'}，"
                f"玩家position={pl_pos}，air_hypnosis_position={air_position}",
                [cid],
                severity=Severity.WARNING,
            )
        )
    return failures


@register_check(
    "MIND-20",
    "空气催眠地点记录的形状可解析",
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=_ALL,
        char_keys=frozenset({flags.KEY}),
        global_keys=frozenset({identity.KEY}),
        reads_player_keys=frozenset({player_ability.KEY, activity.POSITION}),
    ),
)
def check_air_hypnosis_anchor_shape(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 air_hypnosis_position 为空串或可解析为合法场景的字符串列表（warning 级）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    air = c.player_ability_get("air_hypnosis_position")
    if air == "":
        return []
    scene_data = constant.scene_data
    key = _scene_key(air) if isinstance(air, list) else None
    ok = (
        isinstance(air, list)
        and bool(air)
        and all(isinstance(x, str) for x in air)
        and key in scene_data
    )
    if ok:
        return []
    has_air_u5 = any(_u(c, cid) == 5 for cid in c.all_cids)
    return _warn(
        "MIND-20",
        "空气催眠地点记录的形状可解析",
        f"玩家air_hypnosis_position无法解析成合法场景: 取值={air!r}(类型{type(air).__name__}) "
        f"scene_key={key!r}，玩家position={c.position(0)}，当前是否有u=5的角色={has_air_u5}",
        [0],
    )


@_per_char_check(
    "MIND-21",
    "玩家当前催眠类型合法且已解锁",
    _PL,
    (player_ability.KEY, abilities.TALENT),
    (modes.DEBUG,),
)
def check_pl_hypnosis_type_valid(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验非 debug 下玩家 hypnosis_type∈{0..4} 且已解锁对应前置素质（warning 级）。"""
    if ctx.debug_mode:
        return []
    t = ctx.player_ability_get("hypnosis_type")
    prereq = {1: 331, 2: 333, 3: 334, 4: 334}
    ok = (
        isinstance(t, int)
        and not isinstance(t, bool)
        and t in (0, 1, 2, 3, 4)
        and (t == 0 or bool(ctx.talent_int(cid, prereq[t])))
    )
    if ok:
        return []
    talents = {tid: ctx.talent_int(cid, tid) for tid in (331, 332, 333, 334)}
    return _warn(
        "MIND-21",
        "玩家当前催眠类型合法且已解锁",
        (
            f"玩家pl_ability.hypnosis_type={t!r}(类型{type(t).__name__})非法或未解锁对应前置素质，"
            f"talent[331-334]={talents}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-22",
    "无意识状态取值域",
    _LIVE,
    (flags.KEY, activity.BEHAVIOR, activity.STATE),
    identity_fields=True,
)
def check_unconscious_h_range(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验玩家与已登场干员的 unconscious_h 落在整数 [0, 7] 内（warning 级）。"""
    u = _u(ctx, cid)
    if not isinstance(u, bool) and isinstance(u, int) and 0 <= u <= 7:
        return []
    return _warn(
        "MIND-22",
        "无意识状态取值域",
        (
            f"角色id={cid}({ctx.char_name(cid)})的sp_flag.unconscious_h越界: {u!r}，"
            f"is_h={ctx.flag(cid, 'is_h')} "
            f"behavior_id={_behavior_id(ctx, cid)} state={ctx.state(cid)}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-23",
    "睡眠行为与角色状态ID对齐",
    _LIVE,
    (activity.BEHAVIOR, activity.STATE, needs.KEY),
    identity_fields=True,
)
def check_sleep_behavior_state_alignment(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验 behavior_id=='sleep' 时角色 state 必为 111。"""
    if _behavior_id(ctx, cid) != "sleep":
        return []
    state = ctx.state(cid)
    if state == 111:
        return []
    behavior = ctx.behavior(cid)
    return [
        make_failure(
            "MIND-23",
            "睡眠行为与角色状态ID对齐",
            (
                f"角色id={cid}({ctx.char_name(cid)})behavior_id=sleep但state="
                f"{state!r}(类型{type(state).__name__}，应为111)，"
                f"start_time={getattr(behavior, 'start_time', '?')} duration={getattr(behavior, 'duration', '?')} "
                f"sleep_point={num.shown(ctx.needs_raw(cid)['sleep'])}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-24",
    "熟睡值值域",
    _LIVE,
    (needs.KEY, activity.BEHAVIOR, flags.KEY),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_sleep_point_bound(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """校验非 debug 下玩家与已登场干员熟睡值为非 bool 数值且落在 [0, 100] 内。"""
    if ctx.debug_mode:
        return []
    needs_map = ctx.needs_raw(cid)
    sp = needs_map["sleep"]
    if _num(sp) and 0 <= sp <= 100:
        return []
    return [
        make_failure(
            "MIND-24",
            "熟睡值值域",
            (
                f"角色id={cid}({ctx.char_name(cid)})的sleep_point越界: {sp!r}(合法范围[0,100])，"
                f"tired={num.shown(needs_map['tired'])} behavior_id={_behavior_id(ctx, cid)} "
                f"unconscious_h={_u(ctx, cid)}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-25",
    "睡眠无意识必须依附睡眠行为或装睡",
    _NPC,
    (
        flags.KEY,
        activity.BEHAVIOR,
        h_state_domain.KEY,
        needs.KEY,
        activity.STATE,
    ),
    identity_fields=True,
)
def check_sleep_unconscious_needs_sleep_or_pretend(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验 unconscious_h==1 时干员处于 sleep 行为或 pretend_sleep 为真。"""
    if _u(ctx, cid) != 1:
        return []
    beh_id = _behavior_id(ctx, cid)
    pretend = ctx.h_state_raw(cid).get("pretend_sleep", False)
    if beh_id == "sleep" or pretend:
        return []
    return [
        make_failure(
            "MIND-25",
            "睡眠无意识必须依附睡眠行为或装睡",
            (
                f"角色id={cid}({ctx.char_name(cid)})unconscious_h=1但既不在sleep行为中也未装睡: "
                f"behavior_id={beh_id} pretend_sleep={pretend} "
                f"sleep_h_awake={ctx.flag(cid, 'sleep_h_awake')} "
                f"sleep_point={num.shown(ctx.needs_raw(cid)['sleep'])} state={ctx.state(cid)}"
            ),
            [cid],
        )
    ]


@_per_char_check(
    "MIND-28",
    "时停高潮计数结构合法",
    _NPC,
    (h_state_domain.KEY,),
    (modes.TIME_STOP,),
    identity_fields=True,
)
def check_time_stop_orgasm_count_shape(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验 h_state.time_stop_orgasm_count 为整数键、非负数值映射（warning 级）。"""
    raw = ctx.h_state_raw(cid)
    if "time_stop_orgasm_count" not in raw:
        return []
    d = raw["time_stop_orgasm_count"]
    ok = isinstance(d, Mapping) and all(
        _is_int_key(k) and _num(v) and v >= 0 for k, v in d.items()
    )
    if ok:
        return []
    return _warn(
        "MIND-28",
        "时停高潮计数结构合法",
        (
            f"角色id={cid}({ctx.char_name(cid)})的h_state.time_stop_orgasm_count结构非法: {d!r}，"
            f"time_stop_release={raw.get('time_stop_release', False)} "
            f"time_stop_mode={ctx.time_stop}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-29",
    "睡眠计划时分字段合法",
    _LIVE,
    (action_info.KEY,),
    identity_fields=True,
)
def check_sleep_plan_time_shape(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验 plan_to_sleep_time 与 plan_to_wake_time 为合法 [时, 分] 序列（warning 级）。"""
    raw = ctx.action_info_raw(cid)
    if "plan_to_sleep_time" not in raw and "plan_to_wake_time" not in raw:
        return []
    sleep_t = raw.get(
        "plan_to_sleep_time", action_info._DEFAULTS["plan_to_sleep_time"]
    )
    wake_t = raw.get(
        "plan_to_wake_time", action_info._DEFAULTS["plan_to_wake_time"]
    )
    if _time_hm_ok(sleep_t) and _time_hm_ok(wake_t):
        return []
    return _warn(
        "MIND-29",
        "睡眠计划时分字段合法",
        (
            f"角色id={cid}({ctx.char_name(cid)})的睡眠计划时分字段非法: "
            f"plan_to_sleep_time={sleep_t!r} plan_to_wake_time={wake_t!r}，"
            f"sleep_time={_decode_action_time(raw.get('sleep_time'))} "
            f"wake_time={_decode_action_time(raw.get('wake_time'))}"
        ),
        [cid],
    )


@_per_char_check(
    "MIND-30",
    "装睡标记在当前版本不应出现",
    _NPC,
    (h_state_domain.KEY, flags.KEY, activity.BEHAVIOR),
    identity_fields=True,
)
def check_pretend_sleep_should_be_unreachable(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    """校验已登场干员 h_state.pretend_sleep 恒为 False（死代码复活警报，warning 级）。"""
    if not ctx.h_state_raw(cid).get("pretend_sleep", False):
        return []
    return _warn(
        "MIND-30",
        "装睡标记在当前版本不应出现",
        (
            f"角色id={cid}({ctx.char_name(cid)})的h_state.pretend_sleep=True(当前版本该写入路径应不可达，"
            f"属死代码复活警报): "
            f"is_h={ctx.flag(cid, 'is_h')} unconscious_h={_u(ctx, cid)} "
            f"behavior_id={_behavior_id(ctx, cid)} "
            f"sleep_h_awake={ctx.flag(cid, 'sleep_h_awake')}"
        ),
        [cid],
    )
