"""通用结算函数：体力与气力、状态与快感、好感与信赖、绝顶与经验的基础结算"""

from types import FunctionType
from Script.Design import attr_calculation, character_handle, game_time
from Script.Design import handle_ability, handle_premise, map_handle
from Script.System.First_Record_System import first_record_handle
from Script.Core import constant, game_type, get_text, num
from Script.Config import game_config
from Script.Modules.gameplay_resolution import difficulty_service
from Script.Modules.gameplay_resolution import ejaculation_service
import math
import random
from Script.Modules.domains import (
    abilities,
    activity,
    dirty,
    first_record,
    flags,
)
from Script.Modules.domains import h_meters, h_state, history, hypnosis, modes
from Script.Modules.domains import needs, player_ability, player_collection
from Script.Modules.domains import playthrough, status, relations, identity
from Script.Modules.domains import scene_state

_: FunctionType = get_text._
""" 翻译api """


def base_chara_hp_mp_common_settle(
    character_id: int,
    add_time: int = 0,
    hp_value: int = 0,
    mp_value: int = 0,
    degree: int = 0,
    target_flag: bool = False,
    change_data: game_type.CharacterStatusChange | None = None,
    change_data_to_target_change: game_type.CharacterStatusChange | None = None,
) -> None:
    """
    基础角色体力与气力通用结算函数\n
    Keyword arguments:\n
    character_id -- 角色id\n
    add_time -- 结算时间\n
    hp_value -- 体力值，-1为按程度减少，1为按程度增加，其他值则为具体值\n
    mp_value -- 气力值，-1为按程度减少，1为按程度增加，其他值则为具体值\n
    dregree -- 程度系数，0少，1中，2大\n
    target_flag -- 是否对交互对象也进行结算，默认为否，不可与change_data_to_target_change同时使用\n
    change_data -- 结算信息记录对象\n
    change_data_to_target_change -- 交互对象的结算信息记录对象\n
    """
    if add_time == 0 and hp_value == 0 and mp_value == 0:
        return
    # 时停下不结算
    if handle_premise.handle_time_stop_on(character_id):
        return
    target_character_id = activity.target(character_id)
    if activity.dead(character_id):
        return
    # 程度定义
    dregree_dict = {
        0: [1, 3],
        1: [3, 6],
        2: [5, 10],
    }
    hp_adjust: float = dregree_dict[degree][0]
    mp_adjust: float = dregree_dict[degree][1]
    # 群交中消耗减少
    if handle_premise.handle_self_is_h(
        character_id
    ) and handle_premise.handle_group_sex_mode_on(character_id):
        # 玩家减为三分之一
        if character_id == 0:
            hp_adjust /= 3
            mp_adjust /= 3
        # NPC减为二分之一
        else:
            hp_adjust /= 2
            mp_adjust /= 2
    # 隐奸携带模式中双方消耗增加
    if handle_premise.handle_hidden_sex_mode_5(character_id):
        # 玩家的携带H中移动消耗为10倍
        if (
            character_id == 0
            and activity.behavior(character_id).behavior_id
            == constant.Behavior.CARRY_MOVE
        ):
            hp_adjust *= 10
            mp_adjust *= 10
        # 其他所有指令双方消耗均为3倍
        else:
            hp_adjust *= 3
            mp_adjust *= 3
    # 气力结算
    if mp_value in [-1, 1]:
        mp_value = int(add_time * mp_adjust * mp_value)
    if mp_value != 0:
        mp_delta = num.from_int(mp_value)
        # 进行结算
        needs.add(character_id, "mana", mp_delta)
        # 结算信息记录
        if change_data is not None:
            change_data.mana_point = num.Num(change_data.mana_point + mp_delta)
        if change_data_to_target_change is not None:
            change_data_to_target_change.target_change.setdefault(
                character_id, game_type.TargetChange()
            )
            target_change: game_type.TargetChange = (
                change_data_to_target_change.target_change[character_id]
            )
            target_change.mana_point = num.Num(
                target_change.mana_point + mp_delta
            )
        # 最小为0，最大为上限
        needs.set(
            character_id,
            mana=min(
                num.from_int(needs.get(character_id, "mana_max")),
                max(num.Num(0), needs.get(character_id, "mana")),
            ),
        )
        # 如果气力为0则体力进行等值消耗
        if needs.get(character_id, "mana") == 0 and mp_value < 0:
            needs.add(character_id, "hit", mp_delta)
            if change_data is not None:
                change_data.hit_point = num.Num(
                    change_data.hit_point + mp_delta
                )
            if change_data_to_target_change is not None:
                change_data_to_target_change.target_change.setdefault(
                    character_id, game_type.TargetChange()
                )
                target_change = change_data_to_target_change.target_change[
                    character_id
                ]
                target_change.hit_point = num.Num(
                    target_change.hit_point + mp_delta
                )
            needs.set(
                character_id,
                hit=max(num.Num(num.SCALE), needs.get(character_id, "hit")),
            )
        # 交互对象也同样
        if (
            target_flag
            and change_data is not None
            and target_character_id != character_id
        ):
            # 结算信息记录
            change_data.target_change.setdefault(
                target_character_id, game_type.TargetChange()
            )
            target_change = change_data.target_change[target_character_id]
            # 进行结算
            needs.add(target_character_id, "mana", mp_delta)
            target_change.mana_point = num.Num(
                target_change.mana_point + mp_delta
            )
            mana = min(
                num.from_int(needs.get(target_character_id, "mana_max")),
                max(num.Num(0), needs.get(target_character_id, "mana")),
            )
            needs.set(target_character_id, mana=mana)
    # 体力结算
    if hp_value in [-1, 1]:
        hp_value = int(add_time * hp_adjust * hp_value)
    if hp_value != 0:
        # 气力为0时体力消耗3倍
        if needs.get(character_id, "mana") == 0 and hp_value < 0:
            hp_value_last = hp_value * 3
        else:
            hp_value_last = hp_value
        hp_delta = num.from_int(hp_value_last)
        # 进行结算
        needs.add(character_id, "hit", hp_delta)
        # 结算信息记录
        if change_data is not None:
            change_data.hit_point = num.Num(change_data.hit_point + hp_delta)
        if change_data_to_target_change is not None:
            change_data_to_target_change.target_change.setdefault(
                character_id, game_type.TargetChange()
            )
            target_change = change_data_to_target_change.target_change[
                character_id
            ]
            target_change.hit_point = num.Num(
                target_change.hit_point + hp_delta
            )
        # 最小为1，最大为上限
        needs.set(
            character_id,
            hit=min(
                num.from_int(needs.get(character_id, "hit_max")),
                max(num.Num(num.SCALE), needs.get(character_id, "hit")),
            ),
        )
        # 交互对象也同样
        if (
            target_flag
            and change_data is not None
            and target_character_id != character_id
        ):
            if needs.get(target_character_id, "mana") == 0 and hp_value < 0:
                hp_value_last = hp_value * 3
            else:
                hp_value_last = hp_value
            target_hp_delta = num.from_int(hp_value_last)
            # 结算信息记录
            change_data.target_change.setdefault(
                target_character_id, game_type.TargetChange()
            )
            target_change = change_data.target_change[target_character_id]
            # 进行结算
            needs.add(target_character_id, "hit", target_hp_delta)
            target_change.hit_point = num.Num(
                target_change.hit_point + target_hp_delta
            )
            hit = min(
                num.from_int(needs.get(target_character_id, "hit_max")),
                max(num.Num(num.SCALE), needs.get(target_character_id, "hit")),
            )
            needs.set(target_character_id, hit=hit)


