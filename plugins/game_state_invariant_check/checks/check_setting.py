# -*- coding: UTF-8 -*-
"""静态检查系统 - 生育开关、关闭后的卵生存量与烹饪记忆。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from Script.Config import game_config, normal_config
from Script.Modules.domains import (
    identity,
    player_collection,
    playthrough,
    pregnancy as pregnancy_domain,
)
from Script.System.Pregnancy_System import pregnancy_constant
from ..check_registry import (
    CharacterUniverse,
    CheckDeps,
    CheckFailure,
    CheckScope,
    Severity,
    make_failure,
    register_check,
)
from ..context import CheckContext, resolve_ctx

if TYPE_CHECKING:
    from Script.Core import game_type

_BIRTH_01_DEPS = CheckDeps(
    scope=CheckScope.GLOBAL, global_keys=frozenset({playthrough.SETTINGS})
)
_BIRTH_02_DEPS = CheckDeps(
    scope=CheckScope.CROSS_CHARACTER,
    universe=CharacterUniverse.ALL,
    char_keys=frozenset({pregnancy_domain.KEY}),
    global_keys=frozenset({playthrough.SETTINGS, identity.KEY}),
    reads_identity_fields=True,
    reads_player_keys=frozenset({player_collection.KEY}),
)
_COOK_DEPS = CheckDeps(scope=CheckScope.GLOBAL, reads_external_config=True)


@register_check("BIRTH-01", "生育开关", deps=_BIRTH_01_DEPS)
def check_birth_01(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验生育开关覆盖配置键且值为 0/1，配置表外的多余键以 warning 警示。"""
    resolved = resolve_ctx(ctx)
    values = playthrough.settings(playthrough.BIRTH_TYPE, resolved.game)
    config = getattr(game_config, "config_birth_type_setting", None)
    failures: list[CheckFailure] = []
    if isinstance(config, dict):
        for key in config:
            if key not in values:
                msg = f"cid=None key=birth_type_setting[{key!r}] value=<缺失>；配置要求此键"
                failures.append(make_failure("BIRTH-01", "生育开关", msg, []))
    for key, value in values.items():
        if isinstance(config, dict) and key not in config:
            msg = f"cid=None key=birth_type_setting[{key!r}] value={value!r}；配置表无此键"
            failures.append(
                make_failure(
                    "BIRTH-01", "生育开关", msg, [], severity=Severity.WARNING
                )
            )
        if type(value) is not int or value not in (0, 1):
            msg = f"cid=None key=birth_type_setting[{key!r}] value={value!r}；须为0或1"
            failures.append(make_failure("BIRTH-01", "生育开关", msg, []))
    return failures


@register_check("BIRTH-02", "已关闭卵生存量", deps=_BIRTH_02_DEPS)
def check_birth_02(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """按原始种族生育方式检查关闭后的卵、无壳排卵机会与博士持卵索引，不检查胎数。"""
    resolved = resolve_ctx(ctx)
    values = playthrough.settings(playthrough.BIRTH_TYPE, resolved.game)
    races = getattr(game_config, "config_race", None)
    if not isinstance(values, dict) or not isinstance(races, dict):
        return []
    disabled = {
        k
        for k in (
            pregnancy_constant.BIRTH_TYPE_EGG,
            pregnancy_constant.BIRTH_TYPE_EGG_SOFT,
        )
        if values.get(k, 1) == 0
    }
    if not disabled:
        return []
    mothers: set[int] = set()
    failures: list[CheckFailure] = []
    for cid in resolved.all_cids:
        if cid == 0:
            continue
        rec = resolved.char_record(cid)
        race = rec.get("race") if rec is not None else None
        if type(race) is not int:
            continue
        birth_type = getattr(
            races.get(race), "birth_type", pregnancy_constant.BIRTH_TYPE_SINGLE
        )
        if type(birth_type) is not int or birth_type not in disabled:
            continue
        mothers.add(cid)
        preg = resolved.pregnancy_view(cid)
        eggs = getattr(preg, "eggs", None)
        if isinstance(eggs, dict):
            for key, value in eggs.items():
                msg = f"cid={cid!r} key=pregnancy.eggs[{key!r}] value={value!r}；birth_type={birth_type}已关闭"
                failures.append(
                    make_failure("BIRTH-02", "已关闭卵生存量", msg, [cid])
                )
        chance = getattr(preg, "external_ovulation_chance", False)
        if birth_type == pregnancy_constant.BIRTH_TYPE_EGG_SOFT and chance:
            msg = f"cid={cid!r} key=external_ovulation_chance value={chance!r}；无壳卵生已关闭"
            failures.append(
                make_failure("BIRTH-02", "已关闭卵生存量", msg, [cid])
            )
    if (
        mothers
        and 0 in resolved.identity_set
        and resolved.player_collection_raw().get("held_eggs")
    ):
        held = player_collection.get("held_eggs", 0, resolved.game)
        if isinstance(held, dict):
            for key, value in held.items():
                if (
                    isinstance(value, (list, tuple))
                    and len(value) == 2
                    and type(value[0]) is int
                    and value[0] in mothers
                ):
                    msg = f"cid={value[0]} key=pl_collection.held_eggs[{key!r}] value={value!r}；母亲的卵生方式已关闭"
                    failures.append(
                        make_failure(
                            "BIRTH-02", "已关闭卵生存量", msg, [0, value[0]]
                        )
                    )
    return failures


def _check_cook_memory(
    setting: game_type.System_Setting,
    field: str,
    check_id: str,
    name: str,
    low: int,
    high: int,
) -> list[CheckFailure]:
    """校验烹饪记忆字典的页签与数值范围。"""
    memory = getattr(setting, field, None)
    if not isinstance(memory, dict):
        msg = f"cid=None key={field} value={memory!r}；须为dict"
        return [make_failure(check_id, name, msg, [])]
    failures: list[CheckFailure] = []
    for key, value in memory.items():
        if (
            type(key) is not int
            or key not in (0, 1, 2)
            or type(value) is not int
            or not low <= value <= high
        ):
            msg = f"cid=None key={field}[{key!r}] value={value!r}；键须为0–2整数，值须为{low}–{high}整数"
            failures.append(make_failure(check_id, name, msg, []))
    return failures


@register_check("COOK-01", "烹饪模式记忆", deps=_COOK_DEPS)
def check_cook_01(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """烹饪模式字典只允许 0–2 页签，模式为 0 或 1，允许缺键。"""
    _ = ctx
    return _check_cook_memory(
        normal_config.system_setting,
        "makefood_cook_mode",
        "COOK-01",
        "烹饪模式记忆",
        0,
        1,
    )


@register_check("COOK-02", "制作份数记忆", deps=_COOK_DEPS)
def check_cook_02(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """制作份数字典只允许 0–2 页签，份数为 1–10 整数。"""
    _ = ctx
    return _check_cook_memory(
        normal_config.system_setting,
        "makefood_make_count",
        "COOK-02",
        "制作份数记忆",
        1,
        10,
    )
