# -*- coding: UTF-8 -*-
"""静态检查系统 - 养成值、课表与学期快照。只读现有 child_growth，不创建养成数据。"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
import math
from typing import Any, TypeGuard

from Script.Config import game_config
from Script.Core import game_type
from Script.Modules.domains import (
    education,
    growth as growth_domain,
    identity,
    pregnancy,
)
from Script.System.Education_System import education_constant
from .. import check_registry as reg
from ..check_registry import CheckFailure
from ..context import CheckContext, resolve_ctx, run_per_char_check

_NAMES = {
    "EDU-01": "照料值",
    "EDU-02": "性格倾向",
    "EDU-03": "胎教值",
    "EDU-04": "出勤累计",
    "EDU-05": "学期基线",
    "EDU-06": "学期号",
    "EDU-07": "成绩单快照",
    "EDU-08": "全局课表结构",
    "EDU-09": "个人课表结构",
    "EDU-10": "模板与覆盖槽",
    "EDU-11": "模板引用",
    "EDU-12": "课时去重标记",
}

_ALL = reg.CharacterUniverse.ALL
_GROWTH_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.PER_CHARACTER,
    universe=_ALL,
    char_keys=frozenset({growth_domain.KEY}),
)


def _reg(
    check_id: str,
    per_char: Callable[[CheckContext, int], list[CheckFailure]],
    deps: reg.CheckDeps = _GROWTH_DEPS,
) -> Callable[
    [Callable[..., list[CheckFailure]]], Callable[..., list[CheckFailure]]
]:
    return reg.register_check(
        check_id, _NAMES[check_id], deps=deps, per_char=per_char
    )


def _growth_for(ctx: CheckContext, cid: int) -> game_type.CHILD_GROWTH | None:
    """仅在角色已有养成原始键时解码视图，绝不惰性创建。"""
    return None if ctx.growth_raw(cid) is None else ctx.growth_view(cid)


def _finite(value: object) -> TypeGuard[int | float]:
    """接受有限整数或浮点数，排除布尔值与非有限浮点。"""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _int_range(
    value: object, low: int, high: int | None = None
) -> TypeGuard[int]:
    """检查整数及闭区间。"""
    return (
        type(value) is int and value >= low and (high is None or value <= high)
    )


def _f(
    check_id: str,
    cid: int | None,
    key: str,
    value: object,
    rule: str,
    warning: bool = False,
) -> CheckFailure:
    """构造带结构化严重级别的元素定位失败记录。"""
    sev = reg.Severity.WARNING if warning else reg.Severity.ERROR
    return reg.make_failure(
        check_id,
        _NAMES[check_id],
        f"cid={cid!r} key={key} value={value!r}；{rule}",
        [cid] if type(cid) is int else [],
        severity=sev,
    )


def _cells(
    table: object,
    check_id: str,
    cid: int | None,
    prefix: str,
    out: list[CheckFailure],
) -> Iterator[tuple[str, list[Any]]]:
    """校验星期与节次，返回结构完好的格子。"""
    if not isinstance(table, dict):
        return
    for day, periods in table.items():
        day_key = f"{prefix}[{day!r}]"
        if not _int_range(day, 0, 6) or not isinstance(periods, dict):
            msg = "星期须为0–6整数，节次表须为dict"
            out.append(_f(check_id, cid, day_key, periods, msg))
            continue
        for period, cell in periods.items():
            key = f"{day_key}[{period!r}]"
            if (
                not _int_range(period, 0, 8)
                or not isinstance(cell, list)
                or len(cell) != 2
            ):
                msg = "节次须为0–8整数，格子须为二元素list"
                out.append(_f(check_id, cid, key, cell, msg))
                continue
            yield key, cell


def _check_edu_01_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    val = getattr(growth, "care_point", None)
    if not _finite(val) or val < 0:
        return [_f("EDU-01", cid, "care_point", val, "须为有限非负数")]
    return []


@_reg("EDU-01", _check_edu_01_char)
def check_edu_01(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """照料值须为有限非负数。"""
    return run_per_char_check(ctx, _ALL, _check_edu_01_char)


def _check_edu_02_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    points = getattr(growth, "personality_point", None)
    if not isinstance(points, dict):
        return [_f("EDU-02", cid, "personality_point", points, "须为dict")]
    out: list[CheckFailure] = []
    msg = "键须为0–3整数，值须为有限数"
    for k, v in points.items():
        if not _int_range(k, 0, 3) or not _finite(v):
            out.append(_f("EDU-02", cid, f"personality_point[{k!r}]", v, msg))
    return out


@_reg("EDU-02", _check_edu_02_char)
def check_edu_02(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """性格倾向须为dict，键为0–3，值有限，允许负值与缺键。"""
    return run_per_char_check(ctx, _ALL, _check_edu_02_char)


def _check_edu_03_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    out: list[CheckFailure] = []
    limit = education_constant.PRENATAL_POINT_MAX
    rule = f"须为0–{limit}的有限数"
    raw_preg = ctx.pregnancy_raw(cid)
    if "prenatal_point" in raw_preg:
        val = raw_preg["prenatal_point"]
        if not _finite(val) or not 0 <= val <= limit:
            out.append(_f("EDU-03", cid, "pregnancy.prenatal_point", val, rule))
    growth = _growth_for(ctx, cid)
    if growth is not None:
        val = getattr(growth, "prenatal_point", None)
        if not _finite(val) or not 0 <= val <= limit:
            k = "child_growth.prenatal_point"
            out.append(_f("EDU-03", cid, k, val, rule))
    return out


_EDU_03_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.PER_CHARACTER,
    universe=_ALL,
    char_keys=frozenset({pregnancy.KEY, growth_domain.KEY}),
)


@_reg("EDU-03", _check_edu_03_char, _EDU_03_DEPS)
def check_edu_03(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """检查全角色妊娠与已有养成记录的胎教值及常量上限。"""
    return run_per_char_check(ctx, _ALL, _check_edu_03_char)


def _check_edu_04_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    out: list[CheckFailure] = []
    for key in ("attend_class_count", "absent_count", "skip_count"):
        val = getattr(growth, key, None)
        if not _int_range(val, 0):
            out.append(_f("EDU-04", cid, key, val, "须为非负整数"))
    skip = getattr(growth, "skip_count", None)
    absent = getattr(growth, "absent_count", None)
    if _int_range(skip, 0) and _int_range(absent, 0) and skip > absent:
        rule = f"不得超过absent_count={absent}"
        out.append(_f("EDU-04", cid, "skip_count", skip, rule))
    return out


@_reg("EDU-04", _check_edu_04_char)
def check_edu_04(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """出勤、缺课和翘课累计为非负整数，翘课不超过缺课。"""
    return run_per_char_check(ctx, _ALL, _check_edu_04_char)


def _check_edu_05_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    out: list[CheckFailure] = []
    for key, counter in (
        ("semester_base_attend", "attend_class_count"),
        ("semester_base_absent", "absent_count"),
    ):
        val = getattr(growth, key, None)
        total = getattr(growth, counter, None)
        if not _int_range(val, 0) or (_int_range(total, 0) and val > total):
            rule = f"须为非负整数且不超过{counter}={total!r}"
            out.append(_f("EDU-05", cid, key, val, rule))
    return out


@_reg("EDU-05", _check_edu_05_char)
def check_edu_05(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """学期出勤、缺课基线须为非负整数且不超过对应累计。"""
    return run_per_char_check(ctx, _ALL, _check_edu_05_char)


def _check_edu_06_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    val = getattr(growth, "semester_id", None)
    ok = isinstance(val, list) and (
        not val
        or (
            len(val) == 2
            and type(val[0]) is int
            and type(val[1]) is int
            and val[1] in (3, 6, 9, 12)
        )
    )
    if not ok:
        return [
            _f("EDU-06", cid, "semester_id", val, "须为[]或[整数年,3/6/9/12]")
        ]
    return []


@_reg("EDU-06", _check_edu_06_char)
def check_edu_06(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """学期号为空列表或[整数年,季月]，不要求等于当前学期。"""
    return run_per_char_check(ctx, _ALL, _check_edu_06_char)


def _check_edu_07_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    history = getattr(growth, "report_card_history", None)
    if not isinstance(history, list):
        return [_f("EDU-07", cid, "report_card_history", history, "须为list")]
    out: list[CheckFailure] = []
    max_len = education_constant.REPORT_CARD_HISTORY_MAX
    if len(history) > max_len:
        k, r = "report_card_history.length", f"超过保留上限{max_len}"
        out.append(_f("EDU-07", cid, k, len(history), r, True))
    rule = "年份须为1–9999、季月须为3/6/9/12、计数非负、百分比0–100，均为整数"
    for index, entry in enumerate(history):
        prefix = f"report_card_history[{index}]"
        if not isinstance(entry, dict):
            out.append(_f("EDU-07", cid, prefix, entry, "须为dict"))
            continue
        for key in ("year", "month", "attend", "absent", "rate"):
            val = entry.get(key)
            valid = type(val) is int
            if type(val) is int:
                if key == "month":
                    valid = val in (3, 6, 9, 12)
                elif key == "year":
                    valid = 1 <= val <= 9999
                else:
                    valid = val >= 0 and (key != "rate" or val <= 100)
            if not valid:
                out.append(_f("EDU-07", cid, f"{prefix}.{key}", val, rule))
    return out


@_reg("EDU-07", _check_edu_07_char)
def check_edu_07(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验成绩单年份、季月、出缺勤与整数百分比，超出历史上限只警示。"""
    return run_per_char_check(ctx, _ALL, _check_edu_07_char)


