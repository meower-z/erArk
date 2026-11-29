# -*- coding: UTF-8 -*-
"""门诊医生与通用医生管理模块

负责医生分科、分配以及门诊医生获取病人的相关逻辑，
供医疗服务主模块复用。
"""

from __future__ import annotations

from typing import Any
from types import FunctionType

from Script.Config import game_config
from Script.Core import constant, get_text
from Script.Design import handle_ability, handle_premise
from Script.System.Medical_System import (
    hospital_doctor_service,
    medical_constant,
    medical_core,
)
from Script.System.Medical_System import clinic_patient_management
from Script.Modules.domains import medical, medical_patient, visitor, identity
from Script.Modules.domains import work
from Script.Modules.domains import chara_life

_: FunctionType = get_text._
""" 翻译函数 """


def _get_specialization_categories() -> list[dict[str, Any]]:
    """生成医生分科分类列表。

    返回:
        List[Dict[str, Any]]: 每条包含分类键、展示名称与生理系统 ID 的字典。
    """
    # 先插入默认的全科分类作为兜底。
    categories: list[dict[str, Any]] = [
        {
            "key": medical_constant.SPECIALIZATION_GENERAL_KEY,
            "name": _("全科"),
            "system_id": None,
        }
    ]
    # 遍历医疗系统配置表，映射到具体的系统分类。
    body_system_map = (
        getattr(game_config, "config_medical_body_system_by_system", {}) or {}
    )
    for system_id, part_map in sorted(
        body_system_map.items(), key=lambda item: item[0]
    ):
        sample = next(iter(part_map.values()), None)
        system_name = (
            getattr(sample, "system_name", str(system_id))
            if sample
            else str(system_id)
        )
        categories.append(
            {"key": str(system_id), "name": system_name, "system_id": system_id}
        )
    return categories


def get_specialization_categories() -> list[dict[str, Any]]:
    """获取医生分科分类的浅拷贝列表，供 UI 直接使用。"""
    return [dict(item) for item in _get_specialization_categories()]


def _resolve_doctor_specialization(
    role_key: str,
    doctor_id: int,
) -> str:
    """
    读取指定医生在给定岗位下的已保存分科键，不写入状态。

    按保存顺序返回首个包含该医生编号且属于已知分科的键值，未命中时返回全科键。

    参数:
        role_key (str): 门诊或住院岗位键。
        doctor_id (int): 医生角色编号。
    返回:
        str: 匹配到的分科键，未命中时返回全科键。
    """
    keys = {item["key"] for item in _get_specialization_categories()}
    bucket = medical.state().doctor_specializations.get(role_key, {})
    for category_key, doctor_list in bucket.items():
        if category_key in keys and doctor_id in doctor_list:
            return category_key
    return medical_constant.SPECIALIZATION_GENERAL_KEY


def _bind_doctor_to_patient(
    patient: medical_patient.MedicalPatient | None,
    doctor_character: identity.Identity | None,
) -> None:
    """记录医生与病人的绑定关系，避免存在未同步的引用。

    参数:
        patient (Optional[medical_patient.MedicalPatient]): 需要绑定的病人对象。
        doctor_character (Optional[identity.Identity]): 即将接诊的医生对象。
    返回:
        None
    """

    # 缺少任一对象时无需处理绑定。
    if patient is None or doctor_character is None:
        return

    # 写入病人侧的绑定信息并同步医生的运行期字段。
    patient.assigned_doctor_id = doctor_character.cid
    chara_life.medical_patient_id.set(doctor_character.cid, patient.patient_id)


def _clear_doctor_patient_binding(
    patient: medical_patient.MedicalPatient | None,
    doctor_character: identity.Identity | None,
) -> None:
    """解除医生与病人的绑定，防止残留的旧引用。

    参数:
        patient (Optional[medical_patient.MedicalPatient]): 待解除绑定的病人。
        doctor_character (Optional[identity.Identity]): 目标医生对象。
    返回:
        None
    """

    # 清理病人侧的绑定标记，仅当确实指向该医生时才删除。
    if patient is not None:
        assigned = int(getattr(patient, "assigned_doctor_id", 0) or 0)
        if doctor_character is None or assigned == getattr(
            doctor_character, "cid", -1
        ):
            patient.assigned_doctor_id = 0

    # 将医生的运行期病人引用重置为 0，避免重复引用。
    if doctor_character is not None:
        chara_life.medical_patient_id.set(doctor_character.cid, 0)


