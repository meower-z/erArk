"""
save_load 定点数存档升级（v35 -> v36）
======================================
将角色数据与 roster.offstage 中五个连续数值域的 JSON 原始值按 10_000 倍
四舍六入五留双转为整型定点数，保持上限、整数字段与其他域不变。
"""

import math
from fractions import Fraction
from typing import Any

from Script.Modules.domains import _store, needs
from Script.Modules.save_load import kernel_values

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
_INT_NEEDS_MAX_KEYS = ("hit_max", "mana_max")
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


def _to_scaled_int_json(raw: Any, scale: int) -> Any:
    raw_type = type(raw)
    if raw_type is bool:
        return raw
    if raw_type is int:
        return raw if scale == 1 else raw * scale
    if raw_type is float:
        if not math.isfinite(raw):
            return raw
        n, d = raw.as_integer_ratio()
        return _div_round_half_even(n * scale, d)
    if isinstance(raw, dict) and kernel_values.is_frac_object(raw):
        try:
            frac = Fraction(raw[kernel_values.FRAC])
        except (ValueError, ZeroDivisionError):
            return raw
        return _div_round_half_even(frac.numerator * scale, frac.denominator)
    return raw


def _to_fp_json(raw: Any) -> Any:
    return _to_scaled_int_json(raw, _FP_SCALE)


def _to_int_json(raw: Any) -> Any:
    return _to_scaled_int_json(raw, 1)


def _migrate_character_fixed_point(cdata: dict[str, Any]) -> None:
    raw_needs = cdata.get(needs.LEGACY_KEY)
    if isinstance(raw_needs, dict):
        for key in _FP_NEEDS_KEYS:
            if key in raw_needs:
                raw_needs[key] = _to_fp_json(raw_needs[key])
        for key in _INT_NEEDS_MAX_KEYS:
            if key in raw_needs:
                raw_needs[key] = _to_int_json(raw_needs[key])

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
        offstage = state.get(_store.OFFSTAGE)
        if isinstance(offstage, dict):
            for entry in offstage.values():
                if isinstance(entry, dict):
                    _migrate_character_fixed_point(entry)
    return data


__all__ = ["migrate_v35_fixed_point"]
