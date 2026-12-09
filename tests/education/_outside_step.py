"""
教育测试单步外自动提交键集合
============================
供 tests/education/_bootstrap.py 登记允许在内核单步之外自动套用到内核状态的键集合，
同时保持零配置载入副作用，便于快速层单元测试直接验证教育测试的同步链路。
"""

from Script.Modules.domains import (
    activity,
    body_manage,
    chara_key,
    education,
    growth,
    inventory,
    pregnancy,
    roster,
    status,
    wardrobe,
)
from plugins import character_location


def outside_step_keys() -> frozenset[str]:
    """
    返回教育测试允许在内核单步之外自动套用的 working 键集合
    Return arguments:
    frozenset[str] -- 允许自动提交的全局键与角色键集合
    """
    return frozenset(
        {
            *education.KEYS,
            *roster.KEYS,
            pregnancy.KEY,
            growth.KEY,
            status.KEY,
            inventory.ITEMS,
            inventory.FOODS,
            wardrobe.KEY,
            body_manage.KEY,
            *chara_key.BY_KEY,
            *activity.KEYS,
            character_location.LOCATION_KEY,
        }
    )
