# -*- coding: UTF-8 -*-
"""baby_growth_handle：胎教累积与出生折习得珠（Plan 26）；六个照料行为的效果串与 CVE；喂奶 556；胎教 555"""

from _bootstrap import (
    baby_growth_handle,
    check,
    child_growth,
    class_ai,
    clear_schedules,
    constant,
    constant_effect,
    datetime,
    education_constant,
    finish,
    game_config,
    game_type,
    growth,
    growth_handle,
    make_character,
    open_all_classroom,
    pl,
    pregnancy,
    section,
    set_time,
    settle_behavior,
)
from Script.Design import basement, talk
from Script.Kernel import contract
from Script.Settle import past_day_settle
from Script.System.Official_Event_System import official_event_handle
from Script.System.Pregnancy_System import pregnancy_handle
from Script.Design import game_time
from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import aim
from Script.Modules.domains import official, relations

clear_schedules()
mother = make_character(102, "母亲", 0)
baby_a = make_character(
    203, "婴儿A", 152, daughter=True, stage=101, mother_id=102, born_days=3
)
baby_b = make_character(
    204, "婴儿B", 152, daughter=True, stage=101, mother_id=102, born_days=3
)
nurse = make_character(105, "保育员", 153)
E = education_constant

section("胎教累积")
check(
    "初始 0",
    baby_growth_handle.get_prenatal_point(102) == 0.0
    and baby_growth_handle.get_prenatal_point(999) == 0.0,
)
check("一次 +0.5", baby_growth_handle.add_prenatal_point(102) == 0.5)
check("两次 1.0", baby_growth_handle.add_prenatal_point(102) == 1.0)
check("次数折算", baby_growth_handle.get_prenatal_count(102) == 2)
check(
    "封顶 100",
    baby_growth_handle.add_prenatal_point(102, 999) == E.PRENATAL_POINT_MAX,
)
check("对不存在的角色返回 0", baby_growth_handle.add_prenatal_point(999) == 0.0)
check(
    "换算：100 点 → 1000 珠、1 点 → 10 珠、0.5 点 → 5 珠、负数 → 0",
    baby_growth_handle.get_prenatal_juel_value(100.0) == 1000
    and baby_growth_handle.get_prenatal_juel_value(1.0) == 10
    and baby_growth_handle.get_prenatal_juel_value(0.5) == 5
    and baby_growth_handle.get_prenatal_juel_value(-5) == 0,
)