def base_chara_state_common_settle(
    character_id: int,
    add_time: int,
    state_id: int,
    base_value: int = 30,
    ability_level: int = -1,
    extra_adjust: float = 0,
    tenths_add: bool = True,
    change_data: (
        game_type.CharacterStatusChange | game_type.TargetChange | None
    ) = None,
    change_data_to_target_change: game_type.CharacterStatusChange | None = None,
    exact: bool = False,
    add_time_scaled: bool = False,
) -> None:
    """
    基础角色状态通用结算函数\n
    Keyword arguments:\n
    character_id -- 角色id\n
    add_time -- 结算时间\n
    state_id -- 状态id\n
    base_value -- 基础固定值\n
    ability_level -- 系数修正用能力等级\n
    extra_adjust -- 额外系数\n
    tenths_add -- 是否额外增加十分之一\n
    change_data -- 结算信息记录对象\n
    change_data_to_target_change -- 交互对象的结算信息记录对象\n
    exact -- 时间结算传 True，最终值保留精确值；一次性的行动效果为 False，最终值截断为整数
    """
    if activity.dead(character_id):
        return

    feel_state_set = []  # 快感状态
    for tem_state_id in game_config.config_character_state:
        if game_config.config_character_state[tem_state_id].type == 0:
            feel_state_set.append(tem_state_id)
    bad_state_set = {18, 19, 20}  # 负面状态，恐怖抑郁反感
    mentel_state_set = {9, 10, 11, 13, 14, 15, 16, 18, 19, 20}  # 心智状态

    # 基础固定值
    time_base_value = (
        num.Num(add_time + num.from_int(base_value))
        if add_time_scaled
        else num.from_int(add_time + base_value)
    )

    # 系数加成，区分快感状态和普通状态
    if state_id in feel_state_set:
        # 无意识或睡眠状态下不结算心理快感
        if game_config.config_character_state[state_id].name == _("心理") and (
            handle_premise.handle_unconscious_flag_ge_1(character_id)
            or handle_premise.handle_action_sleep(character_id)
        ):
            return
        final_adjust = (
            chara_feel_state_adjust(character_id, state_id, ability_level)
            + extra_adjust
        )
    else:
        # 意识模糊下，不结算负面状态
        if (
            state_id in bad_state_set
            and handle_premise.handle_unconscious_flag_ge_1(character_id)
        ):
            return
        # 深度无意识下，不结算身体物理外的一切状态
        elif (
            state_id in mentel_state_set
            and not handle_premise.handle_normal_6(character_id)
        ):
            return
        final_adjust = (
            chara_base_state_adjust(character_id, state_id, ability_level)
            + extra_adjust
        )

    # 连续重复指令减值，非负面数值，仅玩家的交互对象
    if state_id not in bad_state_set and character_id == activity.target(0):
        # 判断是否为连续指令
        if (
            len(history.recent()) >= 2
            and history.recent()[-1] == history.recent()[-2]
        ):
            # 统计连续指令次数
            last_instr = history.recent()[-1]
            # 如果last_instr属于基础指令则跳过连续相关处理
            if last_instr in [0, 1, 2]:
                pass
            else:
                instruct_count = 0
                # 从后往前遍历
                for instr in reversed(history.recent()):
                    if instr == last_instr:
                        instruct_count += 1
                    else:
                        break
                # 连续指令次数大于2时减值，每次系数-0.15，最低为0.4
                if instruct_count > 2:
                    continuous_adjust = 1 - 0.15 * (instruct_count - 1)
                    continuous_adjust = max(0.4, continuous_adjust)
                    final_adjust *= continuous_adjust

    # 最终值：系数是浮点，在这里转为精确值
    final_value = num.mul_fp(time_base_value, num.exact(final_adjust))
    if tenths_add:
        # 现有状态值（整数部分）的十分之一，最大不超过3倍最终值
        tenths_value = num.mul_ratio(
            num.from_int(num.whole(status.of(character_id)[state_id])), 1, 10
        )
        final_value = num.Num(
            final_value + min(num.Num(3 * final_value), tenths_value)
        )
    if not exact:
        whole_val = (
            num.whole(final_value)
            if final_value >= 0
            else -num.whole(num.Num(-final_value))
        )
        final_value = num.from_int(whole_val)

    # 心控-苦痛快感化，将苦痛状态转化为快感状态
    if (
        state_id == 17
        and final_value > 0
        and handle_premise.handle_hypnosis_pain_as_pleasure(character_id)
    ):
        base_chara_state_common_settle(
            character_id,
            final_value,
            23,
            0,
            ability_level=abilities.ability(character_id)[36],
            tenths_add=False,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
            exact=exact,
            add_time_scaled=True,
        )
        return

    # 结算最终值
    status.add(
        character_id,
        state_id,
        final_value,
        max=num.from_int(99999),
        min=num.Num(0),
    )

    # 顺从对恭顺、露出对羞耻、施虐对先导、受虐对苦痛而产生的额外快感
    if state_id in [10, 14, 16, 17]:
        extra_feel_settle(
            character_id,
            state_id,
            final_value,
            change_data,
            change_data_to_target_change,
            exact,
        )

    # 结算信息记录对象
    if change_data is not None:
        change_data.status_data.setdefault(state_id, num.Num(0))
        change_data.status_data[state_id] = num.Num(
            change_data.status_data[state_id] + final_value
        )
    if change_data_to_target_change is not None:
        change_data_to_target_change.target_change.setdefault(
            character_id, game_type.TargetChange()
        )
        target_change: game_type.TargetChange = (
            change_data_to_target_change.target_change[character_id]
        )
        target_change.status_data.setdefault(state_id, num.Num(0))
        target_change.status_data[state_id] = num.Num(
            target_change.status_data[state_id] + final_value
        )


