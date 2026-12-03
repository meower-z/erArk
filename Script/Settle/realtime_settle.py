"""随行为时间推进的实时结算：玩家实时数据、角色随时间自动变化的数值、精液流动与吸收、疲劳、休息与睡眠等"""

import random
import datetime
import functools
from fractions import Fraction
from types import FunctionType
from typing import TYPE_CHECKING
from Script.Core import game_path_config, constant, get_text, num
from Script.Design import (
    attr_calculation,
    game_time,
    handle_premise,
    handle_npc_ai_in_h,
)
from Script.Modules.gameplay_resolution import semen_dirty_service, ui_hooks
from Script.Config import game_config
from Script.Modules.domains import abilities, action_info, activity, dirty
from Script.Modules.domains import entertainment, flags, h_meters
from Script.Modules.domains import h_state, modes, needs, player_ability
from Script.Modules.domains import playthrough, pregnancy, identity
from Script.Modules.domains import scene_state
from Script.Settle import realtime_needs as _rt_needs

if TYPE_CHECKING:
    from Script.Kernel import core

game_path = game_path_config.game_path
_: FunctionType = get_text._
""" 翻译api """

_drunk_sex_common = None
""" drunk_sex_common 模块的延迟导入缓存（规避循环导入，同时消除每角色每轮重复导入的开销） """
_common_default = None
""" common_default 模块的延迟导入缓存（同上） """
_base_chara_state_exact = None
""" base_chara_state_common_settle(exact=True) 的缓存偏函数 """
_map_handle = None
""" map_handle 模块的延迟导入缓存（同上） """

# 随时间增长的数值每分钟的基础量，取按段取整的结算在行为快照场景里的实际增长率：按段取整时干员 1~5 分钟的短段
# 平均只得到公式的一部分，玩家的 5 分钟等待则因每段至少 1 点疲劳而多得
TIRED_PER_MINUTE_PLAYER = Fraction(11, 60)
""" 玩家醒着时每分钟的疲劳 """
TIRED_PER_MINUTE_NPC = Fraction(7, 72)
""" 干员醒着时每分钟的疲劳 """
URINE_PER_MINUTE = Fraction(4, 5)
""" 每分钟的尿意（尿意增长难度为「中」时；难度按 设置值/2 缩放） """
HUNGER_PER_MINUTE = Fraction(3, 4)
""" 体力气力全满时每分钟的饥饿 """
MILK_PER_MINUTE = Fraction(3, 8)
""" 有泌乳素质的干员每分钟的乳汁 """


def judge_pl_real_time_data() -> None:
    """
    玩家实时数据结算\n
    Keyword arguments:
    无\n
    Return arguments:
    无
    """

    love_hotel_room_lv = entertainment.hotel_room()

    # 酒店退房时间到了则退房
    if love_hotel_room_lv > 0:
        if (
            game_time.judge_date_big_or_small(
                game_time.now(), action_info.get(0, "check_out_time")
            )
            > 0
        ):
            # 输出提示信息
            room_name = [_("标间"), _("情趣主题房"), _("顶级套房")]
            ui_hooks.emit_notice(
                _("\n您入住的{0}到退房时间了，已自动退房\n").format(
                    room_name[love_hotel_room_lv - 1]
                )
            )
            # 结算
            entertainment.set_hotel_room(0)
            action_info.set(0, "check_out_time", datetime.datetime(1, 1, 1))

    # 体外无壳卵：排出满1小时的卵进行受精判定
    from Script.System.Pregnancy_System import soft_egg_handle

    soft_egg_handle.check_soft_eggs_fertilization()


