"""
导航移动服务（navigation_service）
==================================
提供罗德岛基地移动的航程计算、出发执行、每日抵达判定与抵达结算逻辑。
本模块不导入界面模块，供导航面板与每日结算入口调用。
抵达提示装入纯提示 StoryPayload 经 narrative_hooks 发出。
导航成就通过 achievement_service.settle_and_notify 结算。
"""

from dataclasses import dataclass
from types import FunctionType

from Script.Config import game_config
from Script.Core import get_text
from Script.Design import game_time
from Script.Modules.domains import achievement, diplomacy, location, modes
from Script.Modules.domains import visitor, warehouse
from Script.Modules.gameplay_resolution import achievement_service
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Modules.gameplay_resolution import roster_lifecycle_service
from Script.Protocol.narrative_payloads import StoryPayload, Text

_: FunctionType = get_text._
""" 翻译api """
FUEL = 15
""" 燃料在仓库中的资源编号（15）。 """


@dataclass(frozen=True)
class Trip:
    """一次基地移动的不可变航程规划结果。"""

    fuel: int
    """ 本次移动所需消耗的燃料数量。 """
    days: int
    """ 本次移动预计耗费的天数。 """
    stock: int
    """ 规划航程时仓库中的燃料存量。 """
    allowed: bool
    """ 当前条件下是否允许出发（存量足够或处于调试模式时为 True）。 """


def plan_trip(distance: int) -> Trip:
    """
    按目标距离计算基地移动的燃料消耗、天数与可出发状态。
    函数只读取仓库燃料存量与调试模式，不修改状态，也不发出提示。
    所需燃料为 1000 * distance，所需天数为 7 + distance * 3。
    燃料存量不少于所需燃料或调试模式开启时，allowed 为 True。
    Keyword arguments:
    distance -- int，当前国家到目标国家的地图距离
    Return arguments:
    Trip -- 包含燃料消耗、天数、当前燃料存量与是否允许出发的航程规划
    """
    stock = warehouse.amount(FUEL)
    fuel = 1000 * distance
    allowed = stock >= fuel or modes.debug()
    return Trip(fuel, 7 + distance * 3, stock, allowed)


def depart(scene_name: str, trip: Trip) -> None:
    """
    按目标国家名与航程规划发起基地移动并扣除燃料，不发出提示。
    函数在 game_config.config_birthplace 中查找 name 等于 scene_name 的条目。
    未找到匹配条目时，函数不写入任何状态并直接返回。
    找到匹配条目后，调试模式下抵达时刻为 game_time.now()，
    非调试模式下为 game_time.get_sub_date(day=trip.days)。
    随后函数调用 location.set_move 写入目标国家编号与抵达时刻，
    再调用 warehouse.add(FUEL, -trip.fuel) 扣除燃料（调试模式同样扣除）。
    Keyword arguments:
    scene_name -- str，目标国家名称
    trip -- Trip，由 plan_trip 算出的航程规划
    Return arguments:
    None -- 无返回值
    """
    for birthplace_id, birthplace in game_config.config_birthplace.items():
        if birthplace.name == scene_name:
            if modes.debug():
                arrive_time = game_time.now()
            else:
                arrive_time = game_time.get_sub_date(day=trip.days)
            location.set_move(birthplace_id, arrive_time)
            warehouse.add(FUEL, -trip.fuel)
            return


def judge_arrive() -> bool:
    """
    判断罗德岛是否抵达移动目的地，并在到达时执行抵达结算。
    未移动或尚未到达抵达时刻时，函数直接返回 False。
    到达时函数更新所在国家与访客移动标记，并切换出发国与目标国外交官的在编状态。
    随后函数以 gold_enrod 样式按文本宽度发出抵达的纯提示 StoryPayload。
    最后函数将国家 17 与目标国家补入已访问国家列表，并调用 achievement_service.settle_and_notify 结算导航成就。
    Keyword arguments:
    无
    Return arguments:
    bool -- 本次调用完成抵达结算时返回 True，否则返回 False
    """
    going = location.move()
    if going is not None:
        target_scene_id, arrive_time = going
        if game_time.judge_date_big_or_small(game_time.now(), arrive_time):
            now_scene_id = location.country()
            visitor.set_moved(True)
            target_scene_name = game_config.config_birthplace[
                target_scene_id
            ].name
            location.arrive()
            if now_scene_id in diplomacy.table():
                now_diplomat_chara_id = diplomacy.of(now_scene_id)["diplomat"]
                if now_diplomat_chara_id != 0:
                    roster_lifecycle_service.chara_off_line(
                        now_diplomat_chara_id
                    )
            if target_scene_id in diplomacy.table():
                target_diplomat_chara_id = diplomacy.of(target_scene_id)[
                    "diplomat"
                ]
                if target_diplomat_chara_id != 0:
                    roster_lifecycle_service.chara_on_line(
                        target_diplomat_chara_id, game_time.now()
                    )
            notice = Text(
                _("\n罗德岛已抵达目的地：{0}\n").format(target_scene_name),
                style="gold_enrod",
                use_text_width=True,
            )
            narrative_hooks.emit_story(StoryPayload(notice=(notice,)))
            if 17 not in achievement.get("visited_nation_list"):
                achievement.append("visited_nation_list", 17)
            if target_scene_id not in achievement.get("visited_nation_list"):
                achievement.append("visited_nation_list", target_scene_id)
            achievement_service.settle_and_notify(_("导航"))
            return True
    return False