def chara_feel_state_adjust(
    character_id: int, state_id: int, ability_level: int = -1
) -> float:
    """
    角色快感系数获得的共用函数
    Keyword arguments:
    character_id -- 角色id
    state_id -- 状态id
    ability_level -- 系数修正用能力等级，此处为技巧能力等级
    """

    ability = abilities.ability(character_id)

    from Script.Design import handle_talent
    from Script.System.Sex_System import drunk_sex_common

    # 系数加成
    final_adjust: float = 0
    # 部位感觉
    feel_ability_id = state_id
    # 口喉
    if state_id == 21:
        feel_ability_id = 100
    # 兽部
    elif state_id == 22:
        feel_ability_id = 101
    # 心理
    elif state_id == 23:
        feel_ability_id = 102
    feel_adjust = handle_ability.get_ability_adjust(ability[feel_ability_id])
    final_adjust += feel_adjust
    # 技巧
    if ability_level >= 0:
        tech_adjust = handle_ability.get_ability_adjust(ability_level)
        final_adjust = math.sqrt(feel_adjust * tech_adjust)
    # 调香
    if flags.get(character_id, "aromatherapy") == 4:
        final_adjust += 1
    # 催眠-敏感
    if hypnosis.get(character_id, "increase_body_sensitivity"):
        final_adjust += 2
    # V和W快感加成
    if state_id in [4, 7]:
        # 怀孕状态下加V和W快感
        if handle_premise.handle_inflation_1(character_id):
            final_adjust += 1
        # 灌肠下会增加V和W快感
        if handle_premise.handle_enema(character_id):
            final_adjust += dirty.enema_capacity(character_id) * 0.2
    # VAUW的姿势快感加成
    if state_id in [4, 5, 6, 7] and handle_premise.handle_dr_have_sex_position(
        character_id
    ):
        now_position = h_state.get(character_id, "current_sex_position")
        position_feel_adjust = game_config.config_sex_position_data[
            now_position
        ].pleasure_coefficient
        # 如果当前姿势是自己喜欢的体位，则增加额外快感
        favorite_position_id = handle_talent.settle_favorite_sex_position(
            character_id
        )
        if now_position == favorite_position_id:
            position_feel_adjust += 0.5
        final_adjust += position_feel_adjust
    # 子宫奸会大幅增加W快感
    if state_id == 7 and h_state.get(0, "current_womb_sex_position") == 2:
        final_adjust += 2
    # 眼罩增加全部快感
    if handle_premise.handle_self_now_patch(character_id):
        final_adjust += 0.2
    # 无觉刻印会增加无意识状态下的部位快感系数
    if handle_premise.handle_unconscious_flag_ge_1(character_id):
        final_adjust += (handle_ability.get_ability_adjust(ability[19]) - 1) * 2
    # 醉酒程度会增加全部快感
    drunk_level, __ = drunk_sex_common.get_drunk_level(character_id)
    final_adjust += 0.2 * drunk_level
    # 信物调整值
    now_token = player_collection.get("eqip_token")[1]
    if len(now_token):
        # 信物干员的基础调整为0.5
        if character_id in now_token:
            final_adjust += 0.5
        # 全体干员+数量*0.01
        final_adjust += len(now_token) * 0.01
    # 群交中会因在场的其他干员人数进行调整
    if flags.get(
        character_id, "is_h"
    ) and handle_premise.handle_group_sex_mode_on(character_id):
        scene_path_str = map_handle.get_map_system_path_str_for_list(
            activity.position(character_id)
        )
        other_npc_num = len(scene_state.occupants(scene_path_str)) - 2
        # 最大只能吃十个人的加成
        other_npc_num = min(10, other_npc_num)
        final_adjust += other_npc_num * 0.02
    now_difficulty = playthrough.setting(playthrough.DIFFICULTY, 2)
    difficulty_adjust = difficulty_service.get_difficulty_coefficient(
        now_difficulty
    )
    final_adjust *= difficulty_adjust
    # 保证最终值不为负数
    final_adjust = max(0, final_adjust)

    return final_adjust


