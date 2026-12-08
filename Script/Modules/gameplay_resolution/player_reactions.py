"""
gameplay_resolution 的玩家 0 待续行动钩子
========================================
在 PickNextAction 上（位于 tk_ui.player_hook 之外）按固定优先级截下玩家 0 的待续行动：
1. 源石技艺中断解除（解除催眠优先于解除时停）；
2. 强制退出与反应（被吵醒、无意识H两步退出、H/群交结束、群交转普通H）；
3. 定时等待、脚本行为队列、寻路路段与指令后续。
在 StartAction 上（位于 start_gate 之外）消费匹配的待续槽位，确保经开始门回退发呆时亦不会循环重选。
"""

from collections.abc import Mapping, Sequence
from typing import cast

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.domains import player_pending
from Script.Modules.gameplay_resolution import actions, intent, starts
from plugins import working_buffer as working

TARGET_WAIT = "target_wait"
""" 玩家指令后续开始时要求交互对象一起等待的 args 键名 """

UNCONSCIOUS_REACTION_STATUS: Mapping[str, int] = {
    constant.Behavior.LOW_OBSCENITY_ANUS: (
        constant.CharacterStatus.STATUS_LOW_OBSCENITY_ANUS
    ),
    constant.Behavior.HIGH_OBSCENITY_ANUS: (
        constant.CharacterStatus.STATUS_HIGH_OBSCENITY_ANUS
    ),
    constant.Behavior.DO_H_FAIL: constant.CharacterStatus.STATUS_DO_H_FAIL,
}
""" 无意识H退出第一步反应行为id到角色状态码的映射 """

PRIORITY_ORDER: tuple[str, ...] = (
    player_pending.ARTS_HYPNOSIS_CANCEL,
    player_pending.ARTS_TIME_STOP_OFF,
    player_pending.WAKE_BY_NOISE,
    player_pending.UNCONSCIOUS_H_EXIT,
    player_pending.H_END,
    player_pending.GROUP_SEX_TO_H,
    player_pending.WAIT_HOLD,
    player_pending.SCRIPT,
    player_pending.ROUTE_LEG,
    player_pending.THEN_INSTRUCT,
)
""" 玩家待续槽位按固定优先级从高到低的解析顺序 """


def _action_for_slot(slot: str, record: Mapping[str, core.JSON]) -> core.Action:
    """
    将单个非空玩家待续槽位记录转换为对应的内核行动
    Keyword arguments:
    slot -- 槽位键名
    record -- 该槽位的只读记录映射
    Return arguments:
    core.Action -- 面向玩家 0 的内核行动
    """
    if slot == player_pending.ARTS_HYPNOSIS_CANCEL:
        return intent.behavior_action(
            0,
            {
                "behavior_id": constant.Behavior.HYPNOSIS_CANCEL,
                "minutes": cast(int, record["minutes"]),
                "target": cast(int, record["target"]),
                "deferred": True,
            },
        )
    if slot == player_pending.ARTS_TIME_STOP_OFF:
        return intent.behavior_action(
            0,
            {
                "behavior_id": constant.Behavior.TIME_STOP_OFF,
                "minutes": cast(int, record["minutes"]),
                "target": cast(int, record["target"]),
                "deferred": True,
            },
        )
    if slot == player_pending.WAKE_BY_NOISE:
        return intent.behavior_action(
            0,
            {
                "behavior_id": constant.Behavior.WAKE_UP_BY_NOISE,
                "minutes": 1,
                "target": cast(int, record["source"]),
                "state": constant.CharacterStatus.STATUS_WAKE_UP_BY_NOISE,
                "deferred": True,
            },
        )
    if slot == player_pending.UNCONSCIOUS_H_EXIT:
        reaction = record["reaction"]
        target = cast(int, record["target"])
        if reaction is not None:
            behavior_id = str(reaction)
            return intent.behavior_action(
                0,
                {
                    "behavior_id": behavior_id,
                    "minutes": 5,
                    "target": target,
                    "state": UNCONSCIOUS_REACTION_STATUS[behavior_id],
                    "deferred": True,
                },
            )
        return intent.behavior_action(
            0,
            {
                "behavior_id": constant.Behavior.NO_CONSCIOUS_H_END,
                "minutes": 0,
                "target": target,
                "state": constant.CharacterStatus.STATUS_NO_CONSCIOUS_H_END,
                "deferred": True,
            },
        )
    if slot == player_pending.H_END:
        return intent.behavior_action(
            0,
            {
                "behavior_id": str(record["behavior_id"]),
                "minutes": 5,
                "state": cast(int | str, record["state"]),
            },
        )
    if slot == player_pending.GROUP_SEX_TO_H:
        return intent.behavior_action(
            0,
            {
                "behavior_id": constant.Behavior.GROUP_SEX_TO_H,
                "minutes": 0,
                "target": cast(int, record["target"]),
                "state": constant.CharacterStatus.STATUS_GROUP_SEX_TO_H,
                "deferred": True,
            },
        )
    if slot == player_pending.WAIT_HOLD:
        chosen: intent.Intent = {
            "behavior_id": constant.Behavior.WAIT,
            "minutes": cast(int, record["minutes"]),
            "state": constant.CharacterStatus.STATUS_WAIT,
        }
        if record["target_self"]:
            chosen["target"] = 0
        return intent.behavior_action(0, chosen)
    if slot == player_pending.ROUTE_LEG:
        fields: dict[str, core.JSON] = {
            "behavior.move_target": tuple(
                str(part) for part in cast(Sequence[str], record["move_target"])
            ),
            "behavior.move_final_target": tuple(
                str(part)
                for part in cast(Sequence[str], record["move_final_target"])
            ),
        }
        move_src = record["move_src"]
        if move_src is not None:
            fields["behavior.move_src"] = tuple(
                str(part) for part in cast(Sequence[str], move_src)
            )
        if record["ask_close_door"]:
            fields["action_info.ask_close_door_flag"] = False
        chosen = {
            "behavior_id": str(record["behavior_id"]),
            "minutes": cast(int, record["minutes"]),
            "state": cast(int, record["state"]),
            "fields": fields,
        }
        if record["target_self"]:
            chosen["target"] = 0
        if record["open_map"]:
            chosen["args"] = {starts.OPEN_MAP: True}
        return intent.behavior_action(0, chosen)
    if slot == player_pending.SCRIPT:
        return intent.behavior_action(
            0,
            {
                "behavior_id": str(record["behavior_id"]),
                "minutes": cast(int, record["minutes"]),
                "target": cast(int, record["target"]),
                "deferred": True,
            },
        )
    if slot == player_pending.THEN_INSTRUCT:
        chosen = {
            "behavior_id": str(record["behavior_id"]),
            "minutes": cast(int, record["minutes"]),
            "target": cast(int, record["target"]),
            "deferred": True,
        }
        if record["target_wait"]:
            chosen["args"] = {TARGET_WAIT: True}
        return intent.behavior_action(0, chosen, kind=str(record["kind"]))
    raise ValueError(f"未知玩家待续槽位: {slot!r}")


