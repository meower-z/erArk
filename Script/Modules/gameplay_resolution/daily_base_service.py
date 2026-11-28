"""
基地每日结算服务（daily_base_service）
======================================
提供香薰疗愈次数刷新、定期体检抽选等基地每日结算逻辑，
以及按设施等级补开招募线与生产线、读档同步基地状态的逻辑。
本模块不导入界面模块，供基地每日结算、基地刷新与读档步骤调用。
"""

import random

from Script.Design import game_time, handle_premise
from Script.Modules.domains import action_info, facility, identity
from Script.Modules.domains import physical_exam, production, recruit, roster
from Script.Modules.domains import tallies


def settle_aromatherapy_sessions() -> None:
    """
    按设施 16（疗养庭院）的等级刷新当日可用的香薰疗愈次数。
    等级达到 5 级时设为 3 次，4 级时设为 2 次，3 级及以下设为 1 次。
    Keyword arguments:
    无
    Return arguments:
    None -- 直接写入每日计数中的香薰疗愈次数
    """

    level = facility.level(16)

    if level >= 5:
        tallies.set(tallies.AROMATHERAPY, 3)
    elif level == 4:
        tallies.set(tallies.AROMATHERAPY, 2)
    elif level <= 3:
        tallies.set(tallies.AROMATHERAPY, 1)


LINE_LEVELS: tuple[tuple[int, str, tuple[int, ...]], ...] = (
    (7, "recruit", (0, 3, 4, 5)),
    (12, "assembly", (0, 2, 3, 4, 5)),
    (16, "green_house", (0,)),
    (41, "herb_garden", (0, 3, 4, 5)),
)
""" 各设施的线开放等级表，每项为 (设施编号, 线类别, 各条线开放所需最低等级)。 """


def open_lines_by_level() -> None:
    """
    按各设施当前等级与 LINE_LEVELS 对照表，补开尚未开放的招募线与生产线。
    由 sync_on_load 与 basement.get_base_updata 调用。
    本函数不写入其他状态，不改动香薰疗愈次数（tallies.AROMATHERAPY）。
    Keyword arguments:
    无
    Return arguments:
    None -- 仅写入缺失的招募线与生产线
    """
    for cid, kind, needs in LINE_LEVELS:
        level = facility.level(cid)
        line_ids = [i for i, need in enumerate(needs) if level >= need]
        if kind == "recruit":
            recruit.open_lines(line_ids)
        else:
            production.open_lines(kind, line_ids)


def sync_on_load() -> None:
    """
    读档时由 Reset 步骤 sync_base 调用，同步设施对应的线与香薰疗愈次数。
    先调用 open_lines_by_level 补开缺失的招募线与生产线。
    仅当计数表未记录 tallies.AROMATHERAPY 时，调用 settle_aromatherapy_sessions 补入次数。
    计数表已有记录（含 0）时保留原值。
    Keyword arguments:
    无
    Return arguments:
    None -- 按需写入缺失的招募线、生产线与未记录的香薰疗愈次数
    """
    open_lines_by_level()
    if not tallies.recorded(tallies.AROMATHERAPY):
        settle_aromatherapy_sessions()


def settle_health_check() -> None:
    """
    执行每日体检结算，重置今日体检记录并按定期体检设置抽选体检干员。
    开启定期体检且当日为体检日时，清空非玩家在编干员的今日体检时段，并按每日人数上限随机抽选名单内干员分配时段 1 或 2。
    开启定期体检时，按体检周期设置（年、月、周、日）在对应重置日清空本周期已体检名单。
    Keyword arguments:
    无
    Return arguments:
    None -- 直接更新体检领域状态与干员今日体检时段
    """
    physical_exam.clear(physical_exam.TODAY)
    if handle_premise.handle_periodic_health_check_on(0):
        if handle_premise.handle_today_is_healty_check_day(0):
            need_physical_examination_chara_id_list = []
            for chara_id in roster.active():
                if chara_id == 0:
                    continue
                action_info.set(chara_id, "health_check_today", 0)
                if handle_premise.handle_self_in_health_check_list(chara_id):
                    need_physical_examination_chara_id_list.append(chara_id)
            need_chara_num = int(physical_exam.setting(6)) + 1
            final_physical_examination_chara_id_list = []
            if need_chara_num >= len(need_physical_examination_chara_id_list):
                final_physical_examination_chara_id_list = (
                    need_physical_examination_chara_id_list
                )
            else:
                final_physical_examination_chara_id_list = random.sample(
                    need_physical_examination_chara_id_list, need_chara_num
                )
            for chara_id in final_physical_examination_chara_id_list:
                now_character_data = identity.of(chara_id)
                if random.randint(0, 1) == 0:
                    action_info.set(
                        now_character_data.cid, "health_check_today", 1
                    )
                else:
                    action_info.set(
                        now_character_data.cid, "health_check_today", 2
                    )
        if physical_exam.setting(3) == 0:
            if game_time.now().month == 3 and game_time.now().day == 1:
                physical_exam.clear(physical_exam.EXAMINED)
        elif physical_exam.setting(3) == 1:
            if game_time.now().day == 1:
                physical_exam.clear(physical_exam.EXAMINED)
        elif physical_exam.setting(3) == 2:
            if game_time.now().weekday() == 0:
                physical_exam.clear(physical_exam.EXAMINED)
        elif physical_exam.setting(3) == 3:
            physical_exam.clear(physical_exam.EXAMINED)
