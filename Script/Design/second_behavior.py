"""二段行为：获得二段行为、第二结算（高潮、阴茎位置、刻印、道具）与二段行为的口上和效果"""

from __future__ import annotations

from collections.abc import Mapping
from types import FunctionType
from Script.Core import constant, game_type, get_text, num
from Script.Design import game_time, handle_premise, settle_behavior, talk
from Script.System.First_Record_System import first_record_handle
from Script.System.Pregnancy_System import pregnancy_constant
from Script.Config import game_config
from typing import Any, TYPE_CHECKING
from Script.Modules.domains import abilities, activity, identity
from Script.Modules.domains import first_record as first_record_domain, flags
from Script.Modules.domains import growth, h_state, status
from Script.Modules.gameplay_resolution import narrative_hooks, orgasm_ids
from Script.Protocol.narrative_payloads import Piece, StoryPayload, Text
from plugins import working_buffer as working

if TYPE_CHECKING:
    from types import ModuleType

_: FunctionType = get_text._
""" 翻译api """

_orgasm_settle = None
""" orgasm_settle 模块的延迟导入缓存（规避与Script.Settle包的循环导入，同时消除热路径重复导入开销） """


def _get_orgasm_settle() -> ModuleType:
    """
    获取 orgasm_settle 模块（延迟导入并缓存）
    参数：无
    返回值类型：module
    功能描述：首次调用时导入 Script.Settle.orgasm_settle 并缓存，后续直接返回缓存引用
    """
    global _orgasm_settle
    if _orgasm_settle is None:
        from Script.Settle import orgasm_settle as _orgasm_settle_module

        _orgasm_settle = _orgasm_settle_module
    return _orgasm_settle


def character_get_second_behavior(
    character_id: int, second_behavior_id: str, reset: bool = False
) -> None:
    """
    角色获得二段行为
    Keyword arguments:
    character_id -- 角色id
    second_behavior_id -- 二段行为id
    reset -- 是否重置该二段行为，默认为False
    """
    if reset:
        activity.set_second_behavior(character_id, second_behavior_id, 0)
        # 如果该二段行为在必须结算列表中，则不再进行结算
        if (
            second_behavior_id
            in game_config.config_behavior_must_settle_cid_list
        ):
            must_settle = activity.must_settle(character_id)
            if second_behavior_id in must_settle:
                must_settle.remove(second_behavior_id)
                activity.set_must_settle(character_id, must_settle)
        # 如果该二段行为在必须显示列表中，则不再进行显示
        if second_behavior_id in game_config.config_behavior_must_show_cid_list:
            must_show = activity.must_show(character_id)
            if second_behavior_id in must_show:
                must_show.remove(second_behavior_id)
                activity.set_must_show(character_id, must_show)
    else:
        activity.set_second_behavior(character_id, second_behavior_id, 1)
        # 如果该二段行为在必须结算列表中，则进行结算
        if (
            second_behavior_id
            in game_config.config_behavior_must_settle_cid_list
        ):
            activity.set_must_settle(
                character_id,
                [*activity.must_settle(character_id), second_behavior_id],
            )
        # 如果该二段行为在必须显示列表中，则进行显示
        if second_behavior_id in game_config.config_behavior_must_show_cid_list:
            activity.set_must_show(
                character_id,
                [*activity.must_show(character_id), second_behavior_id],
            )
        # ——履历记录：二段行为类统一分发（一处覆盖全部来源，dict去重使重复置1零成本）——
        # (1) 部位绝顶行为则记录初次强/超强绝顶（超强同时回填空缺的强绝顶记录）
        part_str, degree = orgasm_ids.get_orgasm_part_and_degree(
            second_behavior_id
        )
        if part_str is not None and degree >= 2:
            state_id = orgasm_ids.orgasm_part_to_state_id[part_str]
            with first_record_domain.editing(character_id) as fr:
                if state_id not in fr.first_strong_orgasm_dict:
                    fr.first_strong_orgasm_dict[state_id] = [
                        game_time.now(),
                        list(activity.position(character_id)),
                    ]
                if degree == 3 and state_id not in fr.first_super_orgasm_dict:
                    fr.first_super_orgasm_dict[state_id] = [
                        game_time.now(),
                        list(activity.position(character_id)),
                    ]
        # (2) 刻印升级行为则记录刻印首达等级（id格式{类型}_mark_{等级}，与部位绝顶id格式互斥）
        elif "_mark_" in second_behavior_id:
            with first_record_domain.editing(character_id) as fr:
                if second_behavior_id not in fr.first_mark_dict:
                    fr.first_mark_dict[second_behavior_id] = [
                        game_time.now(),
                        list(activity.position(character_id)),
                    ]
        # (3) 固定二段行为id到特殊履历的白名单映射（受精/喷乳绝顶/放尿绝顶）
        elif (
            second_behavior_id
            in first_record_handle.SECOND_BEHAVIOR_TO_SPECIAL_CID
        ):
            special_cid = first_record_handle.SECOND_BEHAVIOR_TO_SPECIAL_CID[
                second_behavior_id
            ]
            special_data = (
                first_record_handle.get_special_data_for_second_behavior(
                    character_id, second_behavior_id
                )
            )
            first_record_handle.record_first_special_record(
                character_id, special_cid, special_data
            )


