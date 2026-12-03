"""连续时间结算的需求增量计算与批量暂存：疲劳、饥饿、休息、睡眠、精液吸收与玩家技艺理智消耗"""

import random
from fractions import Fraction
from types import FunctionType

from Script.Config import game_config
from Script.Core import get_text, num
from Script.Design import (
    attr_calculation,
    basement,
    handle_npc_ai_in_h,
    handle_premise,
)
from Script.Modules.domains import (
    abilities,
    activity,
    dirty,
    facility,
    flags,
    identity,
    needs,
    player_ability,
    prison,
)

_: FunctionType = get_text._
""" 翻译api """

_drunk_sex_common = None
""" drunk_sex_common 模块的延迟导入缓存 """
_dormitory_manager_system = None
""" dormitory_manager_system 模块的延迟导入缓存 """


def stage_need(
    updates: dict[str, num.Num],
    orig_val: num.Num,
    stat: str,
    new_val: num.Num,
) -> None:
    """
    若新值与原值不等或类型不同，记入待提交的需求更新表；恢复为原值且同类型时移出
    Keyword arguments:
    updates -- 本次结算的待提交需求更新表
    orig_val -- 结算前该需求项的原值
    stat -- 需求项键名
    new_val -- 计算后的新值
    """
    if new_val is orig_val:
        updates.pop(stat, None)
        return
    new_kind = type(new_val)
    if new_kind is not type(orig_val):
        updates[stat] = new_val
        return
    if new_kind is Fraction:
        if (
            new_val.numerator != orig_val.numerator
            or new_val.denominator != orig_val.denominator
        ):
            updates[stat] = new_val
        else:
            updates.pop(stat, None)
        return
    if new_val != orig_val:
        updates[stat] = new_val
    else:
        updates.pop(stat, None)


def semen_absorb_into(
    character_id: int,
    true_add_time: int,
    body_part: int,
    orig: needs.Needs,
    updates: dict[str, num.Num],
) -> None:
    """
    结算指定部位精液吸收，并将饥饿度变化暂存到 updates 中
    Keyword arguments:
    character_id -- 角色id
    true_add_time -- 实际行动时间
    body_part -- 身体部位id
    orig -- 结算前需求快照
    updates -- 待提交的需求更新表
    """
    now_body_semen = dirty.body_semen_amount(character_id, body_part)
    if now_body_semen <= 0:
        return
    rate_n = max(100, num.whole(now_body_semen))
    absorb_ml: num.Num = num.add_rational(
        0, rate_n * true_add_time, 500, hi=now_body_semen
    )
    with dirty.editing(character_id) as d:
        d.body_semen[body_part][1] -= absorb_ml
        d.absorbed_total_semen += absorb_ml
        cur_hunger = updates.get("hunger", orig["hunger"])
        if type(absorb_ml) is int and type(cur_hunger) is int:
            new_hunger: num.Num = max(cur_hunger - absorb_ml, 0)
        else:
            new_hunger = num.add_rational(
                cur_hunger, -absorb_ml.numerator, absorb_ml.denominator, lo=0
            )
        stage_need(updates, orig["hunger"], "hunger", new_hunger)
        if d.body_semen[body_part][1] < 3:
            d.body_semen[body_part][1] = 0
        d.body_semen[body_part][2] = attr_calculation.get_semen_now_level(
            d.body_semen[body_part][1], body_part, 0
        )


def settle_tired_into(
    character_id: int,
    true_add_time: int,
    orig: needs.Needs,
    updates: dict[str, num.Num],
    rate: Fraction,
) -> None:
    """
    计算醒着时的疲劳增量并暂存到 updates 中
    Keyword arguments:
    character_id -- 角色id
    true_add_time -- 实际行动时间（分钟）
    orig -- 结算前需求快照
    updates -- 待提交的需求更新表
    rate -- 每分钟基础疲劳速率
    """
    if not handle_premise.handle_time_stop_off(character_id):
        return
    tn = rate.numerator * true_add_time
    td = rate.denominator
    if handle_premise.handle_aromatherapy_flag_8(character_id):
        tn *= 4
        td *= 5
    if orig["drunk"] > 0:
        global _drunk_sex_common
        if _drunk_sex_common is None:
            from Script.System.Sex_System import (
                drunk_sex_common as _drunk_module,
            )

            _drunk_sex_common = _drunk_module
        drunk_level, __ = _drunk_sex_common.get_drunk_level(character_id)
        if drunk_level > 0:
            tn *= 10 + drunk_level
            td *= 10
    new_tired = num.add_rational(orig["tired"], tn, td, hi=160)
    stage_need(updates, orig["tired"], "tired", new_tired)


