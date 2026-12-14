# -*- coding: UTF-8 -*-
"""
静态检查系统 - 数值范围域检查
覆盖 NUM-02…NUM-10 与 NUM-12…NUM-30，纯读不可变 GameState 快照，校验角色状态值、
能力/经验/宝珠表、好感、信赖与催眠、生理需求槽位及基地资源与仓库容量。
配表访问一律走 Script.Config.game_config；配表本身缺失时对应检查退化为跳过。
"""

from collections.abc import Mapping
import math
from typing import Any, TypeGuard

from Script.Config import game_config
from Script.Core import num
from Script.Modules.domains import (
    abilities,
    activity,
    facility,
    flags,
    h_meters,
    h_state as h_state_domain,
    hypnosis as hypnosis_domain,
    identity,
    modes,
    needs,
    player_ability,
    playthrough,
    relations,
    status,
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

_ALL = CharacterUniverse.ALL
_PLAYER = CharacterUniverse.PLAYER
_DEBUG = frozenset({modes.DEBUG})
_NUM04_UNCLAMPED_STR = frozenset({"71"})
_HUNGER_KEY = "hunger.level"
_NUM27_BOUNDS: tuple[tuple[str, str, int], ...] = (
    ("tired", "needs.tired", 160 * num.SCALE),
    ("sleep", "needs.sleep", 100 * num.SCALE),
    ("drunk", "needs.drunk", 100 * num.SCALE),
)
type _SexGroup = tuple[tuple[int, str, str, int], ...]
_CONFIG_STR_KEYS_CACHE: dict[str, tuple[int, int, frozenset[str]]] = {}
_NUM05_SEX_CACHE: tuple[int, int, _SexGroup, _SexGroup] | None = None


def _pc(
    char_keys: frozenset[str] = frozenset(),
    global_keys: frozenset[str] = frozenset(),
    *,
    universe: CharacterUniverse = _ALL,
    reads_clock: bool = False,
    reads_identity: bool = True,
) -> CheckDeps:
    return CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=universe,
        char_keys=char_keys,
        global_keys=global_keys,
        reads_clock=reads_clock,
        reads_identity_fields=reads_identity,
    )


def _exact(value: object) -> TypeGuard[int]:
    """随时间结算的连续数值（num.Num）的合法类型：纯 int 定点数，不含 bool。"""
    return type(value) is int


def _is_finite_number(v: object) -> bool:
    """判断数值是否为精确 int 或 float 且非 NaN/inf（排除 bool）。"""
    return (type(v) is int or type(v) is float) and math.isfinite(v)


def _is_canonical_int_key(k: object) -> TypeGuard[str]:
    """判断原始存储键是否为规范整数字符串（str(int(k)) == k）。"""
    if type(k) is not str or not k:
        return False
    if k.isascii() and k.isdigit():
        return k[0] != "0" or len(k) == 1
    return (
        k[0] == "-"
        and len(k) > 1
        and k[1] != "0"
        and k[1:].isascii()
        and k[1:].isdigit()
    )


def _parse_key(k: object) -> Any:
    return int(k) if _is_canonical_int_key(k) else k


def _config_str_keys(name: str, table: Mapping[Any, Any]) -> frozenset[str]:
    tid, tlen = id(table), len(table)
    cached = _CONFIG_STR_KEYS_CACHE.get(name)
    if cached is not None and cached[0] == tid and cached[1] == tlen:
        return cached[2]
    keys = frozenset(str(k) for k in table if type(k) is int)
    _CONFIG_STR_KEYS_CACHE[name] = (tid, tlen, keys)
    return keys


def _num05_sex_groups(
    config_ability: Mapping[int, Any],
) -> tuple[
    tuple[tuple[int, str, str, int], ...],
    tuple[tuple[int, str, str, int], ...],
]:
    global _NUM05_SEX_CACHE
    tid, tlen = id(config_ability), len(config_ability)
    if (
        _NUM05_SEX_CACHE is not None
        and _NUM05_SEX_CACHE[0] == tid
        and _NUM05_SEX_CACHE[1] == tlen
    ):
        return _NUM05_SEX_CACHE[2], _NUM05_SEX_CACHE[3]
    need_female = tuple(
        (aid, str(aid), d.name, 1)
        for aid, d in config_ability.items()
        if d.sex_need == 1
    )
    need_male = tuple(
        (aid, str(aid), d.name, 0)
        for aid, d in config_ability.items()
        if d.sex_need == 0
    )
    _NUM05_SEX_CACHE = (tid, tlen, need_female, need_male)
    return need_female, need_male