def chara_base_state_adjust(
    character_id: int, state_id: int, ability_level: int = -1
) -> float:
    """
    角色状态系数获得的共用函数
    Keyword arguments:
    character_id -- 角色id
    state_id -- 状态id
    ability_level -- 系数修正用能力等级
    """

    ability_level = max(0, ability_level)

    # 系数加成
    final_adjust: float = 0
    # 能力修正
    if state_id in [13, 15, 17, 18, 20]:  # 与刻印相关的角色状态id
        feel_adjust = attr_calculation.get_mark_debuff_adjust(ability_level)
    else:
        feel_adjust = handle_ability.get_ability_adjust(ability_level)
    final_adjust += feel_adjust
    # 素质修正
    if state_id in [9, 14]:  # 习得、先导
        # 勤劳
        if abilities.talent(character_id)[271] == 1:
            final_adjust += 0.3
        # 懒散
        elif abilities.talent(character_id)[272] == 1:
            final_adjust -= 0.3
        # 教官
        if abilities.talent(character_id)[358] == 1:
            final_adjust += 0.5
    if state_id in [10, 15]:  # 恭顺、屈服
        # 脆弱
        if abilities.talent(character_id)[273] == 1:
            final_adjust += 0.3
        # 坚强
        elif abilities.talent(character_id)[274] == 1:
            final_adjust -= 0.3
        # 献身
        if abilities.talent(character_id)[225] == 1:
            final_adjust += 0.4
    if state_id in [11, 13]:  # 好意、快乐
        # 热情
        if abilities.talent(character_id)[275] == 1:
            final_adjust += 0.3
        # 孤僻
        elif abilities.talent(character_id)[276] == 1:
            final_adjust -= 0.3
    if state_id in [12, 16]:  # 欲情、羞耻
        # 羞耻
        if abilities.talent(character_id)[277] == 1:
            final_adjust += 0.3
        # 开放
        elif abilities.talent(character_id)[278] == 1:
            final_adjust -= 0.3
    # 施虐狂
    if abilities.talent(character_id)[229] == 1 and state_id == 14:
        final_adjust += 0.4
    # 受虐狂
    if abilities.talent(character_id)[230] == 1 and state_id == 17:
        final_adjust += 0.4
    # 感情缺乏
    if abilities.talent(character_id)[223] == 1:
        final_adjust -= 0.4
    # 信物修正
    now_token = player_collection.get("eqip_token")[1]
    token_adjust: float = 0
    if len(now_token):
        # 信物干员的基础调整为0.5
        if character_id in now_token:
            token_adjust += 0.5
        # 全体干员+数量*0.01
        token_adjust += len(now_token) * 0.01
    # 调香
    if flags.get(character_id, "aromatherapy"):
        if flags.get(character_id, "aromatherapy") == 2 and state_id == 9:
            final_adjust += 1
        elif flags.get(character_id, "aromatherapy") == 3 and state_id in [
            17,
            18,
            19,
            20,
        ]:
            final_adjust -= 0.5
        elif flags.get(character_id, "aromatherapy") == 4 and state_id == 12:
            final_adjust += 1
    # 催眠-敏感
    if (
        hypnosis.get(character_id, "increase_body_sensitivity")
        and state_id == 12
    ):
        final_adjust += 2
    # 群交中会因在场的其他干员人数进行调整
    if flags.get(
        character_id, "is_h"
    ) and handle_premise.handle_group_sex_mode_on(character_id):
        scene_path_str = map_handle.get_map_system_path_str_for_list(
            activity.position(character_id)
        )
        other_npc_num = len(scene_state.occupants(scene_path_str)) - 2
        # 最大只能吃十个人的加成
        other_npc_num = min(10, other_npc_num)
        final_adjust += other_npc_num * 0.05
    now_difficulty = playthrough.setting(playthrough.DIFFICULTY, 3)
    difficulty_adjust = difficulty_service.get_difficulty_coefficient(
        now_difficulty
    )
    # 对正面状态的加成
    if state_id in [8, 9, 10, 11, 12, 13, 14, 15, 16]:
        # 攻略进度素质
        character_fall_level = attr_calculation.get_character_fall_level(
            character_id
        )
        final_adjust += character_fall_level * 0.05
        # 信物
        final_adjust += token_adjust
        # 难度调整
        if difficulty_adjust > 1:
            final_adjust *= difficulty_adjust
        else:
            final_adjust /= difficulty_adjust
    # 对负面状态的
    elif state_id in [17, 18, 19, 20]:
        # 攻略进度素质
        character_fall_level = attr_calculation.get_character_fall_level(
            character_id
        )
        final_adjust -= character_fall_level * 0.2
        # 信物
        final_adjust -= token_adjust
        # 难度调整
        if difficulty_adjust > 1:
            final_adjust /= difficulty_adjust
        else:
            final_adjust *= difficulty_adjust
    # 保证最终值不为负数
    final_adjust = max(0, final_adjust)

    return final_adjust