def _emit_remaining_notices(
    leading_notices: dict[str, tuple[Piece, ...]],
) -> None:
    """将未被二段行为口上消费的前置提示逐条作为纯提示剧情包发出。"""
    for pieces in leading_notices.values():
        if pieces:
            narrative_hooks.emit_story(StoryPayload(notice=pieces))


def settle_player_ejaculation(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
    *,
    skip_undure: bool = False,
    with_items: bool = False,
) -> None:
    """在 defer_milestones 作用域内完成玩家高潮判定、二段行为口上合包与残余提示补发。"""
    orgasm_settle = _get_orgasm_settle()
    with narrative_hooks.defer_milestones():
        orgasm_notices = orgasm_settle.orgasm_judge(
            character_id, change_data, skip_undure=skip_undure
        )
        if with_items:
            item_effect(character_id)
        second_behavior_effect(
            character_id, change_data, leading_notices=orgasm_notices
        )
        _emit_remaining_notices(orgasm_notices)


def _collect_orgasm_mark_lists(
    character_id: int,
) -> tuple[list[str], list[str]]:
    orgasm_list: list[str] = []
    mark_list: list[str] = []
    for second_behavior_id in activity.second_ids(character_id):
        if "orgasm" in second_behavior_id:
            orgasm_list.append(second_behavior_id)
        if "mark" in second_behavior_id:
            mark_list.append(second_behavior_id)
    return orgasm_list, mark_list


def check_second_effect(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
    pl_to_npc: bool = False,
) -> None:
    """
    处理第二结算
    Keyword arguments:
    character_id -- 角色id
    change_data -- 状态变更信息记录对象
    pl_to_npc -- 玩家对NPC的行为结算
    """
    orgasm_settle = _get_orgasm_settle()
    orgasm_list: list[str]
    mark_list: list[str]
    if activity.has_second_behaviors(character_id):
        orgasm_list, mark_list = _collect_orgasm_mark_lists(character_id)
    else:
        orgasm_list = []
        mark_list = []

    if character_id == 0:
        character_data = identity.of(0)
        settle_player_ejaculation(character_id, change_data, with_items=True)
        target_id = activity.target(character_data.cid)
        change_data.target_change.setdefault(
            target_id, game_type.TargetChange()
        )
        target_change: (
            game_type.TargetChange | game_type.CharacterStatusChange
        ) = change_data.target_change[target_id]
        mark_notices = mark_effect(target_id, target_change)
        second_behavior_effect(
            target_id, target_change, mark_list, leading_notices=mark_notices
        )
        _emit_remaining_notices(mark_notices)

    if character_id != 0:
        same_room = activity.position_tuple(
            character_id
        ) == activity.position_tuple(0)
        if same_room:
            _judge_character_first_meet_in_room(character_id)
            _judge_child_growth_in_room(character_id)
        h_active = h_state.has_any_active(character_id)
        if h_active:
            _insert_position_effect_active(character_id, change_data)
            _item_effect_active(character_id)
        if activity.has_second_behaviors(character_id):
            second_behavior_effect(character_id, change_data)
            h_active = h_state.has_any_active(character_id)
        nonzero_status = status.has_any_nonzero(character_id)
        raw_status = (
            status.raw_map(character_id)
            if (h_active or nonzero_status)
            else None
        )
        _, _, revs_before = working.revision(h_state.KEY, status.KEY)
        orgasm_settle.orgasm_judge(
            character_id,
            change_data,
            h_active=h_active,
            has_nonzero_status=nonzero_status,
            raw_status=raw_status,
        )
        if activity.has_second_behaviors(character_id):
            second_behavior_effect(
                character_id, change_data, orgasm_list, orgasm_settle_flag=True
            )
            lay_soft_egg_id = pregnancy_constant.LAY_SOFT_EGG_SECOND_BEHAVIOR
            if activity.second_behavior(character_id, lay_soft_egg_id):
                second_behavior_effect(
                    character_id,
                    change_data,
                    [lay_soft_egg_id],
                )
        _, _, revs_after = working.revision(h_state.KEY, status.KEY)
        mark_h_active = h_active if revs_after[0] == revs_before[0] else None
        mark_nonzero = (
            nonzero_status if revs_after[1] == revs_before[1] else None
        )
        mark_raw_status = (
            raw_status if revs_after[1] == revs_before[1] else None
        )
        mark_notices = mark_effect(
            character_id,
            change_data,
            h_active=mark_h_active,
            has_nonzero_status=mark_nonzero,
            raw_status=mark_raw_status,
        )
        if mark_notices or activity.has_second_behaviors(character_id):
            second_behavior_effect(
                character_id,
                change_data,
                mark_list,
                leading_notices=mark_notices,
            )
        if mark_notices:
            _emit_remaining_notices(mark_notices)