def _patient_matches_specialization(
    patient: medical_patient.MedicalPatient | None,
    specialization_key: str,
) -> bool:
    """判断病人的生理系统是否满足医生分科要求。

    参数:
        patient (Optional[medical_patient.MedicalPatient]): 需要匹配的病人对象。
        specialization_key (str): 医生当前的分科键。
    返回:
        bool: True 表示病人满足分科要求。
    """

    # 无病人时直接视为不匹配。
    if patient is None:
        return False

    # 全科医生不限制分科，直接判定成功。
    if specialization_key == medical_constant.SPECIALIZATION_GENERAL_KEY:
        return True

    # 读取或解析病人关联的系统标签，便于后续复用。
    system_keys = set(getattr(patient, "system_keys", []) or [])
    if not system_keys:
        system_keys = clinic_patient_management._resolve_patient_system_keys(
            patient
        )
    return specialization_key in system_keys


def _is_patient_assignable(
    patient: medical_patient.MedicalPatient | None,
    doctor_id: int,
    specialization_key: str,
) -> bool:
    """综合判断病人当前是否可以分配给指定医生。

    参数:
        patient (Optional[medical_patient.MedicalPatient]): 候选病人对象。
        doctor_id (int): 医生的角色 ID。
        specialization_key (str): 医生所属的分科键。
    返回:
        bool: True 表示可以分配。
    """

    # 无病人或状态不在待诊集合中时直接失败。
    if (
        patient is None
        or patient.state not in medical_constant.ASSIGNABLE_PATIENT_STATE_SET
    ):
        return False

    # 已绑定其他医生的病人不能被抢占。
    assigned_doctor = int(getattr(patient, "assigned_doctor_id", 0) or 0)
    if assigned_doctor and assigned_doctor != doctor_id:
        return False

    # 最终根据医生的分科验证病人的系统标签。
    return _patient_matches_specialization(patient, specialization_key)


def assign_doctor_specialization(
    role_key: str,
    doctor_id: int,
    category_key: str,
) -> dict[str, Any]:
    """
    为指定岗位上当前在岗的医生设置分科，并重建该岗位的分科配置。

    目标医生须处于该岗位在岗列表，未知分科键回退至全科。重建时丢弃状态为 GONE 的
    条目，保留在岗与可返舰离舰（AWAY）医生的已选分科。

    参数:
        role_key (str): 门诊或住院岗位键。
        doctor_id (int): 目标医生角色编号。
        category_key (str): 目标分科键。
    返回:
        dict[str, Any]: 含 success 标记及岗位、分科名称或失败原因的结果字典。
    """
    if role_key not in medical_constant.SPECIALIZATION_ROLES:
        return {"success": False, "reason": "invalid_role"}

    if doctor_id not in medical_core.on_duty_doctors(role_key):
        return {"success": False, "reason": "doctor_not_in_role"}

    categories = _get_specialization_categories()
    category_keys = [item["key"] for item in categories]
    resolved_category = (
        category_key
        if category_key in category_keys
        else medical_constant.SPECIALIZATION_GENERAL_KEY
    )

    work_id = medical_core.ROLE_WORK[role_key]
    old_bucket = medical.state().doctor_specializations.get(role_key, {})
    placed = {
        cid: _resolve_doctor_specialization(role_key, cid)
        for ids in old_bucket.values()
        for cid in ids
        if work.lead_state(cid, work_id) is not work.LeadState.GONE
    }
    placed[doctor_id] = resolved_category
    bucket = {
        key: sorted(
            cid for cid, placed_key in placed.items() if placed_key == key
        )
        for key in category_keys
    }
    specializations = dict(medical.state().doctor_specializations)
    specializations[role_key] = bucket
    medical.state().doctor_specializations = specializations

    # 返回带有分科名称的结果字典供 UI 反馈。
    category_name = next(
        (
            item["name"]
            for item in categories
            if item["key"] == resolved_category
        ),
        resolved_category,
    )
    return {
        "success": True,
        "role": role_key,
        "category_key": resolved_category,
        "category_name": category_name,
        "doctor_id": doctor_id,
    }


