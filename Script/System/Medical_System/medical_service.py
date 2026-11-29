# -*- coding: UTF-8 -*-
"""医疗经营系统核心编排模块

该模块负责协调医生与病人子模块的协同工作，
对外提供初始化、结算等高层接口，并重导出常用的业务函数。
"""

from __future__ import annotations

import math
from typing import Any
from types import FunctionType

from Script.Config import normal_config
from Script.Core import get_text
from Script.Modules.domains import economy, medical

from Script.System.Medical_System import (
    clinic_doctor_service,
    clinic_patient_management,
    hospital_doctor_service,
    hospital_patient_management,
    log_system,
    medical_constant,
    medical_core,
)
from Script.Modules.domains import warehouse, work

_: FunctionType = get_text._
""" 翻译函数 """

# 对外的入口在 medical_core.edits 里运行：写医疗部数据的调用在一个 medical.editing() 块里
edits = medical_core.edits

# 医生相关函数重导出
assign_doctor_specialization = (
    clinic_doctor_service.assign_doctor_specialization
)
list_role_doctors = clinic_doctor_service.list_role_doctors
get_specialization_categories = (
    clinic_doctor_service.get_specialization_categories
)
get_doctor_specialization_overview = (
    clinic_doctor_service.get_doctor_specialization_overview
)
acquire_patient_for_doctor = edits(
    clinic_doctor_service.acquire_patient_for_doctor
)
prepare_doctor_medical_behavior = (
    clinic_doctor_service.prepare_doctor_medical_behavior
)


@edits
def sync_doctors() -> None:
    """
    按 work.roster 派生的在编门诊与住院医生名册，同步医生名单、医疗能力、分科结构与床位上限。

    返回:
        None: 在 medical_core.edits 内写入医疗域状态，无返回值。
    """
    roles = medical_constant.MedicalDoctorProfession
    state = medical.state()
    state.clinic_doctor_ids = list(work.roster(roles.CLINICIAN.value))
    state.hospital_doctor_ids = list(work.roster(roles.HOSPITALIST.value))
    state.clinic_doctor_power = medical_core._calculate_doctor_power(
        state.clinic_doctor_ids
    )
    state.hospital_doctor_power = medical_core._calculate_doctor_power(
        state.hospital_doctor_ids
    )
    clinic_doctor_service._ensure_specialization_structure()
    state.bed_limit = medical_core._calculate_medical_bed_limit()


conduct_ward_round = edits(hospital_doctor_service.conduct_ward_round)
get_surgery_candidate_patient_ids = (
    hospital_doctor_service.get_surgery_candidate_patient_ids
)
attempt_surgery = edits(hospital_doctor_service.attempt_surgery)
consume_surgery_resources = edits(
    hospital_doctor_service.consume_surgery_resources
)
evaluate_surgery_preconditions = (
    hospital_doctor_service.evaluate_surgery_preconditions
)

# 病人相关函数重导出
advance_diagnose = edits(clinic_patient_management.advance_diagnose)
set_patient_state = clinic_patient_management.set_patient_state
get_patient_table = clinic_patient_management.get_patient_table
get_medical_price_ratio = clinic_patient_management.get_medical_price_ratio
set_medical_price_ratio = clinic_patient_management.set_medical_price_ratio
get_new_medical_price_ratio = (
    clinic_patient_management.get_new_medical_price_ratio
)
apply_new_medical_price_ratio = (
    clinic_patient_management.apply_new_medical_price_ratio
)
get_patient_priority_mode = clinic_patient_management.get_patient_priority_mode
set_patient_priority_mode = clinic_patient_management.set_patient_priority_mode
predict_medical_patient_refresh = (
    clinic_patient_management.predict_medical_patient_refresh
)
refresh_medical_patients = clinic_patient_management.refresh_medical_patients
select_triage_candidate = clinic_patient_management.select_triage_candidate
estimate_patient_diagnose_income = (
    clinic_patient_management.estimate_patient_diagnose_income
)

try_consume_medicine = hospital_patient_management.try_consume_medicine
try_hospitalize = hospital_patient_management.try_hospitalize
process_hospitalized_patients = (
    hospital_patient_management.process_hospitalized_patients
)
process_single_hospitalized_patient = (
    hospital_patient_management.process_single_hospitalized_patient
)
resolve_surgery_requirements = (
    hospital_patient_management.resolve_surgery_requirements
)
discharge_patient = hospital_patient_management.discharge_patient
refresh_patient_hospital_needs = (
    hospital_patient_management.refresh_patient_hospital_needs
)

# 医疗日志相关函数重导出
append_medical_report = log_system.append_medical_report
get_recent_medical_reports = log_system.get_recent_medical_reports
render_medical_reports = log_system.render_medical_reports