def extra_feel_settle(
    character_id: int,
    state_id: int,
    final_value: num.Num,
    change_data: (
        game_type.CharacterStatusChange | game_type.TargetChange | None
    ),
    change_data_to_target_change: game_type.CharacterStatusChange | None,
    exact: bool = False,
) -> None:
    """
    顺从对恭顺、露出对羞耻、施虐对先导、受虐对苦痛而产生的额外快感
    Keyword arguments:
    character_id -- 角色id
    state_id -- 状态id
    final_value -- 最终值
    change_data -- 状态变更信息记录对象
    change_data_to_target_change -- 状态变更信息记录对象
    exact -- 同 base_chara_state_common_settle：False 时额外快感的量截断为整数
    """
    if activity.dead(character_id):
        return
    share: num.Num = num.mul_ratio(final_value, 1, 20)
    extra_value = max(num.from_int(10), share)
    final_value = extra_value if exact else num.from_int(num.whole(extra_value))

    # 顺从对恭顺
    if state_id == 10 and abilities.ability(character_id)[31] >= 5:
        base_chara_state_common_settle(
            character_id,
            final_value,
            23,
            0,
            ability_level=abilities.ability(character_id)[31],
            tenths_add=False,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
            exact=exact,
            add_time_scaled=True,
        )
        base_chara_experience_common_settle(
            character_id,
            155,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
        )
    # 施虐对先导
    elif state_id == 14 and abilities.ability(character_id)[35] >= 5:
        base_chara_state_common_settle(
            character_id,
            final_value,
            23,
            0,
            ability_level=abilities.ability(character_id)[35],
            tenths_add=False,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
            exact=exact,
            add_time_scaled=True,
        )
        base_chara_experience_common_settle(
            character_id,
            155,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
        )
    # 露出对羞耻
    elif state_id == 16 and abilities.ability(character_id)[34] >= 5:
        base_chara_state_common_settle(
            character_id,
            final_value,
            23,
            0,
            ability_level=abilities.ability(character_id)[34],
            tenths_add=False,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
            exact=exact,
            add_time_scaled=True,
        )
        base_chara_experience_common_settle(
            character_id,
            155,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
        )
    # 受虐对苦痛
    elif state_id == 17 and abilities.ability(character_id)[36] >= 5:
        base_chara_state_common_settle(
            character_id,
            final_value,
            23,
            0,
            ability_level=abilities.ability(character_id)[36],
            tenths_add=False,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
            exact=exact,
            add_time_scaled=True,
        )
        base_chara_experience_common_settle(
            character_id,
            155,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
        )


