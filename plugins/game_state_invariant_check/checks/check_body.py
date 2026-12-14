# -*- coding: UTF-8 -*-
"""
静态检查系统 - 服装/污浊/妊娠/身体素质领域检查
实现 BODY-01 ~ BODY-35 共33条不变式检查（BODY-05 已退役）。
本模块内的检查函数仅通过 CheckContext 读取不可变快照状态，绝不修改任何游戏数据。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import datetime
import math
from typing import Any, TypeGuard

from Script.Core import num
from Script.Modules.domains import (
    abilities,
    dirty as dirty_domain,
    identity,
    modes,
    needs,
    pregnancy,
    relations,
    wardrobe,
)
from .. import check_registry as reg
from ..check_registry import CheckFailure
from ..context import CheckContext, resolve_ctx, run_per_char_check

_NAMES = {
    "BODY-01": "服装四容器的部位键完整",
    "BODY-02": "服装id有效且在正确槽位",
    "BODY-03": "同一槽位内不得有重复服装id",
    "BODY-04": "穿着与脱下不应相交",
    "BODY-06": "角色专属服装不得出现在他人处",
    "BODY-07": "内衣可见性字典形状",
    "BODY-08": "装备情况数值有界",
    "BODY-09": "装饰避孕套挂点合法",
    "BODY-10": "精液记录表键集与条目形状",
    "BODY-11": "精液量非负",
    "BODY-12": "累计精液量不小于当前量",
    "BODY-13": "精液等级与当前量同步",
    "BODY-15": "兽部有精液则须有对应兽部素质",
    "BODY-16": "灌肠状态与容量配对",
    "BODY-17": "精液流通表结构合法",
    "BODY-18": "玩家不应有精液流通",
    "BODY-19": "无意识精液记录列表有效且去重",
    "BODY-20": "阴茎污浊字典键值",
    "BODY-21": "生理周期日为配置内合法值",
    "BODY-22": "受精/妊娠/临盆三阶段互斥",
    "BODY-23": "产后/育儿互斥且须有可追溯的孩子",
    "BODY-24": "怀孕中须有有效受精时间",
    "BODY-25": "孕肚素质与妊娠/临盆绑定",
    "BODY-26": "乳汁量有界且上限为正",
    "BODY-27": "涨奶标记蕴含泌乳素质",
    "BODY-28": "罩杯素质有且只有一个",
    "BODY-29": "臀/腿/足素质各组至多一个",
    "BODY-30": "动态女儿年龄阶段素质有且只有一个",
    "BODY-31": "素质字典完整且取值为0/1",
    "BODY-32": "精液流通源须仍有可扣减的容器",
    "BODY-33": "机械体妊娠须有生育模组",
    "BODY-34": "产后/育儿所引用的孩子须有有效出生时间",
    "BODY-35": "个人服装模板列表有效",
}

_CLOTH_CONTAINERS = (
    "cloth_wear",
    "cloth_off",
    "cloth_locker_in_shower",
    "cloth_locker_in_dormitory",
)
_SEMEN_TABLES = ("body_semen", "cloth_semen", "cloth_locker_semen")

_ALL = reg.CharacterUniverse.ALL
_PLAYER = reg.CharacterUniverse.PLAYER
_PER = reg.CheckScope.PER_CHARACTER
_CROSS = reg.CheckScope.CROSS_CHARACTER

_WARDROBE_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({wardrobe.KEY}),
    reads_identity_fields=True,
)
_WARDROBE_ID_DEPS = _WARDROBE_DEPS
_DIRTY_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({dirty_domain.KEY}),
    reads_identity_fields=True,
)
_DIRTY_WARDROBE_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({dirty_domain.KEY, wardrobe.KEY}),
    reads_identity_fields=True,
)
_TALENT_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({abilities.TALENT}),
    reads_identity_fields=True,
)

_CfgSets = tuple[
    frozenset[int] | None, frozenset[int] | None, dict[int, Any] | None
]
_cfg_cache: tuple[tuple[object, ...], _CfgSets] | None = None
_talent_cache: (
    tuple[tuple[object, int], tuple[frozenset[str], frozenset[int]]] | None
) = None
_UNSET = object()
_semen_level_fn: Any = _UNSET


def _fail(
    check_id: str, message: str, ids: list[int], warn: bool = False
) -> CheckFailure:
    sev = reg.Severity.WARNING if warn else reg.Severity.ERROR
    return reg.make_failure(
        check_id, _NAMES[check_id], message, ids, severity=sev
    )


def _reg(
    check_id: str,
    deps: reg.CheckDeps,
    per_char: Callable[[CheckContext, int], list[CheckFailure]],
) -> Callable[
    [Callable[..., list[CheckFailure]]], Callable[..., list[CheckFailure]]
]:
    return reg.register_check(
        check_id, _NAMES[check_id], deps=deps, per_char=per_char
    )


def _num(x: object) -> TypeGuard[int]:
    """判断 x 是否为纯 int（非 bool）整数值。"""
    return type(x) is int


def _finite_num(x: object) -> TypeGuard[int | float]:
    """判断 x 是否为可安全参与大小比较的有限非 bool 数值（int 或 float）。"""
    return (type(x) is int or type(x) is float) and math.isfinite(x)


def _is_int_str(k: object) -> bool:
    """判断原始映射键是否为合法十进制整数字符串。"""
    if type(k) is not str or not k:
        return False
    if k[0] == "-":
        return len(k) > 1 and k[1:].isascii() and k[1:].isdigit()
    return k.isascii() and k.isdigit()


def _get_game_config() -> Any | None:
    """安全获取 Script.Config.game_config，独立运行环境缺配置时返回 None。"""
    try:
        from Script.Config import game_config

        return game_config
    except Exception:
        return None


def _get_config_sets() -> _CfgSets:
    """统一缓存并获取服装部位、身体部位与服装模板三张静态配置表。"""
    global _cfg_cache
    gc = _get_game_config()
    if gc is None:
        return None, None, None
    raw_ct = getattr(gc, "config_clothing_type", None)
    raw_bp = getattr(gc, "config_body_part", None)
    raw_tem = getattr(gc, "config_clothing_tem", None)
    sig = (
        id(raw_ct),
        len(raw_ct) if raw_ct else 0,
        id(raw_bp),
        len(raw_bp) if raw_bp else 0,
        id(raw_tem),
        len(raw_tem) if raw_tem else 0,
    )
    cached = _cfg_cache
    if cached is not None and cached[0] == sig:
        return cached[1]
    val: _CfgSets = (
        frozenset(raw_ct) if raw_ct else None,
        frozenset(raw_bp) if raw_bp else None,
        raw_tem if raw_tem else None,
    )
    _cfg_cache = (sig, val)
    return val


def _get_talent_keys() -> tuple[frozenset[str], frozenset[int]] | None:
    """缓存 config_talent 的字符串键集合与整数键集合。"""
    global _talent_cache
    gc = _get_game_config()
    talent_config = (
        getattr(gc, "config_talent", None) if gc is not None else None
    )
    if not talent_config:
        return None
    sig = (talent_config, len(talent_config))
    cached = _talent_cache
    if cached is not None and cached[0][0] is sig[0] and cached[0][1] == sig[1]:
        return cached[1]
    val = (
        frozenset(str(k) for k in talent_config),
        frozenset(talent_config),
    )
    _talent_cache = (sig, val)
    return val


def _get_semen_level_fn() -> Callable[[Any, int, int], int] | None:
    """懒加载并缓存 get_semen_now_level 纯函数。"""
    global _semen_level_fn
    fn = _semen_level_fn
    if fn is _UNSET:
        try:
            from Script.Design import attr_calculation

            fn = attr_calculation.get_semen_now_level
        except Exception:
            fn = None
        _semen_level_fn = fn
    return fn


def _cloth_locs(
    ctx: CheckContext, cid: int
) -> list[tuple[str, Mapping[int, Any]]] | None:
    """从 ClothView 取出四个服装容器，任一容器非 Mapping 时返回 None。"""
    cloth = ctx.cloth_view(cid)
    locs: list[tuple[str, Mapping[int, Any]]] = []
    for attr_name in _CLOTH_CONTAINERS:
        d = getattr(cloth, attr_name, None)
        if not isinstance(d, Mapping):
            return None
        locs.append((attr_name, d))
    return locs


def _dirty_tables(
    ctx: CheckContext, cid: int
) -> list[tuple[str, dict[Any, Any]]] | None:
    """从 dirty_view 取出三张精液记录表，结构异常时返回 None。"""
    dirty = ctx.dirty_view(cid)
    tables: list[tuple[str, dict[Any, Any]]] = []
    for attr_name in _SEMEN_TABLES:
        d = getattr(dirty, attr_name, None)
        if not isinstance(d, dict):
            return None
        tables.append((attr_name, d))
    return tables


def _semen_entry_ok(v: object) -> TypeGuard[list[Any]]:
    """校验解码后的单条精液记录 [名字str, 当前量, 等级int, 总量] 形状。"""
    return (
        isinstance(v, list)
        and len(v) == 4
        and isinstance(v[0], str)
        and _num(v[1])
        and type(v[2]) is int
        and _num(v[3])
    )


def _raw_semen_ok(v: object) -> TypeGuard[tuple[Any, ...] | list[Any]]:
    """校验稀疏存储的单条精液三元组 (当前量, 等级int, 总量) 形状。"""
    return (
        isinstance(v, (tuple, list))
        and len(v) >= 3
        and _num(v[0])
        and type(v[1]) is int
        and _num(v[2])
    )


def _check_cloth_container_keys_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    ct, _, _ = _get_config_sets()
    if ct is None:
        return []
    cloth = ctx.cloth_view(cid)
    failures: list[CheckFailure] = []
    for attr_name in _CLOTH_CONTAINERS:
        d = getattr(cloth, attr_name, None)
        if not isinstance(d, Mapping):
            msg = f"角色id={cid}({ctx.char_name(cid)})的{attr_name}不是dict: {type(d).__name__}"
            failures.append(_fail("BODY-01", msg, [cid]))
            continue
        if (
            len(d) == len(ct)
            and ct.issubset(d)
            and all(isinstance(lst, (list, tuple)) for lst in d.values())
        ):
            continue
        keys = set(d)
        missing = ct - keys
        extra = keys - ct
        bad = [t for t, lst in d.items() if not isinstance(lst, (list, tuple))]
        if missing or extra or bad:
            msg = (
                f"角色id={cid}({ctx.char_name(cid)})的{attr_name}键集异常: "
                f"缺失{sorted(missing)} 多余{sorted(extra)} 非list值槽位{sorted(bad)}"
            )
            failures.append(_fail("BODY-01", msg, [cid]))
    return failures


@_reg("BODY-01", _WARDROBE_DEPS, _check_cloth_container_keys_char)
def check_cloth_container_keys(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验四个服装容器按全部服装类型建键且槽位值为序列。"""
    return run_per_char_check(ctx, _ALL, _check_cloth_container_keys_char)


