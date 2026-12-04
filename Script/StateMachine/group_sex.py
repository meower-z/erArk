"""群交与性技实操课邀请相关状态机：受邀前往玩家所在地点"""

from Script.Core import constant
from Script.Design import handle_state_machine
from Script.Modules.domains import activity
from Script.Modules.npc_action_choice import choice


@handle_state_machine.add_state_machine(
    constant.StateMachine.GO_TO_JOIN_GROUP_SEX
)
def character_go_to_join_group_sex(character_id: int) -> choice.Plan:
    """
    受邀前往玩家所在地点加入群交或性技实操课：可达时走一段移动，不可达时原地等待 5 分钟
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    choice.Plan -- 选出的移动或等待计划
    """
    plan = handle_state_machine.new_plan(character_id)
    if plan.move(activity.position(0)):
        plan.set("action_info.follow_wait_time", 0)
        plan.kind("move_leg")
    else:
        plan.set("behavior.duration", 5)
    return plan
