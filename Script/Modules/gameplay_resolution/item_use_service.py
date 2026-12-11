"""
道具使用服务（item_use_service）
================================
提供玩家（角色 0）使用药剂与消耗品的状态结算逻辑，
涵盖药剂效果分派、消耗品可直接使用判定以及扣减与改名写入。
本模块不导入界面模块，供道具背包面板（see_item_info_panel）调用。
"""

import enum
from dataclasses import dataclass

from Script.Config import game_config
from Script.Core import num
from Script.Modules.domains import h_meters, identity, inventory, needs
from Script.Modules.domains import player_ability

RENAME_CARD = 161
""" 改名卡在 config_item 中的道具编号（161）。 """


class DrugEffect(enum.Enum):
    """药剂使用后的效果分类枚举。"""

    GIFT_ONLY = "gift_only"
    """ 标签为 npc_use 的赠礼药剂，不消耗道具且不修改状态。 """
    SANITY = "sanity"
    """ 编号不大于 3 的理智恢复剂，按配置上限恢复玩家理智值。 """
    SEMEN = "semen"
    """ 编号 11 的精力剂，按最大精液量百分比恢复玩家精液量。 """
    NOT_DRUNK = "not_drunk"
    """ 编号 12 的解酒药在玩家未醉酒时使用，已退还道具且不修改醉酒值。 """
    SOBERED = "sobered"
    """ 编号 12 的解酒药在玩家醉酒时使用，按当前醉酒值衰减后降低醉酒值。 """
    GREW = "grew"
    """ 编号 16 的阴茎增大药，玩家 jj_size 加 1 且上限为 3。 """
    SHRANK = "shrank"
    """ 其余药剂分支（如编号 17），玩家 jj_size 减 1 且下限为 0。 """


@dataclass(frozen=True, slots=True)
class DrugUse:
    """单次药剂结算结果的不可变数据对象。"""

    effect: DrugEffect
    """ 本次药剂结算命中的效果分类。 """
    amount: int = 0
    """ 展示数值：SANITY、SEMEN 为配置 effect，SOBERED 为醉酒减少量，其余为 0。 """


def use_drug(item_id: int) -> DrugUse:
    """
    按道具配置为玩家（角色 0）执行一次药剂使用结算，调用时延迟导入 drunk_sex_common。
    标签为 npc_use 时直接返回 GIFT_ONLY 且不写状态。
    其余药剂先扣减 1 个道具，再按编号执行理智恢复、精液按上限比例恢复、
    解酒（未醉时退还道具）或 jj_size 增减（范围 0 至 3）。
    Keyword arguments:
    item_id -- int，药剂在 config_item 中的道具编号
    Return arguments:
    DrugUse -- 结算命中的效果分类及对应的展示数值
    """
    from Script.System.Sex_System import drunk_sex_common

    item = game_config.config_item[item_id]
    effect = item.effect
    if item.tag == "npc_use":
        return DrugUse(DrugEffect.GIFT_ONLY)
    inventory.add_item(0, item_id, -1)
    if item_id <= 3:
        needs.add(
            0,
            "sanity",
            num.from_int(effect),
            max=num.from_int(needs.of(0)["sanity_max"]),
        )
        return DrugUse(DrugEffect.SANITY, effect)
    if item_id == 11:
        semen_max = h_meters.of(0)["semen_max"]
        h_meters.add(
            0,
            "semen",
            num.from_int(int(semen_max * (effect / 100))),
            max=num.from_int(semen_max),
        )
        return DrugUse(DrugEffect.SEMEN, effect)
    if item_id == 12:
        if drunk_sex_common.get_drunk_level(0)[0] == 0:
            inventory.add_item(0, item_id, 1)
            return DrugUse(DrugEffect.NOT_DRUNK)
        effect = int(
            effect * (1 - (num.to_float(needs.of(0)["drunk"]) / 100) * 0.7)
        )
        needs.add(0, "drunk", num.from_int(-effect), min=num.from_int(0))
        return DrugUse(DrugEffect.SOBERED, effect)
    size = player_ability.get(0, "jj_size")
    if item_id == 16:
        player_ability.set(0, jj_size=min(size + 1, 3))
        return DrugUse(DrugEffect.GREW)
    player_ability.set(0, jj_size=max(size - 1, 0))
    return DrugUse(DrugEffect.SHRANK)


def can_use_directly(item_id: int) -> bool:
    """
    判断消耗品是否允许在道具背包中直接使用。
    道具配置标签不为 SP_use 时返回 True。
    Keyword arguments:
    item_id -- int，道具在 config_item 中的编号
    Return arguments:
    bool -- 允许直接使用时返回 True，标签为 SP_use 时返回 False
    """
    return game_config.config_item[item_id].tag != "SP_use"


def use_consumable(item_id: int, new_name: str | None = None) -> None:
    """
    扣除玩家（角色 0）1 个指定消耗品，并在提供新名称时更新玩家姓名。
    Keyword arguments:
    item_id -- int，消耗品在 config_item 中的编号
    new_name -- str | None，非 None 时写入的玩家新姓名，默认为 None
    Return arguments:
    None -- 无返回值，直接更新背包与角色身份数据
    """
    inventory.add_item(0, item_id, -1)
    if new_name is not None:
        identity.update(0, name=new_name)