def _check_cloth_id_validity_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    ct, _, tem = _get_config_sets()
    if ct is None or tem is None:
        return []
    locs = _cloth_locs(ctx, cid)
    if locs is None:
        return []
    failures: list[CheckFailure] = []
    for attr_name, d in locs:
        for t, lst in d.items():
            if not isinstance(lst, (list, tuple)):
                continue
            for c in lst:
                if type(c) is not int or c == 0 or c not in tem:
                    msg = f"角色id={cid}({ctx.char_name(cid)})的{attr_name}[{t}]含非法服装id: {c!r}"
                    failures.append(_fail("BODY-02", msg, [cid]))
                elif getattr(tem[c], "clothing_type", None) != t:
                    msg = (
                        f"角色id={cid}({ctx.char_name(cid)})的{attr_name}[{t}]中服装id={c}"
                        f"({getattr(tem[c], 'name', '?')})的clothing_type="
                        f"{getattr(tem[c], 'clothing_type', None)}与槽位不符"
                    )
                    failures.append(_fail("BODY-02", msg, [cid]))
    return failures


@_reg("BODY-02", _WARDROBE_DEPS, _check_cloth_id_validity_char)
def check_cloth_id_validity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验四容器内所有元素为有效服装模板id且clothing_type等于所在槽位号。"""
    return run_per_char_check(ctx, _ALL, _check_cloth_id_validity_char)


def _check_cloth_slot_duplicates_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    locs = _cloth_locs(ctx, cid)
    if locs is None:
        return []
    failures: list[CheckFailure] = []
    for attr_name, d in locs:
        for t, lst in d.items():
            if not isinstance(lst, (list, tuple)) or len(lst) <= 1:
                continue
            if any(type(c) is not int for c in lst):
                continue
            if len(lst) != len(set(lst)):
                dup = sorted({c for c in lst if lst.count(c) > 1})
                msg = f"角色id={cid}({ctx.char_name(cid)})的{attr_name}[{t}]存在重复服装id{dup}: {list(lst)}"
                failures.append(_fail("BODY-03", msg, [cid]))
    return failures


@_reg("BODY-03", _WARDROBE_DEPS, _check_cloth_slot_duplicates_char)
def check_cloth_slot_duplicates(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验同一容器同一槽位内无重复服装模板id。"""
    return run_per_char_check(ctx, _ALL, _check_cloth_slot_duplicates_char)


