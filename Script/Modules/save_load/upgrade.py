"""
save_load 的存档升级
====================
CURRENT 是 save.json 的写出版本，STEPS[n] 将版本 n 的 JSON 升到 n + 1（版本 0 无标记，不跑 STEPS）。
非恒等步骤：STEPS[2]（fill_v2_needs）、STEPS[28]（drop_v28_medical_staffing）、
STEPS[29]（drop_v29_rosters）、STEPS[30]（migrate_v30_roster_active）、
STEPS[31]（migrate_v31_action_status）、STEPS[32]（drop_v32_plan_queue）、
STEPS[33]（migrate_v33_explicit_lists）、
STEPS[34]（migrate_v34_medical_pricing_and_dispenser）；其余步骤为 _identity（只升版本号）。
旧存档文件 "1" 的处理在 adopt_legacy，本模块经 __all__ 导出其公开名，不在 LOAD_ORDER 里。
"""

import math
from collections.abc import Callable
from fractions import Fraction
from typing import Any

from Script.Modules.domains import needs, production
from plugins import working_buffer as working
from Script.Modules.save_load import index, kernel_values
from Script.Modules.save_load.adopt_legacy import (
    ISLAND_UI_FIELDS,
    PICKLED_EXACT,
    PICKLED_FACILITY,
    PICKLED_MILK_MAX,
    PICKLED_NEEDS,
    REPLACED_COPIES,
    STALE,
    UI_FIELDS,
    V0_MILK,
    V0_NEEDS,
    V0_STRATEGY,
    V1_POWER,
    V4_ECONOMY,
    V5_WORK,
    adopt_economy,
    adopt_facility,
    adopt_pickled,
    adopt_power,
    adopt_v0,
    adopt_work,
    copy_pickled,
    copy_v0_needs,
    drop_ui_fields,
    fill_v0_defaults,
)
from Script.Modules.save_load.migrate_medical import (
    migrate_v34_medical_pricing_and_dispenser,
)

__all__ = [
    "CURRENT",
    "ISLAND_UI_FIELDS",
    "PICKLED_EXACT",
    "PICKLED_FACILITY",
    "PICKLED_MILK_MAX",
    "PICKLED_NEEDS",
    "REPLACED_COPIES",
    "STALE",
    "STEPS",
    "UI_FIELDS",
    "V0_MILK",
    "V0_NEEDS",
    "V0_STRATEGY",
    "V1_POWER",
    "V4_ECONOMY",
    "V5_WORK",
    "adopt_economy",
    "adopt_facility",
    "adopt_pickled",
    "adopt_power",
    "adopt_v0",
    "adopt_work",
    "copy_pickled",
    "copy_v0_needs",
    "drop_ui_fields",
    "drop_v28_medical_staffing",
    "drop_v29_rosters",
    "drop_v32_plan_queue",
    "fill_v0_defaults",
    "fill_v2_needs",
    "migrate_v30_roster_active",
    "migrate_v31_action_status",
    "migrate_v33_explicit_lists",
    "migrate_v34_medical_pricing_and_dispenser",
    "migrate_v35_fixed_point",
]

CURRENT = 35
""" 本游戏写出的 save.json 的版本号 """


def _identity(data: dict[str, Any]) -> dict[str, Any]:
    """
    原样交回存档的 JSON 对象。STEPS 在 JSON 结构不变的步骤上用它。
    这些步骤仍各升一个版本，好让 CURRENT 较低的旧版本游戏拒读较新的存档
    Keyword arguments:
    data -- 版本 n 的 JSON 对象
    Return arguments:
    dict -- 同一个对象
    """
    return data