def _char_adv(ctx: CheckContext, cid: int) -> Any:
    rec = ctx.char_record(cid)
    return rec.get("adv", "?") if rec is not None else "?"


def _check_int_key_coverage(
    ctx: CheckContext,
    cid: int,
    raw: Mapping[str, Any],
    config_name: str,
    check_id: str,
    check_name: str,
    label: str,
) -> list[CheckFailure]:
    config_table = getattr(game_config, config_name, None)
    if not isinstance(config_table, dict):
        return []
    cfg_str_keys = _config_str_keys(config_name, config_table)
    all_present = all(k in raw for k in cfg_str_keys)
    if all_present and len(raw) == len(cfg_str_keys):
        return []
    bad_key_type = any(
        k not in cfg_str_keys and not _is_canonical_int_key(k) for k in raw
    )
    if all_present and not bad_key_type:
        return []
    missing = {k for k in config_table if str(k) not in raw}
    extra = {_parse_key(k) for k in raw if k not in cfg_str_keys}
    return [
        make_failure(
            check_id,
            check_name,
            f"角色cid={cid} name={ctx.char_name(cid)} {label}缺键={missing} "
            f"多余键(仅记录)={extra} 非int键存在={bad_key_type}",
            [cid],
        )
    ]


def _check_num_02_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    return _check_int_key_coverage(
        ctx,
        cid,
        ctx.ability_raw(cid),
        "config_ability",
        "NUM-02",
        "能力字典键集覆盖配表且键为纯int",
        "ability",
    )