def character_aotu_change_value(
    character_id: int,
    now_time: datetime.datetime,
    since: datetime.datetime,
) -> None:
    """
    结算角色随时间自动增加的数值：当前行为与 (since, now_time) 重叠的那段，每分钟按比率精确累加，
    所以怎样切段结算合计都一样；重叠 0 分钟时不改数值
    Keyword arguments:
    character_id -- 角色id
    now_time -- 结算到的时间
    since -- 从这一时刻算起
    """
    global _drunk_sex_common
    if _drunk_sex_common is None:
        from Script.System.Sex_System import drunk_sex_common as _drunk_module

        _drunk_sex_common = _drunk_module
    drunk_sex_common = _drunk_sex_common
    now_behavior_id = activity.behavior(character_id).behavior_id
    if not identity.exists(activity.target(character_id)):
        activity.set_target(character_id, character_id)
    true_add_time = get_true_add_time(character_id, now_time, since)
    if character_id == 0:
        settle_sex_class_notify(
            identity.of(0), now_behavior_id, now_time, since
        )
    if true_add_time == 0:
        return

    orig = needs.of(character_id)
    updates: dict[str, num.Num] = {}

    if now_behavior_id == constant.Behavior.SLEEP:
        if _rt_needs.settle_sleep_into(
            character_id, true_add_time, orig, updates
        ):
            orig = needs.of(character_id)
    else:
        _rt_needs.settle_tired_into(character_id, true_add_time, orig, updates)
        if now_behavior_id == constant.Behavior.REST:
            _rt_needs.settle_rest_into(
                character_id, true_add_time, orig, updates
            )

    if character_id != 0 or playthrough.setting(playthrough.DIFFICULTY, 12):
        pct = random.randint(80, 120)
        diff11 = playthrough.setting(playthrough.DIFFICULTY, 11)
        new_urine = num.add_rational(
            orig["urine"], true_add_time * pct * diff11, 250, hi=300
        )
        _rt_needs.stage_need(updates, orig["urine"], "urine", new_urine)

    cur_hit = updates.get("hit", orig["hit"])
    cur_mana = updates.get("mana", orig["mana"])
    hit_max = orig["hit_max"]
    mana_max = orig["mana_max"]
    hit_w = num.whole(cur_hit)
    mana_w = num.whole(cur_mana)
    pct = random.randint(80, 120)
    h_num, h_den = (
        (1, 1) if hit_w == hit_max else (2 * hit_max - hit_w, hit_max)
    )
    m_num, m_den = (
        (1, 1) if mana_w == mana_max else (2 * mana_max - mana_w, mana_max)
    )
    new_hunger = num.add_rational(
        orig["hunger"],
        true_add_time * 3 * pct * h_num * m_num,
        400 * h_den * m_den,
        hi=240,
    )
    _rt_needs.stage_need(updates, orig["hunger"], "hunger", new_hunger)

    if orig["drunk"] > 0:
        if updates:
            needs.set(character_id, **updates)
            updates.clear()
        drunk_sex_common.reduce_drunk_point(character_id, true_add_time)
        orig = needs.of(character_id)

    if character_id == 0:
        if not flags.get(character_id, "is_h"):
            last_time = action_info.get(character_id, "last_eaj_add_time")
            if (game_time.now() - last_time) > datetime.timedelta(minutes=30):
                h_meters.add(character_id, "eja", -true_add_time * 10, min=0)
        h_meters.add(
            character_id,
            "semen",
            Fraction(true_add_time, 20),
            max=h_meters.of(character_id)["semen_max"],
        )
        _rt_needs.settle_player_ability_into(
            character_id, true_add_time, orig, updates
        )
        if updates:
            needs.set(character_id, **updates)
        if not handle_premise.handle_time_stop_on(
            character_id
        ) and handle_premise.handle_scene_someone_sleeping(character_id):
            settle_sleep_h(character_id, true_add_time)
    else:
        if dirty.has_semen_flow(character_id):
            settle_semen_flow(character_id, true_add_time)
        if dirty.body_semen_amount(character_id, 8) > 0:
            _rt_needs.semen_absorb_into(
                character_id, true_add_time, 8, orig, updates
            )
        if dirty.body_semen_amount(character_id, 15) > 0:
            _rt_needs.semen_absorb_into(
                character_id, true_add_time, 15, orig, updates
            )
        if abilities.talent(character_id)[27]:
            pct = random.randint(80, 120)
            milk_max = pregnancy.milk_max(character_id)
            new_milk = num.add_rational(
                orig["milk"], true_add_time * 3 * pct, 800, hi=milk_max
            )
            _rt_needs.stage_need(updates, orig["milk"], "milk", new_milk)
        if updates:
            needs.set(character_id, **updates)
        if (
            handle_premise.handle_unconscious_flag_0(character_id)
            and handle_premise.handle_normal_1(character_id)
            and handle_premise.handle_normal_5(character_id)
            and handle_premise.handle_normal_6(character_id)
        ):
            settle_conscious_continuous(character_id, true_add_time)


