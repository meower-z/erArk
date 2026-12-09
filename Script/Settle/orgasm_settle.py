"""二段结算中的高潮结算：判断高潮次数与高潮程度，处理寸止判定与寸止解放"""

from contextlib import nullcontext
import random
from types import FunctionType
from Script.Core import game_type, get_text
from Script.Design import attr_calculation, handle_premise, second_behavior
from Script.Config import game_config
from Script.Modules.gameplay_resolution import achievement_service
from Script.Modules.gameplay_resolution import ejaculation_service
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Modules.gameplay_resolution import time_hooks
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import abilities, achievement, activity, identity
from Script.Modules.domains import first_record, h_meters, h_state, status
from Script.Protocol.narrative_payloads import Piece
from plugins import character_predicate_index, working_buffer as working

_: FunctionType = get_text._
""" 翻译api """

_orgasm_state_ids_cache: tuple[object, int, tuple[int, ...]] | None = None


def _orgasm_state_ids() -> tuple[int, ...]:
    """惰性缓存 CharacterState.csv 中 type==0 且非 3 号的高潮部位编号元组。"""
    global _orgasm_state_ids_cache
    states = game_config.config_character_state
    size = len(states)
    cached = _orgasm_state_ids_cache
    if cached is None or cached[0] is not states or cached[1] != size:
        ids = tuple(
            sid for sid, cfg in states.items() if cfg.type == 0 and sid != 3
        )
        cached = (states, size, ids)
        _orgasm_state_ids_cache = cached
    return cached[2]


def _may_have_nonzero_status(character_id: int) -> bool:
    """结合稀疏谓词索引与当前缓冲区脏键，以 O(1) 判断角色 body.status 是否可能含非零项。"""
    _, base, revs = working.revision(status.KEY)
    if type(base) is not core.GameState:
        return True
    who = str(character_id)
    if revs[0] and who in working.pending_values(status.KEY):
        return True
    active = character_predicate_index.members(
        base, time_hooks.PRED_NONZERO_STATUS
    )
    if active is None:
        return True
    return who in active


def orgasm_judge(
    character_id: int,
    change_data: game_type.CharacterStatusChange,
    skip_undure: bool = False,
) -> dict[str, tuple[Piece, ...]]:
    """
    判断第二结算中的高潮，都发生哪些高潮，各多少次
    Keyword arguments:
    character_id -- 角色id
    change_data -- 状态变更信息记录对象
    skip_undure -- 是否跳过忍耐高潮的结算
    Return arguments:
    dict[str, tuple[Piece, ...]] -- 玩家射精时返回行为编号到射精前置提示片段的映射，否则返回空字典
    """
    if character_id == 0:
        meters = h_meters.of(0)
        if meters["eja"] < meters["eja_max"] and not skip_undure:
            return {}
        if handle_premise.handle_pl_semen_le_2(0):
            second_behavior.character_get_second_behavior(
                0, "p_no_semen_climax"
            )
            h_meters.set(0, eja=0)
            h_state.set(0, endure_not_shot_count=0)
            return {}
        if not skip_undure and ejaculation_service.emit_endure_panel():
            return {}
        endure_cnt = h_state.get(0, "endure_not_shot_count")
        behavior_id = (
            "p_orgasm_small"
            if endure_cnt == 0
            else ("p_orgasm_strong" if endure_cnt >= 4 else "p_orgasm_normal")
        )
        second_behavior.character_get_second_behavior(0, behavior_id)
        h_meters.set(0, eja=0)
        return {
            behavior_id: ejaculation_service.resolve_ejaculation(emit=False)
        }
    else:
        if (
            not h_state.has_open_edits()
            and not working.get(str(character_id), h_state.KEY)
            and not _may_have_nonzero_status(character_id)
        ):
            return {}
        char_status = status.of(character_id)
        pre_levels = h_state.orgasm_level_map(character_id)
        shoot_pos = h_state.get(character_id, "shoot_position_body")
        can_drink_semen = shoot_pos in (2, 15) and bool(
            abilities.talent(character_id)[31]
        )
        orgasm_ids = _orgasm_state_ids()
        states = game_config.config_character_state
        need_extra = bool(pre_levels) and any(
            lv >= 10
            and sid != 3
            and (cfg := states.get(sid)) is not None
            and cfg.type == 0
            for sid, lv in pre_levels.items()
        )
        normal_orgasm_dict: dict[int, int] = {}
        extra_orgasm_dict: dict[int, int] = {}
        un_count_orgasm_dict: dict[int, int] = {}
        drink_semen_orgasm_flag = False
        triggered = False
        with (
            h_state.editing(character_id) if need_extra else nullcontext()
        ) as hs:
            for orgasm in orgasm_ids:
                val = char_status[orgasm]
                now_data = (
                    attr_calculation.get_status_level(val) if val > 0 else 0
                )
                pre_data = pre_levels.get(orgasm, 0)
                un_count_data = 0
                extra_add = 0
                if orgasm == 21 and can_drink_semen:
                    un_count_data = 1
                    drink_semen_orgasm_flag = True
                if hs is not None and pre_data >= 10:
                    hs.extra_orgasm_feel.setdefault(orgasm, 0)
                    change_data.status_data.setdefault(orgasm, 0)
                    hs.extra_orgasm_feel[orgasm] += int(
                        change_data.status_data[orgasm]
                    )
                    now_threshold = max(1000, 20000 * (0.9 ** (pre_data - 10)))
                    extra_add = int(
                        hs.extra_orgasm_feel[orgasm] // now_threshold
                    )
                    now_data = pre_data + extra_add
                    hs.extra_orgasm_feel[orgasm] -= int(
                        extra_add * now_threshold
                    )
                    hs.extra_orgasm_count += extra_add
                delta = now_data - pre_data
                if delta != 0:
                    normal_orgasm_dict[orgasm] = delta
                if extra_add != 0:
                    extra_orgasm_dict[orgasm] = extra_add
                if un_count_data != 0:
                    un_count_orgasm_dict[orgasm] = un_count_data
                if delta > 0 or extra_add > 0 or un_count_data > 0:
                    triggered = True
        if triggered:
            orgasm_settle_in_second_behavior(
                character_id,
                change_data,
                normal_orgasm_dict,
                extra_orgasm_dict,
                un_count_orgasm_dict,
            )
        if drink_semen_orgasm_flag:
            h_state.set(character_id, shoot_position_body=-1)
    return {}