_EDU_08_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.CROSS_CHARACTER,
    global_keys=frozenset({education.SCHEDULE, identity.KEY}),
)


@reg.register_check("EDU-08", _NAMES["EDU-08"], deps=_EDU_08_DEPS)
def check_edu_08(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """全局课表按星期、节次存[能力id,教师id]，教师可为-1，不要求在场或在岗。"""
    resolved = resolve_ctx(ctx)
    if not resolved.global_stored(education.SCHEDULE):
        return []
    schedule = education.class_schedule(resolved.game)
    abilities = getattr(game_config, "config_ability", None)
    out: list[CheckFailure] = []
    rule = "能力须在配置表中，教师须为-1或现有角色id"
    for room, table in schedule.items():
        pfx = f"class_schedule[{room!r}]"
        for key, cell in _cells(table, "EDU-08", None, pfx, out):
            ability, teacher = cell
            if (
                type(ability) is not int
                or (isinstance(abilities, dict) and ability not in abilities)
                or type(teacher) is not int
                or (teacher != -1 and not resolved.exists(teacher))
            ):
                out.append(_f("EDU-08", None, key, cell, rule))
    return out


def _check_edu_09_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    out: list[CheckFailure] = []
    rule = "课型须为0–5；0–3目标为场景名，4为娱乐配置id，5为岗位配置id"
    tbl = getattr(growth, "selected_course", None)
    for key, cell in _cells(tbl, "EDU-09", cid, "selected_course", out):
        course_type, target = cell
        valid = _int_range(course_type, 0, 5)
        if valid and course_type <= 3:
            valid = isinstance(target, str)
        elif valid:
            cn = (
                "config_entertainment"
                if course_type == 4
                else "config_work_type"
            )
            cfg = getattr(game_config, cn, None)
            valid = type(target) is int and (
                not isinstance(cfg, dict) or target in cfg
            )
        if not valid:
            out.append(_f("EDU-09", cid, key, cell, rule))
    return out


@_reg("EDU-09", _check_edu_09_char)
def check_edu_09(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """个人课表按课型检查场景名、娱乐配置id或岗位配置id。"""
    return run_per_char_check(ctx, _ALL, _check_edu_09_char)


def _check_slots(
    slots: object, cid: int | None, prefix: str, out: list[CheckFailure]
) -> None:
    """检查模板与覆盖表的时段及活动id。"""
    if not isinstance(slots, dict):
        return
    config = getattr(game_config, "config_entertainment", None)
    rule = "时段须为0–2，活动须为0或娱乐配置id"
    for k, v in slots.items():
        if (
            not _int_range(k, 0, 2)
            or type(v) is not int
            or (v != 0 and isinstance(config, dict) and v not in config)
        ):
            out.append(_f("EDU-10", cid, f"{prefix}[{k!r}]", v, rule))


_EDU_10_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.CROSS_CHARACTER,
    universe=_ALL,
    char_keys=frozenset({growth_domain.KEY}),
    global_keys=frozenset({education.TEMPLATES}),
)


@reg.register_check("EDU-10", _NAMES["EDU-10"], deps=_EDU_10_DEPS)
def check_edu_10(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验模板slot和角色覆盖表，空模板合法。"""
    resolved = resolve_ctx(ctx)
    out: list[CheckFailure] = []
    if resolved.global_stored(education.TEMPLATES):
        for key, tpl in education.templates(resolved.game).items():
            if isinstance(tpl, dict):
                pfx = f"child_schedule_template[{key!r}].slot"
                _check_slots(tpl.get("slot"), None, pfx, out)
    for cid in resolved.all_cids:
        growth = _growth_for(resolved, cid)
        if growth is not None:
            ov = getattr(growth, "schedule_override", None)
            _check_slots(ov, cid, "schedule_override", out)
    return out


def _check_edu_11_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    val = getattr(growth, "schedule_template_id", None)
    raw_tpls = ctx.global_raw(education.TEMPLATES)
    bad = type(val) is not int or (
        val != 0
        and (not isinstance(raw_tpls, Mapping) or str(val) not in raw_tpls)
    )
    if bad:
        return [
            _f("EDU-11", cid, "schedule_template_id", val, "须为0或已有模板id")
        ]
    return []


_EDU_11_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.PER_CHARACTER,
    universe=_ALL,
    char_keys=frozenset({growth_domain.KEY}),
    global_keys=frozenset({education.TEMPLATES}),
)


@_reg("EDU-11", _check_edu_11_char, _EDU_11_DEPS)
def check_edu_11(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """角色模板引用须为0或当前模板表内的键。"""
    return run_per_char_check(ctx, _ALL, _check_edu_11_char)


def _check_edu_12_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    growth = _growth_for(ctx, cid)
    if growth is None:
        return []
    out: list[CheckFailure] = []
    rule = "须为[]或[正整数日期序数,0–8整数节次]"
    for key in ("last_attend_period", "last_absent_period"):
        val = getattr(growth, key, None)
        ok = isinstance(val, list) and (
            not val
            or (
                len(val) == 2
                and _int_range(val[0], 1)
                and _int_range(val[1], 0, 8)
            )
        )
        if not ok:
            out.append(_f("EDU-12", cid, key, val, rule))
    return out


@_reg("EDU-12", _check_edu_12_char)
def check_edu_12(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """出缺勤去重标记须为空列表或[正整数日期序数,0–8节次]。"""
    return run_per_char_check(ctx, _ALL, _check_edu_12_char)
