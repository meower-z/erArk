"""
gameplay_resolution 的干员强制约束钩子
======================================
在 PickNextAction 上截下带有 npc.constraint 的干员选择，并按封闭变体构造对应内核行动；
在 StartAction 上（开始门之前）消费已开始的约束，使替换或移除 npc_action_choice 时
所有强制玩法约束（等待保持、离场结束H、被吵醒、目击H、拉听课、群交、监狱长助手）均保持生效。
"""

from typing import cast

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.domains import npc_constraints
from Script.Modules.gameplay_resolution import (
    actions,
    hidden_sex_service,
    intent,
)
from plugins import walking_movement, working_buffer as working


def action_for(
    who: int, game: core.GameState | None = None
) -> core.Action | None:
    """
    将干员当前的强制玩法约束转换为内核行动，无约束时返回 None
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    core.Action | None -- 对应内核行动或 None
    """
    record = npc_constraints.get(who, game)
    if record is None:
        return None
    kind = str(record["kind"])
    if kind == npc_constraints.WAIT_HOLD:
        chosen: intent.Intent = {
            "behavior_id": constant.Behavior.WAIT,
            "minutes": cast(int, record["minutes"]),
            "state": constant.CharacterStatus.STATUS_WAIT,
        }
        if "target" in record:
            chosen["target"] = cast(int, record["target"])
            chosen["deferred"] = True
        return intent.behavior_action(who, chosen)
    if kind == npc_constraints.H_EXIT:
        return intent.behavior_action(
            who,
            {
                "behavior_id": constant.Behavior.END_H,
                "minutes": 1,
                "state": constant.CharacterStatus.STATUS_END_H,
            },
        )
    if kind == npc_constraints.GROUP_SEX_TIRED_EXIT:
        return intent.behavior_action(
            who,
            {
                "behavior_id": constant.Behavior.GROUP_SEX_NPC_HP_0_END,
                "minutes": cast(int, record["minutes"]),
                "target": cast(int, record["target"]),
                "deferred": True,
            },
        )
    if kind == npc_constraints.WAKE_BY_NOISE:
        return intent.behavior_action(
            who,
            {
                "behavior_id": constant.Behavior.WAKE_UP_BY_NOISE,
                "minutes": 1,
                "target": cast(int, record["source"]),
                "state": constant.CharacterStatus.STATUS_WAKE_UP_BY_NOISE,
                "deferred": True,
            },
        )
    if kind == npc_constraints.DISCOVERY_CHECK:
        return intent.behavior_action(
            who,
            {
                "behavior_id": constant.Behavior.WAIT,
                "minutes": 1,
                "state": constant.CharacterStatus.STATUS_WAIT,
            },
            kind=hidden_sex_service.DISCOVERY,
        )
    if kind == npc_constraints.DISCOVERY_REACTION:
        return intent.behavior_action(
            who,
            {
                "behavior_id": str(record["behavior_id"]),
                "minutes": cast(int, record["minutes"]),
            },
        )
    if kind == npc_constraints.CLASS_PULL:
        chosen = {
            "behavior_id": constant.Behavior.ATTENT_CLASS,
            "minutes": cast(int, record["minutes"]),
        }
        if record["with_status"]:
            chosen["state"] = constant.CharacterStatus.STATUS_ATTENT_CLASS
        return intent.behavior_action(who, chosen)
    if kind == npc_constraints.GROUP_SEX_JOIN:
        return intent.behavior_action(
            who,
            {
                "behavior_id": constant.Behavior.JOIN_GROUP_SEX,
                "minutes": cast(int, record["minutes"]),
            },
        )
    if kind == npc_constraints.WARDEN_ASSIST:
        behavior_id = str(record["behavior_id"])
        return intent.behavior_action(
            who,
            {
                "behavior_id": behavior_id,
                "minutes": cast(int, record["minutes"]),
                "target": cast(int, record["target"]),
                "state": behavior_id,
                "deferred": True,
            },
        )
    raise ValueError(f"未知干员约束类型: {kind!r}")


@core.input_hook(core.pick_next_action)
def pick_constraint(
    who: str,
) -> tuple[str] | core.Intercept[core.Action]:
    """
    PickNextAction 输入钩子：干员带有强制玩法约束时截下选择并交回对应行动
    Keyword arguments:
    who -- 角色键
    Return arguments:
    tuple[str] | core.Intercept[core.Action] -- 截下行动或原样交内层
    """
    if who == actions.PLAYER:
        return (who,)
    chosen = action_for(int(who))
    if chosen is None:
        return (who,)
    return core.Intercept(chosen)


@core.input_hook(core.start_action)
def consume_constraint(act: core.Action) -> tuple[core.Action]:
    """
    StartAction 输入钩子（在开始门之外）：消费与当前约束匹配的干员行动
    Keyword arguments:
    act -- 即将开始的行动
    Return arguments:
    tuple[core.Action] -- 原样交给内层的行动
    """
    if (
        act.who == actions.PLAYER
        or act.action_id == walking_movement.WALK_ACTION_ID
    ):
        return (act,)
    who = int(act.who)
    expected = action_for(who)
    if (
        expected is not None
        and act.action_id == expected.action_id
        and act.duration == expected.duration
        and working.same(
            core.frozen(act.action_data), core.frozen(expected.action_data)
        )
    ):
        npc_constraints.clear(who)
    return (act,)
