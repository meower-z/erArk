"""
干员在编生命周期服务（roster_lifecycle_service）
================================================
提供助理归零、角色离线与角色上线三项在编状态转换逻辑。
本模块不导入任何界面模块，可供后端服务直接调用。
Script/Settle/default.py 中的 ASSISTANT_RESET、CHARA_OFF_LINE 与 CHARA_ON_LINE 结算效果委托本模块执行。
"""

import datetime

from plugins import character_lifecycle_registry
from Script.Config import game_config
from Script.Core import constant, num
from Script.Design import attr_calculation
from Script.Kernel import contract, core
from Script.Modules.domains import (
    activity,
    dirty,
    flags,
    h_state,
    hunger,
    needs,
)
from Script.Modules.domains import relations, roster, status

PHASE_OFF_LINE = "off_line"
""" 角色离线生命周期阶段标识 """
PHASE_ON_LINE = "on_line"
""" 角色上线生命周期阶段标识 """


def clear_assistant(character_id: int) -> None:
    """
    将角色的助理服务数据清零；若该角色为玩家当前助理，则将玩家助理角色编号归零。
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    无
    """
    relations.assistant_services.set(
        character_id, attr_calculation.get_assistant_services_zero()
    )
    if relations.assistant_character_id(0) == character_id:
        relations.assistant_character_id.set(0, 0)


def _legacy_off_line(
    _handle: contract.WriteHandle,
    context: character_lifecycle_registry.CharacterLifecycleContext,
) -> None:
    character_id = int(context.who)
    activity.set_behavior(character_id)
    activity.set_event(character_id)
    clear_assistant(character_id)
    dirty.reset(character_id)
    h_state.reset(character_id)
    for state_id in game_config.config_character_state:
        if game_config.config_character_state[state_id].type == 0:
            status.set(character_id, state_id, num.from_int(0))
    flags.set(character_id, is_follow=0)
    activity.set_position(character_id, ["0", "0"])


def _legacy_on_line(
    _handle: contract.WriteHandle,
    context: character_lifecycle_registry.CharacterLifecycleContext,
) -> None:
    character_id = int(context.who)
    if not isinstance(context.payload, datetime.datetime):
        raise TypeError(
            f"on_line payload must be datetime, got {context.payload!r}"
        )
    now_time = context.payload
    needs.set(character_id, hit=num.from_int(needs.of(character_id)["hit_max"]))
    needs.set(
        character_id, mana=num.from_int(needs.of(character_id)["mana_max"])
    )
    zero = num.from_int(0)
    needs.set(character_id, tired=zero, urine=zero, sleep=zero)
    hunger.sate(character_id)
    old_imprisonment = flags.get(character_id, "imprisonment")
    old_in_diplomatic_visit = flags.get(character_id, "in_diplomatic_visit")
    flags.reset(character_id)
    flags.set(character_id, in_diplomatic_visit=old_in_diplomatic_visit)
    if old_imprisonment:
        flags.set(character_id, imprisonment=True)
    activity.set_target(character_id, character_id)
    activity.update_behavior(
        character_id,
        behavior_id=constant.Behavior.SHARE_BLANKLY,
        start_time=now_time,
        duration=0,
    )
    activity.set_state(character_id, constant.CharacterStatus.STATUS_ARDER)
    core.interrupt(str(character_id))


character_lifecycle_registry.register_hook(
    "legacy.roster.off_line",
    _legacy_off_line,
    phase=PHASE_OFF_LINE,
    owner=__name__,
    order=10,
)
character_lifecycle_registry.register_hook(
    "legacy.roster.on_line",
    _legacy_on_line,
    phase=PHASE_ON_LINE,
    owner=__name__,
    order=10,
)


def chara_off_line(character_id: int) -> None:
    """
    使角色离线并归零离线相关状态：经 character_lifecycle_registry 执行 off_line 阶段全部活跃钩子，
    旧版步骤重置行动与事件数据、清零助理数据、重置污浊和 H 状态、归零类型 0 状态、
    清除 is_follow 标记、移出在编名册并将位置设为 ["0", "0"]。其余特殊状态标记保持不变。
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    无
    """
    character_lifecycle_registry.run_phase(
        PHASE_OFF_LINE,
        contract.WriteHandle(core.world()),
        character_lifecycle_registry.CharacterLifecycleContext(
            who=str(character_id)
        ),
    )
    roster.discard(character_id)


def chara_on_line(character_id: int, now_time: datetime.datetime) -> None:
    """
    使角色上线并重置在编基础状态：经 character_lifecycle_registry 执行 on_line 阶段全部活跃钩子，
    旧版步骤重置需求与饥饿度、重置标记并保留 in_diplomatic_visit 与原 imprisonment、
    合并空闲行为并设为 STATUS_ARDER、打断当前行动并在缺失时加入在编名册。
    Keyword arguments:
    character_id -- 角色id
    now_time -- 当前游戏时间
    Return arguments:
    无
    """
    if not roster.has(character_id):
        roster.add(character_id)
    character_lifecycle_registry.run_phase(
        PHASE_ON_LINE,
        contract.WriteHandle(core.world()),
        character_lifecycle_registry.CharacterLifecycleContext(
            who=str(character_id),
            payload=now_time,
        ),
    )
