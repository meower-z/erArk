"""
成人用品商店服务（item_shop_service）
=====================================
提供成人用品商店的道具购买结算、堆叠上限与粉红凭证校验，以及「购买道具」类成就结算。
本模块不导入界面模块，供成人用品商店面板（h_item_shop_panel）调用。
"""

import enum
from dataclasses import dataclass
from types import FunctionType

from Script.Config import game_config
from Script.Core import get_text
from Script.Modules.domains import achievement, inventory, modes, warehouse
from Script.Modules.gameplay_resolution import achievement_service

_: FunctionType = get_text._
""" 本地化翻译函数。 """
STACK_CAP = 99
""" 单种道具在玩家背包中的最大堆叠数量（99）。 """


class BuyOutcome(enum.Enum):
    """单次商店购买结算结果的枚举。"""

    BOUGHT = "bought"
    """ 粉红凭证充足或处于调试模式，已增加道具、扣除凭证并记录购买编号。 """
    AT_CAP = "at_cap"
    """ 凭证不足且非调试模式，玩家当前持有该道具数量已达堆叠上限。 """
    NO_FUNDS = "no_funds"
    """ 凭证不足、非调试模式且未达堆叠上限，未写入背包与凭证数据。 """


@dataclass(frozen=True, slots=True)
class Purchase:
    """单次购买结算返回的不可变结果对象。"""

    outcome: BuyOutcome
    """ 本次购买的判定结果。 """
    price: int
    """ 本次购买计算出的粉红凭证总价（单价乘以数量）。 """
    achievements: tuple[int, ...]
    """ 本次结算新解锁的「购买道具」类成就编号元组。 """


def buy(item_id: int, number: int = 1) -> Purchase:
    """
    为玩家（角色 0）执行一次成人用品商店购买结算，各分支末尾均结算「购买道具」类成就。
    当仓库资源 4（粉红凭证）不小于总价或处于调试模式时，按上限 STACK_CAP 增加道具、
    扣除总价并将道具编号追加到 buy_item_count_list。
    否则不写入背包与资源，按当前持有数是否等于 STACK_CAP 返回 AT_CAP 或 NO_FUNDS。
    Keyword arguments:
    item_id -- int，道具在 config_item 中的编号
    number -- int，购买数量，默认为 1
    Return arguments:
    Purchase -- 包含判定结果、总价与本次新解锁成就编号元组的结果对象
    """
    price = game_config.config_item[item_id].price * number
    if warehouse.amount(4) >= price or modes.debug():
        inventory.add_item(0, item_id, number, max=STACK_CAP)
        warehouse.add(4, -price)
        achievement.append("buy_item_count_list", item_id)
        outcome = BuyOutcome.BOUGHT
    elif inventory.items(0)[item_id] == STACK_CAP:
        outcome = BuyOutcome.AT_CAP
    else:
        outcome = BuyOutcome.NO_FUNDS
    unlocked = achievement_service.settle_by_type(_("购买道具"))
    return Purchase(outcome, price, tuple(unlocked))
