"""
npc_action_choice 的内核钩子：干员的 PickNextAction 与 StartAction 钩子
========================================================================
PickNextAction 输出钩子把干员的 Idle 换成 choose.choose 选出的行动；
StartAction 输入钩子（在开始门之外）在对应私有目标开始时清空 npc_ai.goal。
"""

from Script.Design import npc_ai_target_filter
from Script.Kernel import core
from Script.Modules.gameplay_resolution import actions
from Script.Modules.npc_action_choice import choose, goals


@core.on_load
@core.on_unload
def reset_target_filters() -> None:
    npc_ai_target_filter.clear_target_filters()


@core.output_hook(core.pick_next_action)
def pick_npc_action(idle: core.Action) -> core.Action:
    """
    干员选下一个行动
    Keyword arguments:
    idle -- 内层给出的行动
    Return arguments:
    Action -- 选出的行动
    """
    if idle.who == actions.PLAYER:
        return idle
    return choose.choose(int(idle.who))


@core.input_hook(core.start_action)
def consume_goal(act: core.Action) -> tuple[core.Action]:
    """
    StartAction 输入钩子（在开始门之外）：消费与当前私有目标匹配的干员行动
    Keyword arguments:
    act -- 即将开始的行动
    Return arguments:
    tuple[core.Action] -- 原样交给内层的行动
    """
    if act.who == actions.PLAYER:
        return (act,)
    who = int(act.who)
    expected = goals.action_for(who)
    if (
        expected is not None
        and act.action_id == expected.action_id
        and act.duration == expected.duration
        and core.same_json(
            core.frozen(act.action_data), core.frozen(expected.action_data)
        )
    ):
        goals.drop(who)
    return (act,)