@edits
def init_medical_department_data(
    *,
    reset_runtime: bool = True,
) -> None:
    """初始化医疗系统运行期数据结构。

    参数:
        reset_runtime (bool): 为 True 时重置全部运行期字段，为 False 时保留已有数据并补全缺失结构。
    返回:
        None: 将初始化结果写入医疗域的内核状态，无返回值。
    """

    # 根据重置标记决定是否重新初始化所有运行期缓存字段。
    if reset_runtime:
        # 全量刷新运行期容器，消除旧局面遗留的引用。
        medical.state().today = {}
        medical.state().hospitalized = {}
        medical.state().surgery_records = []
        medical.state().accumulator = {
            resource_id: 0.0
            for resource_id in medical_constant.ALL_MEDICINE_RESOURCE_IDS
        }
        # 重置收入、计数器与医生配置。
        medical.state().income_today = 0
        medical.state().income_total = 0
        medical.state().daily_counters = medical_constant.MedicalDailyCounters()
        medical.state().recent_reports = []
        medical.state().priority_mode = (
            medical_constant.MedicalPatientPriority.NORMAL.value
        )
        medical.state().player_patient_id = 0
        medical.state().doctor_specializations = {}
    else:
        # 如果不重置则确保容器存在，并同步当前玩家诊疗状态。
        medical_core._ensure_runtime_dict()
        medical.state().player_patient_id = int(
            medical.state().player_patient_id or 0
        )

    # 没有收费系数时写入默认值，防止后续计算出现零值。
    if not medical.state().price_ratio or medical.state().price_ratio <= 0:
        medical.state().price_ratio = (
            medical_core._resolve_default_price_ratio()
        )

    # 按当前在编干员同步医生名单、医疗能力、分科结构与床位上限。
    sync_doctors()

    # 若没有留存的病人数据则刷新今日病人列表。
    patient_table = medical.state().today
    should_refresh_patients = reset_runtime or not patient_table
    if should_refresh_patients:
        refresh_medical_patients()


@edits
def update_medical_save_data_structure(cache_snapshot: dict[str, Any]) -> None:
    """在读档时导入旧存档的医疗收入字段并补全医疗域数据结构。

    参数:
        cache_snapshot (Dict[str, Any]): 读档后的缓存属性字典，需包含 rhodes_island 键。
    返回:
        None: 将导入与初始化结果写入医疗域的内核状态，无返回值。
    """

    medical_core._migrate_legacy_income(cache_snapshot["rhodes_island"])
    init_medical_department_data(reset_runtime=False)