def list_role_doctors(
    role_key: str,
) -> list[int]:
    """
    返回指定岗位当前在岗的医生编号列表，按角色编号升序排列。

    参数:
        role_key (str): 门诊或住院岗位键。
    返回:
        list[int]: 当前在岗医生角色编号升序列表。
    """
    return list(medical_core.on_duty_doctors(role_key))


def get_doctor_specialization_overview(
    role_key: str,
) -> list[dict[str, Any]]:
    """汇总指定角色下各分科的医生与能力信息。

    参数:
        role_key (str): 门诊或住院角色键。
    返回:
        List[Dict[str, Any]]: 每项包含分科名称、医生列表及能力统计。
    """
    # 验证角色键合法性。
    if role_key not in medical_constant.SPECIALIZATION_ROLES:
        return []

    categories = _get_specialization_categories()
    placed = {
        cid: _resolve_doctor_specialization(role_key, cid)
        for cid in medical_core.on_duty_doctors(role_key)
    }
    character_table = identity.table()

    overview: list[dict[str, Any]] = []
    for category in categories:
        # 从结构中取出该分类下的医生列表。
        doctor_ids = [
            cid for cid, key in placed.items() if key == category["key"]
        ]
        doctor_details: list[dict[str, Any]] = []
        total_level = 0
        total_adjust = 0.0
        total_bonus = 0.0
        for doctor_id in doctor_ids:
            # 汇总医生能力信息，用于统计与加成计算。
            character = character_table.get(doctor_id)
            if character is None:
                continue
            ability_level = int(medical_core.medical_level(doctor_id) or 0)
            ability_adjust = float(
                handle_ability.get_ability_adjust(ability_level)
            )
            bonus_multiplier = (
                1.0
                + ability_level
                * medical_constant.SPECIALIZATION_BONUS_PER_LEVEL
            )
            total_level += ability_level
            total_adjust += ability_adjust
            total_bonus += bonus_multiplier
            doctor_details.append(
                {
                    "id": doctor_id,
                    "name": getattr(character, "name", str(doctor_id)),
                    "ability_level": ability_level,
                    "ability_adjust": ability_adjust,
                    "bonus_multiplier": bonus_multiplier,
                }
            )

        average_bonus = (
            total_bonus / len(doctor_details) if doctor_details else 1.0
        )
        overview.append(
            {
                "category_key": category["key"],
                "category_name": category["name"],
                "system_id": category["system_id"],
                "doctor_ids": doctor_ids,
                "doctor_details": doctor_details,
                "doctor_count": len(doctor_details),
                "total_ability_level": total_level,
                "total_ability_adjust": total_adjust,
                "average_bonus_multiplier": average_bonus,
            }
        )

    return overview


def _resolve_specialization_bonus(
    role_key: str,
    doctor_character: identity.Identity | None,
    patient: medical_patient.MedicalPatient | None,
) -> tuple[str, bool, float]:
    """根据医生与病人信息计算分科加成。

    参数:
        role_key (str): 医生角色键。
        doctor_character (Optional[identity.Identity]): 实际医生对象。
        patient (Optional[medical_patient.MedicalPatient]): 当前诊治的病人。
    返回:
        Tuple[str, bool, float]: 分别为分科键、是否匹配、加成倍数。
    """
    # 缺少必要对象时直接返回无加成结果。
    if doctor_character is None or patient is None:
        return (medical_constant.SPECIALIZATION_GENERAL_KEY, True, 1.0)

    # 查找医生在当前角色下的分科。
    specialization_key = _resolve_doctor_specialization(
        role_key, doctor_character.cid
    )
    if specialization_key == medical_constant.SPECIALIZATION_GENERAL_KEY:
        return (specialization_key, True, 1.0)

    # 检查病人的病理系统是否与医生分科匹配。
    system_keys = clinic_patient_management._resolve_patient_system_keys(
        patient
    )
    if specialization_key not in system_keys:
        return (specialization_key, False, 1.0)

    # 按医生能力等级计算加成倍率。
    ability_level = int(medical_core.medical_level(doctor_character.cid) or 0)
    bonus_multiplier = (
        1.0
        + max(ability_level, 0)
        * medical_constant.SPECIALIZATION_BONUS_PER_LEVEL
    )
    return (specialization_key, True, bonus_multiplier)


