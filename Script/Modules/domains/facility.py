"""
基地设施的全局键 base.facility_level、base.facility_open 与 base.effectiveness
==============================================================================
LEVEL 存 {设施id字符串: 等级}（Facility.csv），OPEN 存 {待开放设施id字符串: 是否开放}
（Facility_open.csv），EFFECTIVENESS 存基地效率（百分数）。键缺失时读 1 级、未开放、100。
写入整值替换键，设施id 对外为 int、入键转字符串。people_max 读宿舍区当前效果值。
疗养庭院（16）香薰定额：5 级及以上 3 次，4 级 2 次，其余 1 次。
open_by_level 与 fill_aromatherapy 经 reset.repair 登记为读档修补：前者按等级开放
待开放设施及 LINE_LEVELS 招募线与生产线，后者在香薰计数未记录时补填定额。
"""

from collections.abc import Mapping
from typing import cast

from Script.Config import game_config
from Script.Core import get_text
from Script.Kernel import core, schema
from Script.Modules.domains import production, recruit, tallies
from plugins import working_buffer as working
from Script.Modules.save_load import reset

LEVEL = "base.facility_level"
""" 设施等级的全局键 """
OPEN = "base.facility_open"
""" 待开放设施开放情况的全局键 """
EFFECTIVENESS = "base.effectiveness"
""" 基地效率的全局键 """
START_EFFECTIVENESS = 100
""" 新基地的效率，也是没有 base.effectiveness 时读到的值 """
COURTYARD = 16
""" 疗养庭院的设施id """
LINE_LEVELS: tuple[tuple[int, str, tuple[int, ...]], ...] = (
    (7, "recruit", (0, 3, 4, 5)),
    (12, "assembly", (0, 2, 3, 4, 5)),
    (COURTYARD, "green_house", (0,)),
    (41, "herb_garden", (0, 3, 4, 5)),
)
""" 开线规则表：(设施id, 线种类, 第 i 条线开放所需等级)，recruit 为招募线，其余为 production 种类 """

working.register(LEVEL, None)
working.register(OPEN, None)
working.register(EFFECTIVENESS, START_EFFECTIVENESS)
schema.declare_bag(LEVEL, "global", default=None)
schema.declare_bag(OPEN, "global", default=None)
schema.declare_scalar(EFFECTIVENESS, "global", schema.Num(START_EFFECTIVENESS))


def _map(key: str, game: core.GameState | None) -> Mapping[str, core.JSON]:
    stored = working.get(None, key, game)
    if stored is not None:
        return cast(Mapping[str, core.JSON], stored)
    if key == LEVEL:
        return {str(cid): 1 for cid in game_config.config_facility}
    return {str(cid): False for cid in game_config.config_facility_open}


def _set(key: str, cid: int, value: int | bool) -> None:
    old = _map(key, None)
    if old.get(str(cid)) != value or str(cid) not in old:
        working.put(None, key, {**old, str(cid): value})


def _get(
    key: str, cid: int, default: int | bool | None, game: core.GameState | None
) -> core.JSON:
    found = _map(key, game).get(str(cid), default)
    if found is None:
        raise KeyError(cid)
    return found


def levels(game: core.GameState | None = None) -> dict[int, int]:
    """
    全部设施的等级
    Keyword arguments:
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 设施id 到等级，按键升序的新字典
    """
    stored = _map(LEVEL, game)
    return {int(cid): cast(int, stored[cid]) for cid in sorted(stored, key=int)}


def level(
    cid: int, default: int | None = None, game: core.GameState | None = None
) -> int:
    """
    一个设施的等级
    Keyword arguments:
    cid -- 设施id
    default -- 表里没有这个设施时交回的值，为 None 时报 KeyError
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 等级
    """
    return cast(int, _get(LEVEL, cid, default, game))


def set_level(cid: int, value: int) -> None:
    """
    把一个设施的等级设为 value，写进当前缓冲区。表里这个设施的等级已等于 value 时不写
    Keyword arguments:
    cid -- 设施id
    value -- 等级
    """
    _set(LEVEL, cid, value)


def opens(game: core.GameState | None = None) -> dict[int, bool]:
    """
    全部待开放设施的开放情况
    Keyword arguments:
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 待开放设施id 到是否已开放，按键升序的新字典
    """
    stored = _map(OPEN, game)
    return {
        int(cid): cast(bool, stored[cid]) for cid in sorted(stored, key=int)
    }