def base_chara_favorability_and_trust_common_settle(
    character_id: int,
    add_time: int,
    favorability_flag: bool,
    base_value: int = 0,
    extra_adjust: float = 0,
    change_data: (
        game_type.CharacterStatusChange | game_type.TargetChange | None
    ) = None,
    target_character_id: int = 0,
) -> None:
    """
    基础角色好感与信赖通用结算函数\n
    Keyword arguments:\n
    character_id -- 角色id\n
    add_time -- 结算时间\n
    favorability_flag -- true为好感,false为信赖\n
    base_value -- 基础固定值\n
    extra_adjust -- 额外系数\n
    change_data -- 结算信息记录对象\n
    target_character_id -- 交互对象id，默认为0。在为0时会自动获取角色的交互对象id。若角色没有交互对象，则不会进行结算
    """

    # 判断交互对象
    if target_character_id == 0:
        target_character_id = activity.target(character_id)
    target_data: identity.Identity = identity.of(target_character_id)

    # 防止重复结算
    if (
        change_data is not None
        and character_id != target_character_id
        and (character_id != 0 or target_character_id != 0)
    ):
        if activity.dead(character_id):
            return
        # 无意识状态下不结算
        if handle_premise.handle_unconscious_flag_ge_1(character_id):
            return
        if handle_premise.handle_unconscious_flag_ge_1(target_character_id):
            return
        # 时停状态下不结算
        if handle_premise.handle_time_stop_on(character_id):
            return

        # 信物调整值
        now_token = player_collection.get("eqip_token")[1]
        token_adjust: float = 0
        if len(now_token):
            # 信物干员的基础调整为0.1
            if character_id in now_token or target_character_id in now_token:
                token_adjust += 0.1
            # 全体干员+数量*0.01
            token_adjust += len(now_token) * 0.01

        # 连续重复指令减值
        continuous_adjust: float = 1
        # 判断是否为连续指令
        if (
            len(history.recent()) >= 2
            and history.recent()[-1] == history.recent()[-2]
        ):
            # 统计连续指令次数
            last_instr = history.recent()[-1]
            # 如果last_instr属于基础指令则跳过连续相关处理
            if last_instr in [0, 1, 2]:
                pass
            else:
                instruct_count = 0
                # 从后往前遍历
                for instr in reversed(history.recent()):
                    if instr == last_instr:
                        instruct_count += 1
                    else:
                        break
                # 连续指令次数大于2时减值，每次系数-0.15，最低为0.4
                if instruct_count > 2:
                    continuous_adjust = 1 - 0.15 * (instruct_count - 1)
                    continuous_adjust = max(0.4, continuous_adjust)

        # 结算信息记录对象
        change_data.target_change.setdefault(
            target_character_id, game_type.TargetChange()
        )
        target_change = change_data.target_change[target_character_id]

        # 好感
        if favorability_flag:
            # 基础固定值
            add_favorability = base_value + calculation_favorability(
                character_id, target_character_id, add_time
            )
            final_adjust: float = 1

            # 额外调整
            if extra_adjust != 0:
                final_adjust *= extra_adjust
                # 如果额外调整为负，则最终值也必须为负
                if extra_adjust < 0 and final_adjust * add_favorability > 0:
                    final_adjust *= -1

            # 信物调整
            if token_adjust != 0:
                # 负数则减少，正数则增加
                if final_adjust > 0:
                    final_adjust *= 1 + token_adjust
                else:
                    final_adjust *= 1 - token_adjust

            if add_favorability > 0:
                # 连续重复减值
                final_adjust *= continuous_adjust
                now_difficulty = playthrough.setting(playthrough.DIFFICULTY, 1)
                difficulty_adjust = (
                    difficulty_service.get_difficulty_coefficient(
                        now_difficulty
                    )
                )
                final_adjust *= difficulty_adjust

            # 结算最终值
            add_favorability = int(final_adjust * add_favorability)
            character_handle.add_favorability(
                character_id,
                target_character_id,
                add_favorability,
                change_data,
                target_change,
            )

        # 信赖
        else:
            if character_id == 0 and activity.target(character_id) != 0:
                add_trust = base_value + calculation_trust(
                    character_id, target_character_id, add_time
                )
            else:
                add_trust = base_value + calculation_trust(
                    target_character_id, character_id, add_time
                )
            final_adjust = 1

            # 额外调整
            if extra_adjust != 0:
                final_adjust *= extra_adjust
                # 如果额外调整为负，则最终值也必须为负
                if extra_adjust < 0 and final_adjust * add_trust > 0:
                    final_adjust *= -1

            # 信物调整
            if token_adjust != 0:
                # 负数则减少，正数则增加
                if final_adjust > 0:
                    final_adjust *= 1 + token_adjust
                else:
                    final_adjust *= 1 - token_adjust

            if add_trust > 0:
                # 连续重复减值
                final_adjust *= continuous_adjust
                now_difficulty = playthrough.setting(playthrough.DIFFICULTY, 1)
                difficulty_adjust = (
                    difficulty_service.get_difficulty_coefficient(
                        now_difficulty
                    )
                )
                final_adjust *= difficulty_adjust

            # 结算最终值
            add_trust *= final_adjust
            if character_id == 0 and activity.target(character_id) != 0:
                trust = min(300, relations.trust(target_data.cid) + add_trust)
                relations.trust.set(target_data.cid, trust)
                target_change.trust += add_trust
            else:
                trust = min(300, relations.trust(character_id) + add_trust)
                relations.trust.set(character_id, trust)
                if change_data is not None:
                    change_data.trust += add_trust

    else:
        return


def calculation_favorability(
    character_id: int, target_character_id: int, favorability: int
) -> int:
    """
    按角色当前状态、素质和能力计算最终增加的好感值
    Keyword arguments:
    character_id -- 角色id
    target_character_id -- 目标角色id
    favorability -- 基础好感值
    Return arguments:
    int -- 最终的好感值
    """
    target_character_id_talent = abilities.talent(target_character_id)
    fix = 1.0
    # 状态相关计算#

    # 恭顺、好意、欲情、快乐每级+0.1倍#
    for i in {10, 11, 12, 13}:
        status_level = attr_calculation.get_status_level(
            status.of(target_character_id)[i]
        )
        fix += status_level * 0.1
    # 羞耻、苦痛每级-0.1倍#
    for i in {16, 17}:
        status_level = attr_calculation.get_status_level(
            status.of(target_character_id)[i]
        )
        fix -= status_level * 0.1
    # 恐怖、抑郁、反感每级-0.3倍#
    for i in {18, 19, 20}:
        status_level = attr_calculation.get_status_level(
            status.of(target_character_id)[i]
        )
        fix -= status_level * 0.3

    # 能力相关计算#
    # 亲密、快乐刻印、屈服刻印每级+0.2倍#
    for i in {13, 14, 32}:
        ability_level = abilities.ability(target_character_id)[i]
        fix += ability_level * 0.2
    # 苦痛刻印、恐怖刻印每级-0.3倍#
    for i in {15, 17}:
        ability_level = abilities.ability(target_character_id)[i]
        fix -= ability_level * 0.3
    # 反发刻印每级-1.0倍#
    for i in {18}:
        ability_level = abilities.ability(target_character_id)[i]
        fix -= ability_level * 1.0

    # 素质相关计算#
    # 爱情与隶属系加成0.5~2.0#
    if target_character_id_talent[201] or target_character_id_talent[211]:
        fix += 0.25
    if target_character_id_talent[202] or target_character_id_talent[212]:
        fix += 0.5
    if target_character_id_talent[203] or target_character_id_talent[213]:
        fix += 0.75
    if target_character_id_talent[204] or target_character_id_talent[214]:
        fix += 1.0
    # 受精、妊娠、育儿均+0.5#
    if (
        target_character_id_talent[20]
        or target_character_id_talent[21]
        or target_character_id_talent[22]
    ):
        fix += 0.5
    # 感情缺乏-0.2#
    if target_character_id_talent[223]:
        fix -= 0.2
    # 讨厌男性-0.2#
    if target_character_id_talent[227]:
        fix -= 0.2
    # 博士信息素每级+0.25#
    if abilities.talent(character_id)[306]:
        fix += 0.75
    elif abilities.talent(character_id)[305]:
        fix += 0.5
    elif abilities.talent(character_id)[304]:
        fix += 0.25
    # 好感香薰修正
    if (
        flags.get(character_id, "aromatherapy") == 5
        or flags.get(target_character_id, "aromatherapy") == 5
    ):
        fix += 0.5
    # 空气催眠置为零
    if flags.get(
        target_character_id, "unconscious_h"
    ) == 5 and activity.position(character_id) == player_ability.get(
        character_id, "air_hypnosis_position"
    ):
        fix = 0
    return int(fix * favorability)