def settle_sex_class_notify(
    pl_character_data: identity.Identity,
    now_behavior_id: str,
    now_time: datetime.datetime,
    since: datetime.datetime,
) -> None:
    """
    输出性技实操课的三次提醒（Plan 22 四期 §3.28.6、§3.28.9）

        1. 预约日当天玩家起床后 —— "今天几点在哪间教室有一节你安排的课"
        2. 节次开始前30分钟 —— "选修与点名必修的学生会在开课前 10 分钟动身赶来"
        3. 预定的下课时刻 —— "可以就此结束，也可以继续下去"，只在课上着的时候才发

    第三次的措辞必须写明不强制，否则玩家会以为系统在催他下课——
       玩家还在课堂 H 里时，下课时间由玩家手动决定（口径68），系统不自动下课；
       课堂 H 以别的方式结束（玩家已不在 H）时，由 settle_orphan_class 一并下课（Plan 32 §3.1）。
    Keyword arguments:
    pl_character_data -- 玩家角色数据
    now_behavior_id -- 玩家当前的行为id
    now_time -- 当前时刻
    since -- 上一次结算到的时刻；只发 (since, now_time] 里跨过的提醒
    Return arguments:
    无
    """
    from Script.System.Education_System import sex_class_handle

    text_list = []
    start_time = activity.behavior(pl_character_data.cid).start_time or since
    # 第一次：起床时，只在结算到起床开始的那一段里发
    if (
        now_behavior_id == constant.Behavior.GET_UP
        and since <= start_time < now_time
    ):
        wake_text = sex_class_handle.get_today_class_notify_text()
        if wake_text:
            text_list.append(wake_text)
    # 第二、三次：跨越判定，从行为开始与上一次结算中更晚的那个算起
    text_list.extend(
        sex_class_handle.check_and_send_notify(max(start_time, since), now_time)
    )
    for now_text in text_list:
        ui_hooks.emit_notice(now_text, use_text_width=True)


def get_true_add_time(
    character_id: int,
    now_time: datetime.datetime,
    since: datetime.datetime,
) -> int:
    """
    获取真实的行动时间\n
    Keyword arguments:\n
    character_id -- 角色id\n
    now_time -- 当前时间\n
    since -- 从这一时刻算起\n
    Return arguments:\n
    true_add_time -- 真实的行动时间\n
    """
    now_behavior = activity.behavior(character_id)
    add_time = now_behavior.duration
    start_dt = now_behavior.start_time
    if (
        start_dt.second == 0
        and start_dt.microsecond == 0
        and now_time.second == 0
        and now_time.microsecond == 0
        and since.second == 0
        and since.microsecond == 0
    ):
        start_min = game_time.minutes(start_dt)
        since_min = game_time.minutes(since)
        until_min = game_time.minutes(now_time)
        true_start = start_min if start_min >= since_min else since_min
        end_min = start_min + add_time
        true_end = end_min if end_min <= until_min else until_min
        return true_end - true_start if true_end > true_start else 0
    true_start_time = max(start_dt, since)
    now_character_end_time = game_time.get_sub_date(
        minute=add_time, old_date=start_dt
    )
    true_end_time = min(now_character_end_time, now_time)
    true_add_time = int((true_end_time - true_start_time).total_seconds() / 60)
    return max(true_add_time, 0)


def settle_semen_flow(character_id: int, true_add_time: int) -> None:
    """
    结算精液流动\n
    Keyword arguments:\n
    character_id -- 角色id\n
    true_add_time -- 实际行动时间\n
    """
    # 每个目标每分钟最多流入 2 ml
    flow_semen_max = true_add_time * 2

    new_flow_list = []
    # 遍历每个部位的精液流动
    for all_flow_dict in dirty.view(character_id).semen_flow:
        # 如果all_flow_dict没有键"targets"，则跳过
        if "targets" not in all_flow_dict:
            continue
        # 实际流动的精液总量
        all_real_flow = 0
        # 源头数据
        source_id = all_flow_dict["source"]["id"]
        source_type = all_flow_dict["source"]["type"]
        new_target_list = []
        # 遍历每个流动的目标
        for now_flow_dict in all_flow_dict["targets"]:
            if now_flow_dict["remaining_volume"] > 0:
                # 计算该部位的精液流动
                now_flow = min(
                    flow_semen_max, now_flow_dict["remaining_volume"]
                )
                all_real_flow += now_flow
                now_flow_dict["remaining_volume"] -= now_flow
                now_part_cid = now_flow_dict["id"]
                semen_dirty_service.update_semen_dirty(
                    character_id=character_id,
                    part_cid=now_part_cid,
                    part_type=now_flow_dict["type"],
                    semen_count=now_flow,
                    update_shoot_position_flag=False,
                )
                # 如果目标部位的精液流动完毕，则将其从流动列表中移除
                if now_flow_dict["remaining_volume"] > 0:
                    new_target_list.append(now_flow_dict)
        # 更新流动的目标列表
        all_flow_dict["targets"] = new_target_list
        # 遍历完全目标后，如果实际流动的精液总量大于0，则在源头部位减少相应的精液量
        if all_real_flow > 0:
            semen_dirty_service.update_semen_dirty(
                character_id=character_id,
                part_cid=source_id,
                part_type=source_type,
                semen_count=-all_real_flow,
                update_shoot_position_flag=False,
            )
        # 如果源头部位的精液流动完毕，则将其从流动列表中移除，否则将其加入新的流动列表
        if len(all_flow_dict["targets"]):
            new_flow_list.append(all_flow_dict)
    # 更新流动的源头列表
    with dirty.editing(character_id) as d:
        d.semen_flow = new_flow_list


