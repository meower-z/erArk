# -*- coding: UTF-8 -*-
"""住院病人流程处理模块

封装医疗系统中与住院病人相关的转院、日结算及用药逻辑，
供医生行为与结算流程复用。
"""

from __future__ import annotations

from collections.abc import Callable

from Script.Config import config_def, game_config
from Script.Modules.domains import (
    chara_life,
    identity,
    medical,
    medical_patient,
    warehouse,
)
from Script.System.Medical_System import (
    medical_constant,
    medical_core,
    medical_dispenser,
    medical_pricing,
)


def try_hospitalize(
    patient_id: int,
) -> bool:
    """尝试将病人转入住院列表。

    参数:
        patient_id (int): 等待转住院的病人唯一编号。
    返回:
        bool: 是否成功将病人移动至住院列表。
    """
    from Script.System.Medical_System import medical_service

    # 查找病人并确认尚未在住院列表。
    patient, already_hospitalized = medical_core._locate_patient(patient_id)
    if patient is None or already_hospitalized:
        return False

    # 缺少病情配置无法判断是否需要住院。
    severity_config = game_config.config_medical_severity.get(
        patient.severity_level
    )
    if severity_config is None:
        return False

    # 检查床位是否已满。
    if len(medical.state().hospitalized) >= medical_core.bed_capacity():
        return False

    # 病情不要求住院时记录原因并返回。
    if severity_config.require_hospitalization != 1:
        return False

    # 从门诊列表移除并加入住院表，同时重置相关字段。
    outpatient_table = medical_service.get_patient_table(hospitalized=False)
    hospital_table = medical_service.get_patient_table(hospitalized=True)
    outpatient_table.pop(patient.patient_id, None)
    hospital_table[patient.patient_id] = patient
    medical_service.set_patient_state(
        patient, medical_constant.MedicalPatientState.HOSPITALIZED
    )
    patient.stay_days = 0
    patient.missed_medicine_days = 0
    if int(getattr(patient, "contract_price_percent", 0) or 0) <= 0:
        patient.contract_price_percent = (
            medical_service.get_medical_price_ratio_percent()
        )
    patient.severity_name = severity_config.name
    patient.surgery_blocked = False

    refresh_patient_hospital_needs(
        patient, severity_config, reset_progress=True
    )
    medical_core._bump_daily_counter("hospitalized_today", 1)
    return True


def process_hospitalized_patients() -> None:
    """每日结算住院病人：扣药并判定出院。

    返回:
        None
    """

    # 若无住院病人则直接返回。
    if not medical.state().hospitalized:
        return

    def _consume(patient: medical_patient.MedicalPatient) -> bool:
        return try_consume_medicine(patient, is_hospitalized=True)

    # 复制病人 ID 避免遍历过程中修改集合。
    patient_ids = list(medical.state().hospitalized.keys())
    for patient_id in patient_ids:
        patient = medical.state().hospitalized.get(patient_id)
        if patient is None:
            continue
        process_single_hospitalized_patient(patient, _consume)