def next_pending(
    game: core.GameState | None = None,
) -> tuple[str, core.Action] | None:
    """
    按优先级顺序查找玩家 0 下一项待执行行动，返回 (槽位键名, 内核行动)，全部为空时返回 None
    Keyword arguments:
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    tuple[str, core.Action] | None -- 最高优先级槽位与行动，或 None
    """
    for slot in PRIORITY_ORDER:
        record = player_pending.slot_record(slot, game)
        if record is not None:
            return (slot, _action_for_slot(slot, record))
    return None


def action_for(game: core.GameState | None = None) -> core.Action | None:
    """
    只读返回玩家 0 下一项待执行的内核行动，全部为空时返回 None
    Keyword arguments:
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    core.Action | None -- 最高优先级待续行动或 None
    """
    found = next_pending(game)
    return None if found is None else found[1]


def planned_behaviors(game: core.GameState | None = None) -> list[str]:
    """
    按优先级展开返回玩家 0 当前挂起的全部待执行行为id列表（含无意识H两步退出与脚本行为队列）
    Keyword arguments:
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    list[str] -- 待执行行为id列表
    """
    behaviors: list[str] = []
    for slot in PRIORITY_ORDER:
        if slot == player_pending.SCRIPT:
            behaviors.extend(
                str(item["behavior_id"])
                for item in player_pending.script_records(game)
            )
            continue
        record = player_pending.slot_record(slot, game)
        if record is None:
            continue
        if slot == player_pending.ARTS_HYPNOSIS_CANCEL:
            behaviors.append(constant.Behavior.HYPNOSIS_CANCEL)
        elif slot == player_pending.ARTS_TIME_STOP_OFF:
            behaviors.append(constant.Behavior.TIME_STOP_OFF)
        elif slot == player_pending.WAKE_BY_NOISE:
            behaviors.append(constant.Behavior.WAKE_UP_BY_NOISE)
        elif slot == player_pending.UNCONSCIOUS_H_EXIT:
            if record["reaction"] is not None:
                behaviors.append(str(record["reaction"]))
            behaviors.append(constant.Behavior.NO_CONSCIOUS_H_END)
        elif slot == player_pending.GROUP_SEX_TO_H:
            behaviors.append(constant.Behavior.GROUP_SEX_TO_H)
        elif slot == player_pending.WAIT_HOLD:
            behaviors.append(constant.Behavior.WAIT)
        else:
            behaviors.append(str(record["behavior_id"]))
    return behaviors


@core.input_hook(core.pick_next_action)
def pick_pending(
    who: str,
) -> tuple[str] | core.Intercept[core.Action]:
    """
    PickNextAction 输入钩子（位于 tk_ui.player_hook 之外）：玩家 0 有待续行动时截下并返回
    Keyword arguments:
    who -- 角色键
    Return arguments:
    tuple[str] | core.Intercept[core.Action] -- 截下行动或原样交内层
    """
    if who != actions.PLAYER:
        return (who,)
    chosen = action_for()
    if chosen is None:
        return (who,)
    return core.Intercept(chosen)


@core.input_hook(core.start_action)
def consume_pending(act: core.Action) -> tuple[core.Action]:
    """
    StartAction 输入钩子（位于开始门之外）：消费与当前最高优先级待续槽位匹配的玩家 0 行动
    Keyword arguments:
    act -- 即将开始的行动
    Return arguments:
    tuple[core.Action] -- 原样交给内层的行动
    """
    if act.who != actions.PLAYER:
        return (act,)
    found = next_pending()
    if found is None:
        return (act,)
    slot, expected = found
    if (
        act.action_id == expected.action_id
        and act.duration == expected.duration
        and working.same(
            core.frozen(act.action_data), core.frozen(expected.action_data)
        )
    ):
        if slot == player_pending.UNCONSCIOUS_H_EXIT:
            player_pending.advance_unconscious_h_exit()
        elif slot == player_pending.SCRIPT:
            player_pending.advance_script()
        else:
            player_pending.clear_slot(slot)
    return (act,)