@register_check(
    "NUM-02",
    "能力字典键集覆盖配表且键为纯int",
    deps=_pc(frozenset({abilities.ABILITY})),
    per_char=_check_num_02_char,
)
def check_num_02_ability_dict_keys(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 config_ability 的每个 id 均在角色能力表中存在且原始键均为规范整数字符串。"""
    return run_per_char_check(ctx, _ALL, _check_num_02_char)


def _check_num_03_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    config_lv_adjust = getattr(game_config, "config_ability_lv_adjust", None)
    if not isinstance(config_lv_adjust, dict):
        return []
    failures: list[CheckFailure] = []
    config_ability: dict[Any, Any] | None = None
    valid_sorted: list[Any] | None = None
    for raw_k, value in ctx.ability_raw(cid).items():
        if type(value) is int and value in config_lv_adjust:
            continue
        if config_ability is None:
            cfg = getattr(game_config, "config_ability", None)
            config_ability = cfg if isinstance(cfg, dict) else {}
            valid_sorted = sorted(config_lv_adjust)
        ability_id = _parse_key(raw_k)
        ability_name = (
            config_ability[ability_id].name
            if ability_id in config_ability
            else "?"
        )
        failures.append(
            make_failure(
                "NUM-03",
                "能力值必须是Ability_Lv_Adjust的合法键",
                f"角色cid={cid} name={ctx.char_name(cid)} ability_id={ability_id}({ability_name}) "
                f"value={value!r} 合法键={valid_sorted}",
                [cid],
            )
        )
    return failures


@register_check(
    "NUM-03",
    "能力值必须是Ability_Lv_Adjust的合法键",
    deps=_pc(frozenset({abilities.ABILITY}), _DEBUG),
    per_char=_check_num_03_char,
)
def check_num_03_ability_value_valid_lv(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色能力表的每个值均为 config_ability_lv_adjust 的合法整数键（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_03_char)


def _check_num_04_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    over = {
        _parse_key(k): v
        for k, v in ctx.ability_raw(cid).items()
        if k not in _NUM04_UNCLAMPED_STR and type(v) is int and v > 8
    }
    if not over:
        return []
    cfg = getattr(game_config, "config_ability", None)
    config_ability = cfg if isinstance(cfg, dict) else {}
    detail = {
        k: (
            v,
            config_ability[k].name if k in config_ability else "?",
            config_ability[k].ability_type if k in config_ability else "?",
        )
        for k, v in over.items()
    }
    return [
        make_failure(
            "NUM-04",
            "能力等级不超过8（事件白名单除外）",
            f"角色cid={cid} name={ctx.char_name(cid)} adv={_char_adv(ctx, cid)} "
            f"能力越界(id:(值,名字,类型))={detail}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "NUM-04",
    "能力等级不超过8（事件白名单除外）",
    deps=_pc(frozenset({abilities.ABILITY}), _DEBUG),
    per_char=_check_num_04_char,
)
def check_num_04_ability_level_upper_bound(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色能力值不超过 8（白名单能力 71 舌技除外），越界报 warning（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_04_char)


def _check_num_05_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    config_ability = getattr(game_config, "config_ability", None)
    if not isinstance(config_ability, dict):
        return []
    rec = ctx.char_record(cid)
    sex = rec.get("sex") if rec is not None else None
    if type(sex) is not int or sex not in (0, 1):
        return []
    need_female, need_male = _num05_sex_groups(config_ability)
    disallowed = need_female if sex == 0 else need_male
    raw_ability = ctx.ability_raw(cid)
    detail: dict[int, tuple[Any, str, int]] = {}
    for aid, str_aid, aname, sex_need in disallowed:
        value = raw_ability.get(str_aid)
        if value != 0:
            detail[aid] = (value, aname, sex_need)
    if not detail:
        return []
    return [
        make_failure(
            "NUM-05",
            "感度/扩张类能力与角色性别一致",
            f"角色cid={cid} name={ctx.char_name(cid)} sex={sex} "
            f"性别不符的非零能力(id:(值,名字,sex_need))={detail}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "NUM-05",
    "感度/扩张类能力与角色性别一致",
    deps=_pc(frozenset({abilities.ABILITY}), _DEBUG),
    per_char=_check_num_05_char,
)
def check_num_05_ability_sex_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验与角色性别不符的感度/扩张类能力恒为 0，否则报 warning（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_05_char)


def _check_num_06_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    rec = ctx.char_record(cid)
    sex = rec.get("sex") if rec is not None else None
    if type(sex) is int and sex in (0, 1):
        return []
    return [
        make_failure(
            "NUM-06",
            "角色性别取值域",
            f"角色cid={cid} name={ctx.char_name(cid)} adv={_char_adv(ctx, cid)} sex={sex!r}",
            [cid],
        )
    ]


@register_check(
    "NUM-06", "角色性别取值域", deps=_pc(), per_char=_check_num_06_char
)
def check_num_06_sex_domain(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色身份记录中的 sex 只能是精确整数 0 或 1。"""
    return run_per_char_check(ctx, _ALL, _check_num_06_char)


def _check_num_07_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    return _check_int_key_coverage(
        ctx,
        cid,
        ctx.experience_raw(cid),
        "config_experience",
        "NUM-07",
        "经验字典键集覆盖配表且键为纯int",
        "experience",
    )


@register_check(
    "NUM-07",
    "经验字典键集覆盖配表且键为纯int",
    deps=_pc(frozenset({abilities.EXPERIENCE})),
    per_char=_check_num_07_char,
)
def check_num_07_experience_dict_keys(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 config_experience 的每个 id 均在角色经验表中存在且原始键均为规范整数字符串。"""
    return run_per_char_check(ctx, _ALL, _check_num_07_char)


def _check_num_08_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    bad = {
        _parse_key(k): v
        for k, v in ctx.experience_raw(cid).items()
        if type(v) is not int or v < 0
    }
    if not bad:
        return []
    return [
        make_failure(
            "NUM-08",
            "经验为非负整数",
            f"角色cid={cid} name={ctx.char_name(cid)} 非法经验值={bad}",
            [cid],
        )
    ]


@register_check(
    "NUM-08",
    "经验为非负整数",
    deps=_pc(frozenset({abilities.EXPERIENCE}), _DEBUG),
    per_char=_check_num_08_char,
)
def check_num_08_experience_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色经验表的每个值均为非负整数（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_08_char)


def _check_num_09_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    return _check_int_key_coverage(
        ctx,
        cid,
        ctx.juel_raw(cid),
        "config_juel",
        "NUM-09",
        "宝珠字典键集覆盖配表且键为纯int",
        "juel",
    )


@register_check(
    "NUM-09",
    "宝珠字典键集覆盖配表且键为纯int",
    deps=_pc(frozenset({abilities.JUEL})),
    per_char=_check_num_09_char,
)
def check_num_09_juel_dict_keys(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 config_juel 的每个 id 均在角色宝珠表中存在且原始键均为规范整数字符串。"""
    return run_per_char_check(ctx, _ALL, _check_num_09_char)


def _check_num_10_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    bad = {
        _parse_key(k): v
        for k, v in ctx.juel_raw(cid).items()
        if type(v) is not int or v < 0
    }
    if not bad:
        return []
    return [
        make_failure(
            "NUM-10",
            "宝珠为非负整数",
            f"角色cid={cid} name={ctx.char_name(cid)} 非法宝珠值={bad}",
            [cid],
        )
    ]


@register_check(
    "NUM-10",
    "宝珠为非负整数",
    deps=_pc(frozenset({abilities.JUEL}), _DEBUG),
    per_char=_check_num_10_char,
)
def check_num_10_juel_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色宝珠表的每个值均为非负整数（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_10_char)


def _check_num_12_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    return _check_int_key_coverage(
        ctx,
        cid,
        ctx.status_raw(cid),
        "config_character_state",
        "NUM-12",
        "状态值字典键集覆盖配表且键为纯int",
        "status_data",
    )


@register_check(
    "NUM-12",
    "状态值字典键集覆盖配表且键为纯int",
    deps=_pc(frozenset({status.KEY})),
    per_char=_check_num_12_char,
)
def check_num_12_status_data_dict_keys(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 config_character_state 的每个 id 均在角色状态值表中存在且原始键均为规范整数字符串。"""
    return run_per_char_check(ctx, _ALL, _check_num_12_char)


def _check_num_13_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    bad = {
        _parse_key(k): v
        for k, v in ctx.status_raw(cid).items()
        if not _exact(v) or v < 0
    }
    if not bad:
        return []
    return [
        make_failure(
            "NUM-13",
            "状态值为非负的整数或分数",
            f"角色cid={cid} name={ctx.char_name(cid)} 非法状态值={bad} "
            f"behavior_id={ctx.behavior(cid).behavior_id}",
            [cid],
        )
    ]


@register_check(
    "NUM-13",
    "状态值为非负的整数或分数",
    deps=_pc(frozenset({status.KEY, activity.BEHAVIOR}), _DEBUG),
    per_char=_check_num_13_char,
)
def check_num_13_status_data_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色状态值（body.status）均为非负定点整数 int（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_13_char)


def _check_num_14_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    over = {
        _parse_key(k): v
        for k, v in ctx.status_raw(cid).items()
        if type(v) in (int, float) and v > 99999 * num.SCALE
    }
    if not over:
        return []
    cfg = getattr(game_config, "config_character_state", None)
    config_state = cfg if isinstance(cfg, dict) else {}
    detail = {
        k: (v, config_state[k].name if k in config_state else "?")
        for k, v in over.items()
    }
    return [
        make_failure(
            "NUM-14",
            "状态值不超过99999",
            f"角色cid={cid} name={ctx.char_name(cid)} 越界状态(id:(值,名字))={detail} "
            f"behavior_id={ctx.behavior(cid).behavior_id}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "NUM-14",
    "状态值不超过99999",
    deps=_pc(frozenset({status.KEY, activity.BEHAVIOR}), _DEBUG),
    per_char=_check_num_14_char,
)
def check_num_14_status_data_upper_bound(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色状态值不超过 99999，越界报 warning（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_14_char)


@register_check(
    "NUM-15",
    "好感键有效且必含玩家",
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=_ALL,
        char_keys=frozenset({relations.favorability.key}),
        global_keys=frozenset({identity.KEY}),
        reads_identity_fields=True,
    ),
)
def check_num_15_favorability_keys(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色 social.favorability 的目标 id 均存在于身份表且必含玩家键 0。"""
    resolved = resolve_ctx(ctx)
    ident_raw = resolved.identity_raw_map
    failures: list[CheckFailure] = []
    for cid in resolved.all_cids:
        fav_raw = resolved.favorability_raw(cid)
        has_player = "0" in fav_raw
        if not has_player or not all(k in ident_raw for k in fav_raw):
            dangling = {_parse_key(k) for k in fav_raw if k not in ident_raw}
            failures.append(
                make_failure(
                    "NUM-15",
                    "好感键有效且必含玩家",
                    f"角色cid={cid} name={resolved.char_name(cid)} 悬空目标id={dangling} 含玩家键0={has_player}",
                    [cid],
                )
            )
    return failures


def _check_num_16_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    fav_raw = ctx.favorability_raw(cid)
    bad = {_parse_key(k): v for k, v in fav_raw.items() if type(v) is not int}
    if not bad:
        return []
    observe_over = {
        _parse_key(k): v
        for k, v in fav_raw.items()
        if type(v) in (int, float) and v > 100000
    }
    return [
        make_failure(
            "NUM-16",
            "好感值为整数",
            f"角色cid={cid} name={ctx.char_name(cid)} 非int好感值={bad} "
            f"观测(>100000,非失败条件)={observe_over}",
            [cid],
        )
    ]


@register_check(
    "NUM-16",
    "好感值为整数",
    deps=_pc(frozenset({relations.favorability.key}), _DEBUG),
    per_char=_check_num_16_char,
)
def check_num_16_favorability_type(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色好感表的每个值均为 int，不设上下界（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_16_char)


def _check_num_17_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    trust = ctx.trust(cid)
    hypnosis_degree = ctx.hypnosis_raw(cid).get(
        "hypnosis_degree", hypnosis_domain.DEFAULT["hypnosis_degree"]
    )
    if _is_finite_number(trust) and _is_finite_number(hypnosis_degree):
        return []
    return [
        make_failure(
            "NUM-17",
            "信赖与催眠程度为有限实数",
            f"角色cid={cid} name={ctx.char_name(cid)} trust={trust!r} hypnosis_degree={hypnosis_degree!r} "
            f"target_character_id={ctx.target(cid)}",
            [cid],
        )
    ]


@register_check(
    "NUM-17",
    "信赖与催眠程度为有限实数",
    deps=_pc(
        frozenset({relations.trust.key, hypnosis_domain.KEY, activity.TARGET})
    ),
    per_char=_check_num_17_char,
)
def check_num_17_trust_hypnosis_finite(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色信赖度与催眠程度均为有限 int/float（非 NaN/inf）。"""
    return run_per_char_check(ctx, _ALL, _check_num_17_char)


def _check_num_18_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    raw_needs = ctx.needs_raw(cid)
    hp_max, mp_max = raw_needs["hit_max"], raw_needs["mana_max"]
    if (
        type(hp_max) is int
        and hp_max > 0
        and type(mp_max) is int
        and mp_max > 0
    ):
        return []
    return [
        make_failure(
            "NUM-18",
            "体力/气力上限为正整数",
            f"角色cid={cid} name={ctx.char_name(cid)} adv={_char_adv(ctx, cid)} "
            f"hit_point_max={hp_max!r} mana_point_max={mp_max!r}",
            [cid],
        )
    ]


@register_check(
    "NUM-18",
    "体力/气力上限为正整数",
    deps=_pc(
        frozenset({needs.KEYS["hit_max"], needs.KEYS["mana_max"]}), _DEBUG
    ),
    per_char=_check_num_18_char,
)
def check_num_18_hp_mp_max_positive(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的体力上限与气力上限均为正整数（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_18_char)


def _check_num_19_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    meters, raw_needs = ctx.h_meters_raw(cid), ctx.needs_raw(cid)
    s_max = raw_needs["sanity_max"]
    e_max, sm_max = meters["eja_max"], meters["semen_max"]
    if (
        all(type(v) is int and v > 0 for v in (e_max, sm_max, s_max))
        and s_max <= 9999
    ):
        return []
    return [
        make_failure(
            "NUM-19",
            "玩家专属槽位上限为正整数",
            f"玩家cid=0 sanity_point_max={s_max!r} eja_point_max={e_max!r} "
            f"semen_point_max={sm_max!r} sanity_point={num.shown(raw_needs['sanity'])} "
            f"eja_point={meters['eja']} semen_point={meters['semen']}",
            [0],
        )
    ]


@register_check(
    "NUM-19",
    "玩家专属槽位上限为正整数",
    deps=_pc(
        frozenset(
            {needs.KEYS["sanity_max"], needs.KEYS["sanity"], h_meters.KEY}
        ),
        _DEBUG,
        universe=_PLAYER,
        reads_identity=False,
    ),
    per_char=_check_num_19_char,
)
def check_num_19_player_only_max_fields(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验玩家（cid=0）的理智上限（<=9999）、射精槽上限与精液槽上限均为正整数（debug 跳过）。"""
    return run_per_char_check(ctx, _PLAYER, _check_num_19_char)


def _check_num_20_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode or ctx.dead(cid):
        return []
    raw_needs = ctx.needs_raw(cid)
    hp, hp_max = raw_needs["hit"], raw_needs["hit_max"]
    if (
        _exact(hp)
        and (type(hp_max) is int or type(hp_max) is float)
        and num.SCALE <= hp <= hp_max * num.SCALE
    ):
        return []
    return [
        make_failure(
            "NUM-20",
            "当前体力在[1,上限]",
            f"角色cid={cid} name={ctx.char_name(cid)} hit_point={hp!r} hit_point_max={hp_max!r} "
            f"dead={ctx.dead(cid)} behavior_id={ctx.behavior(cid).behavior_id}",
            [cid],
        )
    ]


@register_check(
    "NUM-20",
    "当前体力在[1,上限]",
    deps=_pc(
        frozenset(
            {
                activity.DEAD,
                needs.KEYS["hit"],
                needs.KEYS["hit_max"],
                activity.BEHAVIOR,
            }
        ),
        _DEBUG,
    ),
    per_char=_check_num_20_char,
)
def check_num_20_hit_point_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个存活角色的当前体力为定点 int 且在 [SCALE, 体力上限 * SCALE] 内（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_20_char)


def _check_num_21_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    raw_needs = ctx.needs_raw(cid)
    mp, mp_max = raw_needs["mana"], raw_needs["mana_max"]
    if (
        _exact(mp)
        and (type(mp_max) is int or type(mp_max) is float)
        and 0 <= mp <= mp_max * num.SCALE
    ):
        return []
    return [
        make_failure(
            "NUM-21",
            "当前气力在[0,上限]",
            f"角色cid={cid} name={ctx.char_name(cid)} mana_point={mp!r} mana_point_max={mp_max!r} "
            f"hit_point={num.shown(raw_needs['hit'])} behavior_id={ctx.behavior(cid).behavior_id}",
            [cid],
        )
    ]


@register_check(
    "NUM-21",
    "当前气力在[0,上限]",
    deps=_pc(
        frozenset(
            {
                needs.KEYS["mana"],
                needs.KEYS["mana_max"],
                needs.KEYS["hit"],
                activity.BEHAVIOR,
            }
        ),
        _DEBUG,
    ),
    per_char=_check_num_21_char,
)
def check_num_21_mana_point_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的当前气力为定点 int 且在 [0, 气力上限 * SCALE] 内（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_21_char)


def _check_num_22_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    raw_needs = ctx.needs_raw(cid)
    sp, sp_max = raw_needs["sanity"], raw_needs["sanity_max"]
    if (
        _exact(sp)
        and (type(sp_max) is int or type(sp_max) is float)
        and 0 <= sp <= sp_max * num.SCALE
    ):
        return []
    extra = (
        f" today_sanity_point_cost={num.shown(ctx.player_ability_get('today_sanity_point_cost'))}"
        if cid == 0
        else ""
    )
    return [
        make_failure(
            "NUM-22",
            "当前理智在[0,上限]",
            f"角色cid={cid} name={ctx.char_name(cid)} sanity_point={sp!r} sanity_point_max={sp_max!r}{extra}",
            [cid],
        )
    ]


@register_check(
    "NUM-22",
    "当前理智在[0,上限]",
    deps=_pc(
        frozenset(
            {
                needs.KEYS["sanity"],
                needs.KEYS["sanity_max"],
                player_ability.KEY,
            }
        ),
        _DEBUG,
    ),
    per_char=_check_num_22_char,
)
def check_num_22_sanity_point_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的当前理智为定点 int 且在 [0, 理智上限 * SCALE] 内（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_22_char)