def settle_hunger_into(
    orig: needs.Needs,
    true_add_time: int,
    updates: dict[str, num.Num],
    rate: Fraction,
) -> None:
    """
    计算饥饿度增量并暂存到 updates 中
    Keyword arguments:
    orig -- 结算前需求快照
    true_add_time -- 实际行动时间（分钟）
    updates -- 待提交的需求更新表
    rate -- 体力气力全满时每分钟的饥饿速率
    """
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
        true_add_time * rate.numerator * pct * h_num * m_num,
        rate.denominator * 100 * h_den * m_den,
        hi=240,
    )
    stage_need(updates, orig["hunger"], "hunger", new_hunger)


def settle_rest_into(
    character_id: int,
    true_add_time: int,
    orig: needs.Needs,
    updates: dict[str, num.Num],
) -> None:
    """
    计算休息时的体力气力回复并暂存到 updates 中
    Keyword arguments:
    character_id -- 角色id
    true_add_time -- 实际行动时间（分钟）
    orig -- 结算前需求快照
    updates -- 待提交的需求更新表
    """
    talent = abilities.talent(character_id)
    if handle_premise.handle_in_rest_room_or_dormitory(character_id):
        now_level = facility.level(31)
        facility_cid = game_config.config_facility_effect_data[_("休息室")][
            int(now_level)
        ]
        facility_effect = game_config.config_facility_effect[
            facility_cid
        ].effect
        if type(facility_effect) is int:
            adj_n, adj_d = 100 + facility_effect, 100
        else:
            eff = num.exact(facility_effect)
            adj_n = 100 * eff.denominator + eff.numerator
            adj_d = 100 * eff.denominator
    else:
        adj_n, adj_d = 3, 10
    if talent[351]:
        adj_n *= 7
        adj_d *= 10
    elif talent[352]:
        adj_n *= 3
        adj_d *= 2
    if handle_premise.handle_imprisonment_1(character_id):
        setting = prison.setting(4)
        if setting == 0:
            adj_d *= 2
        elif setting == 2:
            adj_n *= 3
            adj_d *= 2
    hit_max = orig["hit_max"]
    mana_max = orig["mana_max"]
    new_hit = num.add_rational(
        orig["hit"],
        (hit_max * 3 + 10000) * true_add_time * adj_n,
        1000 * adj_d,
        hi=hit_max,
    )
    new_mana = num.add_rational(
        orig["mana"],
        (mana_max * 3 + 10000) * true_add_time * adj_n,
        500 * adj_d,
        hi=mana_max,
    )
    stage_need(updates, orig["hit"], "hit", new_hit)
    stage_need(updates, orig["mana"], "mana", new_mana)