def second_behavior_effect(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
    second_behavior_list: list | None = None,
    orgasm_settle_flag: bool = False,
    leading_notices: dict[str, tuple[Piece, ...]] | None = None,
) -> None:
    """
    触发二段行为的口上与效果
    Keyword arguments:
    character_id -- 角色id
    change_data -- 状态变更信息记录对象
    second_behavior_list -- 仅计算该范围内的二段行为id列表，为空或None时不限范围，默认为None
    orgasm_settle_flag -- 是否为高潮结算调用，为True时按部位统计部位绝顶行为，每个部位仅程度最高的触发口上，
    其余仅结算效果，默认为False
    leading_notices -- 可选映射，将二段行为id关联到需与该行为口上同包发出的前置提示片段
    """
    # 如果没有任何二段行为，则直接返回
    if not activity.second_behaviors(character_id):
        return

    # 检测是否与玩家处于同一位置，进行必须显示和必须结算的二段行为处理
    if activity.position(character_id) != activity.position(
        0
    ) and activity.behavior(character_id).move_src != activity.position(0):
        if leading_notices:
            must_show_set = set(activity.must_show(character_id))
            for sid in list(leading_notices):
                if sid not in must_show_set:
                    pieces = leading_notices.pop(sid)
                    if pieces:
                        narrative_hooks.emit_story(StoryPayload(notice=pieces))
        if leading_notices:
            talk.must_show_talk_check_with_notices(
                character_id, leading_notices
            )
        else:
            talk.must_show_talk_check(character_id)
        must_settle_check(character_id)
        return

    # 高潮结算调用时，先按部位统计本次待结算的部位绝顶行为，记录每个部位的最高绝顶程度
    part_max_degree_dict: dict[str, int] = {}
    if orgasm_settle_flag:
        for second_behavior_id in activity.second_behaviors(character_id):
            if (
                second_behavior_list
                and second_behavior_id not in second_behavior_list
            ):
                continue
            orgasm_part, orgasm_degree = orgasm_ids.get_orgasm_part_and_degree(
                second_behavior_id
            )
            # 跳过非部位绝顶行为
            if orgasm_part is None:
                continue
            if orgasm_degree > part_max_degree_dict.get(orgasm_part, -1):
                part_max_degree_dict[orgasm_part] = orgasm_degree

    # 遍历二段行为id，进行结算
    for second_behavior_id in activity.second_ids(character_id):
        if activity.second_behavior(character_id, second_behavior_id) != 0:
            if (
                second_behavior_list
                and second_behavior_id not in second_behavior_list
            ):
                continue
            talk_flag = True
            # 高潮结算时，同一部位内非最高程度的绝顶行为仅结算效果，不触发口上
            if part_max_degree_dict:
                orgasm_part, orgasm_degree = (
                    orgasm_ids.get_orgasm_part_and_degree(second_behavior_id)
                )
                if (
                    orgasm_part is not None
                    and orgasm_degree
                    < part_max_degree_dict.get(orgasm_part, -1)
                ):
                    talk_flag = False
            leading = (
                leading_notices.pop(second_behavior_id, ())
                if leading_notices
                else ()
            )
            with narrative_hooks.story_group():
                if leading:
                    narrative_hooks.emit_story(StoryPayload(notice=leading))
                # 触发二段行为的口上
                if talk_flag:
                    talk.handle_second_talk(character_id, second_behavior_id)
                # 如果没找到对应的结算效果，则直接跳过
                if (
                    second_behavior_id
                    not in game_config.config_behavior_effect_data
                ):
                    print(
                        f"debug second_behavior_id = {second_behavior_id}没有找到对应的结算效果"
                    )
                    continue
                # 遍历该二段行为的所有结算效果，挨个触发
                for effect_id in game_config.config_behavior_effect_data[
                    second_behavior_id
                ]:
                    # 综合数值结算判定
                    # 如果effect_id是str类型，则说明是综合数值结算
                    if isinstance(effect_id, str) and "CVE" in effect_id:
                        effect_all_value_list = effect_id.split("_")[1:]
                        settle_behavior.handle_comprehensive_value_effect(
                            character_id, effect_all_value_list, change_data
                        )
                    else:
                        if (
                            effect_id
                            not in constant.settle_second_behavior_effect_data
                        ):
                            print(
                                f"debug second_behavior_id = {second_behavior_id}，effect_id = "
                                f"{effect_id}没有找到对应的结算效果"
                            )
                            continue
                        constant.settle_second_behavior_effect_data[effect_id](
                            character_id, change_data
                        )
            # print(f"debug {character_data.name}触发二段行为效果，behavior_id = {behavior_id}")
            # 触发后该行为值归零
            activity.set_second_behavior(character_id, second_behavior_id, 0)