def orgasm_settle_in_second_behavior(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
    normal_orgasm_dict: dict | None = None,
    extra_orgasm_dict: dict | None = None,
    un_count_orgasm_dict: dict | None = None,
) -> None:
    """
    处理第二结算中的高潮结算
    Keyword arguments:
    character_id -- 角色id
    change_data -- 状态变更信息记录对象
    normal_orgasm_dict -- 普通高潮字典，None 视为空字典
    extra_orgasm_dict -- 额外高潮字典，None 视为空字典
    un_count_orgasm_dict -- 不计数高潮字典，None 视为空字典
    """
    normal_orgasm_dict = normal_orgasm_dict or {}
    extra_orgasm_dict = extra_orgasm_dict or {}
    un_count_orgasm_dict = un_count_orgasm_dict or {}
    part_dict = {
        0: "s",
        1: "b",
        2: "c",
        3: "p",
        4: "v",
        5: "a",
        6: "u",
        7: "w",
        21: "m",
        22: "f",
        23: "h",
    }
    degree_dict = {0: "small", 1: "normal", 2: "strong", 3: "super"}

    supported_orgasm_list = [orgasm for orgasm in part_dict if orgasm != 3]
    orgasm_work_flag = any(
        normal_orgasm_dict.get(orgasm, 0) > 0
        or extra_orgasm_dict.get(orgasm, 0) > 0
        or un_count_orgasm_dict.get(orgasm, 0) > 0
        for orgasm in supported_orgasm_list
    )
    if not orgasm_work_flag:
        return
    ability = abilities.ability(character_id)
    from Script.Settle.common_default import base_chara_experience_common_settle
    from Script.Settle.power_settle import store_power_by_human_power

    time_stop_flag = (
        orgasm_work_flag
        and handle_premise.handle_unconscious_flag_3(character_id)
    )
    orgasm_edge_flag = (
        orgasm_work_flag
        and not time_stop_flag
        and handle_premise.handle_self_orgasm_edge(character_id)
    )
    orgasm_edge_success_flag = False
    if orgasm_edge_flag:
        candidate_orgasm_edge_count = h_state.view(
            character_id
        ).orgasm_edge_count.copy()
        crossed_part_count = 0
        for orgasm in supported_orgasm_list:
            normal_orgasm_data = normal_orgasm_dict.get(orgasm, 0)
            extra_orgasm_data = extra_orgasm_dict.get(orgasm, 0)
            un_count_orgasm_data = un_count_orgasm_dict.get(orgasm, 0)
            if (
                normal_orgasm_data > 0
                or extra_orgasm_data > 0
                or un_count_orgasm_data > 0
            ):
                candidate_orgasm_edge_count[orgasm] = (
                    candidate_orgasm_edge_count.get(orgasm, 0)
                    + normal_orgasm_data
                    + un_count_orgasm_data
                )
                crossed_part_count += 1
        orgasm_edge_success_flag = judge_orgasm_edge_success(
            character_id, candidate_orgasm_edge_count, crossed_part_count
        )
        # 共同寸止失败时，将已累积的寸止计数并入本次不计数高潮一起解放，清空寸止计数并进入解放状态
        if not orgasm_edge_success_flag:
            release_orgasm_dict = un_count_orgasm_dict.copy()
            with h_state.editing(character_id) as hs:
                for orgasm in supported_orgasm_list:
                    held_count = hs.orgasm_edge_count.get(orgasm, 0)
                    if held_count > 0:
                        release_orgasm_dict[orgasm] = (
                            release_orgasm_dict.get(orgasm, 0) + held_count
                        )
                hs.orgasm_edge_count.clear()
                hs.orgasm_edge = 2
            un_count_orgasm_dict = release_orgasm_dict

    part_count = 0  # 部位高潮计数
    tem_orgasm_set = set()  # 临时高潮部位集合
    for orgasm in part_dict:
        # 跳过射精槽
        if orgasm == 3:
            continue

        pre_data = h_state.orgasm_level(
            character_id, orgasm
        )  # 记录里的前高潮程度

        normal_orgasm_data = normal_orgasm_dict.get(orgasm, 0)
        extra_orgasm_data = extra_orgasm_dict.get(orgasm, 0)
        un_count_orgasm_data = un_count_orgasm_dict.get(orgasm, 0)

        # 如果已经进入额外高潮，则将额外高潮次数加入到高潮次数中
        if extra_orgasm_data > 0:
            now_data = pre_data + extra_orgasm_data
        # 否则加入普通高潮次数
        else:
            now_data = pre_data + normal_orgasm_data

        # 如果当前高潮程度大于记录的高潮程度，或者有额外高潮，则进行高潮结算
        if (
            normal_orgasm_data > 0
            or extra_orgasm_data > 0
            or un_count_orgasm_data > 0
        ):
            # 高潮次数统计
            climax_count = normal_orgasm_data + un_count_orgasm_data
            # 刷新记录
            with h_state.editing(character_id) as hs:
                hs.orgasm_level[orgasm] = now_data
                # 时停状态下
                if time_stop_flag:
                    # 绝顶计入时停计数
                    hs.time_stop_orgasm_count.setdefault(orgasm, 0)
                    hs.time_stop_orgasm_count[orgasm] += climax_count
                    continue
                # 如果本次共同寸止成功，则记录该部位并跳过普通结算
                if orgasm_edge_success_flag:
                    # 绝顶计入寸止计数
                    hs.orgasm_edge_count.setdefault(orgasm, 0)
                    hs.orgasm_edge_count[orgasm] += climax_count
            if orgasm_edge_success_flag:
                # 赋予寸止行为
                second_behavior_id = f"{part_dict[orgasm]}_orgasm_edge"
                second_behavior.character_get_second_behavior(
                    character_id, second_behavior_id
                )
                continue
            if handle_premise.handle_group_sex_mode_on(character_id):
                achievement.append_entry("group_sex_record", 2, character_id)
            elif handle_premise.handle_hidden_sex_mode_ge_1(character_id):
                achievement.add_entry("hidden_sex_record", 4)
            elif handle_premise.handle_exhibitionism_sex_mode_ge_1(
                character_id
            ):
                achievement.add_entry("exhibitionism_sex_record", 4)
            if handle_premise.handle_unconscious_flag_1(character_id):
                achievement.add_entry("sleep_sex_record", 3)
            # 该部位高潮计数+1
            part_count += 1
            # 加入高潮部位记录
            tem_orgasm_set.add(orgasm)
            # 本部位本次结算的最高绝顶程度（供无壳卵生的体外排卵判定）
            max_degree = -1
            release_flag = handle_premise.handle_self_orgasm_edge_relase_or_time_stop_orgasm_relase(
                character_id
            )
            roll_count = (
                (0 if climax_count >= 3 else 1)
                if release_flag
                else climax_count
            )
            # 开始根据概率计算
            for __ in range(roll_count):
                # 判断高潮程度
                now_degree = judge_orgasm_degree(now_data)
                # 强绝顶需要该部位敏感度至少为3级
                if now_degree >= 2:
                    if orgasm <= 7:
                        ability_id = orgasm
                    else:
                        ability_id = orgasm + 79
                    if ability[ability_id] < 3:
                        now_degree = 1
                # 赋予二次行为
                second_behavior_id = (
                    f"{part_dict[orgasm]}_orgasm_{degree_dict[now_degree]}"
                )
                second_behavior.character_get_second_behavior(
                    character_id, second_behavior_id
                )
                max_degree = max(max_degree, now_degree)
            # 绝顶解放状态下（含寸止解放与时停解放），如果次数大于等于3，则触发超强绝顶
            if release_flag and climax_count >= 3:
                # 超强绝顶需要该部位敏感度至少为6级，否则变为强绝顶
                now_degree = 3
                if orgasm <= 7:
                    ability_id = orgasm
                else:
                    ability_id = orgasm + 79
                if ability[ability_id] < 6:
                    now_degree = 2
                second_behavior_id = (
                    f"{part_dict[orgasm]}_orgasm_{degree_dict[now_degree]}"
                )
                second_behavior.character_get_second_behavior(
                    character_id, second_behavior_id
                )
                max_degree = max(max_degree, now_degree)
            # 无壳卵生：排卵日与玩家同处时，普通及以上程度的绝顶有概率伴随体外排卵（每排卵日至多一次，命中即消耗机会）
            if (
                max_degree >= 1
                and handle_premise.handle_self_birth_type_egg_soft(character_id)
            ):
                from Script.System.Pregnancy_System import soft_egg_handle

                soft_egg_handle.judge_external_ovulation(
                    character_id, orgasm, max_degree
                )
            if orgasm == 1 and handle_premise.handle_milk_ge_80(character_id):
                second_behavior.character_get_second_behavior(
                    character_id, "b_orgasm_to_milk"
                )
            if orgasm == 6 and handle_premise.handle_urinate_ge_80(
                character_id
            ):
                second_behavior.character_get_second_behavior(
                    character_id, "u_orgasm_to_pee"
                )
            if extra_orgasm_data > 0:
                second_behavior.character_get_second_behavior(
                    character_id, "extra_orgasm"
                )

    if part_count >= 1:
        # 饮精绝顶经验
        if h_state.get(character_id, "shoot_position_body") in [2, 15]:
            base_chara_experience_common_settle(
                character_id, 111, change_data=change_data
            )
    # 如果部位高潮计数大于等于2，则结算多重绝顶
    if part_count >= 2:
        second_behavior_id = f"plural_orgasm_{part_count}"
        second_behavior.character_get_second_behavior(
            character_id, second_behavior_id
        )
        with h_state.editing(character_id) as hs:
            hs.plural_orgasm_set = tem_orgasm_set.copy()
        # 记录该等级多重绝顶的初次达成（时间/地点/参与部位，各等级独立达成、不做高等级回填）
        with first_record.editing(character_id) as fr:
            if part_count not in fr.first_plural_orgasm_dict:
                fr.first_plural_orgasm_dict[part_count] = [
                    game_time.now(),
                    list(activity.position(character_id)),
                    sorted(tem_orgasm_set),
                ]
        if part_count >= 2:
            achievement_service.settle_and_notify(_("绝顶"), 1221)
        if part_count >= 6:
            achievement_service.settle_and_notify(_("绝顶"), 1222)
        if part_count >= 10:
            achievement_service.settle_and_notify(_("绝顶"), 1223)
        # 如果在人力发电室中，则增加人力发电量
        if handle_premise.handle_in_human_power_room(character_id):
            draw_flag = False
            # 如果和玩家在同一位置，则进行显示
            if handle_premise.handle_in_player_scene(character_id):
                draw_flag = True
            store_power_by_human_power(part_count + 3, character_id, draw_flag)