def is_open(
    cid: int, default: bool | None = None, game: core.GameState | None = None
) -> bool:
    """
    一个待开放设施是否已开放
    Keyword arguments:
    cid -- 待开放设施id
    default -- 表里没有这个设施时交回的值，为 None 时报 KeyError
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    bool -- 是否已开放
    """
    return cast(bool, _get(OPEN, cid, default, game))


def set_open(cid: int, value: bool = True) -> None:
    """
    把一个待开放设施的开放情况设为 value，写进当前缓冲区。表里这个设施的值已等于 value 时不写
    Keyword arguments:
    cid -- 待开放设施id
    value -- 是否开放
    """
    _set(OPEN, cid, value)


@reset.repair
def open_by_level() -> None:
    """
    按各设施当前等级开放够条件的待开放设施与各线，写进当前缓冲区。
    对 Facility_open.csv 的每一项，若其 zone_cid // 10 等于某设施当前效果id // 10
    且该效果id % 10 不小于 zone_cid % 10，则设为已开放。
    随后按 LINE_LEVELS 开放尚缺的招募线与生产线。各项已开放时不写。
    该函数经 reset.repair 登记，在每次读档时运行
    """
    for cid, data in game_config.config_facility.items():
        levels = game_config.config_facility_effect_data[data.name]
        effect_cid = levels[level(cid)]
        for open_cid, room in game_config.config_facility_open.items():
            zone = room.zone_cid
            if zone // 10 == effect_cid // 10 and effect_cid % 10 >= zone % 10:
                set_open(open_cid, True)
    for cid, kind, needs in LINE_LEVELS:
        line_ids = [i for i, need in enumerate(needs) if level(cid) >= need]
        if kind == "recruit":
            recruit.open_lines(line_ids)
        else:
            production.open_lines(kind, line_ids)


def aromatherapy_sessions(game: core.GameState | None = None) -> int:
    """
    疗养庭院当前等级对应的每日香薰疗愈定额：5 级及以上 3 次，4 级 2 次，其余 1 次
    Keyword arguments:
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 每日香薰疗愈定额
    """
    now = level(COURTYARD, game=game)
    return 3 if now >= 5 else 2 if now == 4 else 1


def refill_aromatherapy() -> None:
    """把当前缓冲区的计数 tallies.AROMATHERAPY 设为当前定额 aromatherapy_sessions()"""
    tallies.set(tallies.AROMATHERAPY, aromatherapy_sessions())


@reset.repair
def fill_aromatherapy() -> None:
    """
    当前缓冲区的计数表未记录 tallies.AROMATHERAPY 时，调用 refill_aromatherapy 补填。
    该项已记录（含 0）时不写。经 reset.repair 登记，在每次读档时运行
    """
    if not tallies.recorded(tallies.AROMATHERAPY):
        refill_aromatherapy()


def raise_level(cid: int, value: int) -> None:
    """
    把设施等级设为 value 并调用 open_by_level，
    再把前后 aromatherapy_sessions() 之差加到 tallies.AROMATHERAPY。
    差值为 0 时不写计数，仅疗养庭院定额变化时写入差值
    Keyword arguments:
    cid -- 设施id
    value -- 目标等级
    """
    before = aromatherapy_sessions()
    set_level(cid, value)
    open_by_level()
    tallies.add(tallies.AROMATHERAPY, aromatherapy_sessions() - before)


def effectiveness(game: core.GameState | None = None) -> int | float:
    """
    基地效率，单位为百分数
    Keyword arguments:
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    int | float -- 效率
    """
    return cast(int | float, working.get(None, EFFECTIVENESS, game))


def set_effectiveness(value: int | float) -> None:
    """
    把基地效率设为 value，写进当前缓冲区。当前效率与 value 值相等、类型相同时不写
    Keyword arguments:
    value -- 效率，单位为百分数
    """
    old = effectiveness()
    if old != value or type(old) is not type(value):
        working.put(None, EFFECTIVENESS, value)


def effect(name: str, game: core.GameState | None = None) -> int:
    """
    设施在当前等级的效果值
    Keyword arguments:
    name -- 设施名，即 Facility.csv 里按当前语言的名字
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 效果值，没有叫这个名字的设施时为 0
    """
    for cid, data in game_config.config_facility.items():
        if data.name == name:
            levels = game_config.config_facility_effect_data[name]
            effect_cid = levels[level(cid, game=game)]
            return game_config.config_facility_effect[effect_cid].effect
    return 0


def people_max(game: core.GameState | None = None) -> int:
    """
    干员人数上限：宿舍区当前等级的效果值
    Keyword arguments:
    game -- 给出时读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 人数上限
    """
    return effect(get_text._("宿舍区"), game)