def semen_absorb(character_id: int, true_add_time: int, body_part: int) -> None:
    """
    结算精液吸收\n
    Keyword arguments:\n
    character_id -- 角色id\n
    true_add_time -- 实际行动时间\n
    body_part -- 身体部位id\n
    """
    orig = needs.of(character_id)
    updates: dict[str, num.Num] = {}
    _rt_needs.semen_absorb_into(
        character_id, true_add_time, body_part, orig, updates
    )
    if updates:
        needs.set(character_id, **updates)


def change_character_persistent_state(character_id: int) -> None:
    """
    结算角色的状态是否会持续\n
    Keyword arguments:\n
    character_id -- 角色id\n
    """
    ids = None if flags.get(character_id, "is_h") else (8, 9)
    items = h_state.active_body_items(character_id, ids)
    if not items:
        return
    now_time = game_time.now()
    for item_id, end_time in items:
        if end_time is not None and game_time.judge_date_big_or_small(
            now_time, end_time
        ):
            h_state.set_body_item(character_id, item_id, False, None)


def settle_tired(character_id: int, true_add_time: int) -> None:
    """
    疲劳值结算：不睡觉、不在时停中时，每分钟增加 TIRED_PER_MINUTE_PLAYER / TIRED_PER_MINUTE_NPC，最多到 160
    参数:
        character_id (int): 角色ID
        true_add_time (int): 实际行动时间（分钟）
    返回:
        None
    """
    if activity.behavior(character_id).behavior_id == constant.Behavior.SLEEP:
        return
    orig = needs.of(character_id)
    updates: dict[str, num.Num] = {}
    _rt_needs.settle_tired_into(character_id, true_add_time, orig, updates)
    if updates:
        needs.set(character_id, **updates)


def settle_rest(character_id: int, true_add_time: int) -> None:
    """
    休息状态结算：恢复体力和气力
    参数:
        character_id (int): 角色ID
        true_add_time (int): 实际行动时间（分钟）
    返回:
        None
    """
    orig = needs.of(character_id)
    updates: dict[str, num.Num] = {}
    _rt_needs.settle_rest_into(character_id, true_add_time, orig, updates)
    if updates:
        needs.set(character_id, **updates)


def settle_sleep(character_id: int, true_add_time: int) -> None:
    """
    睡眠状态结算：每分钟减少疲劳 1/3，增加熟睡，恢复体力和气力
    参数:
        character_id (int): 角色ID
        true_add_time (int): 实际行动时间（分钟）
    返回:
        None
    """
    orig = needs.of(character_id)
    updates: dict[str, num.Num] = {}
    _rt_needs.settle_sleep_into(character_id, true_add_time, orig, updates)
    if updates:
        needs.set(character_id, **updates)


def settle_player_ability(character_id: int, true_add_time: int) -> None:
    """
    玩家源石技艺结算：视觉系技艺每分钟消耗理智 1/12（乘倍率），时停每分钟消耗 2；理智不足时耗到 0
    参数:
        character_id (int): 角色ID（玩家为0）
        true_add_time (int): 实际行动时间（分钟）
    返回:
        None
    """
    orig = needs.of(character_id)
    updates: dict[str, num.Num] = {}
    _rt_needs.settle_player_ability_into(
        character_id, true_add_time, orig, updates
    )
    if updates:
        needs.set(character_id, **updates)