def must_settle_check(character_id: int) -> None:
    """
    检查是否有必须计算但不必须显示的空白结算
    Keyword arguments:
    character_id -- 角色id
    """
    # 结算效果可能追加必须结算的id。读出的列表是副本，所以每轮重读列表、按下标取
    index = 0
    while index < len(activity.must_settle(character_id)):
        behavior_id = activity.must_settle(character_id)[index]
        index += 1
        # 跳过值为0的行为
        if activity.second_behavior(character_id, behavior_id) == 0:
            continue
        # 遍历该二段行为的所有结算效果，挨个触发，但因为不在结算阶段，所以不会显示具体的结算数据
        change_data = game_type.CharacterStatusChange()
        for effect_id in game_config.config_behavior_effect_data[behavior_id]:
            # 综合数值结算判定
            # 如果effect_id是str类型，则说明是综合数值结算
            if isinstance(effect_id, str) and "CVE" in effect_id:
                effect_all_value_list = effect_id.split("_")[1:]
                settle_behavior.handle_comprehensive_value_effect(
                    character_id, effect_all_value_list, change_data
                )
            else:
                constant.settle_second_behavior_effect_data[effect_id](
                    character_id, change_data
                )
        # 触发后该行为值归零
        activity.set_second_behavior(character_id, behavior_id, 0)
    activity.set_must_settle(character_id, [])


def judge_character_first_meet(character_id: int) -> None:
    """
    判断初见和每日招呼\n
    Keyword arguments:
    character_id -- 角色id\n
    Return arguments:
    bool -- 本次update时间切片内活动是否已完成
    """

    if activity.position_tuple(character_id) != activity.position_tuple(0):
        return
    _judge_character_first_meet_in_room(character_id)


def _judge_character_first_meet_in_room(character_id: int) -> None:
    if (
        handle_premise.handle_normal_6(character_id)
        and handle_premise.handle_action_not_sleep(character_id)
        and not handle_premise.handle_hidden_sex_mode_3_or_4(0)
        and handle_premise.handle_action_not_sleep(0)
    ):
        if first_record_domain.get(character_id, "first_meet"):
            character_get_second_behavior(character_id, "first_meet")
            first_record_domain.set(
                character_id, first_meet=0, day_first_meet=0
            )
        elif first_record_domain.get(character_id, "day_first_meet"):
            if handle_premise.handle_assistant_morning_salutation_on(
                character_id
            ):
                pass
            else:
                character_get_second_behavior(character_id, "day_hello")
            first_record_domain.set(character_id, day_first_meet=0)
            if handle_premise.handle_wear_pan(
                character_id
            ) and handle_premise.handle_ask_give_pan_everyday(character_id):
                character_get_second_behavior(
                    character_id, "give_pan_in_day_first_meet"
                )
            if handle_premise.handle_wear_socks(
                character_id
            ) and handle_premise.handle_ask_give_socks_everyday(character_id):
                character_get_second_behavior(
                    character_id, "give_socks_in_day_first_meet"
                )


