"""
行动携带效果表（behavior_effects）
==================================
本模块在行动开始结算期间暂存行动意图携带的效果列表，供行为结算读取。
公开入口包括 EFFECTS 键名、上下文管理器 carrying 与查询函数 of。
本模块不导入界面模块，读取效果列表时不修改配置表。
"""

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import cast

from Script.Config import game_config
from Script.Modules.gameplay_resolution import intent

EFFECTS = "behavior_effects"
""" Intent.args 中存放携带效果列表的键名（"behavior_effects"）。 """

_carried: dict[int, tuple[str, Sequence[int | str]]] = {}
""" 按角色编号映射当前携带的 (behavior_id, 效果列表) 暂存表。 """


@contextmanager
def carrying(who: int, chosen: intent.Intent) -> Generator[None]:
    """
    在行动结算期间为角色暂存 Intent.args 中键为 EFFECTS 的效果列表，退出上下文后清除。
    若该键缺失或对应值不是元组或列表，则不写入暂存表。
    Keyword arguments:
    who -- int，执行行动的角色编号
    chosen -- intent.Intent，当前开始执行的行动意图
    Return arguments:
    Generator[None] -- 控制暂存生命周期的上下文管理器
    """
    effects = chosen.get("args", {}).get(EFFECTS)
    if not isinstance(effects, tuple | list):
        yield
        return
    _carried[who] = (chosen["behavior_id"], cast(Sequence[int | str], effects))
    try:
        yield
    finally:
        del _carried[who]


def of(who: int, behavior_id: str) -> Sequence[int | str]:
    """
    返回角色当前行动使用的效果列表。
    角色存在暂存记录且记录的行为编号与 behavior_id 一致时返回暂存列表。
    其余情况返回 game_config.config_behavior_effect_data[behavior_id]。
    Keyword arguments:
    who -- int，执行行动的角色编号
    behavior_id -- str，行为编号
    Return arguments:
    Sequence[int | str] -- 行为结算使用的效果项序列
    """
    carried = _carried.get(who)
    if carried is not None and carried[0] == behavior_id:
        return carried[1]
    return game_config.config_behavior_effect_data[behavior_id]
