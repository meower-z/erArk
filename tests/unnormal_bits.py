# -*- coding: UTF-8 -*-
"""
异常位3~6的完整定义
====================
handle_normal_3~6 为了现算便宜先查便宜的条件，判定结果必须等于这里的完整定义（各叶子前提的「或」）。
快速层的逐项对照与慢速层的随机对照都拿 handle_normal_3~6 与 FULL 比较。
游戏模块在函数里导入：慢速层的测试模块导入本模块时还不能载入游戏。
"""


def full_bit3(cid: int) -> bool:
    """
    位3的完整定义：助理、跟随、体检行动链任一成立即异常
    Keyword arguments:
    cid -- 角色id
    Return arguments:
    bool -- 是否异常
    """
    from Script.Design import handle_premise as HP

    return bool(
        HP.handle_is_assistant(cid)
        or HP.handle_is_follow(cid)
        or HP.handle_self_in_health_check_action_chain(cid)
    )


def full_bit4(cid: int) -> bool:
    """
    位4的完整定义：全裸或大致全裸即异常
    Keyword arguments:
    cid -- 角色id
    Return arguments:
    bool -- 是否异常
    """
    from Script.Design import handle_premise as HP

    return bool(HP.handle_cloth_off(cid) or HP.handle_cloth_most_off(cid))


def full_bit5(cid: int) -> bool:
    """
    位5的完整定义：睡眠半梦半醒（且在睡觉或睡眠无意识）、醉酒、平然任一成立即异常
    Keyword arguments:
    cid -- 角色id
    Return arguments:
    bool -- 是否异常
    """
    from Script.Design import handle_premise as HP

    return bool(
        (
            HP.handle_sleep_level_0(cid)
            and (
                HP.handle_action_sleep(cid) or HP.handle_unconscious_flag_1(cid)
            )
        )
        or HP.handle_drunk_level_2(cid)
        or HP.handle_unconscious_flag_4(cid)
    )


def full_bit6(cid: int) -> bool:
    """
    位6的完整定义：睡眠等级≥1（且在睡觉或睡眠无意识）、空气、烂醉、时停任一成立即异常
    Keyword arguments:
    cid -- 角色id
    Return arguments:
    bool -- 是否异常
    """
    from Script.Design import handle_premise as HP

    return bool(
        (
            HP.handle_sleep_level_ge_1(cid)
            and (
                HP.handle_action_sleep(cid) or HP.handle_unconscious_flag_1(cid)
            )
        )
        or HP.handle_unconscious_flag_5(cid)
        or HP.handle_drunk_level_3(cid)
        or (HP.handle_time_stop_on(cid) or HP.handle_unconscious_flag_3(cid))
    )


FULL = {3: full_bit3, 4: full_bit4, 5: full_bit5, 6: full_bit6}
""" 位3~6的完整定义 """
