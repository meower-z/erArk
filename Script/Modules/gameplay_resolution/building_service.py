"""
基建设施服务（building_service）
================================
提供基地设施升级条件校验与升级执行，以及贸易区子设施修建判定、候选列表与修建结算。
本模块不导入界面模块，供基建界面面板（building_panel）调用。
"""

import enum
from dataclasses import dataclass
from types import FunctionType

from Script.Config import game_config
from Script.Core import get_text
from Script.Modules.domains import economy, facility, warehouse

_: FunctionType = get_text._
""" 本地化翻译函数。 """
CENTER = 0
""" 控制中枢在 config_facility 中的设施编号（0）。 """
TRADE = 11
""" 贸易区在 config_facility 中的设施编号（11）。 """
TOP_LEVEL = 5
""" 基地设施的最高等级（5）。 """
SHOP_IDS = range(150, 170)
""" 贸易区商店子设施在 config_facility_open 中的候选编号区间（150 至 169）。 """


class Blocker(enum.Enum):
    """阻止设施升级的前置条件枚举。"""

    MAX_LEVEL = "max_level"
    """ 设施当前已达最高等级 TOP_LEVEL，无法继续升级。 """
    NO_MONEY = "no_money"
    """ 仓库资源 1（龙门币）数量低于下一等级所需升级费用。 """
    NEEDS_CENTER = "needs_center"
    """ 非控制中枢设施的下一等级高于控制中枢当前等级加 1。 """


@dataclass(frozen=True, slots=True)
class LevelUp:
    """单次设施升级结算返回的不可变结果对象。"""

    blockers: tuple[Blocker, ...]
    """ 阻止本次升级的前置条件元组，为空表示升级已执行。 """
    name: str
    """ 该设施在 config_facility_effect 中的名称。 """
    level: int
    """ 本次调用结束后的设施当前等级。 """


@dataclass(frozen=True, slots=True)
class ShopBuild:
    """单次贸易区子设施修建返回的不可变结果对象。"""

    built: bool
    """ 修建是否执行，为 True 表示已开放房间并登记商店名。 """
    name: str
    """ 目标子设施在 config_facility_open 中的名称。 """


def _facility(effect_cid: int) -> int:
    """
    按设施效果配置的名称反查对应的设施编号。
    Keyword arguments:
    effect_cid -- int，设施在 config_facility_effect 中的效果编号
    Return arguments:
    int -- config_facility 中名称匹配的设施编号
    """
    name = game_config.config_facility_effect[effect_cid].name
    return next(
        cid
        for cid, data in game_config.config_facility.items()
        if data.name == name
    )


def blockers(effect_cid: int) -> tuple[Blocker, ...]:
    """
    检查指定设施效果项当前不能升级的原因，不修改游戏状态。
    当前等级等于 TOP_LEVEL 时返回单元素元组 (Blocker.MAX_LEVEL,)。
    其余等级按顺序检查仓库龙门币是否不足，以及非控制中枢的下一等级是否高于中枢等级加 1。
    返回空元组表示满足升级条件。
    Keyword arguments:
    effect_cid -- int，当前等级对应的设施效果编号
    Return arguments:
    tuple[Blocker, ...] -- 阻止升级的原因元组，为空时允许升级
    """
    if game_config.config_facility_effect[effect_cid].level == TOP_LEVEL:
        return (Blocker.MAX_LEVEL,)
    after = game_config.config_facility_effect[effect_cid + 1]
    found = []
    if warehouse.amount(1) < after.money_use:
        found.append(Blocker.NO_MONEY)
    center = facility.level(CENTER)
    if _facility(effect_cid) != CENTER and after.level > center + 1:
        found.append(Blocker.NEEDS_CENTER)
    return tuple(found)


def level_up(effect_cid: int) -> LevelUp:
    """
    校验前置条件并执行一次设施升级。
    blockers(effect_cid) 为空时扣除下一等级所需龙门币，
    并调用 facility.raise_level 将对应设施升 1 级。
    存在阻断原因时不写入游戏状态。
    Keyword arguments:
    effect_cid -- int，当前等级对应的设施效果编号
    Return arguments:
    LevelUp -- 包含阻断原因元组、设施名称与调用后设施等级的结果对象
    """
    cid = _facility(effect_cid)
    found = blockers(effect_cid)
    if not found:
        after = game_config.config_facility_effect[effect_cid + 1]
        warehouse.add(1, -after.money_use)
        facility.raise_level(cid, facility.level(cid) + 1)
    name = game_config.config_facility_effect[effect_cid].name
    return LevelUp(found, name, facility.level(cid))


def can_build_shop() -> bool:
    """
    判断贸易区当前是否仍有可修建子设施的名额。
    当贸易区等级低于 TOP_LEVEL 且已开放商店数小于当前等级效果名额时返回 True。
    Return arguments:
    bool -- 允许继续修建贸易区子设施时返回 True，否则返回 False
    """
    slots = facility.effect(game_config.config_facility[TRADE].name)
    return (
        facility.level(TRADE) < TOP_LEVEL and len(economy.shops_open()) < slots
    )


def buildable_shops() -> tuple[int, ...]:
    """
    按 SHOP_IDS 顺序列出贸易区当前允许修建的子设施开放编号。
    过滤未配置、已开放、名称已在已开放商店列表中的项，
    以及贸易区等级未满 3 级时的娱乐设施和未满 4 级时的酒店。
    Return arguments:
    tuple[int, ...] -- 按编号升序排列的可修建子设施开放编号元组
    """
    level = facility.level(TRADE)
    locked = {_("娱乐设施"): level < 3, _("酒店"): level < 4}
    found = []
    for open_cid in SHOP_IDS:
        data = game_config.config_facility_open.get(open_cid)
        if data is None or facility.is_open(open_cid):
            continue
        if data.name in economy.shops_open() or locked.get(data.info, False):
            continue
        found.append(open_cid)
    return tuple(found)


def build_trade(open_cid: int) -> ShopBuild:
    """
    校验名额与候选项并修建指定的贸易区子设施。
    当 can_build_shop() 为 True 且 open_cid 在 buildable_shops() 中时，
    开放该子设施并将其名称写入已开放商店列表。
    任一条件不满足时不写入游戏状态并返回 built=False。
    Keyword arguments:
    open_cid -- int，子设施在 config_facility_open 中的开放编号
    Return arguments:
    ShopBuild -- 包含修建是否执行与子设施名称的结果对象
    """
    name = game_config.config_facility_open[open_cid].name
    if not can_build_shop() or open_cid not in buildable_shops():
        return ShopBuild(False, name)
    facility.set_open(open_cid, True)
    economy.open_shop(name)
    return ShopBuild(True, name)