def process_single_hospitalized_patient(
    patient: medical_patient.MedicalPatient | None,
    consume_medicine: Callable[[medical_patient.MedicalPatient], bool],
    *,
    doctor: identity.Identity | None = None,
    is_daily_settlement: bool = True,
) -> dict[str, object]:
    """对单名住院病人执行一次日结算或日间查房流程。

    参数:
        patient (Optional[medical_patient.MedicalPatient]): 目标病人，若 None 则直接跳过。
        consume_medicine (Callable[[medical_patient.MedicalPatient], bool]): 用于扣药的回调。
        doctor (Optional[identity.Identity]): 记录巡诊医生信息的角色对象。
        is_daily_settlement (bool): 是否为每日结算，False 表示日间查房。
    返回:
        Dict[str, object]: 巡诊结果与收益统计。
    """
    from Script.System.Medical_System import medical_service

    result: dict[str, object] = {
        "handled": False,
        "success": False,
        "discharged": False,
        "result": "skip",
        "patient_id": getattr(patient, "patient_id", 0),
        "income_delta": 0,
    }
    if patient is None:
        return result

    severity_before = int(getattr(patient, "severity_level", 0) or 0)
    severity_config = game_config.config_medical_severity.get(
        patient.severity_level
    )
    if severity_config is None:
        discharge_patient(patient, bonus_income=0, cured=False)
        result.update(
            {"handled": True, "discharged": True, "result": "missing_config"}
        )
        return result

    contract_ratio = medical_pricing.contract_price_ratio(
        patient, medical_service.get_medical_price_ratio_percent()
    )
    if patient.need_surgery:
        patient.surgery_blocked = False
    if is_daily_settlement:
        patient.stay_days += 1

    has_pending_needs = any(
        float(patient.need_resources.get(rid, 0.0) or 0.0)
        > medical_constant.FLOAT_EPSILON
        for rid in medical_constant.ALL_MEDICINE_RESOURCE_IDS
    )
    if not has_pending_needs:
        refresh_patient_hospital_needs(
            patient, severity_config, reset_progress=False
        )

    income_before = int(medical.state().income_today)
    success = consume_medicine(patient)

    consumed_units = (
        dict(getattr(patient, "last_consumed_units", {}) or {})
        if success
        else {}
    )
    consumed_total = round(
        sum(float(value or 0.0) for value in consumed_units.values()), 3
    )
    if consumed_total > medical_constant.FLOAT_EPSILON:
        medical_core._bump_daily_counter("medicine_consumed", consumed_units)

    result.update(
        {
            "handled": True,
            "success": success,
            "consumed_units": consumed_total,
            "severity_before": severity_before,
        }
    )
    medical_core._bump_daily_counter("diagnose_completed_hospital", 1)

    if success:
        patient.missed_medicine_days = 0
        medical_core._bump_daily_counter("medicine_completed_hospital", 1)
        new_severity = severity_before - 1
        next_config = (
            game_config.config_medical_severity.get(new_severity)
            if new_severity >= 0
            else None
        )
        if new_severity < 0 or next_config is None:
            discharge_bonus = int(
                round(float(severity_config.discharge_bonus) * contract_ratio)
            )
            discharge_patient(patient, bonus_income=discharge_bonus, cured=True)
            result.update(
                {
                    "discharged": True,
                    "result": "discharged",
                    "severity_after": -1,
                }
            )
        else:
            patient.severity_level = new_severity
            patient.severity_name = next_config.name
            if new_severity < 2:
                patient.need_surgery = False
                patient.surgery_blocked = False
            refresh_patient_hospital_needs(
                patient, next_config, reset_progress=True
            )
            result.update(
                {
                    "result": "severity_decreased",
                    "severity_after": new_severity,
                }
            )
    else:
        medical_core._bump_daily_counter("hospital_waiting_medicine", 1)
        if is_daily_settlement:
            patient.missed_medicine_days += 1
            max_missed = int(severity_before) + 3
            if patient.missed_medicine_days > max_missed:
                discharge_patient(patient, bonus_income=0, cured=False)
                result.update(
                    {
                        "discharged": True,
                        "result": "transferred_shortage",
                        "severity_after": severity_before,
                    }
                )
            else:
                base_income = int(
                    round(
                        float(severity_config.hospital_base_income)
                        * contract_ratio
                    )
                )
                if base_income > 0:
                    medical_core._apply_income_to_rhodes(base_income)
                result.update(
                    {
                        "result": "pending",
                        "severity_after": patient.severity_level,
                    }
                )
        else:
            result.update(
                {"result": "pending", "severity_after": patient.severity_level}
            )

    income_after = int(medical.state().income_today)
    result["income_delta"] = income_after - income_before
    result.setdefault("severity_after", patient.severity_level)
    return result


def try_consume_medicine(
    patient: medical_patient.MedicalPatient | None,
    *,
    is_hospitalized: bool = False,
) -> bool:
    """尝试为病人原子配药并按实际用量结算药费。

    参数:
        patient (medical_patient.MedicalPatient): 等待扣药的病人对象。
        is_hospitalized (bool): 标记病人是否在住院区，用于决定倍率与计数。
    返回:
        bool: 药物是否全部满足需求。
    """
    from Script.System.Medical_System import medical_service

    if patient is None:
        return False
    severity_config = game_config.config_medical_severity.get(
        patient.severity_level
    )
    if severity_config is None:
        return False

    stock = warehouse.stock()
    plan = medical_dispenser.plan_atomic_dispense(
        patient.need_resources,
        stock,
        medical.state().opened_milli,
        medical_constant.ALL_MEDICINE_RESOURCE_IDS,
    )
    if not plan.can_dispense:
        patient.last_consumed_units = {}
        return False

    for resource_id, bottles in plan.bottles_to_open.items():
        current_stock = int(stock.get(resource_id, 0) or 0)
        warehouse.set(resource_id, current_stock - bottles)
    medical.state().opened_milli = plan.next_opened_milli

    for resource_id in medical_constant.ALL_MEDICINE_RESOURCE_IDS:
        patient.need_resources[resource_id] = 0.0

    dispensed = {
        resource_id: medical_dispenser.from_milli(milli)
        for resource_id, milli in plan.needed_milli.items()
    }
    patient.last_consumed_units = dispensed
    consumed_history = patient.medicine_consumed_units
    for resource_id, amount in dispensed.items():
        prev = float(consumed_history.get(resource_id, 0.0) or 0.0)
        consumed_history[resource_id] = round(prev + amount, 3)

    unit_prices: dict[int, float] = {}
    for resource_id in plan.needed_milli:
        resource_config = game_config.config_resouce.get(resource_id)
        unit_prices[resource_id] = (
            float(getattr(resource_config, "price", 0.0) or 0.0)
            if resource_config
            else 0.0
        )
    medicine_ratio = float(
        (
            severity_config.hospital_success_income_ratio
            if is_hospitalized and severity_config.hospital_success_income_ratio
            else None
        )
        or severity_config.medicine_income_ratio
        or 0.0
    )
    contract_ratio = medical_pricing.contract_price_ratio(
        patient, medical_service.get_medical_price_ratio_percent()
    )
    total_income = medical_dispenser.calculate_medicine_income(
        plan.needed_milli, unit_prices, medicine_ratio, contract_ratio
    )
    medical_core._apply_income_to_rhodes(total_income)
    if not is_hospitalized and dispensed:
        medical_core._bump_daily_counter("medicine_consumed", dispensed)
    return True