ARTS_BREAK_EXEMPT = frozenset(
    {
        constant.Behavior.HYPNOSIS_CANCEL,
        constant.Behavior.TIME_STOP_OFF,
        constant.Behavior.LOW_OBSCENITY_ANUS,
        constant.Behavior.HIGH_OBSCENITY_ANUS,
        constant.Behavior.DO_H_FAIL,
    }
)
""" 玩家在做这些行为时理智耗尽，技艺不中断 """


def _arts_ends_to_plan(
    game: "core.GameState | None" = None,
) -> list[str]:
    """
    要给玩家排上的解除行为：催眠或时停还开着、解除行为还没排上
    Return arguments:
    list -- 解除催眠、解除时停的行为id
    """
    from Script.Modules.gameplay_resolution import plan_queue

    ends: list[str] = []
    if handle_premise.handle_target_in_hypnosis(0):
        ends.append(constant.Behavior.HYPNOSIS_CANCEL)
    if modes.time_stop(game):
        ends.append(constant.Behavior.TIME_STOP_OFF)
    return [b for b in ends if not plan_queue.plan_has(0, b, game)]


def arts_break_due(game: "core.GameState | None" = None) -> bool:
    """
    玩家理智耗尽、还有源石技艺开着且没排上解除
    Return arguments:
    bool -- 该中断技艺时为真
    """
    if (
        needs.of(0, game)["sanity"] > 0
        or activity.behavior(0, game).behavior_id in ARTS_BREAK_EXEMPT
    ):
        return False
    return bool(
        player_ability.get(0, "visual", game) or _arts_ends_to_plan(game)
    )


def break_arts() -> "core.Effects":
    """
    理智耗尽，开着的源石技艺全部中断：关透视，给玩家排上解除催眠与解除时停
    Return arguments:
    Effects -- 要交回内核的打断
    """
    from Script.Modules.gameplay_resolution import instruct_plan_service as ips

    ui_hooks.emit_notice(
        _("\n理智值不足，开启的源石技艺已全部中断\n"),
        style="red",
        use_text_width=True,
    )
    needs.set(0, sanity=0)
    player_ability.set(0, visual=False)
    items: list[core.Effect] = []
    for behavior_id in _arts_ends_to_plan():
        items.extend(ips.plan_instruct_common_settle(behavior_id))
    return tuple(items)


def get_sleep_disturbance_value(
    behavior_id: str, true_add_time: int
) -> num.Num:
    """
    根据玩家行为类型计算对睡眠角色熟睡程度的减轻量：每分钟按行为类型的系数
    参数:
        behavior_id (str): 行为id
        true_add_time (int): 实际行动时间（分钟）
    返回:
        Num -- 本次行为对熟睡程度的减轻量
    """
    behavior_data = game_config.config_behavior.get(behavior_id)
    tags = getattr(behavior_data, "tag", "") if behavior_data else ""

    # 影响排序：插入 > 道具/侍奉 > 性爱 > 非性爱
    factor: num.Num
    if "插入" in tags:
        factor = 3
    elif "道具" in tags or "侍奉" in tags:
        factor = 2
    elif "性爱" in tags:
        factor = 1
    else:
        factor = Fraction(1, 2)
    return true_add_time * factor