def _check_num_23_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    meters = ctx.h_meters_raw(cid)
    eja = meters["eja"]
    if _exact(eja) and eja >= 0:
        return []
    endure = ctx.h_state_raw(cid).get("endure_not_shot_count", 0)
    return [
        make_failure(
            "NUM-23",
            "射精槽非负且不设上限",
            f"角色cid={cid} name={ctx.char_name(cid)} eja_point={eja!r} "
            f"eja_point_max={meters['eja_max']} endure_not_shot_count={endure} "
            f"is_h={ctx.flag(cid, 'is_h')}",
            [cid],
        )
    ]


@register_check(
    "NUM-23",
    "射精槽非负且不设上限",
    deps=_pc(frozenset({h_meters.KEY, h_state_domain.KEY, flags.KEY}), _DEBUG),
    per_char=_check_num_23_char,
)
def check_num_23_eja_point_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验角色射精槽为非负定点 int，不设上限（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_23_char)


def _check_num_24_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    meters = ctx.h_meters_raw(cid)
    semen, semen_max, tem_extra = (
        meters["semen"],
        meters["semen_max"],
        meters["extra_semen"],
    )
    if (
        _exact(semen)
        and type(tem_extra) is int
        and (type(semen_max) is int or type(semen_max) is float)
        and 0 <= semen <= semen_max * num.SCALE
        and 0 <= tem_extra <= semen_max * 4
    ):
        return []
    return [
        make_failure(
            "NUM-24",
            "精液槽与临时精液槽范围",
            f"角色cid={cid} name={ctx.char_name(cid)} semen_point={semen!r} "
            f"semen_point_max={semen_max!r} tem_extra_semen_point={tem_extra!r}",
            [cid],
        )
    ]