def refresh_patient_hospital_needs(
    patient: medical_patient.MedicalPatient,
    severity_config: config_def.Medical_Severity,
    *,
    reset_progress: bool,
) -> None:
    """刷新住院病人的当日用药需求。

    参数:
        patient (medical_patient.MedicalPatient): 待刷新需求的住院病人。
        severity_config (config_def.Medical_Severity): 对应病情等级配置。
        reset_progress (bool): 兼容保留参数。
    返回:
        None
    """
    prescription = _build_hospital_prescription(severity_config)
    patient.ensure_resource_keys()
    for resource_id in medical_constant.ALL_MEDICINE_RESOURCE_IDS:
        patient.need_resources[resource_id] = float(
            prescription.get(resource_id, 0.0)
        )
    _ = reset_progress


def _build_hospital_prescription(
    severity_config: config_def.Medical_Severity,
) -> dict[int, float]:
    """依据病情等级生成住院用药模板。

    参数:
        severity_config (config_def.Medical_Severity): 病情等级配置。
    返回:
        Dict[int, float]: 资源 ID 到推荐消耗量的映射。
    """

    prescription: dict[int, float] = {}
    normal_amount = (
        float(severity_config.normal_medicine_min)
        + float(severity_config.normal_medicine_max)
    ) / 2.0
    normal_amount = max(
        normal_amount, float(severity_config.normal_medicine_min)
    )
    prescription[medical_constant.MedicalMedicineResource.NORMAL.value] = max(
        normal_amount, 0.0
    )
    special_template = game_config.medical_severity_special_medicine.get(
        severity_config.cid, {}
    )
    for resource_id, amount in special_template.items():
        prescription[int(resource_id)] = max(float(amount), 0.0)
    return prescription


def resolve_surgery_requirements(
    severity_config: config_def.Medical_Severity,
) -> dict[int, float]:
    """根据病情等级生成手术所需药品需求表。

    参数:
        severity_config (config_def.Medical_Severity): 手术对应的病情等级配置。
    返回:
        Dict[int, float]: 手术所需药品资源及数量映射。
    """

    # 手术药品需求基于住院处方，并套用额外倍率。
    base = _build_hospital_prescription(severity_config)
    result: dict[int, float] = {}
    for resource_id, amount in base.items():
        result[resource_id] = max(
            amount * medical_constant.SURGERY_RESOURCE_MULTIPLIER, 0.0
        )
    if not result:
        result[medical_constant.MedicalMedicineResource.NORMAL.value] = max(
            float(severity_config.normal_medicine_max), 1.0
        )
    return result


def discharge_patient(
    patient: medical_patient.MedicalPatient,
    *,
    bonus_income: int,
    cured: bool = True,
) -> None:
    """处理病人出院或转院，释放医生绑定并按治愈标记入账奖励。

    参数:
        patient (medical_patient.MedicalPatient): 即将出院的病人。
        bonus_income (int): 出院奖励的货币收益。
        cured (bool): True 表示治愈出院并计入治疗量与奖励，False 表示缺药转院。
    返回:
        None
    """
    from Script.System.Medical_System import medical_service

    hospital_table = medical_service.get_patient_table(hospitalized=True)
    hospital_table.pop(patient.patient_id, None)
    medical_service.set_patient_state(
        patient, medical_constant.MedicalPatientState.DISCHARGED
    )
    assigned_doctor_id = int(
        getattr(patient, "assigned_hospital_doctor_id", 0) or 0
    )
    if assigned_doctor_id:
        if (
            chara_life.medical_patient_id(assigned_doctor_id)
            == patient.patient_id
        ):
            chara_life.medical_patient_id.set(assigned_doctor_id, 0)
        patient.assigned_hospital_doctor_id = 0
    medical_core._bump_daily_counter("discharged_today", 1)
    if cured:
        medical.state().weekly_weighted_treatment += patient.severity_level
        medical_core._apply_income_to_rhodes(bonus_income)