def settle_sleep_into(
    character_id: int,
    true_add_time: int,
    orig: needs.Needs,
    updates: dict[str, num.Num],
) -> bool:
    """
    计算睡眠时的疲劳、熟睡与体力气力变化并暂存到 updates 中；自然醒来时先行提交并返回 True
    Keyword arguments:
    character_id -- 角色id
    true_add_time -- 实际行动时间（分钟）
    orig -- 结算前需求快照
    updates -- 待提交的需求更新表
    Return arguments:
    bool -- 干员自然醒来并中断后续睡眠回复时返回 True，否则返回 False
    """
    global _dormitory_manager_system
    if _dormitory_manager_system is None:
        from Script.System.Dormitory_System import (
            dormitory_manager_system as _dorm_module,
        )

        _dormitory_manager_system = _dorm_module
    dormitory_manager_system = _dormitory_manager_system
    talent = abilities.talent(character_id)
    tired_before = orig["tired"]
    sleep_before = orig["sleep"]
    tired_w = num.whole(tired_before)
    new_tired = num.add_rational(tired_before, -true_add_time, 3, lo=0)
    stage_need(updates, tired_before, "tired", new_tired)
    level, __ = attr_calculation.get_sleep_level(sleep_before)
    if level <= 1:
        add_sn, add_sd = true_add_time * (160 + tired_w) * 3, 320
    else:
        add_sn = true_add_time * (160 + tired_w) * random.randint(-30, 60)
        add_sd = 16000
    if (
        new_tired <= 0
        and handle_premise.handle_time_day(character_id)
        and handle_premise.handle_self_not_sleep_pills(character_id)
        and handle_premise.handle_drunk_level_0(character_id)
    ):
        new_sleep = num.add_rational(
            sleep_before, -add_sn, add_sd, hi=100, lo=0
        )
        stage_need(updates, sleep_before, "sleep", new_sleep)
        if new_sleep <= 0 and character_id:
            if updates:
                needs.set(character_id, **updates)
                updates.clear()
            if (
                activity.position(0) == activity.position(character_id)
                and activity.target(0) == character_id
                and flags.get(character_id, "unconscious_h") == 1
            ):
                info_text = _("\n{0}已经睡饱了，从睡梦中自然苏醒过来\n").format(
                    identity.of(character_id).name
                )
                handle_npc_ai_in_h.recover_from_unconscious_h(0, info_text)
            else:
                from Script.Modules.gameplay_resolution import plan_queue

                plan_queue.interrupt(character_id)
            return True
    else:
        new_sleep = num.add_rational(sleep_before, add_sn, add_sd, hi=100, lo=0)
        stage_need(updates, sleep_before, "sleep", new_sleep)
    adj_n, adj_d = 1, 1
    if talent[351]:
        adj_n, adj_d = 7, 10
    elif talent[352]:
        adj_n, adj_d = 3, 2
    if handle_premise.handle_imprisonment_1(character_id):
        setting = prison.setting(4)
        if setting == 0:
            adj_d *= 2
        elif setting == 2:
            adj_n *= 3
            adj_d *= 2
    else:
        eff = num.exact(basement.calc_facility_efficiency(4))
        if type(eff) is int:
            adj_n *= eff
        else:
            adj_n *= eff.numerator
            adj_d *= eff.denominator
        knowledge_level = (
            dormitory_manager_system.get_dormitory_manager_knowledge(
                character_id
            )
        )
        if knowledge_level:
            adj_n *= 20 + knowledge_level
            adj_d *= 20
    hit_max = orig["hit_max"]
    mana_max = orig["mana_max"]
    new_hit = num.add_rational(
        orig["hit"],
        (hit_max + 1200) * true_add_time * adj_n,
        400 * adj_d,
        hi=hit_max,
    )
    new_mana = num.add_rational(
        orig["mana"],
        (mana_max + 1200) * true_add_time * adj_n,
        200 * adj_d,
        hi=mana_max,
    )
    stage_need(updates, orig["hit"], "hit", new_hit)
    stage_need(updates, orig["mana"], "mana", new_mana)
    return False


def settle_player_ability_into(
    character_id: int,
    true_add_time: int,
    orig: needs.Needs,
    updates: dict[str, num.Num],
) -> None:
    """
    计算玩家源石技艺的理智消耗并暂存到 updates 中
    Keyword arguments:
    character_id -- 角色id（玩家为0）
    true_add_time -- 实际行动时间（分钟）
    orig -- 结算前需求快照
    updates -- 待提交的需求更新表
    """
    if player_ability.get(character_id, "visual"):
        talent = abilities.talent(character_id)
        multiple = max(talent[307] + talent[308] + talent[309], 1)
        cur_sanity = updates.get("sanity", orig["sanity"])
        down_sp = min(Fraction(true_add_time * multiple, 12), cur_sanity)
        stage_need(updates, orig["sanity"], "sanity", cur_sanity - down_sp)
        player_ability.add_sanity_cost(character_id, down_sp)
    if handle_premise.handle_time_stop_on(character_id):
        cur_sanity = updates.get("sanity", orig["sanity"])
        down_sp = min(true_add_time * 2, cur_sanity)
        stage_need(updates, orig["sanity"], "sanity", cur_sanity - down_sp)
        player_ability.add_sanity_cost(character_id, down_sp)