def calculation_trust(giver_id: int, receiver_id: int, add_time: int) -> float:
    """
    按角色当前状态、素质和能力计算最终增加的信赖度
    Keyword arguments:
    giver_id -- 给予信赖的角色id
    receiver_id -- 获得信赖的角色id
    add_time -- 指令的时间
    Return arguments:
    float -- 最终的信赖度
    """
    fix = 1.0

    # 能力相关计算#
    # 亲密、快乐刻印、屈服刻印每级+0.2倍#
    for i in {13, 14, 32}:
        ability_level = abilities.ability(receiver_id)[i]
        fix += ability_level * 0.2
    # 苦痛刻印、恐怖刻印每级-0.3倍#
    for i in {15, 17}:
        ability_level = abilities.ability(receiver_id)[i]
        fix -= ability_level * 0.3
    # 反发刻印每级-1.0倍#
    for i in {18}:
        ability_level = abilities.ability(receiver_id)[i]
        fix -= ability_level * 1.0

    # 素质相关计算#
    # 爱情与隶属系加成0.5~2.0#
    if abilities.talent(receiver_id)[201] or abilities.talent(receiver_id)[211]:
        fix += 0.25
    if abilities.talent(receiver_id)[202] or abilities.talent(receiver_id)[212]:
        fix += 0.5
    if abilities.talent(receiver_id)[203] or abilities.talent(receiver_id)[213]:
        fix += 0.75
    if abilities.talent(receiver_id)[204] or abilities.talent(receiver_id)[214]:
        fix += 1.0
    # 受精、妊娠、育儿均+0.5#
    if (
        abilities.talent(receiver_id)[20]
        or abilities.talent(receiver_id)[21]
        or abilities.talent(receiver_id)[22]
    ):
        fix += 0.5
    # 感情缺乏-0.2#
    if abilities.talent(receiver_id)[223]:
        fix -= 0.2
    # 讨厌男性-0.2#
    if abilities.talent(receiver_id)[227]:
        fix -= 0.2
    # 博士信息素每级+0.25#
    if abilities.talent(giver_id)[306]:
        fix += 0.75
    elif abilities.talent(giver_id)[305]:
        fix += 0.5
    elif abilities.talent(giver_id)[304]:
        fix += 0.25
    # 好感香薰修正
    if (
        flags.get(giver_id, "aromatherapy") == 5
        or flags.get(receiver_id, "aromatherapy") == 5
    ):
        fix += 0.5
    # 空气催眠置为零
    if flags.get(receiver_id, "unconscious_h") == 5 and activity.position(
        giver_id
    ) == player_ability.get(giver_id, "air_hypnosis_position"):
        fix = 0
    trust_add = add_time / 60 * fix
    return trust_add


def base_chara_climix_common_settle(
    character_id: int,
    part_id: int = 0,
    base_value: int = 500,
    adjust: float = -1,
    degree: int = -1,
    change_data: game_type.CharacterStatusChange | None = None,
    change_data_to_target_change: game_type.CharacterStatusChange | None = None,
) -> None:
    """
    基础角色绝顶通用结算函数\n
    Keyword arguments:\n
    character_id -- 角色id\n
    part_id -- 部位id，即性器官id\n
    base_value -- 基础固定值\n
    adjust -- 系数\n
    degree -- 绝顶程度，默认-1，0小1普2强3超\n
    change_data -- 结算信息记录对象
    change_data_to_target_change -- 结算信息记录对象
    """
    from Script.Design import second_behavior

    if activity.dead(character_id):
        return
    # 只能选择正确部位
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
    if part_id not in part_dict:
        return
    # 只有玩家有P部位
    if character_id != 0 and part_id == 3:
        return

    # 部位快感
    if part_id != 3:
        random_adjust = random.uniform(0.8, 1.2)
        if adjust >= 0:
            adjust *= random_adjust
        else:
            adjust = random_adjust
        base_chara_state_common_settle(
            activity.target(character_id),
            base_value,
            part_id,
            extra_adjust=adjust,
            change_data=change_data,
            change_data_to_target_change=change_data_to_target_change,
        )

        # 触发绝顶
        degree_dict = {0: "small", 1: "normal", 2: "strong", 3: "super"}
        # 如果指定了程度，则直接使用指定的程度
        if degree >= 0:
            second_behavior_id = (
                f"{part_dict[part_id]}_orgasm_{degree_dict[degree]}"
            )
        # 否则根据之前的高潮程度来判断
        else:
            pre_data = h_state.orgasm_level(
                character_id, part_id
            )  # 记录里的前高潮程度
            if pre_data % 3 == 0:
                degree = 0
            elif pre_data % 3 == 1:
                degree = 1
            elif pre_data % 3 == 2:
                degree = 2
            second_behavior_id = (
                f"{part_dict[part_id]}_orgasm_{degree_dict[degree]}"
            )
        second_behavior.character_get_second_behavior(
            character_id, second_behavior_id
        )
        with h_state.editing(character_id) as hs:
            hs.orgasm_level[part_id] += 1

    # 触发射精面板
    if part_id == 3:
        h_meters.set(character_id, eja=num.Num(0))
        ejaculation_service.resolve_ejaculation()