def release_orgasm_edge_now(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
) -> None:
    """
    将该角色累计的寸止计数解放为绝顶，清零寸止计数后，在当前H阶段内立即结算本次新增绝顶的口上与数值
    Keyword arguments:
    character_id -- 角色id
    change_data -- 状态变更信息记录对象（自身结算传根对象，交互对象或群交成员传其TargetChange）
    """
    # 未处于寸止累计时无需解放
    if h_state.get(character_id, "orgasm_edge") == 0:
        return
    # 变为寸止解放状态
    h_state.set(character_id, orgasm_edge=2)
    # 将寸止计数转化为绝顶
    orgasm_settle_in_second_behavior(
        character_id,
        change_data,
        un_count_orgasm_dict=h_state.view(character_id).orgasm_edge_count,
    )
    # 清零寸止计数
    with h_state.editing(character_id) as hs:
        for state_id in game_config.config_character_state:
            if game_config.config_character_state[state_id].type == 0:
                hs.orgasm_edge_count[state_id] = 0
    # 立即结算刚解放绝顶的口上与数值，使其落在退出重置与退出奖励之前，同样按部位仅取最高绝顶程度触发口上
    second_behavior.second_behavior_effect(
        character_id, change_data, orgasm_settle_flag=True
    )


def judge_orgasm_degree(level_count: int) -> int:
    """
    判断高潮程度
    Keyword arguments:
    level_count -- 高潮次数，10级以下为当前等级，以上则为10+额外高潮次数
    Return arguments:
    int -- 高潮程度，0小绝顶，1普通绝顶，2强绝顶，3超强绝顶
    """
    # 小、普、强的基础概率
    base_probability = [0.98, 0.02, 0.00]
    # 开始根据高潮次数计算概率
    for _ in range(level_count - 1):
        # 前半段减少小的，增加普的和强的
        if base_probability[0] > 0:
            base_probability[0] -= 0.12
            base_probability[1] += 0.10
            base_probability[2] += 0.02
        # 后半段减少普的0.05，增加强的0.05
        else:
            base_probability[1] -= 0.05
            base_probability[2] += 0.05
    # 确保概率不为负数
    base_probability = [max(0, p) for p in base_probability]
    # 随机抽取概率
    random_num = random.uniform(0, sum(base_probability))
    # 判断高潮程度
    if random_num < base_probability[0]:
        return 0
    elif random_num < base_probability[0] + base_probability[1]:
        return 1
    else:
        return 2