def _judge_child_growth_in_room(character_id: int) -> None:
    growth_data = growth.of(character_id)
    if growth_data is None:
        return
    if not handle_premise.handle_action_not_sleep(
        character_id
    ) or not handle_premise.handle_action_not_sleep(0):
        return
    if handle_premise.handle_hidden_sex_mode_3_or_4(0):
        return
    from Script.System.Education_System import (
        class_ai,
        education_constant,
        growth_handle,
        sex_class_handle,
    )

    if class_ai.judge_skip_class_today(character_id):
        on_sex_class = (
            flags.get(character_id, "is_h")
            or sex_class_handle.judge_in_running_class(character_id)
            or class_ai.get_course_stage(character_id)
            in (
                education_constant.COURSE_STAGE_SEX_PENDING,
                education_constant.COURSE_STAGE_JOIN_SEX_CLASS,
            )
        )
        if not on_sex_class:
            character_get_second_behavior(character_id, "caught_skip_class")
        return
    if growth_data.show_off_ability and growth_handle.get_character_stage(
        character_id
    ) in (102, 103):
        character_get_second_behavior(character_id, "show_off_study")


def judge_child_growth_second_behavior(character_id: int) -> None:
    """
    判断孩子与玩家同场景时的养成二段行为（Plan 22）
    两件事都是"攒着等见面再兑现"：
        炫耀     —— 能力升级发生在玩家睡觉时的睡眠结算里，当场没有观众（方案 §3.15）
        翘课被抓 —— 翘课的孩子撞见了玩家（方案 §3.19）；她在 H 中、在实操课上或正要去上实操课时不算（Plan 32 §3.10 L2）
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    无
    """
    if activity.position_tuple(character_id) != activity.position_tuple(0):
        return
    _judge_child_growth_in_room(character_id)


def _insert_position_effect_active(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
) -> None:
    insert_pos = h_state.get(character_id, "insert_position")
    if insert_pos == -1:
        return
    from Script.Settle.common_default import base_chara_experience_common_settle

    if not handle_premise.handle_self_is_h(character_id):
        h_state.set(
            character_id,
            insert_position=-1,
            insert_position_change_save=-1,
        )
        insert_pos = -1
    if insert_pos != -1 and activity.position_tuple(
        character_id
    ) == activity.position_tuple(0):
        if handle_premise.handle_group_sex_mode_off(character_id):
            if (
                h_state.get(character_id, "insert_position_change_save")
                != insert_pos
            ):
                h_state.set(
                    character_id, insert_position_change_save=insert_pos
                )
            else:
                if insert_pos < 20:
                    second_behavior_id = f"penis_in_body_{insert_pos}"
                else:
                    second_behavior_id = f"penis_in_cloth_{insert_pos - 20}"
                    if insert_pos == 28:
                        if handle_premise.handle_wear_skirt(character_id):
                            second_behavior_id += "_skirt"
                        else:
                            second_behavior_id += "_trousers"
                character_get_second_behavior(character_id, second_behavior_id)
        pl_sex_pos = h_state.get(0, "current_sex_position")
        if pl_sex_pos != -1:
            exp_id = 140 + pl_sex_pos
            base_chara_experience_common_settle(
                character_id, exp_id, change_data=change_data
            )
            base_chara_experience_common_settle(
                0, exp_id, change_data_to_target_change=change_data
            )


def insert_position_effect(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
) -> None:
    """
    处理第二结算中的阴茎位置结算
    Keyword arguments:
    character_id -- 角色id
    change_data: game_type.CharacterStatusChange,
    """
    if not h_state.has_any_active(character_id):
        return
    _insert_position_effect_active(character_id, change_data)


def get_now_state_all_value_and_text_from_mark_up_data(
    mark_up_id: int, character_id: int
) -> tuple:
    """
    从刻印数据中获取刻印的总值和提示文本
    Keyword arguments:
    mark_up_id -- 刻印id
    character_id -- 角色id
    Return arguments:
    tuple -- 总值,提示文本
    """
    # 本地化常用对象，减少每次循环访问全局模块属性的成本
    character_status_data = status.of(character_id)
    mark_up_data_need_state_list = (
        game_config.config_mark_up_data_need_state_list[mark_up_id]
    )
    mark_up_data_all_value = 0
    mark_up_data_text = ""
    for need_state in mark_up_data_need_state_list:
        # 跳过空值
        if need_state == ["0"] or need_state == [0]:
            continue
        # 如果长度为2，说明有权重调整
        if len(need_state) == 2:
            state_id = need_state[0]
            adjust = need_state[1]
            # 计算当前状态值
            now_state_value = int(character_status_data[state_id] * adjust)
            mark_up_data_all_value += now_state_value
            mark_up_data_text += f" {game_config.config_character_state[state_id].name}*{adjust} = {now_state_value} "
        else:
            state_id = need_state[0]
            now_state_value = num.shown(character_status_data[state_id])
            mark_up_data_all_value += now_state_value
            mark_up_data_text += f" {game_config.config_character_state[state_id].name} = {now_state_value} "
    return mark_up_data_all_value, mark_up_data_text