def base_chara_experience_common_settle(
    character_id: int,
    experience_id: int,
    base_value: int = 1,
    target_flag: bool = False,
    change_data: (
        game_type.CharacterStatusChange | game_type.TargetChange | None
    ) = None,
    change_data_to_target_change: (
        game_type.CharacterStatusChange | game_type.TargetChange | None
    ) = None,
) -> None:
    """
    基础角色经验通用结算函数\n
    Keyword arguments:\n
    character_id -- 角色id\n
    experience_id -- 经验id\n
    base_value -- 基础固定值\n
    target_flag -- 是否加到交互对象身上\n
    change_data -- 状态变更信息记录对象\n
    change_data_to_target_change -- 交互对象结算信息记录对象
    """
    character_data: identity.Identity = identity.of(character_id)
    experience_type = game_config.config_experience[experience_id].type
    final_character_id = character_id
    if activity.dead(character_data.cid):
        return
    # 改为加到交互对象身上
    if target_flag:
        final_character_id = activity.target(character_data.cid)
        character_data = identity.of(final_character_id)

    # 深度无意识下心理经验不结算
    if experience_type == 7 and not handle_premise.handle_normal_6(
        final_character_id
    ):
        return

    # 结算无意识经验
    if (
        final_character_id != 0
        and handle_premise.handle_unconscious_flag_ge_1(final_character_id)
        or handle_premise.handle_self_time_stop_orgasm_relase(
            final_character_id
        )
    ):
        # 普通部位
        if experience_type == 1:
            # 根据经验序号转化为对应的经验id
            new_exp_id = game_config.config_experience_relations[
                experience_id
            ].unconscious_exp_id
            base_chara_experience_common_settle(
                final_character_id, new_exp_id, change_data=change_data
            )
        # 绝顶经验
        elif experience_type == 2:
            base_chara_experience_common_settle(
                final_character_id, 78, change_data=change_data
            )
        # 性交经验
        elif experience_type == 3:
            base_chara_experience_common_settle(
                final_character_id, 79, change_data=change_data
            )
            # 睡姦经验与被睡姦经验
            if handle_premise.handle_unconscious_flag_1(final_character_id):
                base_chara_experience_common_settle(
                    0, 120, change_data=change_data
                )
                base_chara_experience_common_settle(
                    final_character_id, 121, change_data=change_data
                )
            # 催眠姦经验与被催眠姦经验
            elif handle_premise.handle_unconscious_hypnosis_flag(
                final_character_id
            ):
                base_chara_experience_common_settle(
                    0, 126, change_data=change_data
                )
                base_chara_experience_common_settle(
                    final_character_id, 127, change_data=change_data
                )
            # 时姦经验与被时姦经验
            elif handle_premise.handle_unconscious_flag_3(
                final_character_id
            ) or handle_premise.handle_self_time_stop_orgasm_relase(
                final_character_id
            ):
                base_chara_experience_common_settle(
                    0, 124, change_data=change_data
                )
                base_chara_experience_common_settle(
                    final_character_id, 125, change_data=change_data
                )

    if modes.sex_class() and final_character_id != 0:
        from Script.System.Education_System import sex_class_handle

        if (
            experience_id
            and experience_id == sex_class_handle.get_now_bonus_exp_id()
            and final_character_id in sex_class_handle.get_class_member_list()
        ):
            base_value = int(
                base_value
                * sex_class_handle.get_subject_bonus(final_character_id)
            )

    # 结算最终值
    experience = abilities.experience(character_data.cid)
    now = experience.get(experience_id, 0) + base_value
    experience[experience_id] = max(0, now)

    # 口交经验结算时补记口交初体验（覆盖早安咬/晚安咬、测试口腔吮吸、AI文本等不经阴茎位置效果的口交来源）
    # 判定只用"dict无键2"而不用exp42==0——多周目下经验按比例继承，exp42非0不代表本周目发生过口交
    if (
        experience_id == 42
        and final_character_id != 0
        and not first_record.has_part_sex(final_character_id, 2)
    ):
        with first_record.editing(final_character_id) as fr:
            fr.first_part_sex_dict[2] = {
                "id": 0,
                "time": game_time.now(),
                "place": list(activity.position(character_data.cid)),
                "posture": "",
                "item": -1,
            }
    # 饮精绝顶经验结算时记录特殊履历：第一次饮精绝顶（附记精液来源：H中记当时的H模式，精液食物记食物名称）
    elif experience_id == 111 and not first_record.has_special(
        final_character_id, 7
    ):
        rec = first_record_handle.record_first_special_record
        rec(
            final_character_id,
            7,
            first_record_handle.get_semen_source_text(final_character_id),
        )

    # 确认结算信息记录对象
    final_change_data = change_data
    if change_data is not None and target_flag:
        change_data.target_change.setdefault(
            final_character_id, game_type.TargetChange()
        )
        final_change_data = change_data.target_change[final_character_id]
    elif change_data_to_target_change is not None:
        change_data_to_target_change.target_change.setdefault(
            final_character_id, game_type.TargetChange()
        )
        final_change_data = change_data_to_target_change.target_change[
            final_character_id
        ]

    # 结算信息记录对象增加经验
    if final_change_data is not None:
        final_change_data.experience.setdefault(experience_id, 0)
        final_change_data.experience[experience_id] += base_value