section("出生转写：折成习得珠、不给任何经验（Plan 26 §3.2）")
J = E.LEARN_STATE_ID
subject_exp_set = {
    growth_handle.get_subject_exp_id(a) for a in E.SUBJECT_ABILITY_LIST
} - {0}
pregnancy.update(102, prenatal_point=40.0)
exp_before_a = dict(ca.experience(baby_a))
text_a = baby_growth_handle.settle_prenatal_to_child(102, 203)
text_b = baby_growth_handle.settle_prenatal_to_child(102, 204)
assert growth.of(203) is not None
assert growth.of(204) is not None
growth_a = child_growth(203)
growth_b = child_growth(204)
check(
    "双胎各自全额 40 点",
    growth_a.prenatal_point == 40.0 and growth_b.prenatal_point == 40.0,
)
check("转写不清零母亲侧", pregnancy.of(102).prenatal_point == 40.0)
check(
    "双胎各得 400 个习得珠",
    ca.juel(baby_a).get(J, 0) == 400 and ca.juel(baby_b).get(J, 0) == 400,
    (ca.juel(baby_a).get(J, 0), ca.juel(baby_b).get(J, 0)),
)
check(
    "经验一项都没动（18 门科目的升级经验，含 7 种性交类，全是 0）",
    dict(ca.experience(baby_a)) == exp_before_a
    and all(ca.experience(baby_a).get(e, 0) == 0 for e in subject_exp_set),
)
juel_name = baby_growth_handle.get_learn_juel_name()
check(
    "说明文本含次数、珠数与珠名",
    "80" in text_a
    and "400" in text_a
    and bool(juel_name)
    and juel_name in text_a,
    text_a,
)
check(
    "读口：孩子出生时折得的珠与胎教次数",
    baby_growth_handle.get_child_prenatal_juel(203) == 400
    and baby_growth_handle.get_child_prenatal_count(203) == 80
    and baby_growth_handle.get_child_prenatal_juel(102) == 0
    and baby_growth_handle.get_child_prenatal_count(999) == 0,
)
baby_growth_handle.clear_prenatal_point(102)
check("清零", baby_growth_handle.get_prenatal_point(102) == 0.0)
check(
    "无胎教不出文本、不建养成数据",
    baby_growth_handle.settle_prenatal_to_child(102, 105) == ""
    and growth.of(105) is None,
)
pregnancy.update(102, prenatal_point=1.0)
juel_before = ca.juel(baby_b).get(J, 0)
text = baby_growth_handle.settle_prenatal_to_child(102, 204)
assert growth.of(204) is not None
check(
    "1 点：折 10 个珠，也有一句文本",
    growth_b.prenatal_point == 1.0
    and ca.juel(baby_b).get(J, 0) - juel_before == 10
    and "10" in text,
    text,
)
_orig_juel_rate = E.PRENATAL_JUEL_PER_POINT
E.PRENATAL_JUEL_PER_POINT = 0
juel_before = ca.juel(baby_b).get(J, 0)
text = baby_growth_handle.settle_prenatal_to_child(102, 204)
E.PRENATAL_JUEL_PER_POINT = _orig_juel_rate
check(
    "比例调到 0 时折不出珠：不加珠、给「还不足以留下什么」那句",
    ca.juel(baby_b).get(J, 0) == juel_before and "还不足以留下什么" in text,
    text,
)
pregnancy.update(102, prenatal_point=0.0)

section("胎教结算 555")
change = game_type.CharacterStatusChange()
aim(pl.cid, 102)
constant.settle_behavior_effect_data[
    constant_effect.BehaviorEffect.PRENATAL_ADD_ADJUST
](0, 30, change, game_time.now())
check("对孕肚说话一次 +0.5", pregnancy.of(102).prenatal_point == 0.5)
constant.settle_behavior_effect_data[
    constant_effect.BehaviorEffect.PRENATAL_ADD_ADJUST
](0, 0, change, game_time.now())
check("add_time=0 不累积", pregnancy.of(102).prenatal_point == 0.5)
aim(pl.cid, 0)
constant.settle_behavior_effect_data[
    constant_effect.BehaviorEffect.PRENATAL_ADD_ADJUST
](0, 30, change, game_time.now())
check("没有交互对象不累积", pregnancy.of(102).prenatal_point == 0.5)
check(
    "三条胎教指令的效果串都挂了 555",
    all(
        555 in game_config.config_behavior_effect_data[b]
        for b in ("prenatal_talk", "prenatal_music", "prenatal_touch")
    ),
)

section("六个照料行为的效果串")
chain = {
    b: [e for e in game_config.config_behavior_effect_data[b]]
    for b in (
        "hold_child",
        "sing_children_song",
        "nuirse_child",
        "change_diapers",
        "teach_talk",
        "give_toy",
    )
}
common = chain["hold_child"][:6]
check(
    "前 6 项六个行为相同",
    all(one[:6] == common for one in chain.values()),
    chain,
)
check(
    "六条链的追加项互不相同",
    len({tuple(one[6:]) for one in chain.values()}) == 6,
)
check(
    "抱小孩：照料 +0.3、坚强 +0.5",
    "CVE_A2_Growth|20_G_0.3" in chain["hold_child"]
    and "CVE_A2_Growth|11_G_0.5" in chain["hold_child"],
)
check(
    "换尿布：羞耻方向（倾向 3 减）",
    "CVE_A2_Growth|13_L_0.5" in chain["change_diapers"],
)
check("喂奶：556", 556 in chain["nuirse_child"])
check(
    "哼唱：音乐经验 + 热情",
    "CVE_A2_E|85_G_8" in chain["sing_children_song"]
    and "CVE_A2_Growth|12_G_0.5" in chain["sing_children_song"],
)

