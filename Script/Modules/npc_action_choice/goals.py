"""
npc_action_choice 的私有干员目标存储（Character.data["npc_ai.goal"]）
===================================================================
仅由 NPC 决策插件内部读写，玩家 0 不可使用，内核与 gameplay_resolution 不得导入本模块。
每个干员至多持有一个待开始的私有目标，行动开始时由 npc_hook.consume_goal 消费清空。
"""

from collections.abc import Mapping, Sequence
from typing import cast

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.gameplay_resolution import intent, working
from Script.Modules.npc_action_choice import choice

KEY = "npc_ai.goal"
""" 干员私有目标在角色数据里的键名 """

working.register(KEY, None)


def _require_npc(who: int) -> int:
    """
    校验角色编号为干员（非玩家 0）并返回整型编号
    Keyword arguments:
    who -- 角色id
    Return arguments:
    int -- 干员角色id
    """
    cid = int(who)
    if cid == 0:
        raise ValueError("npc_ai.goal 仅限干员使用")
    return cid


def _json(value: object) -> core.JSON:
    """
    校验并转换为可冻结的 JSON 值
    Keyword arguments:
    value -- 任意待写入值
    Return arguments:
    core.JSON -- 转换后的 JSON 值
    """
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return tuple(_json(item) for item in value)
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError(f"{value!r} 含非字符串键")
        return {key: _json(item) for key, item in value.items()}
    raise TypeError(f"{value!r} 不是 JSON 值")


def _thaw(value: object) -> object:
    """
    把冻结的只读映射与元组还原为可变 dict 与 list
    Keyword arguments:
    value -- 存下的只读值
    Return arguments:
    object -- 可变 Python 值
    """
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_thaw(item) for item in value]
    return value


def _store(
    who: int,
    kind: str,
    goal_intent: Mapping[str, object],
    interrupt: bool,
) -> None:
    """
    把单个私有目标写入干员数据，需要时打断当前行动
    Keyword arguments:
    who -- 干员角色id
    kind -- 行动种类名
    goal_intent -- 行动意图映射
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    working.put(
        str(cid),
        KEY,
        {"kind": str(kind), "intent": _json(goal_intent)},
    )
    if interrupt:
        working.interrupt(cid)


def get(
    who: int, game: core.GameState | None = None
) -> tuple[str, intent.Intent] | None:
    """
    只读查询干员当前的私有目标
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    tuple[str, intent.Intent] | None -- (行动种类, 意图副本)，无目标时为 None
    """
    raw = working.get(str(_require_npc(who)), KEY, game)
    if raw is None:
        return None
    record = cast(Mapping[str, core.JSON], raw)
    return (
        str(record["kind"]),
        cast(intent.Intent, _thaw(record["intent"])),
    )


def drop(who: int) -> None:
    """
    清空干员当前的私有目标，本就为空时不写入
    Keyword arguments:
    who -- 干员角色id
    """
    cid = _require_npc(who)
    if working.get(str(cid), KEY) is not None:
        working.put(str(cid), KEY, None)


def set_plan(plan: choice.Plan, *, interrupt: bool = True) -> None:
    """
    把状态机产出的计划记为干员的私有目标，默认打断其当前行动
    Keyword arguments:
    plan -- 状态机产出的计划
    interrupt -- 是否打断该干员当前行动
    """
    _store(plan.character_id, plan.action_kind, plan.intent, interrupt)


def plan_invite_move(who: int, target_scene: Sequence[str]) -> None:
    """
    为受邀参加群交的干员写入首段前往玩家位置的私有目标，寻路失败则等待 5 分钟一次，均打断当前行动
    Keyword arguments:
    who -- 干员角色id
    target_scene -- 玩家当前场景路径
    """
    cid = _require_npc(who)
    plan = choice.Plan(cid)
    if plan.move(list(target_scene)):
        plan.set("action_info.follow_wait_time", 0)
        set_plan(plan)
        return
    set_wait(cid, 5)


def set_move(
    who: int,
    minutes: int,
    move_target: Sequence[str],
    move_final_target: Sequence[str],
    *,
    interrupt: bool = True,
) -> None:
    """
    为干员记下移动目标（状态机移动或智能跟随移动），默认打断当前行动
    Keyword arguments:
    who -- 干员角色id
    minutes -- 移动分钟数
    move_target -- 本段移动目标场景路径
    move_final_target -- 最终目标场景路径
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    goal_intent: intent.Intent = {
        "behavior_id": constant.Behavior.MOVE,
        "minutes": int(minutes),
        "target": cid,
        "state": constant.CharacterStatus.STATUS_MOVE,
        "fields": {
            "behavior.move_target": tuple(str(part) for part in move_target),
            "behavior.move_final_target": tuple(
                str(part) for part in move_final_target
            ),
        },
    }
    _store(cid, "Behavior", goal_intent, interrupt)


def set_wait(
    who: int,
    minutes: int,
    *,
    target: int | None = None,
    interrupt: bool = True,
) -> None:
    """
    为干员记下原地等待目标（寻路失败回退、门外等待或新角色入场等待）
    Keyword arguments:
    who -- 干员角色id
    minutes -- 等待分钟数
    target -- 可选交互对象角色id
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    goal_intent: intent.Intent = {
        "behavior_id": constant.Behavior.WAIT,
        "minutes": int(minutes),
        "state": constant.CharacterStatus.STATUS_WAIT,
    }
    if target is not None:
        goal_intent["target"] = int(target)
    _store(cid, "Behavior", goal_intent, interrupt)


def action_for(
    who: int, game: core.GameState | None = None
) -> core.Action | None:
    """
    把干员当前的私有目标转为内核行动，无目标时返回 None
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    core.Action | None -- 对应内核行动或 None
    """
    found = get(who, game)
    if found is None:
        return None
    kind, goal_intent = found
    return intent.behavior_action(int(who), goal_intent, kind)
