"""
食堂与进食服务（canteen_service）
=================================
提供将玩家背包中的正常调味食物放入食堂取餐区，以及进食与饮用阻断判定的逻辑。
本模块不直接导入界面模块，供指令处理入口与食物背包面板调用。
提示文本装入纯提示 StoryPayload 经 narrative_hooks 发出。
"""

from dataclasses import dataclass
from types import FunctionType
from typing import Literal

from plugins import premise_registry
from Script.Core import constant_promise, get_text
from Script.Design import handle_premise
from Script.Modules.domains import activity, identity, inventory, kitchen
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Protocol.narrative_payloads import StoryPayload, Text

_: FunctionType = get_text._
""" 翻译api """
EatKind = Literal["eat", "drink"]
""" 进食查询类别字面量，取 "eat"（食用）或 "drink"（饮用）。 """
BlockReason = Literal["full", "not_thirsty", "unconscious", "no_target"]
""" 进食阻断码字面量，取 "full"、"not_thirsty"、"unconscious" 或 "no_target"。 """


@dataclass(frozen=True, slots=True)
class EatBlock:
    """进食阻断结果，记录受阻角色编号 who 与阻断码 reason。"""

    who: int
    """ 受阻角色编号，无交互目标时为 0（玩家），有目标时为交互对象编号。 """
    reason: BlockReason
    """ 无法进食或饮用的阻断码。 """


def eat_block(kind: EatKind | None, special: bool) -> EatBlock | None:
    """
    判定角色 0 或其当前交互目标能否进食或饮用，并在受阻时返回阻断结果。
    函数依次检查特殊调味无目标、不饿、不渴与普通食物下的目标意识状态。
    Keyword arguments:
    kind -- EatKind | None，进食类别（"eat"、"drink" 或 None）
    special -- bool，是否为特殊调味食物
    Return arguments:
    EatBlock | None -- 受阻时返回对应的 EatBlock，允许进食或饮用时返回 None
    """
    who = activity.target(0)
    if special and who == 0:
        return EatBlock(0, "no_target")
    if (
        kind == "eat"
        and premise_registry.has_premise(constant_promise.Premise.HUNGER_LE_79)
        and handle_premise.handle_premise(
            constant_promise.Premise.HUNGER_LE_79, who
        )
    ):
        return EatBlock(who, "full")
    if kind == "drink" and not handle_premise.handle_urinate_le_49(who):
        return EatBlock(who, "not_thirsty")
    if who != 0 and not special and not handle_premise.handle_t_normal_6(0):
        return EatBlock(who, "unconscious")
    return None


def put_selfmade_food_in() -> None:
    """
    将角色 0 背包中正常调味的食物放入食堂取餐区。
    函数按背包顺序取出 special_seasoning 为 0 的食物，将其上架到对应食谱编号的食堂货架。
    其他调味类型的食物留在背包中。
    开场提示与逐份上架提示按文本宽度装入同一个纯提示 StoryPayload 发出。
    Keyword arguments:
    无
    Return arguments:
    None -- 无返回值，直接更新玩家食物背包与食堂货架
    """
    character_data: identity.Identity = identity.of(0)

    id_list_normal = []
    for i, food_data in inventory.foods(0).items():
        if food_data.special_seasoning == 0:
            id_list_normal.append(i)

    if len(id_list_normal):
        info_draw_text = _(
            "{0}开始将身上没有调味的食物放进食堂取餐区里\n"
        ).format(character_data.name)
    else:
        info_draw_text = _("{0}身上没有正常调味的食物\n").format(
            character_data.name
        )
    texts = [info_draw_text]
    for uid in id_list_normal:
        food_data = inventory.foods(0)[uid]
        recipes_id = str(food_data.recipe)
        kitchen.stock(recipes_id, inventory.take_food(0, uid))
        texts.append(_("{0}已放入食堂\n").format(food_data.name))
    notice = tuple(Text(text, use_text_width=True) for text in texts)
    narrative_hooks.emit_story(StoryPayload(notice=notice))
