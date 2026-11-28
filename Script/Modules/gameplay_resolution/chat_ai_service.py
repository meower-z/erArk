"""
文本生成AI直接对话后端服务（chat_ai_service）
=============================================
本模块将直接对话解析结果 DirectModeResult 转换为行为效果列表，并选择直接对话指令。
公开入口包括 effects 与 choose，以及关系效果表与角色状态映射常量。
本模块不导入界面模块，仅在 choose 调用时按需导入 handle_instruct。
"""

from typing import NoReturn

from Script.Core import constant
from Script.Design.handle_chat_ai import DirectModeResult
from Script.Modules.gameplay_resolution import behavior_effects

RELATIONSHIP_EFFECTS: dict[int, tuple[int, ...]] = {
    1: (23,),
    3: (21,),
    4: (21, 22),
}
""" 关系变化档位到效果编号元组的映射表（1 对应 23，3 对应 21，4 对应 21 与 22）。 """
STATE_IDS = range(9, 21)
""" 参与效果转换的角色状态编号有效区间（9 至 20）。 """
STATE_EFFECT_OFFSET = 42
""" 角色状态编号转换为效果编号时的固定偏移量（42）。 """


def _ids(value: int | list[int]) -> list[int]:
    """
    将单个编号或编号列表转为编号列表。
    value 为列表时直接返回自身，为 -1 时返回空列表，为其他整数时返回单元素列表。
    Keyword arguments:
    value -- int | list[int]，单个编号或编号列表
    Return arguments:
    list[int] -- 转换后的编号列表
    """
    if isinstance(value, list):
        return value
    return [] if value == -1 else [value]


def effects(result: DirectModeResult) -> list[int | str]:
    """
    按直接对话解析结果生成行为效果列表。
    依次加入体力气力消耗对应的 10+tired 与 11+tired、关系档位映射效果、
    9 至 20 区间内角色状态加 42 后的编号，以及各经验编号对应的 CVE_A2_E|{id}_G_1 项。
    Keyword arguments:
    result -- DirectModeResult，直接对话返回的解析结果
    Return arguments:
    list[int | str] -- 供行动携带并参与结算的效果列表
    """
    tired = result["tired"]
    found: list[int | str] = [10 + tired, 11 + tired]
    found += RELATIONSHIP_EFFECTS.get(result["relationship"], ())
    found += [
        state + STATE_EFFECT_OFFSET
        for state in _ids(result["character_state"])
        if state in STATE_IDS
    ]
    found += [f"CVE_A2_E|{exp}_G_1" for exp in _ids(result["experience"])]
    return found


def choose(result: DirectModeResult) -> NoReturn:
    """
    按直接对话解析结果生成效果列表，并选择 AI_CHAT_INSTRUCT 玩家动作。
    调用时将耗时设为 result["time"]，开启强制交互对象等待，
    并将效果列表放入 Intent.args 的 behavior_effects.EFFECTS 键中。
    Keyword arguments:
    result -- DirectModeResult，直接对话返回的解析结果
    Return arguments:
    NoReturn -- 选中玩家动作后直接跳出，不正常返回
    """
    from Script.System.Instruct_System import handle_instruct

    handle_instruct.chara_handle_instruct_common_settle(
        constant.Behavior.AI_CHAT_INSTRUCT,
        duration=result["time"],
        force_taget_wait=True,
        args={behavior_effects.EFFECTS: effects(result)},
    )