def judge_orgasm_edge_success(
    character_id: int,
    orgasm_edge_count: dict | None = None,
    crossed_part_count: int = 1,
) -> bool:
    """
    判断高潮寸止是否成功
    Keyword arguments:
    character_id -- 角色id
    orgasm_edge_count -- 用于本次判定的寸止计数字典，None时使用角色实时寸止计数
    crossed_part_count -- 本次同时跨过绝顶阈值的部位数，成功率按max(1, 该数/2)取幂，多部位同时寸止更难
    Return arguments:
    bool -- 是否成功
    """
    character_data: identity.Identity = identity.of(character_id)
    # 目前的高潮寸止数量，同一部位寸止次数越多，成功率越低
    all_orgasm_edge_count = 0
    if not orgasm_edge_count:
        orgasm_edge_count = h_state.view(character_id).orgasm_edge_count
    for __, value in orgasm_edge_count.items():
        all_orgasm_edge_count += value * value
    # 玩家的高潮寸止技巧
    skill_ability_lv = abilities.ability(0)[30]
    info_draw_text = "\n"
    over_count = skill_ability_lv * 3 - all_orgasm_edge_count
    # 如果次数小于技巧等级*3，则成功
    if over_count >= 0:
        orgasm_edge_success_flag = True
        if over_count <= 2:
            info_draw_text += _(
                "成功寸止了{0}的绝顶，但差不多也到了能控制住的极限了，还是尽快释放出来比较好\n"
            ).format(character_data.name)
        else:
            info_draw_text += _("成功寸止了{0}的绝顶\n").format(
                character_data.name
            )
    # 否则，每超出一次，则有15%的概率失败
    else:
        fail_rate = 0.15 * over_count * -1
        # 多部位同时寸止时，单部位成功率按max(1, 跨阈部位数/2)取幂（p^max(1,k/2)），据此换算总失败率
        # 先把单部位成功率夹到[0,1]，避免fail_rate>1时负底数取偶次幂反而降低失败率
        success_rate = max(0.0, 1 - fail_rate) ** max(1, crossed_part_count / 2)
        fail_rate = 1 - success_rate
        random_num = random.uniform(0, 1)
        if random_num < fail_rate:
            orgasm_edge_success_flag = False
            info_draw_text += _("尝试寸止{0}的绝顶，但失败了\n").format(
                character_data.name
            )
        else:
            orgasm_edge_success_flag = True
            info_draw_text += _(
                "成功寸止了{0}的绝顶，但已经超过了能控制住的极限，随时都可能释放出来\n"
            ).format(character_data.name)
    # 绘制提示信息
    narrative_hooks.emit_notice_text(info_draw_text)
    return orgasm_edge_success_flag
