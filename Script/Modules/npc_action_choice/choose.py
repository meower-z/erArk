"""
npc_action_choice 的选择：干员选下一个行动
==========================================
choose 依次检查私有干员目标（goals）、强制跟随（is_follow == 2），
再由 handle_npc_ai.choose_state_machine 按目标与前提选出状态机。
选择只读不写；行动开始时由 gameplay_resolution 与 npc_hook 写入并消费私有目标。
"""

from typing import cast

from plugins import npc_decision_registry
from Script.Core import constant
from Script.Design import character_move, handle_npc_ai, handle_state_machine
from Script.Kernel import core
from Script.Modules.domains import activity, flags
from Script.Modules.gameplay_resolution import actions, intent
from Script.Modules.npc_action_choice import goals
from Script.StateMachine import default as state_machines

MACHINES = state_machines
""" 状态机模块：导入本模块时一并导入，它的装饰器 add_state_machine 把各状态机登记进 handle_state_machine.plans """

TICK_MINUTES = 5
""" Tick 的间隔分钟数 """

_DEFAULT_CHOOSE_STATE_MACHINE = handle_npc_ai.choose_state_machine


def _forced_follow_action(character_id: int) -> core.Action | None:
    """
    强制跟随模式（is_follow == 2）下的干员行动：同场景时跟随 1 分钟，否则寻路走向玩家
    Keyword arguments:
    character_id -- 干员角色id
    Return arguments:
    core.Action | None -- 跟随或移动行动，不处于强制跟随时为 None
    """
    if flags.get(character_id, "is_follow") != 2:
        return None
    if activity.position(character_id) == activity.position(0):
        return intent.behavior_action(
            character_id,
            {
                "behavior_id": constant.Behavior.FOLLOW,
                "minutes": 1,
                "target": character_id,
                "state": constant.CharacterStatus.STATUS_FOLLOW,
            },
        )
    _move_type, _path, move_path, move_time = character_move.character_move(
        character_id, activity.position(0)
    )
    return intent.behavior_action(
        character_id,
        {
            "behavior_id": constant.Behavior.MOVE,
            "minutes": move_time,
            "target": character_id,
            "state": constant.CharacterStatus.STATUS_FOLLOW,
            "fields": {
                "behavior.move_target": tuple(str(part) for part in move_path)
            },
        },
    )


def _action_for_decision(
    decision_id: npc_decision_registry.DecisionId, character_id: int
) -> core.Action:
    if npc_decision_registry.has_builder(decision_id):
        plan = npc_decision_registry.build_decision(
            decision_id, str(character_id)
        )
        if plan is None:
            return blank(character_id)
        return core.Action(
            str(character_id),
            plan.action_id,
            cast(core.JSON, plan.action_data),
            core.world().clock,
            max(1, plan.duration),
        )
    if type(decision_id) is int:
        return handle_state_machine.plan_of(decision_id, character_id).action()
    return blank(character_id)


def choose(character_id: int) -> core.Action:
    """
    干员选下一个行动，只读状态
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    Action -- 选出的行动；没有可选的行动时为发呆到下一次 Tick
    """
    goal_action = goals.action_for(character_id)
    if goal_action is not None:
        return goal_action
    follow_action = _forced_follow_action(character_id)
    if follow_action is not None:
        return follow_action
    decision_id: npc_decision_registry.DecisionId | None
    if handle_npc_ai.choose_state_machine is _DEFAULT_CHOOSE_STATE_MACHINE:
        decision_id = handle_npc_ai.choose_decision(character_id)
    else:
        decision_id = handle_npc_ai.choose_state_machine(character_id)
    if decision_id is None:
        return blank(character_id)
    return _action_for_decision(decision_id, character_id)


def blank(character_id: int) -> core.Action:
    """
    发呆到下一次 Tick（上一次 Tick 之后 5 分钟），至少 1 分钟
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    Action -- 发呆的行动
    """
    clock = core.clock()
    ticked = actions.ticked(at_boundary=True)
    return intent.behavior_action(
        character_id,
        {
            "behavior_id": constant.Behavior.SHARE_BLANKLY,
            "minutes": max(1, ticked + TICK_MINUTES - clock),
            "target": character_id,
            "state": constant.CharacterStatus.STATUS_ARDER,
        },
    )
