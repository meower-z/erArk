"""
新游戏开局服务（new_game_service）
==================================
本模块提供开局设定重置与世界数据初始化，供新游戏角色创建流程与新周目重置共用。
本模块公开函数 first_bonus_and_setting_updata 与 game_start，由
creator_character_flow 与 new_round_inherit_service 调用。
本模块不执行界面绘制，也不导入 Script.UI 或 Tk 模块。
"""

from types import FunctionType

from Script.Config import game_config
from Script.Core import get_text
from Script.Design import attr_calculation, character_handle, game_time
from Script.Modules.domains import country, facility, physical_exam
from Script.Modules.domains import playthrough, prison, visitor, warehouse
from Script.Modules.domains.playthrough import FIRST_BONUS, WORLD
from Script.Modules.gameplay_resolution import vehicle_service

_: FunctionType = get_text._
""" 翻译api """


def first_bonus_and_setting_updata() -> None:
    """
    重置初始奖励开关、世界设定、难度与生殖方式、体检与调教设定，并写入初始仓库库存。
    Return arguments:
    None -- 无返回值
    """
    for cid in game_config.config_first_bonus:
        playthrough.set_setting(FIRST_BONUS, cid, False)
    for cid in game_config.config_world_setting:
        playthrough.set_setting(WORLD, cid, 0)
    playthrough.reset_difficulty_and_birth()
    warehouse.start({1: 20000, 11: 20, 15: 1000, 21: 10})
    physical_exam.set_settings(
        attr_calculation.get_physical_exam_setting_zero()
    )
    prison.reset_settings()


def game_start() -> None:
    """
    依次初始化宿舍、角色位置与设施开关、角色设定、食材商店、难度与生殖方式、国家数据，
    再按等级开放设施并补充香薰。
    角色娱乐初始化依赖设施开放状态，因此在设施开放之后执行。
    随后重置并初始化医疗部、更新基地载具并记录访客时间。
    最后结算周目成就，并为每个新达成成就发送提示。
    Return arguments:
    None -- 无返回值
    """
    from Script.System.Cooking_System import cooking
    from Script.Modules.gameplay_resolution import achievement_service
    from Script.System.Medical_System import medical_service
    from Script.System.Dormitory_System import common as dormitory_common

    dormitory_common.init_character_dormitory()
    character_handle.init_character_position()
    character_handle.init_character_facility_open()
    character_handle.handle_character_setting()
    cooking.restock_canteen(clear=True)
    cooking.restock_restaurants(include_stall=True)
    playthrough.reset_difficulty_and_birth()
    country.fill()
    facility.open_by_level()
    facility.refill_aromatherapy()
    character_handle.init_character_entertainment()
    medical_service.init_medical_department_data(reset_runtime=True)
    vehicle_service.update_basement_vehicle_data()
    visitor.set_last_arrival(game_time.now())
    achievement_service.settle_and_notify(_("周目"))