def fill_v2_needs(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 2 升 3：旧存档文件 "2" 里每一份 body.needs（各角色数据里的与 roster.offstage 里的）补上 PICKLED_NEEDS
    的十项，取未缩放默认值 0，已有的项不变。十项的值在旧存档文件 "1" 的角色对象上，
    读档时由 adopt_pickled 写进 body.needs
    Keyword arguments:
    data -- 版本 2 的 JSON 对象，原地修改
    Return arguments:
    dict -- 版本 3 的 JSON 对象
    """
    added = {stat: 0 for stat in PICKLED_NEEDS.values()}
    tables = [c["data"] for c in data["characters"].values()]
    tables.extend(data["data"].get(working.OFFSTAGE, {}).values())
    for table in tables:
        if needs.KEY in table:
            table[needs.KEY] = {**added, **table[needs.KEY]}
    return data


V28_MEDICAL = "base.medical"
""" 版本 28 的存档里存放医疗部数据的全局键 """
V28_MEDICAL_STAFFING = (
    "bed_limit",
    "clinic_doctor_ids",
    "clinic_doctor_power",
    "hospital_doctor_ids",
    "hospital_doctor_power",
)
""" 版本 28 的存档里 base.medical 中在升至版本 29 时删去的五个医疗配员与床位键 """


def drop_v28_medical_staffing(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 28 升 29：当存档的 data 字段与其中的 base.medical 均为字典时，删去
    V28_MEDICAL_STAFFING 中的五个键并保留其余字段。若 data 或 base.medical
    不是字典，原样返回存档
    Keyword arguments:
    data -- 版本 28 的 JSON 对象，删键时原地修改
    Return arguments:
    dict -- 版本 29 的 JSON 对象
    """
    state = data.get("data")
    stored = state.get(V28_MEDICAL) if isinstance(state, dict) else None
    if isinstance(stored, dict):
        for name in V28_MEDICAL_STAFFING:
            stored.pop(name, None)
    return data


V29_ROSTERS = "base.work"
""" 版本 29 的存档里在升至版本 30 时删去的岗位名册全局键 """


def drop_v29_rosters(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 29 升 30：当存档的 data 字段为字典时，删去 V29_ROSTERS（base.work）键，
    并在 base.production 为字典时从其每个字典子项里删去 workers 键。
    若 data 不是字典，原样返回存档
    Keyword arguments:
    data -- 版本 29 的 JSON 对象，删键时原地修改
    Return arguments:
    dict -- 版本 30 的 JSON 对象
    """
    state = data.get("data")
    if not isinstance(state, dict):
        return data
    state.pop(V29_ROSTERS, None)
    stored = state.get(production.KEY)
    if isinstance(stored, dict):
        for part in stored.values():
            if isinstance(part, dict):
                part.pop("workers", None)
    return data


V30_ROSTER_ACTIVE = "roster.active"
""" 版本 30 的存档里在升至版本 31 时迁入 characters 并删去的在编名册全局键 """


def migrate_v30_roster_active(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 30 升 31：当存档的 data 字段为字典时，删去 V30_ROSTER_ACTIVE（roster.active）键。
    若该键为列表且 characters 为字典，则将不在 characters 中的正整数在编干员补入 characters
    （取回停放数据），并将不在名单内的正整数干员移回 roster.offstage（去掉 open 后与已有停放
    记录按不冲突键合并，存在重复键或停放结构损坏时抛 SaveRefused），保留 0 号玩家不变。
    Keyword arguments:
    data -- 版本 30 的 JSON 对象，原地修改
    Return arguments:
    dict -- 版本 31 的 JSON 对象
    """
    state = data.get("data")
    if not isinstance(state, dict):
        return data
    raw_active = state.pop(V30_ROSTER_ACTIVE, None)
    chars = data.get("characters")
    if not isinstance(raw_active, list) or not isinstance(chars, dict):
        return data
    active_ids = sorted(
        {cid for cid in raw_active if type(cid) is int and cid > 0}
    )
    active_keys = {str(cid) for cid in active_ids}
    clock = data.get("clock", 0)
    offstage = state.get(working.OFFSTAGE)
    for cid in active_ids:
        who = str(cid)
        if who in chars:
            continue
        parked = offstage.pop(who, None) if isinstance(offstage, dict) else None
        chars[who] = {
            "action": {
                "action_id": "kernel.Idle",
                "action_data": None,
                "start": clock if type(clock) is int else 0,
                "duration": 0,
            },
            "data": parked if isinstance(parked, dict) else {},
        }
    stale = [
        who
        for who in list(chars)
        if who != "0"
        and who.isascii()
        and who.isdigit()
        and who not in active_keys
    ]
    for who in stale:
        entry = chars.pop(who)
        raw_data = entry.get("data") if isinstance(entry, dict) else None
        if isinstance(raw_data, dict):
            kept = {k: v for k, v in raw_data.items() if k != "open"}
            if kept:
                if offstage is None:
                    offstage = {}
                    state[working.OFFSTAGE] = offstage
                elif not isinstance(offstage, dict):
                    raise index.SaveRefused(
                        f"存档的 {working.OFFSTAGE} 数据损坏"
                    )
                existing = offstage.get(who)
                if existing is None:
                    offstage[who] = kept
                elif isinstance(existing, dict):
                    conflicts = existing.keys() & kept.keys()
                    if conflicts:
                        joined = ", ".join(sorted(conflicts))
                        raise index.SaveRefused(
                            f"角色 {who} 的数据在 characters 与"
                            f" {working.OFFSTAGE} 中存在重复键：{joined}"
                        )
                    offstage[who] = {**existing, **kept}
                else:
                    raise index.SaveRefused(
                        f"角色 {who} 的 {working.OFFSTAGE} 数据损坏"
                    )
    return data


def migrate_v31_action_status(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 31 升 32：为 characters 中每个角色的 action 补齐 status、interrupted_at 与 end_settled。
    action_id 为 "kernel.Idle" 且 duration == 0 时记为已完成并已收尾，其余记为进行中；
    已有字段保持不变，结构非字典时原样交由解码阶段校验拒绝。
    Keyword arguments:
    data -- 版本 31 的 JSON 对象，原地修改
    Return arguments:
    dict -- 版本 32 的 JSON 对象
    """
    chars = data.get("characters")
    if not isinstance(chars, dict):
        return data
    for entry in chars.values():
        if not isinstance(entry, dict):
            continue
        act = entry.get("action")
        if not isinstance(act, dict):
            continue
        closed_idle = (
            act.get("action_id") == "kernel.Idle"
            and type(act.get("duration")) is int
            and act.get("duration") == 0
        )
        if closed_idle:
            act.setdefault("status", "finished")
            act.setdefault("interrupted_at", None)
            act.setdefault("end_settled", True)
        else:
            act.setdefault("status", "in_progress")
            act.setdefault("interrupted_at", None)
            act.setdefault("end_settled", False)
    return data


V32_PLAN_QUEUE = "plan.queue"
""" 版本 32 及以前存档里在升至版本 33 时删去的计划队列全局键 """


def drop_v32_plan_queue(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 32 升 33：当存档的 data 字段为字典时，删去 V32_PLAN_QUEUE（plan.queue）键。
    若 data 不是字典，原样返回存档
    Keyword arguments:
    data -- 版本 32 的 JSON 对象，删键时原地修改
    Return arguments:
    dict -- 版本 33 的 JSON 对象
    """
    state = data.get("data")
    if isinstance(state, dict):
        state.pop(V32_PLAN_QUEUE, None)
    return data


def migrate_v33_explicit_lists(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 33 升 34：在解码前把原 JSON 对象的插入顺序显式转为列表条目，并剥离过时的 map_paths：
    - data["base.commission"]["ongoing"] 由 {cid: 委托} 转为 [[cid, 委托], ...]
    - 角色数据与 roster.offstage 里的 inventory.food_bag 由 {uid: 记录} 转为 [[uid, 记录], ...]
    Keyword arguments:
    data -- 版本 33 的 JSON 对象，原地修改
    Return arguments:
    dict -- 版本 34 的 JSON 对象
    """
    data.pop("map_paths", None)
    state = data.get("data")
    if isinstance(state, dict):
        comm = state.get("base.commission")
        if isinstance(comm, dict) and isinstance(comm.get("ongoing"), dict):
            comm["ongoing"] = [[k, v] for k, v in comm["ongoing"].items()]
        offstage = state.get(working.OFFSTAGE)
        if isinstance(offstage, dict):
            for entry in offstage.values():
                if isinstance(entry, dict) and isinstance(
                    entry.get("inventory.food_bag"), dict
                ):
                    entry["inventory.food_bag"] = [
                        [k, v] for k, v in entry["inventory.food_bag"].items()
                    ]
    chars = data.get("characters")
    if isinstance(chars, dict):
        for entry in chars.values():
            if not isinstance(entry, dict):
                continue
            cdata = entry.get("data")
            if isinstance(cdata, dict) and isinstance(
                cdata.get("inventory.food_bag"), dict
            ):
                cdata["inventory.food_bag"] = [
                    [k, v] for k, v in cdata["inventory.food_bag"].items()
                ]
    return data


_FP_SCALE = 10_000
_FP_NEEDS_KEYS = (
    "tired",
    "hunger",
    "urine",
    "milk",
    "hit",
    "mana",
    "sanity",
    "sleep",
    "drunk",
)
_FP_H_METERS_KEYS = ("eja", "semen")


def _div_round_half_even(a: int, b: int) -> int:
    if b < 0:
        a = -a
        b = -b
    q, r = divmod(a, b)
    twice = r * 2
    if twice > b or (twice == b and q & 1):
        return q + 1
    return q


def _to_fp_json(raw: Any) -> Any:
    raw_type = type(raw)
    if raw_type is bool:
        return raw
    if raw_type is int:
        return raw * _FP_SCALE
    if raw_type is float:
        if not math.isfinite(raw):
            return raw
        n, d = raw.as_integer_ratio()
        return _div_round_half_even(n * _FP_SCALE, d)
    if isinstance(raw, dict) and kernel_values.is_frac_object(raw):
        try:
            frac = Fraction(raw[kernel_values.FRAC])
        except (ValueError, ZeroDivisionError):
            return raw
        return _div_round_half_even(
            frac.numerator * _FP_SCALE, frac.denominator
        )
    return raw


def _migrate_character_fixed_point(cdata: dict[str, Any]) -> None:
    raw_needs = cdata.get(needs.KEY)
    if isinstance(raw_needs, dict):
        for key in _FP_NEEDS_KEYS:
            if key in raw_needs:
                raw_needs[key] = _to_fp_json(raw_needs[key])

    raw_meters = cdata.get("h.meters")
    if isinstance(raw_meters, dict):
        for key in _FP_H_METERS_KEYS:
            if key in raw_meters:
                raw_meters[key] = _to_fp_json(raw_meters[key])

    raw_status = cdata.get("body.status")
    if isinstance(raw_status, dict):
        for key, val in raw_status.items():
            raw_status[key] = _to_fp_json(val)

    raw_ability = cdata.get("player.ability")
    if (
        isinstance(raw_ability, dict)
        and "today_sanity_point_cost" in raw_ability
    ):
        raw_ability["today_sanity_point_cost"] = _to_fp_json(
            raw_ability["today_sanity_point_cost"]
        )

    raw_dirty = cdata.get("body.dirty")
    if isinstance(raw_dirty, dict):
        if "absorbed_total_semen" in raw_dirty:
            raw_dirty["absorbed_total_semen"] = _to_fp_json(
                raw_dirty["absorbed_total_semen"]
            )
        body_semen = raw_dirty.get("body_semen")
        if isinstance(body_semen, dict):
            for entry in body_semen.values():
                if isinstance(entry, list) and len(entry) >= 3:
                    entry[0] = _to_fp_json(entry[0])
        semen_flow = raw_dirty.get("semen_flow")
        if isinstance(semen_flow, list):
            for flow in semen_flow:
                if not isinstance(flow, dict):
                    continue
                targets = flow.get("targets")
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if (
                        isinstance(target, dict)
                        and "remaining_volume" in target
                    ):
                        target["remaining_volume"] = _to_fp_json(
                            target["remaining_volume"]
                        )


def migrate_v35_fixed_point(data: dict[str, Any]) -> dict[str, Any]:
    """
    版本 35 升 36：将角色数据与 roster.offstage 中五个连续数值域的 JSON 原始值
    按 10_000 倍四舍六入五留双转为整型定点数，保持上限、整数字段与其他域不变。
    Keyword arguments:
    data -- 版本 35 的 JSON 对象，原地修改
    Return arguments:
    dict -- 版本 36 的 JSON 对象
    """
    chars = data.get("characters")
    if isinstance(chars, dict):
        for entry in chars.values():
            if not isinstance(entry, dict):
                continue
            cdata = entry.get("data")
            if isinstance(cdata, dict):
                _migrate_character_fixed_point(cdata)
    state = data.get("data")
    if isinstance(state, dict):
        offstage = state.get(working.OFFSTAGE)
        if isinstance(offstage, dict):
            for entry in offstage.values():
                if isinstance(entry, dict):
                    _migrate_character_fixed_point(entry)
    return data


STEPS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _identity,
    2: fill_v2_needs,
    3: _identity,
    4: _identity,
    5: _identity,
    6: _identity,
    7: _identity,
    8: _identity,
    9: _identity,
    10: _identity,
    11: _identity,
    12: _identity,
    13: _identity,
    14: _identity,
    15: _identity,
    16: _identity,
    17: _identity,
    18: _identity,
    19: _identity,
    20: _identity,
    21: _identity,
    22: _identity,
    23: _identity,
    24: _identity,
    25: _identity,
    26: _identity,
    27: _identity,
    28: drop_v28_medical_staffing,
    29: drop_v29_rosters,
    30: migrate_v30_roster_active,
    31: migrate_v31_action_status,
    32: drop_v32_plan_queue,
    33: migrate_v33_explicit_lists,
    34: migrate_v34_medical_pricing_and_dispenser,
}
""" 版本 n 到 n + 1 的升级步骤。版本 0 升 1 不是 JSON 步骤，见模块说明 """