def settle_sleep_h(character_id: int, true_add_time: int) -> None:
    """
    结算玩家当前场景内所有睡眠NPC的熟睡程度变化与被吵醒判定
    参数:
        character_id (int): 角色ID
        true_add_time (int): 实际行动时间（分钟）
    返回:
        None
    """
    # 延迟导入并缓存，避免循环导入且不在热路径反复执行导入机制
    global _map_handle, _drunk_sex_common
    if _map_handle is None:
        from Script.Design import map_handle as _map_handle_module

        _map_handle = _map_handle_module
    map_handle = _map_handle
    if _drunk_sex_common is None:
        from Script.System.Sex_System import drunk_sex_common as _drunk_module

        _drunk_sex_common = _drunk_module
    drunk_sex_common = _drunk_sex_common

    scene_path_str = map_handle.get_map_system_path_str_for_list(
        activity.position(character_id)
    )

    # 遍历玩家当前场景内所有睡眠中的NPC
    for sleeper_id in list(scene_state.occupants(scene_path_str)):
        # 上一个被吵醒的角色可能已经把玩家赶出了本场景，此时不再继续结算，避免玩家被连续推开多个场景
        if (
            map_handle.get_map_system_path_str_for_list(
                activity.position(character_id)
            )
            != scene_path_str
        ):
            break
        # 跳过玩家和非睡眠角色
        if sleeper_id == 0:
            continue
        sleeper_data: identity.Identity = identity.of(sleeper_id)
        if activity.behavior(sleeper_id).behavior_id != constant.Behavior.SLEEP:
            continue
        # 等待、休息、睡觉行为，或目标服用安眠药、烂醉爆睡时不受影响
        # 烂醉豁免与安眠药同级：深度昏睡状态不会被动静吵醒，否则会反复吵醒后又立刻重新爆睡
        if (
            activity.behavior(character_id).behavior_id
            in {
                constant.Behavior.WAIT,
                constant.Behavior.REST,
                constant.Behavior.SLEEP,
            }
            or h_state.body_item_on(sleeper_id, 9)
            or drunk_sex_common.get_drunk_level(sleeper_id)[0] >= 3
        ):
            continue

        # 计算本次动作对熟睡程度的影响
        down_sleep = get_sleep_disturbance_value(
            activity.behavior(character_id).behavior_id, true_add_time
        )

        # 仅玩家当前睡奸目标使用完整影响，非睡奸目标影响减半
        is_sleep_h_target = (
            sleeper_id == activity.target(character_id)
            and flags.get(sleeper_data.cid, "unconscious_h") == 1
        )
        if not is_sleep_h_target:
            down_sleep = Fraction(down_sleep, 2)
        if down_sleep <= 0:
            continue

        # 减少熟睡程度；睡眠等级大于1时也照常结算，只是不会进入醒来判定
        needs.set(
            sleeper_id, sleep=max(0, needs.of(sleeper_id)["sleep"] - down_sleep)
        )

        # 重新计算当前熟睡等级
        sleep_level, __ = attr_calculation.get_sleep_level(
            needs.of(sleeper_id)["sleep"]
        )
        # 只有睡眠等级小于等于1时才判定是否被吵醒
        if sleep_level <= 1:
            handle_npc_ai_in_h.judge_weak_up_in_sleep_h(
                character_id, sleeper_id
            )


