"""
npc_action_choice 的选择：干员选下一个行动
==========================================
choose 依次检查私有干员目标（goals）、强制跟随（is_follow == 2）、受邀前往群交
（go_to_join_group_sex），再由 handle_npc_ai.choose_state_machine 按目标与前提选出状态机。
选择只读不写；行动开始时由 gameplay_resolution 与 npc_hook 写入并消费私有目标。
"""

from Script.Core import constant
from Script.Design import character_move, handle_npc_ai, handle_state_machine
from Script.Kernel import core
from Script.Modules.domains import activity, flags
from Script.Modules.gameplay_resolution import actions, intent
from Script.Modules.npc_action_choice import choice, goals
from Script.StateMachine import default as state_machines

MACHINES = state_machines
""" 状态机模块：导入本模块时一并导入，它的装饰器 add_state_machine 把各状态机登记进 handle_state_machine.plans """

TICK_MINUTES = 5
""" Tick 的间隔分钟数 """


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


def _group_sex_invite_action(character_id: int) -> core.Action | None:
    """
    受邀前往加入群交（go_to_join_group_sex）且尚未抵达玩家场景时的行动：寻路前往玩家，无路时等待 5 分钟
    Keyword arguments:
    character_id -- 干员角色id
    Return arguments:
    core.Action | None -- 移动或等待行动，不满足条件时为 None
    """
    if (
        not flags.get(character_id, "go_to_join_group_sex")
        or flags.get(character_id, "is_h")
        or activity.position(character_id) == activity.position(0)
    ):
        return None
    to_dr = activity.position(0)
    minutes = choice.route_minutes(character_id, to_dr)
    if minutes > 0:
        return intent.behavior_action(
            character_id,
            {
                "behavior_id": constant.Behavior.MOVE,
                "minutes": minutes,
                "fields": {"action_info.follow_wait_time": 0},
                "move": {"to": list(to_dr), "show": True},
            },
        )
    return intent.behavior_action(
        character_id,
        {
            "behavior_id": constant.Behavior.WAIT,
            "minutes": 5,
            "state": constant.CharacterStatus.STATUS_WAIT,
        },
    )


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
    invite_action = _group_sex_invite_action(character_id)
    if invite_action is not None:
        return invite_action
    state_machine_id = handle_npc_ai.choose_state_machine(character_id)
    if state_machine_id is None:
        return blank(character_id)
    return handle_state_machine.plan_of(state_machine_id, character_id).action()


def blank(character_id: int) -> core.Action:
    """
    发呆到下一次 Tick（上一次 Tick 之后 5 分钟），至少 1 分钟
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    Action -- 发呆的行动
    """
    game = core.state()
    ticked = game.data.get(actions.TICKED)
    if not isinstance(ticked, int):
        ticked = game.clock
    return intent.behavior_action(
        character_id,
        {
            "behavior_id": constant.Behavior.SHARE_BLANKLY,
            "minutes": max(1, ticked + TICK_MINUTES - game.clock),
            "target": character_id,
            "state": constant.CharacterStatus.STATUS_ARDER,
        },
    )