@edits
def settle_medical_department(
    *,
    draw_flag: bool = True,
) -> dict[str, Any]:
    """执行每日医疗经营结算并输出日志。

    参数:
        draw_flag (bool): 为 True 时立即绘制文本日志，用于在 UI 中回显结算结果。
    返回:
        Dict[str, Any]: 汇总结算成功标记、收入、统计信息、队列快照以及日志文本。
    """

    # 确保运行期容器完整，防止结算中断。
    medical_core._ensure_runtime_dict()

    # 先处理住院病人的日常消耗，避免统计落后一步。
    process_hospitalized_patients()

    # 拉取显性日常计数器，确保结算阶段使用统一字段。
    counters = medical_core._obtain_daily_counters()
    stats: dict[str, int] = counters.as_dict()

    # 拉取实收收入与收费系数，供结算描述使用。
    income_today = int(medical.state().income_today or 0)
    price_ratio = float(medical.state().price_ratio or 1.0)

    # 统计队列中各状态人数，为日志与 UI 提供摘要。
    waiting_states = medical_constant.WAITING_QUEUE_STATE_SET
    patients = list(medical.state().today.values())
    hospitalized_patients = list(medical.state().hospitalized.values())

    waiting_count = 0
    waiting_medication = 0
    medicine_granted_count = 0
    for patient in patients:
        state = patient.state
        if state in waiting_states:
            waiting_count += 1
        if state == medical_constant.MedicalPatientState.WAITING_MEDICATION:
            waiting_medication += 1
        elif state == medical_constant.MedicalPatientState.MEDICINE_GRANTED:
            medicine_granted_count += 1

    hospitalized_count = len(hospitalized_patients)
    need_surgery_count = 0
    blocked_surgery_count = 0
    for patient in hospitalized_patients:
        if patient.need_surgery:
            need_surgery_count += 1
            if patient.surgery_blocked:
                blocked_surgery_count += 1

    # 记录队列快照，供日志与外部查询使用。
    queue_snapshot = {
        "waiting": waiting_count,
        "waiting_medication": waiting_medication,
        "medicine_granted": medicine_granted_count,
        "hospitalized": hospitalized_count,
        "need_surgery": need_surgery_count,
        "surgery_blocked": blocked_surgery_count,
    }

    # 计算药品库存快照，便于日志输出消耗、缺口与库存
    inventory_snapshot: dict[int, dict[str, float]] = {}
    inventory_map = warehouse.stock()
    accumulator_map = dict(medical.state().accumulator or {})
    consumption_map = (
        medical_constant.MedicalDailyCounters._coerce_consumption_mapping(
            stats.get("medicine_consumed", {})
        )
    )
    resource_ids = set(medical_constant.ALL_MEDICINE_RESOURCE_IDS)
    resource_ids.update(consumption_map.keys())
    resource_ids.update(accumulator_map.keys())
    # 按资源ID排序输出，确保日志顺序稳定
    for resource_id in sorted(resource_ids):
        # 今日消耗的药品数量
        consumed_units = float(consumption_map.get(resource_id, 0.0) or 0.0)
        # 当前库存剩余药品数量
        stock_units = float(inventory_map.get(resource_id, 0) or 0)
        # 今日累计待消耗药品总量
        pending_total = float(accumulator_map.get(resource_id, 0.0) or 0.0)
        # 实际需要消耗的药品数量（取整）
        required_units = int(
            math.floor(pending_total + medical_constant.FLOAT_EPSILON)
        )
        # 药品缺口数量（需消耗但库存不足部分）
        shortage_units = max(0.0, float(required_units) - stock_units)
        inventory_snapshot[resource_id] = {
            "consumed": consumed_units,  # 今日消耗
            "shortage": shortage_units,  # 缺口
            "remain": float(stock_units),  # 剩余库存
        }

    # 将结算结果写入医疗经营日志，供 UI 与历史记录查看。
    log_entry = log_system.append_medical_report(
        {
            "title": _("○医疗部结算"),
            "income": income_today,
            "price_ratio": price_ratio,
            "stats": stats.copy(),
            "queue": queue_snapshot,
            "inventory_detail": inventory_snapshot,
        },
    )

    # 使用统一的日志渲染函数生成文本，并按需绘制在界面上。
    report_text = log_system.render_medical_reports(
        [log_entry],
        width=normal_config.config_normal.text_width,
        draw_flag=draw_flag,
        day_past_flag=True,
    )

    from Script.Modules.gameplay_resolution import achievement_service

    achievement_service.settle_and_notify(_("龙门币"))

    # --- 清理已完成流程的病人记录，避免缓存持续膨胀 ---
    cleared_outpatient_ids: list[int] = []
    cleared_hospitalized_ids: list[int] = []

    # 门诊表中过滤已拿药治疗或已出院的病人。
    outpatient_table = medical.state().today
    for patient_id, patient in list(outpatient_table.items()):
        should_remove = False
        # 病人等待天数+1
        patient.clinic_waiting_days += 1
        # 已拿药治疗或已出院的病人予以剔除。
        if patient.state in (
            medical_constant.MedicalPatientState.MEDICINE_GRANTED,
            medical_constant.MedicalPatientState.DISCHARGED,
        ):
            should_remove = True
        # 等待天数超过病情程度+3天的病人予以剔除，视为自行离开。
        elif patient.clinic_waiting_days > ((patient.severity_level or 0) + 3):
            should_remove = True
        # 符合移除条件时从门诊表中剔除该病人记录。
        if should_remove:
            outpatient_table.pop(patient_id, None)
            cleared_outpatient_ids.append(patient_id)

    # 住院表一般不会保留已出院病人，但仍补充一次兜底清理逻辑。
    hospital_table = medical.state().hospitalized
    for patient_id, patient in list(hospital_table.items()):
        if patient.state == medical_constant.MedicalPatientState.DISCHARGED:
            hospital_table.pop(patient_id, None)
            cleared_hospitalized_ids.append(patient_id)

    # 结算结束后重置当日收入与计数器，等待下一轮业务累计。
    medical.state().income_today = 0
    economy.set_income(0)
    medical.state().daily_counters = medical_constant.MedicalDailyCounters()

    # 检查是否有待调整的收费系数，若有则应用并清空。
    clinic_patient_management.apply_new_medical_price_ratio()

    # 结算完成后刷新病人列表，使用更新后的收费系数。
    refresh_medical_patients()
    medical.state().bed_limit = medical_core._calculate_medical_bed_limit()

    return {
        "success": True,
        "income": income_today,
        "stats": stats,
        "queue": queue_snapshot,
        "report": log_entry,
        "text": report_text,
    }
