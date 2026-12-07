"""医疗部药品调剂柜（毫单位整数）原子配药与计费纯函数模块。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from Script.Modules.domains import medical_patient

MILLI_PER_UNIT: int = 1000
"""单瓶整药对应的毫单位数量，已开封余量恒处于 0..999。"""


@dataclass(frozen=True)
class DispensePlan:
    """一次原子配药的规划结果，包含是否可配、需求毫单位、开瓶数与新余量。"""

    can_dispense: bool
    """库存与已开封余量之和是否足以覆盖全部所需药品。"""
    needed_milli: dict[int, int]
    """本次实际配发的各药品需求量（毫单位）。"""
    bottles_to_open: dict[int, int]
    """本次需从仓库新开封扣除的各药品整瓶数。"""
    next_opened_milli: dict[int, int]
    """配药完成后调剂柜内各药品新的已开封余量（0..999 毫单位）。"""


def to_milli(amount: float) -> int:
    """将浮点药品单位四舍五入为非负毫单位整数。

    参数:
        amount (float): 药品单位数量。
    返回:
        int: 非负毫单位整数。
    """
    return max(int(round(float(amount or 0.0) * MILLI_PER_UNIT)), 0)


def from_milli(milli: int) -> float:
    """将毫单位整数转换为保留三位小数的药品单位数。

    参数:
        milli (int): 毫单位整数。
    返回:
        float: 保留三位小数的药品单位数。
    """
    return round(int(milli) / float(MILLI_PER_UNIT), 3)


def normalize_opened_milli(raw: Mapping[int, int] | None) -> dict[int, int]:
    """规范化调剂柜余量映射，确保资源编号为整数且余量处于 0..999。

    参数:
        raw (Mapping[int, int] | None): 原始调剂柜余量映射。
    返回:
        dict[int, int]: 规范化后的资源编号到 0..999 毫单位余量映射。
    """
    if not isinstance(raw, Mapping):
        return {}
    normalized: dict[int, int] = {}
    for raw_id, raw_val in raw.items():
        try:
            rid = int(raw_id)
            val = int(raw_val or 0)
        except (TypeError, ValueError):
            continue
        normalized[rid] = max(0, min(MILLI_PER_UNIT - 1, val))
    return normalized


def plan_atomic_dispense(
    need_resources: Mapping[int, float],
    stock: Mapping[int, int],
    opened_milli: Mapping[int, int],
    resource_ids: Iterable[int],
) -> DispensePlan:
    """规划全有或全无的原子配药方案，任一药品不足即整体拒绝。

    参数:
        need_resources (Mapping[int, float]): 病人所需药品单位映射。
        stock (Mapping[int, int]): 仓库当前整瓶库存映射。
        opened_milli (Mapping[int, int]): 调剂柜已开封毫单位余量映射。
        resource_ids (Iterable[int]): 参与校验的药品资源编号序列。
    返回:
        DispensePlan: 原子配药规划结果。
    """
    next_opened = normalize_opened_milli(opened_milli)
    needed_milli: dict[int, int] = {}
    bottles_to_open: dict[int, int] = {}

    for rid in resource_ids:
        need = to_milli(need_resources.get(rid, 0.0))
        if need <= 0:
            continue
        cur_stock = max(int(stock.get(rid, 0) or 0), 0)
        cur_open = next_opened.get(rid, 0)
        avail = cur_stock * MILLI_PER_UNIT + cur_open
        if avail < need:
            return DispensePlan(False, {}, {}, {})
        if cur_open >= need:
            bottles = 0
            rem = cur_open - need
        else:
            deficit = need - cur_open
            bottles = (deficit + MILLI_PER_UNIT - 1) // MILLI_PER_UNIT
            rem = cur_open + bottles * MILLI_PER_UNIT - need
        needed_milli[rid] = need
        if bottles > 0:
            bottles_to_open[rid] = bottles
        next_opened[rid] = rem

    return DispensePlan(True, needed_milli, bottles_to_open, next_opened)


def calculate_medicine_income(
    needed_milli: Mapping[int, int],
    unit_prices: Mapping[int, float],
    medicine_ratio: float,
    contract_ratio: float,
) -> int:
    """按单名病人实际领用的毫单位剂量与单一线性合同价计算药费收入。

    参数:
        needed_milli (Mapping[int, int]): 本次配发的各药品毫单位数。
        unit_prices (Mapping[int, float]): 各药品单价映射。
        medicine_ratio (float): 病情配置对应的药费倍率。
        contract_ratio (float): 病人锁定的线性合同收费倍率。
    返回:
        int: 四舍五入后的非负药费龙门币收入。
    """
    total = 0.0
    for rid, milli in needed_milli.items():
        if milli <= 0:
            continue
        unit_price = float(unit_prices.get(rid, 0.0) or 0.0)
        total += (
            unit_price
            * (int(milli) / float(MILLI_PER_UNIT))
            * float(medicine_ratio)
            * float(contract_ratio)
        )
    return max(int(round(total)), 0)


def calculate_live_shortages(
    pending_patients: Iterable[medical_patient.MedicalPatient],
    stock: Mapping[int, int],
    opened_milli: Mapping[int, int],
    resource_ids: Iterable[int],
) -> dict[int, float]:
    """按当前在院或在诊待药病人实时汇总药品缺口（单位数）。

    参数:
        pending_patients (Iterable[medical_patient.MedicalPatient]): 待发药病人集合。
        stock (Mapping[int, int]): 仓库当前整瓶库存映射。
        opened_milli (Mapping[int, int]): 调剂柜已开封毫单位余量映射。
        resource_ids (Iterable[int]): 需统计的药品资源编号序列。
    返回:
        dict[int, float]: 资源编号到缺口单位数（保留三位小数）的映射。
    """
    ids = tuple(resource_ids)
    pending_milli = {rid: 0 for rid in ids}
    for patient in pending_patients:
        for rid in ids:
            pending_milli[rid] += to_milli(patient.need_resources.get(rid, 0.0))
    norm_open = normalize_opened_milli(opened_milli)
    shortages: dict[int, float] = {}
    for rid in ids:
        avail = max(int(stock.get(rid, 0) or 0), 0) * MILLI_PER_UNIT
        avail += norm_open.get(rid, 0)
        shortages[rid] = from_milli(max(0, pending_milli[rid] - avail))
    return shortages


__all__ = [
    "DispensePlan",
    "MILLI_PER_UNIT",
    "calculate_live_shortages",
    "calculate_medicine_income",
    "from_milli",
    "normalize_opened_milli",
    "plan_atomic_dispense",
    "to_milli",
]
