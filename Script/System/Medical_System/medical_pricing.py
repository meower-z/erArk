"""医疗部收费系数、等级上下限与供需倍率纯函数模块。"""

from __future__ import annotations

import math

from Script.Config import config_def
from Script.Modules.domains import medical_patient
from Script.Modules.save_load import migrate_medical

PRICE_RATIO_HARD_MIN_PERCENT: int = migrate_medical.PRICE_RATIO_HARD_MIN_PERCENT
"""收费系数全局硬下限（百分点，20 代表 0.20 倍）。"""
PRICE_RATIO_HARD_MAX_PERCENT: int = migrate_medical.PRICE_RATIO_HARD_MAX_PERCENT
"""收费系数全局硬上限（百分点，300 代表 3.00 倍）。"""
DEFAULT_PRICE_RATIO_PERCENT: int = migrate_medical.DEFAULT_PRICE_RATIO_PERCENT
"""默认收费系数（百分点，100 代表 1.00 倍）。"""
DEMAND_DECAY_K: float = 1.65
"""收费系数变化对病人刷新数量的指数衰减斜率。"""

_HARD_MIN_RATIO: float = PRICE_RATIO_HARD_MIN_PERCENT / 100.0
_HARD_MAX_RATIO: float = PRICE_RATIO_HARD_MAX_PERCENT / 100.0


def ratio_to_percent(value: float | int) -> int:
    """将浮点或整型收费倍率四舍五入为整数百分点。

    参数:
        value (float | int): 收费倍率，例如 1.25。
    返回:
        int: 对应的整数百分点，例如 125。
    """
    return int(round(float(value) * 100))


def percent_to_ratio(percent: int) -> float:
    """将整数百分点收费系数换算为两位小数倍率。

    参数:
        percent (int): 整数百分点，例如 125。
    返回:
        float: 两位小数收费倍率，例如 1.25。
    """
    return round(int(percent) / 100.0, 2)


def price_bounds_percent(
    level_config: config_def.Medical_Hospital_Level | None,
) -> tuple[int, int]:
    """根据医院等级配置解析合法的收费百分点闭区间。

    参数:
        level_config (config_def.Medical_Hospital_Level | None): 医院等级配置。
    返回:
        tuple[int, int]: 钳制在全局硬上下限内的 (最低百分点, 最高百分点)。
    """
    if level_config is None:
        return (PRICE_RATIO_HARD_MIN_PERCENT, PRICE_RATIO_HARD_MAX_PERCENT)
    low = max(
        PRICE_RATIO_HARD_MIN_PERCENT, ratio_to_percent(level_config.ratio_min)
    )
    high = min(
        PRICE_RATIO_HARD_MAX_PERCENT, ratio_to_percent(level_config.ratio_max)
    )
    low = min(low, PRICE_RATIO_HARD_MAX_PERCENT)
    if low > high:
        high = low
    return (low, high)


def clamp_price_percent(
    percent: int,
    level_config: config_def.Medical_Hospital_Level | None = None,
) -> int:
    """将整数百分点收费系数钳制在当前等级与全局硬边界内。

    参数:
        percent (int): 原始百分点数值。
        level_config (config_def.Medical_Hospital_Level | None): 医院等级配置。
    返回:
        int: 钳制后的整数百分点。
    """
    low, high = price_bounds_percent(level_config)
    return max(low, min(int(percent), high))


def clamp_price_ratio(
    value: float,
    level_config: config_def.Medical_Hospital_Level | None = None,
) -> float:
    """将浮点收费倍率按整数百分点钳制后返回两位小数倍率。

    参数:
        value (float): 原始浮点收费倍率。
        level_config (config_def.Medical_Hospital_Level | None): 医院等级配置。
    返回:
        float: 钳制后的收费倍率。
    """
    return percent_to_ratio(
        clamp_price_percent(ratio_to_percent(value), level_config)
    )


def refresh_multiplier(price_ratio: float) -> float:
    """按指数曲线计算收费系数对应的病人刷新倍率。

    参数:
        price_ratio (float): 当前收费倍率。
    返回:
        float: 刷新倍率 exp(-DEMAND_DECAY_K * (r - 1.0))。
    """
    clamped = max(_HARD_MIN_RATIO, min(float(price_ratio), _HARD_MAX_RATIO))
    return math.exp(-DEMAND_DECAY_K * (clamped - 1.0))


def income_multiplier(price_ratio: float) -> float:
    """返回钳制在硬上下限内的统一线性收入倍率。

    参数:
        price_ratio (float): 当前收费倍率。
    返回:
        float: 线性收入倍率。
    """
    return max(_HARD_MIN_RATIO, min(float(price_ratio), _HARD_MAX_RATIO))


def contract_price_ratio(
    patient: medical_patient.MedicalPatient | None,
    fallback_percent: int = DEFAULT_PRICE_RATIO_PERCENT,
) -> float:
    """读取病人锁定合同价倍率，缺失时回落到指定百分点或默认值。

    参数:
        patient (medical_patient.MedicalPatient | None): 目标病人对象。
        fallback_percent (int): 病人未记录合同价时的回退百分点。
    返回:
        float: 钳制在全局硬上下限内的两位小数合同收费倍率。
    """
    raw = (
        int(getattr(patient, "contract_price_percent", 0) or 0)
        if patient is not None
        else 0
    )
    if raw <= 0:
        raw = int(fallback_percent or 0)
    if raw <= 0:
        raw = DEFAULT_PRICE_RATIO_PERCENT
    return percent_to_ratio(clamp_price_percent(raw, None))


__all__ = [
    "DEFAULT_PRICE_RATIO_PERCENT",
    "DEMAND_DECAY_K",
    "PRICE_RATIO_HARD_MAX_PERCENT",
    "PRICE_RATIO_HARD_MIN_PERCENT",
    "clamp_price_percent",
    "clamp_price_ratio",
    "contract_price_ratio",
    "income_multiplier",
    "percent_to_ratio",
    "price_bounds_percent",
    "ratio_to_percent",
    "refresh_multiplier",
]