@register_check(
    "NUM-24",
    "精液槽与临时精液槽范围",
    deps=_pc(frozenset({h_meters.KEY}), _DEBUG),
    per_char=_check_num_24_char,
)
def check_num_24_semen_point_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验精液槽在 [0, 上限] 且临时精液槽在 [0, 上限*4]（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_24_char)


_WH_KEYS = frozenset(
    {warehouse.KEY, warehouse.MODULES, facility.LEVEL, modes.DEBUG}
)


@register_check(
    "NUM-25",
    "基地资源键集覆盖配表且为非负整数",
    deps=CheckDeps(
        scope=CheckScope.GLOBAL, global_keys=_WH_KEYS, reads_clock=True
    ),
)
def check_num_25_base_resource(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 base.stock 覆盖 config_resouce、原始键为规范整数字符串且值为非负整数（debug 仅查键集）。"""
    resolved = resolve_ctx(ctx)
    config_resouce = getattr(game_config, "config_resouce", None)
    if not isinstance(config_resouce, dict):
        return []
    raw_val = resolved.global_raw(warehouse.KEY)
    raw_stock: Mapping[str, Any] = (
        raw_val if isinstance(raw_val, Mapping) else {}
    )
    cfg_str_keys = _config_str_keys("config_resouce", config_resouce)
    debug_on = resolved.debug_mode
    all_present = all(k in raw_stock for k in cfg_str_keys)
    key_type_ok = (all_present and len(raw_stock) == len(cfg_str_keys)) or all(
        k in cfg_str_keys or _is_canonical_int_key(k) for k in raw_stock
    )
    values_ok = debug_on or all(
        type(v) is int and v >= 0 for v in raw_stock.values()
    )
    if all_present and key_type_ok and values_ok:
        return []
    missing = {k for k in config_resouce if str(k) not in raw_stock}
    value_bad = (
        {}
        if debug_on
        else {
            _parse_key(k): v
            for k, v in raw_stock.items()
            if type(v) is not int or v < 0
        }
    )
    detail_names = {
        k: config_resouce[k].name
        for k in (*value_bad, *missing)
        if k in config_resouce
    }
    return [
        make_failure(
            "NUM-25",
            "基地资源键集覆盖配表且为非负整数",
            f"资源缺键={missing} 键类型合法={key_type_ok} 非法值={value_bad} 涉及资源名={detail_names} "
            f"game_time={resolved.now} warehouse_capacity={warehouse.capacity(resolved.game)}",
        )
    ]


@register_check(
    "NUM-26",
    "仓库容量为非负整数",
    deps=CheckDeps(scope=CheckScope.GLOBAL, global_keys=_WH_KEYS),
)
def check_num_26_warehouse_capacity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 warehouse.capacity(game) 为非负整数（debug 跳过）。"""
    resolved = resolve_ctx(ctx)
    if resolved.debug_mode:
        return []
    capacity = warehouse.capacity(resolved.game)
    if type(capacity) is int and capacity >= 0:
        return []
    materials = warehouse.stock(resolved.game)
    return [
        make_failure(
            "NUM-26",
            "仓库容量为非负整数",
            f"warehouse_capacity={capacity!r} facility_level[3]={facility.levels(resolved.game).get(3)} "
            f"base.warehouse_modules={warehouse.extra_modules(resolved.game)} "
            f"base.stock[31]={materials.get(31)} base.stock[12]={materials.get(12)}",
        )
    ]


def _check_num_27_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    raw_needs = ctx.needs_raw(cid)
    bad_fields = {
        label: raw_needs[key]
        for key, label, upper in _NUM27_BOUNDS
        if not (_exact(raw_needs[key]) and 0 <= raw_needs[key] <= upper)
    }
    raw_hunger = ctx.char_stored(cid, _HUNGER_KEY)
    if raw_hunger is not None and not (
        _exact(raw_hunger) and 0 <= raw_hunger <= 240 * num.SCALE
    ):
        bad_fields[_HUNGER_KEY] = raw_hunger
    if not bad_fields:
        return []
    return [
        make_failure(
            "NUM-27",
            "疲劳/饥饿/熟睡/醉酒在各自量程内",
            f"角色cid={cid} name={ctx.char_name(cid)} 越界字段={bad_fields} "
            f"behavior_id={ctx.behavior(cid).behavior_id} state={ctx.state(cid)} "
            f"unconscious_h={ctx.flag(cid, 'unconscious_h')}",
            [cid],
        )
    ]


@register_check(
    "NUM-27",
    "疲劳/饥饿/熟睡/醉酒在各自量程内",
    deps=_pc(
        frozenset(
            {
                needs.KEYS["tired"],
                needs.KEYS["sleep"],
                needs.KEYS["drunk"],
                _HUNGER_KEY,
                activity.BEHAVIOR,
                activity.STATE,
                flags.KEY,
            }
        ),
        _DEBUG,
    ),
    per_char=_check_num_27_char,
)
def check_num_27_fatigue_family_range(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 body.needs 的 tired/sleep/drunk 与 hunger.level 为定点 int 且在各自量程内（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_27_char)


def _check_num_28_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    raw_needs = ctx.needs_raw(cid)
    urinate = raw_needs["urine"]
    if _exact(urinate) and urinate >= 0:
        return []
    return [
        make_failure(
            "NUM-28",
            "尿意值非负且为整数",
            f"角色cid={cid} name={ctx.char_name(cid)} urine={urinate!r} "
            f"drunk_point={num.shown(raw_needs['drunk'])} behavior_id={ctx.behavior(cid).behavior_id}",
            [cid],
        )
    ]


@register_check(
    "NUM-28",
    "尿意值非负且为整数",
    deps=_pc(
        frozenset(
            {needs.KEYS["urine"], needs.KEYS["drunk"], activity.BEHAVIOR}
        ),
        _DEBUG,
    ),
    per_char=_check_num_28_char,
)
def check_num_28_urinate_point_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验 body.needs 的 urine 为非负定点 int（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_28_char)