section("CVE 实跑")
aim(pl.cid, 203)
change = game_type.CharacterStatusChange()
settle_behavior.handle_comprehensive_value_effect(
    0, ["A2", "Growth|11", "G", "0.5"], change
)
check(
    "倾向 1 +0.5（坚强方向）",
    growth_a.personality_point.get(1, 0.0) == 0.5,
)
settle_behavior.handle_comprehensive_value_effect(
    0, ["A2", "Growth|13", "L", "0.5"], change
)
check(
    "倾向 3 -0.5（羞耻方向）",
    growth_a.personality_point.get(3, 0.0) == -0.5,
)
settle_behavior.handle_comprehensive_value_effect(
    0, ["A2", "Growth|20", "G", "0.3"], change
)
check("照料值 +0.3", abs(growth_a.care_point - 0.3) < 1e-9)
exp_before = ca.experience(baby_a).get(85, 0)
settle_behavior.handle_comprehensive_value_effect(
    0, ["A2", "E|85", "G", "8"], change
)
check("音乐经验 +8", ca.experience(baby_a).get(85, 0) - exp_before == 8)
settle_behavior.handle_comprehensive_value_effect(
    0, ["A2", "Growth|0", "G", "9"], change
)
check("出勤数不可被 CVE 改写", growth_a.attend_class_count == 0)

section("喂奶 556")
hp_max = kernel_data.needs_of(baby_a.cid)["hit_max"]
favor_before = relations.favorability(baby_a.cid).get(0, 0)
nurse_child = constant.settle_behavior_effect_data[
    constant_effect.BehaviorEffect.NUIRSE_CHILD_ADD_ADJUST
]
kernel_data.written(nurse_child, 0, 30, change, game_time.now())
check(
    "玩家喂奶：体力上限 +2、好感增加",
    kernel_data.needs_of(baby_a.cid)["hit_max"]
    == hp_max + E.NUIRSE_CHILD_HP_MAX_ADD
    and relations.favorability(baby_a.cid).get(0, 0) > favor_before,
)
aim(nurse.cid, 203)
favor_before = relations.favorability(baby_a.cid).get(0, 0)
hp_max = kernel_data.needs_of(baby_a.cid)["hit_max"]
kernel_data.written(nurse_child, 105, 30, change, game_time.now())
check(
    "保育员喂奶：只加体质不加好感",
    kernel_data.needs_of(baby_a.cid)["hit_max"]
    == hp_max + E.NUIRSE_CHILD_HP_MAX_ADD
    and relations.favorability(baby_a.cid).get(0, 0) == favor_before,
)
aim(pl.cid, 102)
hp_max = kernel_data.needs_of(mother.cid)["hit_max"]
kernel_data.written(nurse_child, 0, 30, change, game_time.now())
check("非婴儿不生效", kernel_data.needs_of(mother.cid)["hit_max"] == hp_max)
aim(pl.cid, 203)
hp_max = kernel_data.needs_of(baby_a.cid)["hit_max"]
kernel_data.written(nurse_child, 0, 0, change, game_time.now())
check(
    "add_time=0 不生效", kernel_data.needs_of(baby_a.cid)["hit_max"] == hp_max
)

# ---------------------------------------------------------------------------
# Plan 32（第十三轮复查）
# ---------------------------------------------------------------------------
section(
    "Plan 32 L19 / L16：婴儿长成幼女（真实的 pregnancy_handle._settle_baby_grow_up）"
)
# 上线时刷娱乐走成年随机池，要读场所开放表。夹具里这张表默认是空的
open_all_classroom()
clear_schedules()
with kernel_data.writing():
    official_event_handle.push_official_event("婴儿5", 203)
    official_event_handle.push_official_event("通用27", 203)