def _check_wear_off_disjoint_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    locs = _cloth_locs(ctx, cid)
    if locs is None:
        return []
    wear, off = locs[0][1], locs[1][1]
    failures: list[CheckFailure] = []
    for t, lst_w in wear.items():
        lst_o = off.get(t)
        if not lst_w or not lst_o:
            continue
        if not isinstance(lst_w, (list, tuple)) or not isinstance(
            lst_o, (list, tuple)
        ):
            continue
        if any(type(c) is not int for c in lst_w) or any(
            type(c) is not int for c in lst_o
        ):
            continue
        inter = set(lst_w) & set(lst_o)
        if inter:
            msg = (
                f"角色id={cid}({ctx.char_name(cid)})槽位{t}的穿着与脱下同时含有"
                f"{sorted(inter)}: wear={list(lst_w)} off={list(lst_o)}"
            )
            failures.append(_fail("BODY-04", msg, [cid], True))
    return failures


@_reg("BODY-04", _WARDROBE_DEPS, _check_wear_off_disjoint_char)
def check_wear_off_disjoint(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验同一槽位的cloth_wear与cloth_off无交集（warning）。"""
    return run_per_char_check(ctx, _ALL, _check_wear_off_disjoint_char)


def _check_exclusive_cloth_owner_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if cid == 0:
        return []
    rec = ctx.char_record(cid)
    adv = rec.get("adv", 0) if rec is not None else 0
    if type(adv) is not int or adv <= 0:
        return []
    _, _, tem = _get_config_sets()
    if tem is None:
        return []
    locs = _cloth_locs(ctx, cid)
    if locs is None:
        return []
    failures: list[CheckFailure] = []
    for attr_name, d in locs:
        for t, lst in d.items():
            if not isinstance(lst, (list, tuple)):
                continue
            for c in lst:
                if type(c) is int and c in tem:
                    owner = getattr(tem[c], "npc", 0)
                    if owner not in (0, adv):
                        msg = (
                            f"角色id={cid}({ctx.char_name(cid)}, adv={adv})的{attr_name}[{t}]"
                            f"持有专属于npc={owner}的服装id={c}({getattr(tem[c], 'name', '?')})"
                        )
                        failures.append(_fail("BODY-06", msg, [cid], True))
    return failures


@_reg("BODY-06", _WARDROBE_ID_DEPS, _check_exclusive_cloth_owner_char)
def check_exclusive_cloth_owner(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验专属服装只出现在adv与之相符的角色身上或衣柜里（warning）。"""
    return run_per_char_check(ctx, _ALL, _check_exclusive_cloth_owner_char)


def _check_cloth_see_shape_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    see = getattr(ctx.cloth_view(cid), "cloth_see", None)
    ok = (
        isinstance(see, Mapping)
        and {6, 9} <= set(see) <= {6, 9, 10}
        and all(type(k) is int and type(v) is bool for k, v in see.items())
    )
    if not ok:
        msg = f"角色id={cid}({ctx.char_name(cid)})的cloth_see形状异常: {see!r}"
        return [_fail("BODY-07", msg, [cid])]
    return []


@_reg("BODY-07", _WARDROBE_DEPS, _check_cloth_see_shape_char)
def check_cloth_see_shape(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验cloth_see包含6与9且至多含10，键为int、值严格为bool。"""
    return run_per_char_check(ctx, _ALL, _check_cloth_see_shape_char)


def _check_equipment_condition_bound_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_cloth = ctx.cloth_raw(cid)
    val = (
        raw_cloth.get("equipment_condition", 0)
        if isinstance(raw_cloth, Mapping)
        else 0
    )
    if not _finite_num(val) or not (-4 <= val <= 2):
        msg = f"角色id={cid}({ctx.char_name(cid)})的equipment_condition越界: {val!r} (合法范围[-4,2])"
        return [_fail("BODY-08", msg, [cid])]
    return []


@_reg("BODY-08", _WARDROBE_DEPS, _check_equipment_condition_bound_char)
def check_equipment_condition_bound(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验equipment_condition为有限数值且在[-4, 2]内。"""
    return run_per_char_check(ctx, _ALL, _check_equipment_condition_bound_char)


def _check_condom_decoration_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if not ctx.dirty_raw(cid).get("condom_decoration"):
        return []
    ct, _, _ = _get_config_sets()
    if ct is None:
        return []
    deco = getattr(ctx.dirty_view(cid), "condom_decoration", None)
    if deco is None:
        return []
    if not isinstance(deco, Mapping):
        msg = f"角色id={cid}({ctx.char_name(cid)})的condom_decoration不是dict: {type(deco).__name__}"
        return [_fail("BODY-09", msg, [cid], True)]
    wear = getattr(ctx.cloth_view(cid), "cloth_wear", None)
    failures: list[CheckFailure] = []
    for k, v in deco.items():
        key_ok = (
            isinstance(k, tuple)
            and len(k) == 2
            and type(k[0]) is int
            and type(k[1]) is int
        )
        if key_ok and k == (0, 0):
            pos_ok = True
        elif key_ok and k[0] == 1 and k[1] in ct:
            slot = wear.get(k[1]) if isinstance(wear, Mapping) else None
            pos_ok = isinstance(slot, (list, tuple)) and len(slot) > 0
        else:
            pos_ok = False
        value_ok = isinstance(v, (list, tuple)) and all(
            _finite_num(x) and x >= 0 for x in v
        )
        if not (key_ok and pos_ok and value_ok):
            msg = f"角色id={cid}({ctx.char_name(cid)})的condom_decoration存在非法挂点: 键={k!r} 值={v!r}"
            failures.append(_fail("BODY-09", msg, [cid], True))
    return failures


@_reg("BODY-09", _DIRTY_WARDROBE_DEPS, _check_condom_decoration_char)
def check_condom_decoration(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验condom_decoration挂点与对应在身服装合法（warning）。"""
    return run_per_char_check(ctx, _ALL, _check_condom_decoration_char)


def _check_semen_table_shape_fallback(
    ctx: CheckContext, cid: int, ct: frozenset[int], bp: frozenset[int]
) -> list[CheckFailure]:
    tables = _dirty_tables(ctx, cid)
    name = ctx.char_name(cid)
    if tables is None:
        return [
            _fail(
                "BODY-10",
                f"角色id={cid}({name})的污浊表结构缺失或类型错误",
                [cid],
            )
        ]
    failures: list[CheckFailure] = []
    td = dict(tables)
    if not set(td["body_semen"]) >= bp:
        msg = f"角色id={cid}({name})的body_semen缺失身体部位键{sorted(bp - set(td['body_semen']))}"
        failures.append(_fail("BODY-10", msg, [cid]))
    if not set(td["cloth_semen"]) >= ct:
        msg = f"角色id={cid}({name})的cloth_semen缺失服装部位键{sorted(ct - set(td['cloth_semen']))}"
        failures.append(_fail("BODY-10", msg, [cid]))
    locker = td["cloth_locker_semen"]
    if locker != {} and not set(locker) >= ct:
        msg = (
            f"角色id={cid}({name})的cloth_locker_semen半初始化"
            f"(非空但缺键{sorted(ct - set(locker))})，裸下标访问会KeyError"
        )
        failures.append(_fail("BODY-10", msg, [cid]))
    for table_name, d in tables:
        for p, v in d.items():
            if not _semen_entry_ok(v):
                msg = f"角色id={cid}({name})的{table_name}[{p!r}]条目形状异常: {v!r}"
                failures.append(_fail("BODY-10", msg, [cid]))
    return failures


def _check_semen_table_shape_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_dirty = ctx.dirty_raw(cid)
    if not raw_dirty:
        return []
    tables = tuple((name, raw_dirty.get(name)) for name in _SEMEN_TABLES)
    if not any(sub for _, sub in tables):
        return []
    ct, bp, _ = _get_config_sets()
    if ct is None or bp is None:
        return []
    failures: list[CheckFailure] = []
    for table_name, raw_sub in tables:
        if not raw_sub:
            continue
        if not isinstance(raw_sub, Mapping):
            return _check_semen_table_shape_fallback(ctx, cid, ct, bp)
        for k_str, entry in raw_sub.items():
            if not _is_int_str(k_str):
                return _check_semen_table_shape_fallback(ctx, cid, ct, bp)
            if not _raw_semen_ok(entry):
                msg = f"角色id={cid}({ctx.char_name(cid)})的{table_name}[{int(k_str)!r}]条目形状异常: {entry!r}"
                failures.append(_fail("BODY-10", msg, [cid]))
    return failures


@_reg("BODY-10", _DIRTY_DEPS, _check_semen_table_shape_char)
def check_semen_table_shape(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验三张精液记录表键集与条目四元形状。"""
    return run_per_char_check(ctx, _ALL, _check_semen_table_shape_char)


def _check_semen_non_negative_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_dirty = ctx.dirty_raw(cid)
    if not raw_dirty:
        return []
    failures: list[CheckFailure] = []
    for table_name in _SEMEN_TABLES:
        raw_sub = raw_dirty.get(table_name)
        if not raw_sub or not isinstance(raw_sub, Mapping):
            continue
        for k_str, entry in raw_sub.items():
            if _raw_semen_ok(entry) and (entry[0] < 0 or entry[2] < 0):
                p = int(k_str) if _is_int_str(k_str) else k_str
                msg = f"角色id={cid}({ctx.char_name(cid)})的{table_name}[{p!r}]出现负量: 当前量={entry[0]} 累计量={entry[2]}"
                failures.append(_fail("BODY-11", msg, [cid]))
    if "absorbed_total_semen" in raw_dirty:
        absorbed = raw_dirty["absorbed_total_semen"]
        if not (_num(absorbed) and absorbed >= 0):
            msg = f"角色id={cid}({ctx.char_name(cid)})的absorbed_total_semen非法: {absorbed!r}"
            failures.append(_fail("BODY-11", msg, [cid]))
    return failures


@_reg("BODY-11", _DIRTY_DEPS, _check_semen_non_negative_char)
def check_semen_non_negative(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验三张污浊表的当前量与累计量以及累计吸收量均非负。"""
    return run_per_char_check(ctx, _ALL, _check_semen_non_negative_char)


_BODY_12_DEPS = reg.CheckDeps(
    scope=_CROSS, universe=_ALL, char_keys=frozenset({dirty_domain.KEY})
)


@reg.register_check("BODY-12", _NAMES["BODY-12"], deps=_BODY_12_DEPS)
def check_semen_total_ge_current(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验累计精液量不小于当前量（聚合至多一条 warning）。"""
    resolved = resolve_ctx(ctx)
    hits: list[tuple[int, str, object, object, object]] = []
    for cid in resolved.all_cids:
        raw_dirty = resolved.dirty_raw(cid)
        if not raw_dirty:
            continue
        for table_name in _SEMEN_TABLES:
            raw_sub = raw_dirty.get(table_name)
            if not raw_sub or not isinstance(raw_sub, Mapping):
                continue
            scale = num.SCALE if table_name == "body_semen" else 1
            for k_str, entry in raw_sub.items():
                if _raw_semen_ok(entry) and entry[2] * scale < entry[0]:
                    p = int(k_str) if _is_int_str(k_str) else k_str
                    hits.append((cid, table_name, p, entry[0], entry[2]))
    if not hits:
        return []
    sample = "; ".join(
        f"cid={h[0]} {h[1]}[{h[2]!r}] 当前{h[3]}>累计{h[4]}" for h in hits[:5]
    )
    msg = (
        f"共{len(hits)}处累计量小于当前量(已知衣柜并回路径缺陷的特征): "
        f"{sample}{' ...' if len(hits) > 5 else ''}"
    )
    return [_fail("BODY-12", msg, sorted({h[0] for h in hits}), True)]


def _check_semen_level_sync_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_dirty = ctx.dirty_raw(cid)
    if not raw_dirty:
        return []
    raw_bs = raw_dirty.get("body_semen")
    raw_cs = raw_dirty.get("cloth_semen")
    raw_ls = raw_dirty.get("cloth_locker_semen")
    if not raw_bs and not raw_cs and not raw_ls:
        return []
    ct, bp, _ = _get_config_sets()
    level_fn = _get_semen_level_fn()
    if ct is None or bp is None or level_fn is None:
        return []
    failures: list[CheckFailure] = []
    for table_name, raw_sub, key_set, part_type in (
        ("body_semen", raw_bs, bp, 0),
        ("cloth_semen", raw_cs, ct, 1),
        ("cloth_locker_semen", raw_ls, ct, 1),
    ):
        if not raw_sub or not isinstance(raw_sub, Mapping):
            continue
        for k_str, entry in raw_sub.items():
            if not _is_int_str(k_str) or not _raw_semen_ok(entry):
                continue
            p = int(k_str)
            if p not in key_set or (entry[0] == 0 and entry[1] == 0):
                continue
            try:
                expect = level_fn(entry[0], p, part_type)
            except Exception:
                continue
            if entry[1] != expect:
                msg = (
                    f"角色id={cid}({ctx.char_name(cid)})的{table_name}[{p}]等级失步: "
                    f"量={entry[0]} 记录等级={entry[1]} 期望等级={expect}"
                )
                failures.append(_fail("BODY-13", msg, [cid]))
    return failures


@_reg("BODY-13", _DIRTY_DEPS, _check_semen_level_sync_char)
def check_semen_level_sync(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验三张污浊表的等级字段与按当前量重算结果一致。"""
    return run_per_char_check(ctx, _ALL, _check_semen_level_sync_char)


def _check_beast_part_semen_talent_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_body = ctx.dirty_raw(cid).get("body_semen")
    if not raw_body or not isinstance(raw_body, Mapping):
        return []
    failures: list[CheckFailure] = []
    for part_str, part, talent_id in (
        ("12", 12, 113),
        ("13", 13, 112),
        ("14", 14, 111),
    ):
        entry = raw_body.get(part_str)
        if (
            entry is not None
            and _raw_semen_ok(entry)
            and entry[0] > 0
            and not ctx.talent_int(cid, talent_id)
        ):
            msg = f"角色id={cid}({ctx.char_name(cid)})的body_semen[{part}]有量{entry[0]}但缺少素质{talent_id}"
            failures.append(_fail("BODY-15", msg, [cid]))
    return failures


_BODY_15_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({dirty_domain.KEY, abilities.TALENT}),
    reads_identity_fields=True,
)


@_reg("BODY-15", _BODY_15_DEPS, _check_beast_part_semen_talent_char)
def check_beast_part_semen_talent(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验尾巴/兽角/兽耳有当前精液量时持有对应兽部素质。"""
    return run_per_char_check(ctx, _ALL, _check_beast_part_semen_talent_char)


def _check_enema_state_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    raw_dirty = ctx.dirty_raw(cid)
    if not raw_dirty or (
        "a_clean" not in raw_dirty and "enema_capacity" not in raw_dirty
    ):
        return []
    a_clean = raw_dirty.get("a_clean", 0)
    capacity = raw_dirty.get("enema_capacity", 0)
    ok = (
        type(a_clean) is int
        and 0 <= a_clean <= 4
        and type(capacity) is int
        and 0 <= capacity <= 6
        and (capacity == 0 or a_clean in (1, 3))
    )
    if not ok:
        msg = f"角色id={cid}({ctx.char_name(cid)})的灌肠状态非法: a_clean={a_clean!r} enema_capacity={capacity!r}"
        return [_fail("BODY-16", msg, [cid])]
    return []


@_reg("BODY-16", _DIRTY_DEPS, _check_enema_state_char)
def check_enema_state(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验a_clean与enema_capacity范围及进行态配对。"""
    return run_per_char_check(ctx, _ALL, _check_enema_state_char)


def _check_semen_flow_shape_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if not ctx.dirty_raw(cid).get("semen_flow"):
        return []
    ct, bp, _ = _get_config_sets()
    if ct is None or bp is None:
        return []
    flow: object = ctx.dirty_view(cid).semen_flow
    if not isinstance(flow, list):
        msg = f"角色id={cid}({ctx.char_name(cid)})的semen_flow不是list: {type(flow).__name__}"
        return [_fail("BODY-17", msg, [cid])]
    failures: list[CheckFailure] = []
    for f in flow:
        ok = (
            isinstance(f, dict)
            and set(f) == {"source", "targets"}
            and isinstance(f.get("source"), dict)
            and set(f["source"]) == {"type", "id"}
            and (
                (f["source"]["type"] == 0 and f["source"]["id"] in bp)
                or (f["source"]["type"] == 1 and f["source"]["id"] in ct)
            )
            and isinstance(f.get("targets"), list)
            and all(
                isinstance(t, dict)
                and set(t) == {"type", "id", "remaining_volume"}
                and (
                    (t["type"] == 0 and t["id"] in bp)
                    or (t["type"] == 1 and t["id"] in ct)
                    or (t["type"] == 2 and t["id"] == 0)
                )
                and type(t["remaining_volume"]) is int
                and t["remaining_volume"] > 0
                for t in f["targets"]
            )
        )
        if not ok:
            msg = f"角色id={cid}({ctx.char_name(cid)})的semen_flow含非法条目: {f!r}"
            failures.append(_fail("BODY-17", msg, [cid]))
    return failures


@_reg("BODY-17", _DIRTY_DEPS, _check_semen_flow_shape_char)
def check_semen_flow_shape(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验semen_flow每项的source与targets结构合法。"""
    return run_per_char_check(ctx, _ALL, _check_semen_flow_shape_char)


def _check_player_no_semen_flow_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if not ctx.dirty_raw(cid).get("semen_flow"):
        return []
    flow: object = ctx.dirty_view(cid).semen_flow
    if isinstance(flow, list) and flow == []:
        return []
    return [
        _fail("BODY-18", f"玩家的semen_flow应为空列表，实际: {flow!r}", [cid])
    ]


_BODY_18_DEPS = reg.CheckDeps(
    scope=_PER, universe=_PLAYER, char_keys=frozenset({dirty_domain.KEY})
)


@_reg("BODY-18", _BODY_18_DEPS, _check_player_no_semen_flow_char)
def check_player_no_semen_flow(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验玩家(cid 0)的semen_flow恒为空列表。"""
    return run_per_char_check(ctx, _PLAYER, _check_player_no_semen_flow_char)


def _check_unconscious_semen_lists_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_dirty = ctx.dirty_raw(cid)
    if not raw_dirty or (
        "body_semen_in_unconscious" not in raw_dirty
        and "cloth_semen_in_unconscious" not in raw_dirty
    ):
        return []
    ct, bp, _ = _get_config_sets()
    if ct is None or bp is None:
        return []
    failures: list[CheckFailure] = []
    for attr_name, key_set in (
        ("body_semen_in_unconscious", bp),
        ("cloth_semen_in_unconscious", ct),
    ):
        if attr_name not in raw_dirty:
            continue
        lst = raw_dirty[attr_name]
        if not isinstance(lst, (list, tuple)) or any(
            type(x) is not int for x in lst
        ):
            msg = f"角色id={cid}({ctx.char_name(cid)})的{attr_name}类型异常: {lst!r}"
            failures.append(_fail("BODY-19", msg, [cid]))
            continue
        seen = set(lst)
        if not seen <= key_set or len(seen) != len(lst):
            msg = f"角色id={cid}({ctx.char_name(cid)})的{attr_name}含越界或重复元素: {list(lst)}"
            failures.append(_fail("BODY-19", msg, [cid]))
    return failures


@_reg("BODY-19", _DIRTY_DEPS, _check_unconscious_semen_lists_char)
def check_unconscious_semen_lists(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验无意识精液记录列表元素为有效部位号int且无重复。"""
    return run_per_char_check(ctx, _ALL, _check_unconscious_semen_lists_char)


def _check_penis_dirty_dict_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    raw_dirty = ctx.dirty_raw(cid)
    if "penis_dirty_dict" not in raw_dirty:
        return []
    d: object = raw_dirty["penis_dirty_dict"]
    ok = (
        isinstance(d, Mapping)
        and set(d) <= {"semen", "blood"}
        and all(type(v) is bool for v in d.values())
    )
    if not ok:
        msg = f"角色id={cid}({ctx.char_name(cid)})的penis_dirty_dict形状异常: {d!r}"
        return [_fail("BODY-20", msg, [cid])]
    return []


@_reg("BODY-20", _DIRTY_DEPS, _check_penis_dirty_dict_char)
def check_penis_dirty_dict(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验penis_dirty_dict的键仅为semen/blood且值严格为bool。"""
    return run_per_char_check(ctx, _ALL, _check_penis_dirty_dict_char)


def _check_reproduction_period_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    gc = _get_game_config()
    period_config = (
        getattr(gc, "config_reproduction_period", None)
        if gc is not None
        else None
    )
    if not period_config:
        return []
    period = ctx.pregnancy_raw(cid).get("reproduction_period", 0)
    if type(period) is not int or period not in period_config:
        msg = (
            f"角色id={cid}({ctx.char_name(cid)})的reproduction_period非法: "
            f"{period!r} (配置键{sorted(period_config)})"
        )
        return [_fail("BODY-21", msg, [cid])]
    return []


_BODY_21_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({pregnancy.KEY}),
    reads_identity_fields=True,
)


@_reg("BODY-21", _BODY_21_DEPS, _check_reproduction_period_char)
def check_reproduction_period(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验reproduction_period为配置表内的合法整数键。"""
    return run_per_char_check(ctx, _ALL, _check_reproduction_period_char)


def _check_pregnancy_stage_exclusive_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    stages = [i for i in (20, 21, 22) if ctx.talent_int(cid, i)]
    if len(stages) > 1:
        msg = f"角色id={cid}({ctx.char_name(cid)})同时持有妊娠阶段素质{stages}"
        return [_fail("BODY-22", msg, [cid])]
    return []


@_reg("BODY-22", _TALENT_DEPS, _check_pregnancy_stage_exclusive_char)
def check_pregnancy_stage_exclusive(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验素质20受精/21妊娠/22临盆至多持有一个。"""
    return run_per_char_check(ctx, _ALL, _check_pregnancy_stage_exclusive_char)


_BODY_23_DEPS = reg.CheckDeps(
    scope=_CROSS,
    universe=_ALL,
    char_keys=frozenset({abilities.TALENT, relations.child_id_list.key}),
    global_keys=frozenset({identity.KEY}),
    reads_clock=True,
)


@reg.register_check("BODY-23", _NAMES["BODY-23"], deps=_BODY_23_DEPS)
def check_postpartum_child(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验素质23产后与24育儿互斥且child_id_list末位id存在于身份表。"""
    resolved = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for cid in resolved.all_cids:
        t23 = resolved.talent_int(cid, 23)
        t24 = resolved.talent_int(cid, 24)
        if t23 and t24:
            msg = (
                f"角色id={cid}({resolved.char_name(cid)})同时持有产后23与育儿24"
            )
            failures.append(_fail("BODY-23", msg, [cid]))
        if t23 or t24:
            child_list = resolved.child_ids(cid)
            if not (
                isinstance(child_list, (list, tuple))
                and len(child_list) > 0
                and resolved.exists(child_list[-1])
            ):
                msg = f"角色id={cid}({resolved.char_name(cid)})处于产后/育儿阶段但child_id_list无效: {child_list!r} (崩溃级)"
                failures.append(_fail("BODY-23", msg, [cid]))
    return failures


def _check_fertilization_time_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if not (
        ctx.talent_int(cid, 20)
        or ctx.talent_int(cid, 21)
        or ctx.talent_int(cid, 22)
    ):
        return []
    raw_preg = ctx.pregnancy_raw(cid)
    ft = (
        ctx.pregnancy_view(cid).fertilization_time
        if "fertilization_time" in raw_preg
        else pregnancy.UNSET_TIME
    )
    now_time = ctx.now
    if not (
        isinstance(ft, datetime.datetime) and ft.year > 1 and ft <= now_time
    ):
        msg = f"角色id={cid}({ctx.char_name(cid)})处于妊娠阶段但fertilization_time无效: {ft!r} (game_time={now_time})"
        return [_fail("BODY-24", msg, [cid])]
    return []


_BODY_24_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({abilities.TALENT, pregnancy.KEY}),
    reads_clock=True,
    reads_identity_fields=True,
)


@_reg("BODY-24", _BODY_24_DEPS, _check_fertilization_time_char)
def check_fertilization_time(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验处于妊娠三阶段的角色持有有效且不晚于当前时间的受精时间。"""
    return run_per_char_check(ctx, _ALL, _check_fertilization_time_char)


def _check_pregnancy_belly_talent_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    belly = bool(ctx.talent_int(cid, 26))
    pregnant = bool(ctx.talent_int(cid, 21) or ctx.talent_int(cid, 22))
    if belly != pregnant:
        msg = f"角色id={cid}({ctx.char_name(cid)})孕肚素质失步: talent26={belly} 妊娠/临盆={pregnant}"
        return [_fail("BODY-25", msg, [cid], True)]
    return []


_BODY_25_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({abilities.TALENT}),
    global_keys=frozenset({modes.DEBUG}),
    reads_identity_fields=True,
)


@_reg("BODY-25", _BODY_25_DEPS, _check_pregnancy_belly_talent_char)
def check_pregnancy_belly_talent(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验素质26孕肚与21妊娠/22临盆绑定（debug模式跳过，warning）。"""
    return run_per_char_check(ctx, _ALL, _check_pregnancy_belly_talent_char)


def _check_milk_bounds_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    milk = ctx.needs_raw(cid).get("milk")
    mmax = ctx.pregnancy_raw(cid).get("milk_max", 200)
    if not (
        _num(milk)
        and _finite_num(mmax)
        and 0 < mmax
        and 0 <= milk <= mmax * num.SCALE
    ):
        msg = f"角色id={cid}({ctx.char_name(cid)})乳汁量非法: milk={milk!r} milk_max={mmax!r}"
        return [_fail("BODY-26", msg, [cid])]
    return []


_BODY_26_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({needs.KEYS["milk"], pregnancy.KEY}),
    reads_identity_fields=True,
)


@_reg("BODY-26", _BODY_26_DEPS, _check_milk_bounds_char)
def check_milk_bounds(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验body.needs的milk与乳汁上限有界且上限为正。"""
    return run_per_char_check(ctx, _ALL, _check_milk_bounds_char)


def _check_lactation_flag_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if not ctx.pregnancy_raw(cid).get("lactation_flag"):
        return []
    if ctx.talent_int(cid, 27) != 1:
        msg = f"角色id={cid}({ctx.char_name(cid)})的lactation_flag残留但素质27已失去"
        return [_fail("BODY-27", msg, [cid], True)]
    return []


_BODY_27_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({pregnancy.KEY, abilities.TALENT}),
    reads_identity_fields=True,
)


@_reg("BODY-27", _BODY_27_DEPS, _check_lactation_flag_char)
def check_lactation_flag(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """校验lactation_flag为真时素质27必为1（warning）。"""
    return run_per_char_check(ctx, _ALL, _check_lactation_flag_char)


def _check_cup_talent_unique_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if cid == 0:
        return []
    rec = ctx.char_record(cid)
    if rec is not None and rec.get("race", 0) == 2:
        return []
    hit = [i for i in range(121, 126) if ctx.talent_int(cid, i)]
    if len(hit) != 1:
        msg = f"角色id={cid}({ctx.char_name(cid)})罩杯素质数异常: 命中{hit} (崩溃级)"
        return [_fail("BODY-28", msg, [cid])]
    return []


_BODY_28_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({abilities.TALENT}),
    reads_identity_fields=True,
)


@_reg("BODY-28", _BODY_28_DEPS, _check_cup_talent_unique_char)
def check_cup_talent_unique(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非玩家、非机械体角色的罩杯素质121~125恰好持有一个。"""
    return run_per_char_check(ctx, _ALL, _check_cup_talent_unique_char)


def _check_body_part_talent_groups_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    failures: list[CheckFailure] = []
    for group in ((126, 127, 128), (129, 130), (131, 132)):
        hit = [i for i in group if ctx.talent_int(cid, i)]
        if len(hit) > 1:
            msg = f"角色id={cid}({ctx.char_name(cid)})互斥素质组{group}同时命中{hit}"
            failures.append(_fail("BODY-29", msg, [cid]))
    return failures


@_reg("BODY-29", _TALENT_DEPS, _check_body_part_talent_groups_char)
def check_body_part_talent_groups(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验臀/腿/足三组互斥档位各至多持有一个。"""
    return run_per_char_check(ctx, _ALL, _check_body_part_talent_groups_char)


def _check_age_stage_talent_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if cid == 0 or ctx.father_id(cid) != 0:
        return []
    hit = [i for i in range(101, 108) if ctx.talent_int(cid, i)]
    if len(hit) != 1:
        msg = f"角色id={cid}({ctx.char_name(cid)})年龄阶段素质数异常: 命中{hit}"
        return [_fail("BODY-30", msg, [cid])]
    return []


_BODY_30_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({relations.father_id.key, abilities.TALENT}),
    reads_identity_fields=True,
)


@_reg("BODY-30", _BODY_30_DEPS, _check_age_stage_talent_char)
def check_age_stage_talent(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验动态女儿的年龄阶段素质101~107恰好持有一个。"""
    return run_per_char_check(ctx, _ALL, _check_age_stage_talent_char)


def _check_talent_dict_shape_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    keys_pair = _get_talent_keys()
    if keys_pair is None:
        return []
    str_keys, int_keys = keys_pair
    raw_talent = ctx.talent_raw(cid)
    matched = 0
    bad: list[tuple[object, object]] = []
    for k, v in raw_talent.items():
        if k in str_keys:
            matched += 1
            if type(v) is not int or (v != 0 and v != 1):
                bad.append((k, v))
        elif not _is_int_str(k) or type(v) is not int or (v != 0 and v != 1):
            bad.append((k, v))
    if matched == len(str_keys) and not bad:
        return []
    missing = (
        sorted(k for k in int_keys if str(k) not in raw_talent)
        if matched < len(str_keys)
        else []
    )
    msg = f"角色id={cid}({ctx.char_name(cid)})素质表异常: 缺失键{missing} 非法键值{bad[:10]}"
    return [_fail("BODY-31", msg, [cid])]


@_reg("BODY-31", _TALENT_DEPS, _check_talent_dict_shape_char)
def check_talent_dict_shape(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """单趟校验素质字典覆盖config_talent全部键且键值合法（0/1整数）。"""
    return run_per_char_check(ctx, _ALL, _check_talent_dict_shape_char)


_BODY_32_DEPS = reg.CheckDeps(
    scope=_CROSS,
    universe=_ALL,
    char_keys=frozenset({dirty_domain.KEY, wardrobe.KEY}),
)


@reg.register_check("BODY-32", _NAMES["BODY-32"], deps=_BODY_32_DEPS)
def check_semen_flow_source_container(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验semen_flow服装源槽位当前仍有衣服（聚合至多一条 warning）。"""
    resolved = resolve_ctx(ctx)
    hits: list[tuple[int, int]] = []
    for cid in resolved.all_cids:
        if not resolved.dirty_raw(cid).get("semen_flow"):
            continue
        flow = getattr(resolved.dirty_view(cid), "semen_flow", None)
        wear = getattr(resolved.cloth_view(cid), "cloth_wear", None)
        if not isinstance(flow, list) or not isinstance(wear, Mapping):
            continue
        for f in flow:
            if not isinstance(f, dict) or not isinstance(f.get("source"), dict):
                continue
            src = f["source"]
            if src.get("type") == 1:
                src_id = src.get("id")
                if type(src_id) is int:
                    slot = wear.get(src_id)
                    if isinstance(slot, (list, tuple)) and len(slot) == 0:
                        hits.append((cid, src_id))
    if not hits:
        return []
    sample = "; ".join(f"cid={h[0]} 源槽位{h[1]}" for h in hits[:5])
    msg = (
        f"共{len(hits)}条流通的服装源槽位已无衣服(扣量将落空、凭空复制): "
        f"{sample}{' ...' if len(hits) > 5 else ''}"
    )
    return [_fail("BODY-32", msg, sorted({h[0] for h in hits}), True)]


def _check_mechanical_pregnancy_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    if ctx.debug_mode:
        return []
    rec = ctx.char_record(cid)
    if rec is None or rec.get("race", 0) != 2 or ctx.talent_int(cid, 171):
        return []
    hit = [i for i in (20, 21, 22, 26) if ctx.talent_int(cid, i)]
    if hit:
        msg = f"机械体角色id={cid}({ctx.char_name(cid)})无素质171却处于妊娠相关阶段{hit}"
        return [_fail("BODY-33", msg, [cid], True)]
    return []


_BODY_33_DEPS = reg.CheckDeps(
    scope=_PER,
    universe=_ALL,
    char_keys=frozenset({abilities.TALENT}),
    global_keys=frozenset({modes.DEBUG}),
    reads_identity_fields=True,
)


@_reg("BODY-33", _BODY_33_DEPS, _check_mechanical_pregnancy_char)
def check_mechanical_pregnancy(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验机械体处于妊娠相关阶段时持有素质171生育模组（debug模式跳过，warning）。"""
    return run_per_char_check(ctx, _ALL, _check_mechanical_pregnancy_char)


_BODY_34_DEPS = reg.CheckDeps(
    scope=_CROSS,
    universe=_ALL,
    char_keys=frozenset(
        {abilities.TALENT, relations.child_id_list.key, pregnancy.KEY}
    ),
    global_keys=frozenset({identity.KEY}),
    reads_clock=True,
)


@reg.register_check("BODY-34", _NAMES["BODY-34"], deps=_BODY_34_DEPS)
def check_child_born_time(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验产后/育儿角色末位孩子的born_time有效且不晚于当前时间（warning）。"""
    resolved = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for cid in resolved.all_cids:
        if not (resolved.talent_int(cid, 23) or resolved.talent_int(cid, 24)):
            continue
        child_list = resolved.child_ids(cid)
        if not (
            isinstance(child_list, (list, tuple))
            and len(child_list) > 0
            and resolved.exists(child_list[-1])
        ):
            continue
        child_id = child_list[-1]
        raw_preg = resolved.pregnancy_raw(child_id)
        born_time = (
            resolved.pregnancy_view(child_id).born_time
            if "born_time" in raw_preg
            else pregnancy.UNSET_TIME
        )
        now_time = resolved.now
        if not (
            isinstance(born_time, datetime.datetime)
            and born_time.year > 1
            and born_time <= now_time
        ):
            msg = (
                f"角色id={cid}({resolved.char_name(cid)})的末位孩子id={child_id}"
                f"({resolved.char_name(child_id)})的born_time无效: {born_time!r} (game_time={now_time})"
            )
            failures.append(_fail("BODY-34", msg, [cid, child_id], True))
    return failures


def _check_clothing_tem_list_char(
    ctx: CheckContext, cid: int
) -> list[CheckFailure]:
    _, _, tem = _get_config_sets()
    if tem is None:
        return []
    raw_cloth = ctx.cloth_raw(cid)
    lst: object = (
        raw_cloth.get("clothing_tem")
        if isinstance(raw_cloth, Mapping)
        else None
    )
    if lst is None:
        return []
    if not isinstance(lst, (list, tuple)) or any(
        type(x) is not int or x not in tem for x in lst
    ):
        bad = (
            lst
            if not isinstance(lst, (list, tuple))
            else [x for x in lst if type(x) is not int or x not in tem]
        )
        rec = ctx.char_record(cid)
        adv = rec.get("adv", "?") if rec is not None else "?"
        msg = f"角色id={cid}({ctx.char_name(cid)}, adv={adv})的clothing_tem含无效项: {bad!r}"
        return [_fail("BODY-35", msg, [cid], True)]
    return []


@_reg("BODY-35", _WARDROBE_ID_DEPS, _check_clothing_tem_list_char)
def check_clothing_tem_list(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验clothing_tem为有效服装模板id组成的序列（warning）。"""
    return run_per_char_check(ctx, _ALL, _check_clothing_tem_list_char)