def settle_conscious_continuous(character_id: int, true_add_time: int) -> None:
    """
    有意识下持续结算：羞耻、苦痛、欲情等状态增减
    参数:
        character_id (int): 角色ID
        true_add_time (int): 实际行动时间（分钟）
    返回:
        None
    """
    global _common_default, _base_chara_state_exact, _map_handle
    if _common_default is None:
        from Script.Settle import common_default as _common_default_module
        from Script.Design import map_handle as _map_handle_module

        _common_default = _common_default_module
        _base_chara_state_exact = functools.partial(
            _common_default_module.base_chara_state_common_settle, exact=True
        )
        _map_handle = _map_handle_module
    base_chara_state_common_settle = _base_chara_state_exact
    map_handle = _map_handle
    now_char_ability = abilities.ability(character_id)
    scene_chara_count = len(
        map_handle.get_chara_now_scene_all_chara_id_list(character_id)
    )
    others_count = scene_chara_count - 2
    other_chara_count_adjust: num.Num | None = None
    if scene_chara_count > 2:
        if handle_premise.handle_group_sex_mode_on(
            character_id
        ) and handle_premise.handle_self_is_h(character_id):
            other_chara_count_adjust = (
                2 if others_count > 20 else Fraction(others_count, 10)
            )
            base_chara_state_common_settle(
                character_id,
                add_time=true_add_time,
                state_id=16,
                base_value=0,
                ability_level=now_char_ability[34],
                extra_adjust=other_chara_count_adjust,
                tenths_add=False,
            )
            base_chara_state_common_settle(
                character_id,
                add_time=true_add_time,
                state_id=23,
                base_value=0,
                ability_level=now_char_ability[34],
                extra_adjust=other_chara_count_adjust,
                tenths_add=False,
            )
        if handle_premise.handle_scene_others_conscious(character_id):
            if handle_premise.handle_not_wear_bra_or_pan(
                character_id
            ) and handle_premise.handle_normal_2(character_id):
                extra = 0
                if handle_premise.handle_not_wear_bra(character_id):
                    extra += 1
                if handle_premise.handle_not_wear_pan(character_id):
                    extra += 2
                base_chara_state_common_settle(
                    character_id,
                    add_time=true_add_time,
                    state_id=16,
                    base_value=0,
                    ability_level=now_char_ability[34],
                    extra_adjust=extra,
                    tenths_add=False,
                )
            if handle_premise.handle_hidden_sex_mode_ge_1(character_id):
                hidden_sex_mode = flags.get(character_id, "hidden_sex_mode")
                extra_add = 4 - hidden_sex_mode + Fraction(others_count, 10)
                base_chara_state_common_settle(
                    character_id,
                    add_time=true_add_time * 5,
                    state_id=16,
                    base_value=0,
                    ability_level=now_char_ability[34],
                    extra_adjust=extra_add,
                    tenths_add=False,
                )
                base_chara_state_common_settle(
                    character_id,
                    add_time=true_add_time * 5,
                    state_id=23,
                    base_value=0,
                    ability_level=now_char_ability[34],
                    extra_adjust=extra_add,
                    tenths_add=False,
                )
    if handle_premise.handle_exhibitionism_sex_mode_ge_1(character_id):
        if other_chara_count_adjust is None:
            other_chara_count_adjust = (
                2 if others_count > 20 else Fraction(others_count, 10)
            )
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 3,
            state_id=16,
            base_value=0,
            ability_level=now_char_ability[34],
            extra_adjust=other_chara_count_adjust,
            tenths_add=False,
        )
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 3,
            state_id=23,
            base_value=0,
            ability_level=now_char_ability[34],
            extra_adjust=other_chara_count_adjust,
            tenths_add=False,
        )
    # 女儿与自己H时增加欲情和心理快感
    if handle_premise.handle_self_is_player_daughter(
        character_id
    ) and handle_premise.handle_self_is_h(character_id):
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 5,
            state_id=12,
            base_value=0,
            ability_level=now_char_ability[33],
            extra_adjust=5,
            tenths_add=False,
        )
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 5,
            state_id=23,
            base_value=0,
            ability_level=now_char_ability[33],
            extra_adjust=5,
            tenths_add=False,
        )
    # 灌肠苦痛增加
    if handle_premise.handle_enema(character_id):
        extra = dirty.enema_capacity(character_id)
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 5,
            state_id=17,
            base_value=0,
            ability_level=now_char_ability[15],
            extra_adjust=extra,
            tenths_add=False,
        )
    # 捆绑时欲情、羞耻、苦痛
    if handle_premise.handle_self_now_bondage(character_id):
        bond_id = h_state.get(character_id, "bondage")
        data = game_config.config_bondage[bond_id]
        adjust = Fraction(data.level, 2)
        for sid in (12, 16, 17):
            base_chara_state_common_settle(
                character_id,
                add_time=true_add_time * 3,
                state_id=sid,
                base_value=0,
                ability_level=now_char_ability[
                    33 if sid == 12 else 34 if sid == 16 else 15
                ],
                extra_adjust=adjust,
                tenths_add=False,
            )
    # 破处下增加苦痛
    first_sex_adjust = 0
    if character_id != 0 and handle_premise.handle_first_sex_in_today(
        character_id
    ):
        first_sex_adjust += 3
    if handle_premise.handle_first_a_sex_in_today(character_id):
        first_sex_adjust += 3
    if handle_premise.handle_first_u_sex_in_today(character_id):
        first_sex_adjust += 10
    if handle_premise.handle_first_w_sex_in_today(character_id):
        first_sex_adjust += 5
    if first_sex_adjust > 0:
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 5,
            state_id=17,
            base_value=0,
            ability_level=now_char_ability[15],
            extra_adjust=first_sex_adjust,
            tenths_add=False,
        )
    # 被监禁状态下持续增长屈服和恐怖
    if handle_premise.handle_imprisonment_1(character_id):
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 5,
            state_id=15,
            base_value=0,
            ability_level=now_char_ability[14],
            extra_adjust=3,
            tenths_add=False,
        )
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 5,
            state_id=18,
            base_value=0,
            ability_level=now_char_ability[17],
            extra_adjust=3,
            tenths_add=False,
        )
    # 浴室中增加润滑
    if handle_premise.handle_h_in_bathroom(character_id):
        base_chara_state_common_settle(
            character_id,
            add_time=true_add_time * 10,
            state_id=8,
            base_value=0,
            tenths_add=False,
        )