_orig_must_show = talk.must_show_talk_check
# 母亲一侧必显二段的口上显示与本条无关，打桩成空函数（跑完即还原）
talk.must_show_talk_check = lambda character_id: None
kernel_data.written(pregnancy_handle._settle_baby_grow_up, 102, 203)
talk.must_show_talk_check = _orig_must_show
check(
    "L19 前提：长成幼女（素质 101 → 102）",
    ca.talent(baby_a)[102] == 1 and ca.talent(baby_a)[101] == 0,
)
_left_203 = [one["uid"] for one in official.queue() if one["chara_id"] == 203]
check(
    "L16 婴儿期入队、还没处理的婴儿 5 清掉，通用 27（通用桶）照留",
    _left_203 == ["通用27"],
    _left_203,
)

section(
    "Plan 32 L5 / M2：真实的跨天结算只清过期的翘课 flag；今天过生日的女儿队首是生日事件"
)
_new_day = datetime.datetime(
    2026, 9, 8, 0, 5
)  # 周二：避开周日的外交结算与周一的助理轮换
set_time(_new_day)
skip_new = make_character(
    206, "新一天翘了课的萝莉", 152, daughter=True, stage=103, mother_id=102
)
skip_old = make_character(
    207, "昨天翘了课的萝莉", 152, daughter=True, stage=103, mother_id=102
)
birthday_girl = make_character(
    208, "今天过生日的萝莉", 152, daughter=True, stage=103, mother_id=102
)
pregnancy.update(206, born_time=datetime.datetime(2025, 9, 20, 9, 0))
pregnancy.update(207, born_time=datetime.datetime(2025, 9, 20, 9, 0))
pregnancy.update(208, born_time=datetime.datetime(2025, 9, 8, 6, 0))
with growth.editing(206) as _g_new:
    _g_new.skip_class_flag, _g_new.skip_class_day = True, _new_day.toordinal()
with growth.editing(207) as _g_old:
    _g_old.skip_class_flag, _g_old.skip_class_day = (
        True,
        _new_day.toordinal() - 1,
    )
clear_schedules()
_orig_base_newday = basement.update_base_resouce_newday


def _noop_base_newday(handle: contract.WriteHandle) -> None:
    del handle
    return None


# 基建日结在夹具里读不到 2 号体检设置，会报 KeyError（README 夹具陷阱）。它排在角色刷新段之后，这里换成空函数
basement.update_base_resouce_newday = _noop_base_newday
_new_day_error = ""
try:
    kernel_data.written(past_day_settle.update_new_day)
except Exception as now_error:
    import traceback  # noqa: E402

    traceback.print_exc()
    _new_day_error = repr(now_error)
finally:
    basement.update_base_resouce_newday = _orig_base_newday
check("跨天结算在夹具里跑通", not _new_day_error, _new_day_error)
_g_new_after = growth.of(206)
_g_old_after = growth.of(207)
check(
    "L5 新一天挂上的翘课 flag 跨天后仍在，今天仍算已翘课（此前被无条件清掉，当天余下节次重新掷翘课）",
    _g_new_after is not None
    and _g_new_after.skip_class_flag
    and class_ai.judge_skip_class_today(206, _new_day),
)
check(
    "L5 对照：前一天的残留照清",
    _g_old_after is not None
    and not _g_old_after.skip_class_flag
    and not class_ai.judge_skip_class_today(207, _new_day),
)
_queue = official.queue()
check(
    "M2 今天过生日的萝莉：跨天结算后队首是她的生日事件，且只有一条（在日常派发之前推入，日常派发不会再抽到它）",
    bool(_queue)
    and _queue[0]["uid"] == E.BIRTHDAY_EVENT_UID
    and _queue[0]["chara_id"] == 208
    and sum(1 for one in _queue if one["uid"] == E.BIRTHDAY_EVENT_UID) == 1,
    [(one["uid"], one["chara_id"]) for one in _queue],
)

finish()
