"""
跟随与召集服务
==============
本模块提供无界面依赖的全员跟随与单人召集规则，写入 flags 的 is_follow。
本模块仅通过返回值传递结果，不发送界面提示文本。
本模块不直接导入界面、结算或输入输出模块。
"""

from Script.Design import handle_premise
from Script.Modules.domains import flags, roster

SUMMON_FOLLOW = {0: 3, 1: 4, 3: 1}
""" 召集方式（0 办公室、1 当前位置、3 跟随）到 is_follow（3、4、1）的映射。 """


def follow_all() -> None:
    """
    遍历在编名单（roster.active），将除玩家 0 外的干员 is_follow 设为 1
    （智能跟随），不做异常、访客或离线筛选，直接写入当前工作缓冲区。
    Return arguments:
    None -- 无返回值
    """
    for npc_id in roster.active():
        if npc_id != 0:
            flags.set(npc_id, is_follow=1)


def summon(character_id: int, move_type: int) -> bool:
    """
    按指定召集方式为目标角色写入 is_follow 标记，不发送提示文本。
    函数先以 handle_premise.handle_normal_24567 校验 2、4、5、6、7 类状态
    （AI 停止、服装异常、意识模糊、无意识、离线）。
    校验未通过时，函数不写入状态并返回 False。
    校验通过时，函数将 is_follow 设为 SUMMON_FOLLOW[move_type] 并返回 True。
    Keyword arguments:
    character_id -- int，目标角色编号
    move_type -- int，召集方式编号（0 办公室、1 当前位置、3 调试智能跟随）
    Return arguments:
    bool -- 写入成功返回 True，状态异常未写入返回 False
    """
    if not handle_premise.handle_normal_24567(character_id):
        return False
    flags.set(character_id, is_follow=SUMMON_FOLLOW[move_type])
    return True