def _check_num_29_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    urinate = ctx.needs_raw(cid)["urine"]
    if not (type(urinate) in (int, float) and urinate > 300 * num.SCALE):
        return []
    diff = playthrough.settings(playthrough.DIFFICULTY, ctx.game)
    return [
        make_failure(
            "NUM-29",
            "角色尿意值不超过300",
            f"角色cid={cid} name={ctx.char_name(cid)} urine={urinate!r} "
            f"behavior_id={ctx.behavior(cid).behavior_id} "
            f"difficulty_setting[11]={diff.get(11)} difficulty_setting[12]={diff.get(12)}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "NUM-29",
    "角色尿意值不超过300",
    deps=_pc(
        frozenset({needs.KEYS["urine"], activity.BEHAVIOR}),
        frozenset({modes.DEBUG, playthrough.SETTINGS}),
    ),
    per_char=_check_num_29_char,
)
def check_num_29_urinate_point_upper_bound(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验所有角色 body.needs 的 urine 不超过 300，越界报 warning（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_29_char)


def _check_num_30_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    desire = ctx.needs_raw(cid)["desire"]
    if type(desire) is int and desire >= 0:
        return []
    return [
        make_failure(
            "NUM-30",
            "欲望值为非负整数且不设上限",
            f"角色cid={cid} name={ctx.char_name(cid)} desire_point={desire!r} "
            f"ability[33]={ctx.ability_raw(cid).get('33')} game_time={ctx.now}",
            [cid],
        )
    ]


@register_check(
    "NUM-30",
    "欲望值为非负整数且不设上限",
    deps=_pc(
        frozenset({needs.KEYS["desire"], abilities.ABILITY}),
        _DEBUG,
        reads_clock=True,
    ),
    per_char=_check_num_30_char,
)
def check_num_30_desire_point_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个角色的欲望值（body.needs["desire"]）为非负整数（debug 跳过）。"""
    return run_per_char_check(ctx, _ALL, _check_num_30_char)
