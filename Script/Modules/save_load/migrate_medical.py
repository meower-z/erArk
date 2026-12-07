"""
save_load 医疗部存档升级（v34 -> v35）
======================================
将 base.medical 中的浮点收费系数与旧药品累加器迁移为整数百分点与调剂柜毫单位余量，
并将 base.medical_clinic / base.medical_ward 中的病人字段迁移为锁定合同价与连续缺药天数。
本模块为纯 JSON 变换，重复执行幂等。
"""

from typing import Any

PRICE_RATIO_HARD_MIN_PERCENT: int = 20
"""收费系数全局硬下限（百分点，20 代表 0.20 倍）。"""
PRICE_RATIO_HARD_MAX_PERCENT: int = 300
"""收费系数全局硬上限（百分点，300 代表 3.00 倍）。"""
DEFAULT_PRICE_RATIO_PERCENT: int = 100
"""默认收费系数（百分点，100 代表 1.00 倍）。"""

_MAX_OPENED_MILLI = 999
_MEDICAL_KEY = "base.medical"
_PATIENT_TABLES = ("base.medical_clinic", "base.medical_ward")


def _clamp_percent(value: int) -> int:
    return max(
        PRICE_RATIO_HARD_MIN_PERCENT,
        min(PRICE_RATIO_HARD_MAX_PERCENT, value),
    )


def legacy_ratio_to_percent(raw: object) -> int:
    """将旧存档浮点收费倍率转换为钳制在硬上下限内的整数百分点。

    参数:
        raw (object): 旧存档字段值，非正数或非法类型返回 0。
    返回:
        int: 处于硬上下限内的整数百分点，无效或非正数返回 0。
    """
    if isinstance(raw, bool) or raw is None:
        return 0
    if isinstance(raw, int | float | str):
        try:
            ratio = float(raw)
        except ValueError:
            return 0
        if ratio <= 0:
            return 0
        return _clamp_percent(int(round(ratio * 100)))
    return 0


def _parse_percent(raw: object) -> int:
    if isinstance(raw, bool) or raw is None:
        return 0
    if isinstance(raw, int | float | str):
        try:
            value = int(round(float(raw)))
        except ValueError:
            return 0
        return _clamp_percent(value) if value > 0 else 0
    return 0


def _normalize_opened_milli(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for raw_key, raw_val in raw.items():
        if isinstance(raw_key, bool) or isinstance(raw_val, bool):
            continue
        try:
            key = str(int(raw_key))
            val = int(raw_val)
        except (TypeError, ValueError):
            continue
        out[key] = max(0, min(_MAX_OPENED_MILLI, val))
    return out


def _migrate_patient(patient: dict[str, Any], fallback_percent: int) -> None:
    legacy_ratio = patient.pop("price_ratio", None)
    if "contract_price_percent" in patient:
        pct = _parse_percent(patient["contract_price_percent"])
    else:
        pct = legacy_ratio_to_percent(legacy_ratio)
    patient["contract_price_percent"] = pct if pct > 0 else fallback_percent

    raw_missed = patient.get("missed_medicine_days", 0)
    if isinstance(raw_missed, bool):
        missed = 0
    elif isinstance(raw_missed, int | float | str):
        try:
            missed = int(raw_missed)
        except ValueError:
            missed = 0
    else:
        missed = 0
    patient["missed_medicine_days"] = max(missed, 0)
    patient.pop("medicine_recorded", None)
    patient.pop("medicine_progress", None)


def migrate_v34_medical_pricing_and_dispenser(
    data: dict[str, Any],
) -> dict[str, Any]:
    """
    版本 34 升 35：迁移医疗部整数百分点收费系数、调剂柜余量与病人合同价及缺药计数。
    对已迁移存档重复执行结果不变，结构异常时安全原样返回。
    Keyword arguments:
    data -- 版本 34 的 JSON 对象，原地修改
    Return arguments:
    dict -- 版本 35 的 JSON 对象
    """
    state = data.get("data")
    if not isinstance(state, dict):
        return data

    fallback_percent = DEFAULT_PRICE_RATIO_PERCENT
    med = state.get(_MEDICAL_KEY)
    if isinstance(med, dict):
        legacy_price = med.pop("price_ratio", None)
        if "price_ratio_percent" in med:
            med["price_ratio_percent"] = _parse_percent(
                med["price_ratio_percent"]
            )
        else:
            med["price_ratio_percent"] = legacy_ratio_to_percent(legacy_price)

        legacy_new = med.pop("new_price_ratio", None)
        if "new_price_ratio_percent" in med:
            med["new_price_ratio_percent"] = _parse_percent(
                med["new_price_ratio_percent"]
            )
        else:
            med["new_price_ratio_percent"] = legacy_ratio_to_percent(legacy_new)

        med.pop("accumulator", None)
        if "opened_milli" in med and isinstance(med["opened_milli"], dict):
            med["opened_milli"] = _normalize_opened_milli(med["opened_milli"])
        else:
            med["opened_milli"] = {}

        if med["price_ratio_percent"] > 0:
            fallback_percent = med["price_ratio_percent"]

    for table_key in _PATIENT_TABLES:
        table = state.get(table_key)
        if not isinstance(table, dict):
            continue
        for patient in table.values():
            if isinstance(patient, dict):
                _migrate_patient(patient, fallback_percent)

    return data


__all__ = [
    "DEFAULT_PRICE_RATIO_PERCENT",
    "PRICE_RATIO_HARD_MAX_PERCENT",
    "PRICE_RATIO_HARD_MIN_PERCENT",
    "legacy_ratio_to_percent",
    "migrate_v34_medical_pricing_and_dispenser",
]