_ORIG_MARK_UP_STATE = get_now_state_all_value_and_text_from_mark_up_data


def get_now_juel_all_value_and_text_from_mark_down_data(
    mark_down_id: int, character_id: int
) -> tuple:
    """
    从刻印数据中获取刻印的总值和提示文本
    Keyword arguments:
    mark_down_id -- 刻印id
    character_id -- 角色id
    Return arguments:
    tuple -- 总值,提示文本
    """
    juel = abilities.juel(character_id)
    mark_down_data = game_config.config_mark_down_data[mark_down_id]
    mark_down_data_need_juel_list = []
    mark_down_data_need_juel_list.append(mark_down_data.need_juel_1)
    mark_down_data_need_juel_list.append(mark_down_data.need_juel_2)
    mark_down_data_need_juel_list.append(mark_down_data.need_juel_3)
    # 如果有1号，则替换为全快感珠
    if "1" in mark_down_data_need_juel_list:
        mark_down_data_need_juel_list.remove("1")
        for state_id in game_config.config_character_state:
            if game_config.config_character_state[state_id].type == 0:
                mark_down_data_need_juel_list.append(str(state_id))
    mark_down_data_all_value = 0
    mark_down_data_text = ""
    for need_juel in mark_down_data_need_juel_list:
        # 跳过空值
        if need_juel == "0":
            continue
        # 如果存在|符号，说明有权重调整
        if "|" in need_juel:
            juel_id = int(need_juel.split("|")[0])
            adjust = float(need_juel.split("|")[1])
            # 计算当前宝珠值
            now_juel_value = int(juel[juel_id] * adjust)
            mark_down_data_all_value += now_juel_value
            mark_down_data_text += f" {game_config.config_juel[juel_id].name}*{adjust} = {now_juel_value} "
        else:
            juel_id = int(need_juel)
            now_juel_value = int(juel[juel_id])
            mark_down_data_all_value += now_juel_value
            mark_down_data_text += (
                f" {game_config.config_juel[juel_id].name} = {now_juel_value} "
            )
    return mark_down_data_all_value, mark_down_data_text


_mark_need_cache: (
    tuple[
        object,
        int,
        dict[int, tuple[tuple[str, float | int | None], ...]],
    ]
    | None
) = None


def _mark_need_specs(
    mark_up_id: int,
) -> tuple[tuple[str, float | int | None], ...]:
    global _mark_need_cache
    tbl = game_config.config_mark_up_data_need_state_list
    size = len(tbl)
    cached = _mark_need_cache
    if cached is None or cached[0] is not tbl or cached[1] != size:
        compiled: dict[int, tuple[tuple[str, float | int | None], ...]] = {}
        for mid, rows in tbl.items():
            items: list[tuple[str, float | int | None]] = []
            for need_state in rows:
                if need_state == ["0"] or need_state == [0]:
                    continue
                sid_str = str(need_state[0])
                weight = need_state[1] if len(need_state) == 2 else None
                items.append((sid_str, weight))
            compiled[mid] = tuple(items)
        cached = (tbl, size, compiled)
        _mark_need_cache = cached
    return cached[2][mark_up_id]


def _mark_up_state_value_raw(
    mark_up_id: int, raw_status: Mapping[str, num.Num]
) -> int:
    total = 0
    for sid_str, weight in _mark_need_specs(mark_up_id):
        val = raw_status.get(sid_str, 0)
        if not val:
            continue
        if weight is not None:
            total += int(val * weight)
        else:
            total += num.shown(val)
    return total


def _min_mark_threshold(
    mark_cfg: Mapping[int, Any], a: int, b: int, c: int
) -> int:
    """返回同一刻印三级配置中的最低状态阈值"""
    return min(
        mark_cfg[a].need_state_all_value,
        mark_cfg[b].need_state_all_value,
        mark_cfg[c].need_state_all_value,
    )


_mark_thresholds_cache: tuple[object, int, int, int, int, int] | None = None


