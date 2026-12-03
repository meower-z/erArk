"""
特殊口上权重加成规则（talk_special_bonus）
==========================================
集中定义时停解放、女儿、爱情旅馆、浴室、逆推、隐奸、露出、群交与监禁
九类特殊情境对应的前提集合及判定入口，供口上池与旧版选句共用。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from Script.Config import normal_config
from Script.Core import constant_promise
from Script.Design import handle_premise

_P = constant_promise.Premise
SPECIAL_TALK_GROUPS: tuple[frozenset[str], ...] = (
    frozenset(
        {_P.SELF_TIME_STOP_ORGASM_RELAESE, _P.TARGET_TIME_STOP_ORGASM_RELAESE}
    ),
    frozenset({_P.SELF_IS_PLAYER_DAUGHTER, _P.SELF_NOT_PLAYER_DAUGHTER}),
    frozenset({_P.H_IN_LOVE_HOTEL}),
    frozenset({_P.H_IN_BATHROOM}),
    frozenset({_P.NPC_ACTIVE_H, _P.T_NPC_ACTIVE_H}),
    frozenset(
        {
            _P.HIDDEN_SEX_MODE_GE_1,
            _P.HIDDEN_SEX_MODE_1,
            _P.HIDDEN_SEX_MODE_2,
            _P.HIDDEN_SEX_MODE_3,
            _P.HIDDEN_SEX_MODE_4,
            _P.HIDDEN_SEX_MODE_1_OR_2,
            _P.HIDDEN_SEX_MODE_3_OR_4,
            _P.HIDDEN_SEX_MODE_1_OR_3,
            _P.HIDDEN_SEX_MODE_2_OR_4,
            _P.TARGET_HIDDEN_SEX_MODE_GE_1,
            _P.TARGET_HIDDEN_SEX_MODE_1,
            _P.TARGET_HIDDEN_SEX_MODE_2,
            _P.TARGET_HIDDEN_SEX_MODE_3,
            _P.TARGET_HIDDEN_SEX_MODE_4,
            _P.TARGET_HIDDEN_SEX_MODE_1_OR_2,
            _P.TARGET_HIDDEN_SEX_MODE_3_OR_4,
            _P.TARGET_HIDDEN_SEX_MODE_1_OR_3,
            _P.TARGET_HIDDEN_SEX_MODE_2_OR_4,
        }
    ),
    frozenset(
        {
            _P.EXHIBITIONISM_SEX_MODE_GE_1,
            _P.EXHIBITIONISM_SEX_MODE_1,
            _P.EXHIBITIONISM_SEX_MODE_2,
            _P.EXHIBITIONISM_SEX_MODE_3,
            _P.EXHIBITIONISM_SEX_MODE_4,
            _P.TARGET_EXHIBITIONISM_SEX_MODE_GE_1,
            _P.TARGET_EXHIBITIONISM_SEX_MODE_1,
            _P.TARGET_EXHIBITIONISM_SEX_MODE_2,
            _P.TARGET_EXHIBITIONISM_SEX_MODE_3,
            _P.TARGET_EXHIBITIONISM_SEX_MODE_4,
        }
    ),
    frozenset({_P.GROUP_SEX_MODE_ON}),
    frozenset({_P.IMPRISONMENT_1, _P.T_IMPRISONMENT_1}),
)
""" 特殊口上权重加成对应的前提集合表，顺序与判定元组一一对应。 """


def active_special_talk_groups(character_id: int) -> tuple[frozenset[str], ...]:
    """
    计算角色当前生效的特殊口上权重加成前提组。
    Keyword arguments:
    character_id -- int，角色 id
    Return arguments:
    tuple[frozenset[str], ...] -- 当前命中条件的特殊口上前提组元组
    """
    hp = handle_premise
    checks = (
        hp.handle_self_time_stop_orgasm_relase(character_id)
        or hp.handle_target_time_stop_orgasm_relase(character_id),
        hp.handle_self_is_player_daughter(character_id)
        or hp.handle_target_is_player_daughter(character_id),
        hp.handle_h_in_love_hotel(character_id),
        hp.handle_h_in_bathroom(character_id),
        hp.handle_npc_active_h(character_id)
        or hp.handle_t_npc_active_h(character_id),
        hp.handle_hidden_sex_mode_ge_1(character_id)
        or hp.handle_t_hidden_sex_mode_ge_1(character_id),
        hp.handle_exhibitionism_sex_mode_ge_1(character_id),
        hp.handle_group_sex_mode_on(character_id),
        hp.handle_imprisonment_1(character_id)
        or hp.handle_t_imprisonment_1(character_id),
    )
    return tuple(
        group
        for active, group in zip(checks, SPECIAL_TALK_GROUPS, strict=True)
        if active
    )


def apply_special_talk_bonus(
    weight: float,
    premises: Collection[str],
    active_groups: Sequence[frozenset[str]],
    special_mult: float,
) -> float:
    """
    按生效的特殊口上加成组累乘权重倍率。
    Keyword arguments:
    weight -- float，基础权重
    premises -- Collection[str]，口上前提集合
    active_groups -- Sequence[frozenset[str]]，当前角色生效的特殊口上前提组
    special_mult -- float，单组命中的倍率
    Return arguments:
    float -- 累乘加成后的权重
    """
    for judge_group in active_groups:
        if not judge_group.isdisjoint(premises):
            weight *= special_mult
    return weight


def special_talk_weight(
    character_id: int, talk_premise_set: Collection[str]
) -> int:
    """
    计算单条口上前提集合在角色当前特殊情境下的总加成倍率。
    Keyword arguments:
    character_id -- int，角色 id
    talk_premise_set -- Collection[str]，口上前提集合
    Return arguments:
    int -- 额外权重加成倍率
    """
    special_mult = normal_config.system_setting.draw_setting.get(15, 5)
    new_weight = 1
    for judge_group in active_special_talk_groups(character_id):
        if not judge_group.isdisjoint(talk_premise_set):
            new_weight *= special_mult
    return new_weight
