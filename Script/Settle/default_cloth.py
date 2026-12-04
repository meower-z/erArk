"""服装相关的行为结算效果函数，各自用 add_settle_behavior_effect 按 id 注册"""

from collections.abc import Iterable
import datetime
from types import FunctionType
from Script.Design import attr_calculation, clothing, handle_premise
from Script.Design import map_handle, settle_behavior
from Script.Core import constant_effect, game_type, get_text
from Script.Config import game_config
from Script.Modules.domains import activity, dirty, identity, scene_state
from Script.Modules.domains import flags, wardrobe
from Script.Modules.gameplay_resolution import narrative_hooks

_: FunctionType = get_text._
""" 翻译api """


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.CHANGE_UNDERWERA
)
def handle_change_underware(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    换新的内衣（胸部+内裤）
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    wardrobe.set_part(character_id, "cloth_wear", 6, [])
    wardrobe.set_part(character_id, "cloth_wear", 9, [])
    if character_id:
        clothing.get_underwear(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.BRA_SEE
)
def handle_bra_see(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    胸罩可视
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    wardrobe.set_part(character_id, "cloth_see", 6, True)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.TARGET_BRA_SEE
)
def handle_target_bra_see(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    交互对象胸罩可视
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    handle_bra_see(
        activity.target(character_id), add_time, change_data, now_time
    )


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.PAN_SEE
)
def handle_pan_see(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    内裤可视
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    wardrobe.set_part(character_id, "cloth_see", 9, True)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.TARGET_PAN_SEE
)
def handle_target_pan_see(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    交互对象内裤可视
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    handle_pan_see(
        activity.target(character_id), add_time, change_data, now_time
    )


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.CLOTH_SEE_ZERO
)
def handle_cloth_see_zero(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    内衣可视清零
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    wardrobe.set(character_id, "cloth_see", {6: False, 9: False})


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.RESTE_CLOTH
)
def handle_reset_cloth(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    衣服重置为初始状态
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """

    if not add_time:
        return
    if character_id:
        clothing.get_npc_cloth(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.SCENE_ALL_CHARACTERS_BRA_PAN_SEE
)
def handle_scene_all_characters_bra_pan_see(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    场景内所有角色胸罩、内裤可视
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    scene_path_str = map_handle.get_map_system_path_str_for_list(
        activity.position(character_id)
    )
    for chara_id in scene_state.occupants(scene_path_str):
        if chara_id == 0:
            continue
        handle_bra_see(chara_id, add_time, change_data, now_time)
        handle_pan_see(chara_id, add_time, change_data, now_time)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_T_PAN
)
def handle_get_t_pan(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    获得交互对象的内裤
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.pl_get_chara_pan(activity.target(character_id))


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_T_SOCKS
)
def handle_get_t_sock(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    获得交互对象的袜子
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.pl_get_chara_socks(activity.target(character_id))


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_SCENE_T_PAN
)
def handle_get_scene_t_pan(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    获得场景内所有其他角色的内裤
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    scene_path_str = map_handle.get_map_system_path_str_for_list(
        activity.position(character_id)
    )
    # 遍历当前角色列表
    for chara_id in scene_state.occupants(scene_path_str):
        # 遍历非玩家的角色
        if chara_id > 0:
            clothing.pl_get_chara_pan(chara_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_SCENE_T_SOCKS
)
def handle_get_scene_t_socks(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    获得场景内所有其他角色的袜子
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    scene_path_str = map_handle.get_map_system_path_str_for_list(
        activity.position(character_id)
    )
    # 遍历当前角色列表
    for chara_id in scene_state.occupants(scene_path_str):
        # 遍历非玩家的角色
        if chara_id > 0:
            clothing.pl_get_chara_socks(chara_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.SELF_CLOTH_BACK
)
def handle_self_cloth_back(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    自己穿回H时脱掉的衣服
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    character_data: identity.Identity = identity.of(character_id)
    cloth = wardrobe.clone_mutable_snapshot(character_id)

    # 穿回脱下的衣服
    wear_flag = False
    for i in game_config.config_clothing_type:
        if len(cloth.cloth_off[i]):
            cloth.cloth_wear[i], cloth.cloth_off[i] = cloth.cloth_off[i], []
            wear_flag = True
    wardrobe.put(character_id, cloth)
    if wear_flag:
        if flags.get(character_id, "unconscious_h"):
            text = _("\n给{0}穿上了脱下的衣服，并尽量整理成H前的样子\n").format(
                character_data.name
            )
        else:
            text = _("\n{0}穿回了脱下的衣服\n").format(character_data.name)
        narrative_hooks.emit_notice_text(text, use_text_width=True)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.T_CLOTH_BACK
)
def handle_t_cloth_back(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    交互对象穿回H时脱掉的衣服
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    handle_self_cloth_back(
        activity.target(character_id), add_time, change_data, now_time
    )


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.SCENE_ALL_CHARACTERS_CLOTH_BACK
)
def handle_scene_all_characters_cloth_back(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    场景内所有角色穿回H时脱掉的衣服
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    scene_path_str = map_handle.get_map_system_path_str_for_list(
        activity.position(character_id)
    )
    # 遍历当前角色列表
    for chara_id in scene_state.occupants(scene_path_str):
        if chara_id == 0:
            continue
        handle_self_cloth_back(chara_id, add_time, change_data, now_time)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.WEAR_CLOTH_OFF
)
def handle_wear_cloth_off(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    脱掉全部衣服
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.get_all_cloth_off(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.WEAR_CLOTH_OFF_MOST
)
def handle_wear_cloth_off_most(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    脱掉大部分衣服（保留首饰等）
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.get_cloth_wear_zero_except_need(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_SHOWER_CLOTH
)
def handle_get_shower_cloth(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    清零其他衣服并换上浴帽和浴巾
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.get_shower_cloth(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_SWIM_CLOTH
)
def handle_get_swim_cloth(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    清零其他衣服并换上泳衣
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.get_swim_cloth(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_SLEEP_CLOTH
)
def handle_get_sleep_cloth(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    睡觉服装结算（正常时清零其他衣服并换上睡衣）
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    # 管理中则全裸
    if handle_premise.handle_ask_not_wear_cloth_in_sleep(character_id):
        clothing.get_all_cloth_off(character_id)
    # 囚犯则跳过
    elif handle_premise.handle_imprisonment_1(character_id):
        pass
    else:
        clothing.get_sleep_cloth(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_SELF_PRISONER_CLOTH
)
def handle_get_self_prisoner_cloth(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    按照监禁设定对自身进行囚犯服装结算
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    clothing.handle_prisoner_clothing(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.LOCKER_CLOTH_IN_SHOWER_RESET
)
def handle_locker_cloth_in_shower_reset(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    大浴场衣柜里的衣服清零
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    wardrobe.set(
        character_id,
        "cloth_locker_in_shower",
        attr_calculation.get_shower_cloth_locker_zero(),
    )
    clothing.clean_locker_semen(character_id)


def _transfer_wear_to_locker(
    character_id: int,
    locker_field: str,
    parts: Iterable[int],
    *,
    special_list: list[int] | None = None,
) -> None:
    """批量将指定部位上除首饰与必穿项以外的衣物转移到目标衣柜字段，最多产生一次服装写入"""
    part_list = tuple(parts)
    cloth = wardrobe.of(character_id)
    clothing_tem = game_config.config_clothing_tem
    if special_list is None:
        has_candidate = any(
            clothing_tem[cloth_id].tag != 6
            for ct in part_list
            for cloth_id in cloth.cloth_wear[ct]
        )
        if not has_candidate:
            return
        special_set = set(clothing.chara_special_wear_cloth(character_id))
        cloth = wardrobe.of(character_id)
    else:
        special_set = set(special_list)

    wear = cloth.cloth_wear
    locker = getattr(cloth, locker_field)
    new_wear: dict[int, list[int]] | None = None
    new_locker: dict[int, list[int]] | None = None
    for ct in part_list:
        items = wear[ct]
        if not items:
            continue
        moved: list[int] = []
        kept: list[int] = []
        for cloth_id in items:
            if clothing_tem[cloth_id].tag != 6 and cloth_id not in special_set:
                moved.append(cloth_id)
            else:
                kept.append(cloth_id)
        if moved:
            if new_wear is None:
                new_wear = {k: list(v) for k, v in wear.items()}
                new_locker = {k: list(v) for k, v in locker.items()}
            assert new_locker is not None
            new_wear[ct] = kept
            new_locker[ct].extend(moved)
    if new_wear is not None:
        wardrobe.set_fields(
            character_id,
            cloth_wear=new_wear,
            **{locker_field: new_locker},
        )


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.WEAR_TO_SHOWER_LOCKER
)
def handle_wear_to_shower_locker(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    身上首饰以外的衣服转移到大浴场柜子里
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return

    _transfer_wear_to_locker(
        character_id,
        "cloth_locker_in_shower",
        game_config.config_clothing_type,
    )
    dirty.swap_cloth_and_locker_semen(character_id)
    from Script.System.Item_System import condom_handle

    condom_handle.remove_cloth_decoration(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.SHOWER_LOCKER_TO_WEAR
)
def handle_shower_locker_to_wear(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    大浴场衣柜里的衣服转移到身上
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return

    cloth = wardrobe.of(character_id)
    locker = cloth.cloth_locker_in_shower
    if any(locker[ct] for ct in game_config.config_clothing_type):
        new_wear = {k: list(v) for k, v in cloth.cloth_wear.items()}
        new_locker = {k: list(v) for k, v in locker.items()}
        for ct in game_config.config_clothing_type:
            if new_locker[ct]:
                new_wear[ct].extend(new_locker[ct])
                new_locker[ct] = []
        wardrobe.set_fields(
            character_id,
            cloth_wear=new_wear,
            cloth_locker_in_shower=new_locker,
        )

    clothing.locker_cloth_semen_to_wear_cloth_semen(character_id)
    clothing.chara_special_wear_cloth(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.FOOT_CLOTH_TO_SHOWER_LOCKER
)
def handle_foot_cloth_to_shower_locker(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    袜子和鞋子转移到大浴场衣柜里
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return

    _transfer_wear_to_locker(character_id, "cloth_locker_in_shower", (10, 11))
    with dirty.editing(character_id) as d:
        for clothing_type in game_config.config_clothing_type:
            if clothing_type not in d.cloth_locker_semen:
                cloth_text = game_config.config_clothing_type[
                    clothing_type
                ].name
                d.cloth_locker_semen[clothing_type] = [cloth_text, 0, 0, 0]

        for clothing_type in (10, 11):
            cloth_text = game_config.config_clothing_type[clothing_type].name
            if clothing_type not in d.cloth_semen:
                d.cloth_semen[clothing_type] = [cloth_text, 0, 0, 0]
            (
                d.cloth_semen[clothing_type],
                d.cloth_locker_semen[clothing_type],
            ) = (
                d.cloth_locker_semen[clothing_type],
                d.cloth_semen[clothing_type],
            )
    from Script.System.Item_System import condom_handle

    condom_handle.remove_cloth_decoration(character_id, [10, 11])


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.SHOWER_LOCKER_TO_DORMITORY_LOCKER
)
def handle_shower_locker_to_dormitory_locker(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    大浴场衣柜里的衣服转移到宿舍衣柜
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return

    wardrobe.set_fields(
        character_id,
        cloth_locker_in_dormitory=wardrobe.of(
            character_id
        ).cloth_locker_in_shower,
        cloth_locker_in_shower=attr_calculation.get_shower_cloth_locker_zero(),
    )


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.WEAR_TO_DORMITORY_LOCKER
)
def handle_wear_to_dormitory_locker(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    身上除首饰与必穿项外的所有衣服转移到宿舍衣柜里
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    if not character_id:
        return
    if handle_premise.handle_imprisonment_1(character_id):
        return

    dorm_locker = wardrobe.of(character_id).cloth_locker_in_dormitory
    if any(dorm_locker[ct] for ct in game_config.config_clothing_type):
        return

    special_cloth_list = clothing.chara_special_wear_cloth(character_id)
    _transfer_wear_to_locker(
        character_id,
        "cloth_locker_in_dormitory",
        game_config.config_clothing_type,
        special_list=special_cloth_list,
    )
    dirty.swap_cloth_and_locker_semen(character_id)
    from Script.System.Item_System import condom_handle

    condom_handle.remove_cloth_decoration(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.CLEAN_LOCKER_CLOTH_SEMEN
)
def handle_clean_locker_cloth_semen(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    清理衣柜里的衣服精液
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    clothing.clean_locker_semen(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.GET_CLOTH_FROM_DORMITORY_LOCKER
)
def handle_get_cloth_from_dormitory_locker(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    清空身上的旧衣服，从宿舍的衣柜里穿上衣服、内衣内裤，并转移衣柜中的精液数据到穿着的衣服上
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    clothing.get_cloth_from_dormitory_locker(character_id)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.UP_AND_BRA_TO_TEM
)
def handle_up_and_bra_to_tem(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    自己的上衣和胸罩转移到临时脱下
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    cloth = wardrobe.clone_mutable_snapshot(character_id)

    for i in [5, 6]:
        if len(cloth.cloth_wear[i]):
            cloth.cloth_off[i], cloth.cloth_wear[i] = cloth.cloth_wear[i], []
    wardrobe.put(character_id, cloth)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.DOWN_AND_PAN_TO_TEM
)
def handle_down_and_pan_to_tem(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    自己的下衣和内裤转移到临时脱下
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    cloth = wardrobe.clone_mutable_snapshot(character_id)

    for i in [8, 9]:
        if len(cloth.cloth_wear[i]):
            cloth.cloth_off[i], cloth.cloth_wear[i] = cloth.cloth_wear[i], []
    wardrobe.put(character_id, cloth)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.TARGET_UP_AND_BRA_TO_TEM
)
def handle_target_up_and_bra_to_tem(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    交互对象的上衣和胸罩转移到临时脱下
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    cloth = wardrobe.clone_mutable_snapshot(activity.target(character_id))

    for i in [5, 6]:
        if len(cloth.cloth_wear[i]):
            cloth.cloth_off[i], cloth.cloth_wear[i] = cloth.cloth_wear[i], []
    wardrobe.put(activity.target(character_id), cloth)


@settle_behavior.add_settle_behavior_effect(
    constant_effect.BehaviorEffect.TARGET_DOWN_AND_PAN_TO_TEM
)
def handle_target_down_and_pan_to_tem(
    character_id: int,
    add_time: int,
    change_data: game_type.CharacterStatusChange,
    now_time: datetime.datetime,
) -> None:
    """
    交互对象的下衣和内裤转移到临时脱下
    Keyword arguments:
    character_id -- 角色id
    add_time -- 结算时间
    change_data -- 状态变更信息记录对象
    now_time -- 结算的时间
    """
    if not add_time:
        return
    cloth = wardrobe.clone_mutable_snapshot(activity.target(character_id))

    for i in [8, 9]:
        if len(cloth.cloth_wear[i]):
            cloth.cloth_off[i], cloth.cloth_wear[i] = cloth.cloth_wear[i], []
    wardrobe.put(activity.target(character_id), cloth)