def _mark_thresholds(mark_cfg: Mapping[int, Any]) -> tuple[int, int, int, int]:
    global _mark_thresholds_cache
    size = len(mark_cfg)
    cached = _mark_thresholds_cache
    if cached is not None and cached[0] is mark_cfg and cached[1] == size:
        return cached[2], cached[3], cached[4], cached[5]
    t_yield = _min_mark_threshold(mark_cfg, 10, 11, 12)
    t_pain = _min_mark_threshold(mark_cfg, 21, 22, 23)
    t_terror = _min_mark_threshold(mark_cfg, 41, 42, 43)
    t_hate = _min_mark_threshold(mark_cfg, 51, 52, 53)
    _mark_thresholds_cache = (mark_cfg, size, t_yield, t_pain, t_terror, t_hate)
    return t_yield, t_pain, t_terror, t_hate


def mark_effect(
    character_id: int,
    change_data: game_type.CharacterStatusChange | game_type.TargetChange,
    *,
    h_active: bool | None = None,
    has_nonzero_status: bool | None = None,
    raw_status: Mapping[str, num.Num] | None = None,
) -> dict[str, tuple[Piece, ...]]:
    """
    处理第二结算中的刻印结算，返回本次获得刻印二段行为编号到能力提升提示片段的映射。
    Keyword arguments:
    character_id -- 角色id
    change_data -- 状态变更记录对象
    Return arguments:
    dict[str, tuple[Piece, ...]] -- 刻印二段行为编号到提示片段元组的映射
    """
    if character_id == 0:
        return {}

    mark_up_fn = get_now_state_all_value_and_text_from_mark_up_data
    delta_status = change_data.status_data
    mark_cfg = game_config.config_mark_up_data
    t_yield, t_pain, t_terror, t_hate = _mark_thresholds(mark_cfg)
    has_h = (
        h_state.has_any_active(character_id) if h_active is None else h_active
    )
    unconscious = handle_premise.handle_unconscious_flag_ge_1(character_id)
    nonzero_st = (
        status.has_any_nonzero(character_id)
        if has_nonzero_status is None
        else has_nonzero_status
    )
    if (
        mark_up_fn is _ORIG_MARK_UP_STATE
        and not delta_status
        and not has_h
        and not unconscious
        and not nonzero_st
        and t_yield > 0
        and t_pain > 0
        and t_terror > 0
        and t_hate > 0
    ):
        return {}

    single_happy_count, all_happy_count = (
        h_state.orgasm_count_totals(character_id) if has_h else (0, 0)
    )

    if mark_up_fn is _ORIG_MARK_UP_STATE:
        st_map = (
            status.raw_map(character_id) if raw_status is None else raw_status
        )
        yield_count = _mark_up_state_value_raw(10, st_map)
        pain_count = _mark_up_state_value_raw(21, st_map)
        terror_count = _mark_up_state_value_raw(41, st_map)
        hate_count = _mark_up_state_value_raw(51, st_map)
    else:
        yield_count = mark_up_fn(10, character_id)[0]
        pain_count = mark_up_fn(21, character_id)[0]
        terror_count = mark_up_fn(41, character_id)[0]
        hate_count = mark_up_fn(51, character_id)[0]
    if delta_status:
        d17 = delta_status.get(17, 0)
        d18 = delta_status.get(18, 0)
        pain_count += d17 * 5
        terror_count += d18 * 5 + d17
        hate_count += (
            delta_status.get(20, 0) * 5 + d18 + delta_status.get(19, 0) + d17
        )

    happy_ready = single_happy_count >= 2 or all_happy_count >= 5
    yield_ready = yield_count >= t_yield
    pain_ready = pain_count >= t_pain
    terror_ready = terror_count >= t_terror
    hate_ready = hate_count >= t_hate
    if not (
        happy_ready
        or yield_ready
        or pain_ready
        or terror_ready
        or hate_ready
        or unconscious
    ):
        return {}

    ability = abilities.ability(character_id)
    character_data: identity.Identity = identity.of(character_id)
    notices: dict[str, tuple[Piece, ...]] = {}

    def record_notice(behavior_id: str, template: str) -> None:
        notices[behavior_id] = (
            Text(template.format(character_data.name) + "\n"),
        )

    if happy_ready:
        for lv, single_req, all_req, min_cur, target_lv, tpl in (
            (1, 2, 5, 0, 1, _("在快乐刻印的影响下，{0}的欲望提升至1级\n")),
            (2, 8, 20, 3, 3, _("在快乐刻印的影响下，{0}的欲望提升至3级\n")),
            (3, 16, 50, 5, 5, _("在快乐刻印的影响下，{0}的欲望提升至5级\n")),
        ):
            if ability[13] < lv and (
                single_happy_count >= single_req or all_happy_count >= all_req
            ):
                ability[13] = lv
                bid = f"happy_mark_{lv}"
                character_get_second_behavior(character_id, bid)
                if ability[33] < min_cur:
                    ability[33] = target_lv
                    record_notice(bid, tpl)

    if yield_ready:
        for lv, mid, target_lv, tpl in (
            (1, 10, 1, _("在屈服刻印的影响下，{0}的顺从提升至1级\n")),
            (2, 11, 3, _("在屈服刻印的影响下，{0}的顺从提升至3级\n")),
            (3, 12, 5, _("在屈服刻印的影响下，{0}的顺从提升至5级\n")),
        ):
            if (
                yield_count >= mark_cfg[mid].need_state_all_value
                and ability[14] < lv
            ):
                ability[14] = lv
                bid = f"yield_mark_{lv}"
                character_get_second_behavior(character_id, bid)
                if ability[31] < target_lv:
                    ability[31] = target_lv
                    record_notice(bid, tpl)

    if (
        pain_ready
        and ability[15] <= 2
        and handle_premise.handle_normal_6(character_id)
        and handle_premise.handle_not_hypnosis_pain_as_pleasure(character_id)
    ):
        for lv, mid, target_lv, tpl in (
            (1, 21, 1, _("在苦痛刻印的影响下，{0}的受虐提升至1级\n")),
            (2, 22, 3, _("在苦痛刻印的影响下，{0}的受虐提升至3级\n")),
            (3, 23, 5, _("在苦痛刻印的影响下，{0}的受虐提升至5级\n")),
        ):
            if (
                pain_count >= mark_cfg[mid].need_state_all_value
                and ability[15] < lv
            ):
                ability[15] = lv
                bid = f"pain_mark_{lv}"
                character_get_second_behavior(character_id, bid)
                if ability[36] < target_lv:
                    ability[36] = target_lv
                    record_notice(bid, tpl)

    if unconscious:
        unconscious_single = single_happy_count + single_happy_count
        unconscious_exp = abilities.experience(character_id)[78]
        for lv, single_req, exp_req, target_lv, tpl in (
            (1, 2, 5, 0, ""),
            (2, 8, 20, 0, ""),
            (3, 16, 50, 0, ""),
            (4, None, 100, 6, _("在无觉刻印的影响下，{0}的欲望提升至6级\n")),
            (5, None, 200, 7, _("在无觉刻印的影响下，{0}的欲望提升至7级\n")),
            (6, None, 500, 8, _("在无觉刻印的影响下，{0}的欲望提升至8级\n")),
        ):
            if ability[19] < lv and (
                (single_req is not None and unconscious_single >= single_req)
                or unconscious_exp >= exp_req
            ):
                ability[19] = lv
                bid = f"unconscious_mark_{lv}"
                character_get_second_behavior(character_id, bid)
                if target_lv and ability[33] < target_lv:
                    ability[33] = target_lv
                    record_notice(bid, tpl)

    if terror_ready:
        for lv, mid in ((1, 41), (2, 42), (3, 43)):
            if (
                terror_count >= mark_cfg[mid].need_state_all_value
                and ability[17] < lv
            ):
                ability[17] = lv
                character_get_second_behavior(character_id, f"terror_mark_{lv}")

    if (
        hate_ready
        and ability[18] <= 2
        and handle_premise.handle_normal_6(character_id)
    ):
        for lv, mid in ((1, 51), (2, 52), (3, 53)):
            if (
                hate_count >= mark_cfg[mid].need_state_all_value
                and ability[18] < lv
            ):
                ability[18] = lv
                character_get_second_behavior(character_id, f"hate_mark_{lv}")

    return notices


def _item_effect_active(character_id: int) -> None:
    for i, _end in h_state.active_body_items(character_id):
        if i == 11 and activity.second_behavior(character_id, "day_hello") != 0:
            continue
        body_item_data = game_config.config_body_item[i]
        if body_item_data.type == 2 and not handle_premise.handle_self_is_h(
            character_id
        ):
            if handle_premise.handle_self_now_sex_toy_off(character_id):
                continue
            if not handle_premise.handle_in_player_scene(character_id):
                flags.set(character_id, sex_toy_level=0)
                continue
        second_behavior_id = body_item_data.behavior_id
        character_get_second_behavior(character_id, second_behavior_id)

    if handle_premise.handle_self_now_bondage(character_id):
        character_get_second_behavior(character_id, "condage")


def item_effect(character_id: int) -> None:
    """
    处理第二结算中的道具结算
    Keyword arguments:
    character_id -- 角色id
    """
    if character_id != 0 and h_state.has_any_active(character_id):
        _item_effect_active(character_id)
