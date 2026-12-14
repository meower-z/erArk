"""食堂指令相关的前提处理函数"""

from Script.Core import constant_promise
from Script.Design.handle_premise.handle_premise_place import (
    handle_in_take_food,
)
from Script.Design.handle_premise.premise_registry import (
    add_premise,
    resolve_premise,
)


@add_premise(constant_promise.Premise.NOT_IN_CLOSED_CANTEEN)
def handle_not_in_closed_canteen(character_id: int) -> int:
    """校验角色不在已关闭的食堂取餐区，食堂启用或不在取餐区时返回 1。"""
    if handle_in_take_food(character_id):
        enabled = resolve_premise(constant_promise.Premise.CANTEEN_ENABLED)
        if enabled is None or not enabled(character_id):
            return 0
    return 1