def acquire_patient_for_doctor(
    doctor_character: identity.Identity | None,
) -> medical_patient.MedicalPatient | None:
    """为门诊医生选取待诊病人。

    参数:
        doctor_character (Optional[identity.Identity]): 待分配的医生对象。
    返回:
        Optional[medical_patient.MedicalPatient]: 分配到的病人对象，若无则为 None。
    """
    # --- 无医生对象时无法分配病人 ---
    if doctor_character is None:
        return None

    # --- 获取当日病人表 ---
    patient_table = medical.state().today
    if not patient_table:
        return None

    # --- 解析医生 ID 与分科信息，用于后续筛选 ---
    doctor_id = int(getattr(doctor_character, "cid", 0) or 0)
    specialization_key = _resolve_doctor_specialization(
        medical_constant.SPECIALIZATION_ROLE_CLINIC,
        doctor_id,
    )

    # --- 若医生已有绑定病人则尝试直接沿用 ---
    assigned_id = chara_life.medical_patient_id(doctor_character.cid)
    cached_patient = patient_table.get(assigned_id) if assigned_id else None
    if _is_patient_assignable(cached_patient, doctor_id, specialization_key):
        _bind_doctor_to_patient(cached_patient, doctor_character)
        return cached_patient
    if cached_patient is not None:
        _clear_doctor_patient_binding(cached_patient, doctor_character)

    # --- 根据分科与状态过滤可分配的病人列表 ---
    candidates: list[medical_patient.MedicalPatient] = [
        patient
        for patient in patient_table.values()
        if _is_patient_assignable(patient, doctor_id, specialization_key)
    ]
    if not candidates:
        return None

    # --- 按既定分诊策略选出最终病人并写回绑定 ---
    patient = clinic_patient_management.select_triage_candidate(candidates)
    if patient is None:
        return None
    _bind_doctor_to_patient(patient, doctor_character)
    return patient


def prepare_doctor_medical_behavior(
    doctor_character: identity.Identity | None,
    behavior_id: str | None,
) -> medical_patient.MedicalPatient | None:
    """为指定行为预先准备医生与病人的绑定关系。

    参数:
        doctor_character (Optional[identity.Identity]): 执行行为的医生对象。
        behavior_id (Optional[str]): 当前即将执行的行为 ID。
    返回:
        Optional[medical_patient.MedicalPatient]: 准备好的病人对象，若无则为 None。
    """
    # 缺少医生或行为标识时无需准备。
    if doctor_character is None or not behavior_id:
        return None

    # 根据行为类型路由到不同的病人获取流程。
    if behavior_id == constant.Behavior.CURE_PATIENT:
        return acquire_patient_for_doctor(doctor_character)
    if behavior_id == getattr(constant.Behavior, "WARD_ROUND", "ward_round"):
        return hospital_doctor_service._acquire_hospital_patient_for_doctor(
            doctor_character, require_surgery=False
        )
    if behavior_id == getattr(
        constant.Behavior, "PERFORM_SURGERY", "perform_surgery"
    ):
        return hospital_doctor_service._acquire_hospital_patient_for_doctor(
            doctor_character, require_surgery=True
        )
    return None


def _is_medical_doctor_candidate(
    character_id: int,
) -> bool:
    """判断指定角色是否可以被纳入医生候选。

    参数:
        character_id (int): 干员 ID。
    返回:
        bool: True 表示符合医生候选条件。
    """
    # 角色 ID 为 0 时必然不可用。
    if character_id == 0:
        return False

    if not identity.exists(character_id):
        return False

    # 仅允许空岗、门诊或住院岗位的干员。
    work_id = chara_life.work_type(character_id)
    clinic_work_id = medical_constant.MedicalDoctorProfession.CLINICIAN.value
    hospital_work_id = (
        medical_constant.MedicalDoctorProfession.HOSPITALIST.value
    )

    if work_id not in {0, clinic_work_id, hospital_work_id}:
        return False

    # 来访者无法被纳入医生队伍。
    if visitor.is_visitor(character_id):
        return False

    # 校验基础前提，确保干员满足正常工作条件。
    if not handle_premise.handle_normal_2(character_id):
        return False
    if not handle_premise.handle_normal_7(character_id):
        return False

    return True
