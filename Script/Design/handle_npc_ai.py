"""NPC行为AI：行动前的检查、查找并选择目标活动、自动工作或娱乐、打断当前行动的判断"""

import datetime
import random
from types import FunctionType
from typing import Any, cast
from plugins import npc_decision_registry
from Script.Core import (
    game_path_config,
    game_type,
    constant,
    value_handle,
    get_text,
)
from Script.Design import attr_calculation, character_move, game_time
from Script.Design import handle_premise, map_handle, npc_ai_target_filter
from Script.Config import game_config
from Script.Kernel import contract, core
from Script.Modules.domains import _store, abilities, action_info, activity
from Script.Modules.domains import chara_life
from Script.Modules.domains import entertainment, facility, flags, hypnosis
from Script.Modules.domains import needs, npc_constraints, roster, identity
from Script.Modules.domains import room_interaction, scene_state

game_path = game_path_config.game_path
_: FunctionType = get_text._
""" 翻译api """

_handle_npc_ai_in_h = None
""" handle_npc_ai_in_h 模块的延迟导入缓存（规避循环导入，同时消除每角色每轮重复导入的开销） """


def run_npc_pre_behavior_checks(
    character_id: int, pl_start_time: datetime.datetime
) -> None:
    """
    依次执行NPC的行动前检查序列：无法自由移动、助理、跟随、H状态与无意识\n
    疲劳与它引出的收场是事件（gameplay_resolution.events），不在这里\n
    Keyword arguments:\n
    character_id -- 角色id\n
    pl_start_time -- 玩家行动开始时间\n
    """
    # 延迟导入并缓存，避免循环导入且不在热路径反复执行导入机制
    global _handle_npc_ai_in_h
    if _handle_npc_ai_in_h is None:
        from Script.Design import handle_npc_ai_in_h as _in_h_module

        _handle_npc_ai_in_h = _in_h_module
    handle_npc_ai_in_h = _handle_npc_ai_in_h

    judge_character_cant_move(character_id)  # 无法自由移动的角色
    judge_assistant_character(character_id)  # 助理
    judge_character_follow(character_id)  # 跟随模式
    handle_npc_ai_in_h.judge_character_h_obscenity_unconscious(
        character_id, pl_start_time
    )  # H状态、猥亵与无意识


def before_pick(character_id: int) -> None:
    """
    干员选行动之前的行动前检查（run_npc_pre_behavior_checks），以此刻为玩家行动的开始
    Keyword arguments:
    character_id -- 角色id
    """
    run_npc_pre_behavior_checks(character_id, game_time.now())


def early_end(character_id: int) -> bool:
    """
    判断行动是否提前结束：先判学生岗赶去上课（judge_student_leave_truncate），
    再判休息、睡觉与工作 / 娱乐中到了淋浴时间（judge_interrupt_character_behavior）。
    只返回判定结果而不直接排入打断，由调用方统一发出 Interrupt 效果
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    bool -- 应提前结束当前行为时为真
    """
    return judge_student_leave_truncate(character_id) or bool(
        judge_interrupt_character_behavior(character_id)
    )


def next_early_end_after(
    game: _store.StateView, start: int, end: int
) -> int | None:
    """
    计算在 (start, end) 之间最早的已知 NPC 提前结束时刻（学生上课退场时刻与助理早安问候起床时刻），
    供 clamp_time_elapse 精准夹紧，避免长步长跳过学生上课或早安问候节点。
    Keyword arguments:
    game -- 当前 GameState 或实时 World（时钟为 start）
    start -- 流逝前的时钟分钟数
    end -- 待夹紧的终点分钟数
    Return arguments:
    int | None -- 最早命中 (start, end) 的提前结束分钟数，无则返回 None
    """
    if end <= start + 1:
        return None
    from Script.System.Education_System import class_ai

    earliest: int | None = None
    if isinstance(game, core.WorldReader):
        world_view = cast(Any, game)
        items = (
            (key, world_view.action(key)) for key in world_view.character_keys()
        )
    else:
        items = ((key, ch.action) for key, ch in game.characters.items())
    for key, act in items:
        character_id = int(key)
        if not character_id:
            continue
        if (
            act.status is not core.ActionStatus.IN_PROGRESS
            or act.end_time <= start
        ):
            continue
        candidate_dt: datetime.datetime | None = None
        if chara_life.work_type(character_id) == class_ai.STUDENT_WORK_TYPE:
            candidate_dt = class_ai.get_student_leave_time(character_id)
        elif flags.get(character_id, "sleep", game):
            candidate_dt = get_salutation_wake_time(character_id)
        if candidate_dt is None:
            continue
        minute = game_time.minutes(candidate_dt)
        if start < minute < end and (earliest is None or minute < earliest):
            earliest = minute
    return earliest


def commit_group_sex_tired_exit(character_id: int) -> None:
    """
    力竭的干员退出群交（事件 GroupExit）\n
    退出行为排进它的计划队列，开始时结算退出效果链（1503欲望清零/528补HPMP上限/403重置H状态/635穿回衣服）。\n
    再按玩家所在场景里除它以外仍在H、且还没排上退出的群交成员数收尾：仅剩1人时玩家转为与她的普通H，\n
    无人时结束群交，2人及以上则保持群交模式不变；玩家的收尾行动也排进队列。\n
    排给别人的打断由计划队列交回内核。\n
    Keyword arguments:\n
    character_id -- 力竭退出的NPC角色id\n
    """
    from Script.Modules.domains import player_pending
    from Script.System.Instruct_System import handle_instruct

    # 目标指向自己并排上退出行为
    activity.set_target(character_id, character_id)
    handle_instruct.plan_instruct_common_settle(
        constant.Behavior.GROUP_SEX_NPC_HP_0_END, character_id, character_id
    )
    remaining_ids = [
        chara_id
        for chara_id in scene_state.room_occupants(0)
        if chara_id
        and chara_id != character_id
        and flags.get(chara_id, "is_h")
        and not npc_constraints.is_exiting_group_sex(chara_id)
    ]
    # 仅剩1人转为普通H
    if len(remaining_ids) == 1:
        player_pending.request_group_sex_to_h(remaining_ids[0])
    # 已无仍在H的成员，结束群交
    elif len(remaining_ids) == 0:
        handle_instruct.plan_group_sex_end()


def judge_assistant_character(character_id: int) -> int:
    """
    处理助理角色的行为\n
    Keyword arguments:
    character_id -- 角色id\n
    Return arguments:
    bool -- 本次update时间切片内活动是否已完成
    """
    # 如果自己不是助理，则返回
    if handle_premise.handle_not_assistant(character_id):
        return 0

    start_time_hour = activity.start_datetime(character_id).hour
    now_time_hour = game_time.now().hour
    # 如果超过了12点，则将早安问候设为已问候
    if start_time_hour >= 12 and now_time_hour >= 12:
        flags.set(character_id, morning_salutation=2)
    # 如果早于18点且不是睡觉时间，则清零晚安问候
    if (
        start_time_hour < 18
        and not handle_premise.handle_game_time_is_sleep_time(character_id)
    ):
        flags.set(character_id, night_salutation=0)
    return 1


def judge_character_follow(character_id: int) -> int:
    """
    处理跟随模式
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    bool -- 本次update时间切片内活动是否已完成
    """
    from Script.Settle import default

    # 智能跟随
    if flags.get(character_id, "is_follow") == 1:
        # 取消所有工作和娱乐状态
        default.handle_cancel_all_work_and_entertainment_flag(
            character_id,
            1,
            game_type.CharacterStatusChange(),
            datetime.datetime(1, 1, 1),
        )
        return 1

    # 维持强制跟随的状态：由 npc_action_choice.choose 在 PickNextAction 直接按 is_follow == 2 选出
    if flags.get(character_id, "is_follow") == 2:
        return 1
    return 0


def judge_character_cant_move(character_id: int) -> int:
    """
    无法自由移动的角色\n
    Keyword arguments:
    character_id -- 角色id\n
    Return arguments:
    bool -- 本次update时间切片内活动是否已完成
    """
    talent = abilities.talent(character_id)

    cant_move_flag = False

    # 被囚禁
    if flags.get(character_id, "imprisonment"):
        cant_move_flag = True
        # 如果不在自己的监狱，且玩家不在关押区，不在H中，则瞬移回自己的监狱
        if (
            not handle_premise.handle_in_detention_area(0)
            and handle_premise.handle_not_in_dormitory(character_id)
            and not flags.get(character_id, "is_h")
        ):
            dormitory_list = map_handle.get_map_system_path_for_str(
                chara_life.dormitory(character_id)
            )
            map_handle.character_move_scene(
                activity.position(character_id), dormitory_list, character_id
            )

    # 临盆和产后
    if talent[22] == 1 or talent[23] == 1:
        cant_move_flag = True
        needs.set(character_id, desire=0)  # 欲望锁0
        # 临盆与产后角色不在此改写行为或状态，只锁定欲望并在需要时移至住院部

        # 检测当前位置是否在医疗部的住院部，如果不在的话则移动至住院部
        now_position = activity.position(character_id)
        now_scene_str = map_handle.get_map_system_path_str_for_list(
            now_position
        )
        now_scene_data = constant.scene_data[now_scene_str]
        if "Inpatient_Department" not in now_scene_data.scene_tag:
            to_Inpatient_Department = map_handle.get_map_system_path_for_str(
                random.choice(constant.place_data["Inpatient_Department"])
            )
            map_handle.character_move_scene(
                activity.position(character_id),
                to_Inpatient_Department,
                character_id,
            )
    return cant_move_flag


def _plugin_rules_for_tier(
    tier: int | None, searched_tiers: set[int]
) -> tuple[npc_decision_registry.CandidateRuleEntry, ...]:
    if tier is not None:
        return npc_decision_registry.rules_for_tier(tier)
    active = npc_decision_registry.active_rules()
    return tuple(rule for rule in active if rule.tier not in searched_tiers)


def _eval_tier_with_plugins(
    character_id: int,
    view: contract.ReadView,
    candidates: list[str],
    plugin_rules: tuple[npc_decision_registry.CandidateRuleEntry, ...],
    null_target_set: set[str],
    premise_data: dict[str, float],
    target_weight_data: dict[str, float],
    *,
    get_first_only: bool = False,
) -> npc_decision_registry.DecisionId | None:
    who_key = str(character_id)

    def _eval_premise(premise: str) -> float:
        cached = premise_data.get(premise)
        if cached is not None:
            return cached
        val = max(handle_premise.handle_premise(premise, character_id), 0)
        premise_data[premise] = val
        return val

    before = tuple(rule for rule in plugin_rules if rule.order < 0)
    after = tuple(rule for rule in plugin_rules if rule.order >= 0)
    buckets: dict[float, list[tuple[str, npc_decision_registry.DecisionId]]] = (
        {}
    )

    def _scan(
        rules: tuple[npc_decision_registry.CandidateRuleEntry, ...],
    ) -> npc_decision_registry.DecisionId | None:
        for rule in rules:
            weight = npc_decision_registry.evaluate_rule(
                rule, view, who_key, premise_eval=_eval_premise
            )
            if weight <= 0.0:
                continue
            if get_first_only or weight >= 100.0:
                return rule.decision_id
            buckets.setdefault(weight, []).append(
                (f"plugin:{rule.rule_id}", rule.decision_id)
            )
        return None

    if (hit := _scan(before)) is not None:
        return hit
    if candidates:
        target_data, immediate, _ = _collect_target_weights(
            character_id,
            candidates,
            null_target_set,
            premise_data,
            target_weight_data,
            get_first_only=get_first_only,
        )
        if immediate is not None:
            return game_config.config_target[immediate].state_machine_id
        for weight, targets in target_data.items():
            bucket = buckets.setdefault(weight, [])
            for tid in sorted(targets):
                bucket.append(
                    (
                        f"target:{tid}",
                        game_config.config_target[tid].state_machine_id,
                    )
                )
    if (hit := _scan(after)) is not None:
        return hit
    if not buckets:
        return None
    picked_weight = value_handle.get_rand_value_for_value_region(
        list(buckets.keys())
    )
    ordered = sorted(buckets[picked_weight], key=lambda item: item[0])
    return random.choice(ordered)[1]


def _choose_decision(
    character_id: int, view: contract.ReadView | None
) -> npc_decision_registry.DecisionId | None:
    if hypnosis.of(character_id)[
        "blockhead"
    ] and handle_premise.handle_normal_6(character_id):
        return None
    if flags.get(character_id, "is_h"):
        if handle_premise.handle_group_sex_mode_on(
            character_id
        ) and handle_premise.handle_masturebate_flag_3(character_id):
            pass
        else:
            return None

    premise_data: dict[str, float] = {}
    target_weight_data: dict[str, float] = {}
    null_target_set: set[str] = set()
    searched_tiers: set[int] = set()
    snapshot = npc_ai_target_filter.TargetSnapshot(character_id, premise_data)
    attr_cache: dict[str, Any] = {}
    pred_cache: dict[str, bool] = {}

    def _try_tier(
        tier: int | None, *, get_first_only: bool = False
    ) -> npc_decision_registry.DecisionId | None:
        nonlocal premise_data
        candidates = npc_ai_target_filter.match_target_tier(
            tier,
            snapshot,
            attr_cache,
            pred_cache,
            searched_tiers,
            null_target_set,
        )
        plugin_rules = (
            _plugin_rules_for_tier(tier, searched_tiers)
            if view is not None
            else ()
        )
        if tier is not None:
            searched_tiers.add(tier)
        if view is None or not plugin_rules:
            if not candidates:
                return None
            picked, __, hit, premise_data = search_target(
                character_id,
                candidates,
                null_target_set,
                premise_data,
                target_weight_data,
                get_first_only=get_first_only,
            )
            snapshot.premise_data = premise_data
            if not hit:
                return None
            return game_config.config_target[picked].state_machine_id
        picked_decision = _eval_tier_with_plugins(
            character_id,
            view,
            candidates,
            plugin_rules,
            null_target_set,
            premise_data,
            target_weight_data,
            get_first_only=get_first_only,
        )
        snapshot.premise_data = premise_data
        return picked_decision

    def _try_auto(move_flag: bool, work_flag: bool) -> int | None:
        nonlocal premise_data
        sm, premise_data = npc_auto_work_or_entertainment(
            character_id,
            premise_data,
            move_flag=move_flag,
            work_flag=work_flag,
        )
        snapshot.premise_data = premise_data
        return sm if sm else None

    decision = _try_tier(0)
    if decision is None and not handle_premise.handle_normal_1(character_id):
        decision = _try_tier(12, get_first_only=True)
    if decision is None and handle_premise.handle_unnormal_27(character_id):
        decision = _try_tier(13, get_first_only=True)
    if decision is None:
        decision = _try_tier(11, get_first_only=True)
    if decision is None and handle_premise.handle_is_assistant(character_id):
        if handle_premise.handle_assistant_salutation_of_ai_disable(
            character_id
        ):
            decision = _try_tier(42)
        if decision is None:
            decision = _try_tier(43)
        if decision is None:
            decision = _try_tier(41)
    if decision is None and handle_premise.handle_have_work(character_id):
        work_type_data = game_config.config_work_type[
            chara_life.work_type(character_id)
        ]
        if work_type_data.auto_ai and (
            handle_premise.common_place_judge_by_SceneName(
                character_id, work_type_data.place
            )
            or handle_premise.common_place_judge_by_SceneTag(
                character_id, work_type_data.place_tag
            )
        ):
            decision = _try_auto(False, True)
        else:
            decision = _try_tier(22)
        if decision is None:
            if work_type_data.auto_ai:
                decision = _try_auto(True, True)
            else:
                decision = _try_tier(21)
    if decision is None:
        ent_time_weight = handle_premise.handle_all_entertainment_time(
            character_id
        )
        premise_data["all_entertainment_time"] = max(ent_time_weight, 0)
        pred_cache["all_entertainment_time"] = bool(ent_time_weight > 0)
        if ent_time_weight:
            enter_time = game_time.judge_entertainment_time(character_id) - 1
            entertainment_type_data = game_config.config_entertainment[
                chara_life.entertainment_type(character_id)[enter_time]
            ]
            if entertainment_type_data.auto_ai and (
                handle_premise.common_place_judge_by_SceneName(
                    character_id, entertainment_type_data.place
                )
                or handle_premise.common_place_judge_by_SceneTag(
                    character_id, entertainment_type_data.place_tag
                )
            ):
                decision = _try_auto(False, False)
            else:
                decision = _try_tier(32)
            if decision is None:
                decision = _try_tier(33)
            if decision is None:
                if entertainment_type_data.auto_ai:
                    decision = _try_auto(True, False)
                else:
                    decision = _try_tier(31)

    if decision is None:
        decision = _try_tier(None)
    return decision


def choose_decision(
    character_id: int, view: contract.ReadView
) -> npc_decision_registry.DecisionId | None:
    """
    查询角色可用目标活动与已激活插件候选规则，选出状态机或插件决策标识
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    int | str | None -- 决策标识；角色在H中、是木头人或没有可做的行动时为 None
    """
    return _choose_decision(character_id, view)


def choose_state_machine(character_id: int) -> int | None:
    """
    查询角色可用目标活动，选出状态机
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    int | None -- 状态机id；角色在H中、是木头人或没有可做的行动时为 None
    """
    picked = _choose_decision(character_id, None)
    return picked if type(picked) is int else None


def _collect_target_weights(
    character_id: int,
    target_list: list,
    null_target: set,
    premise_data: dict[str, float],
    target_weight_data: dict[str, float],
    get_first_only: bool = False,
) -> tuple[dict[float, set[str]], str | None, float]:
    target_data: dict[float, set[str]] = {}
    for target in target_list:
        if target in null_target:
            continue
        if target in target_weight_data:
            target_data.setdefault(target_weight_data[target], set())
            target_data[target_weight_data[target]].add(target)
            continue
        if target not in game_config.config_target_premise_data:
            target_weight_data[target] = 1
            target_data.setdefault(1, set())
            target_data[1].add(target)
            continue
        target_premise_list = game_config.sorted_target_premises(target)
        now_weight: float = 0
        now_target_pass_judge = 0
        premise_judge: float = 1
        for premise in target_premise_list:
            premise_judge = 0
            if premise in premise_data:
                premise_judge = premise_data[premise]
            else:
                premise_judge = handle_premise.handle_premise(
                    premise, character_id
                )
                premise_judge = max(premise_judge, 0)
                premise_data[premise] = premise_judge
            if premise_judge:
                now_weight += premise_judge
            else:
                now_target_pass_judge = 1
                break
        if now_target_pass_judge:
            null_target.add(target)
            target_weight_data[target] = 0
            continue
        if premise_judge:
            target_data.setdefault(now_weight, set())
            target_data[now_weight].add(target)
            target_weight_data[target] = now_weight
            if get_first_only or now_weight >= 100:
                return target_data, target, now_weight
    return target_data, None, 0.0


def search_target(
    character_id: int,
    target_list: list,
    null_target: set,
    premise_data: dict[str, float],
    target_weight_data: dict[str, float],
    get_first_only: bool = False,
) -> tuple[str, float, int, dict[str, float]]:
    """
    查找可用目标\n
    Keyword arguments:\n
    character_id -- 角色id\n
    target_list -- 检索的目标列表\n
    null_target -- 被排除的目标\n
    premise_data -- 已算出的前提权重\n
    target_weight_data -- 已算出权重的目标列表\n
    get_first_only -- 是否只获取第一个符合条件的目标，默认False\n
    Return arguments:\n
    int -- 目标id\n
    float -- 目标权重\n
    bool -- 前提是否能够被满足\n
    Dict[str, float] -- 新的前提数据\n
    """
    target_data, immediate, immediate_weight = _collect_target_weights(
        character_id,
        target_list,
        null_target,
        premise_data,
        target_weight_data,
        get_first_only=get_first_only,
    )
    if immediate is not None:
        return immediate, immediate_weight, 1, premise_data
    if target_data:
        value_weight = value_handle.get_rand_value_for_value_region(
            list(target_data.keys())
        )
        final_target = random.choice(sorted(target_data[value_weight]))
        return final_target, value_weight, 1, premise_data
    return "", 0, 0, premise_data


def npc_auto_work_or_entertainment(
    character_id: int,
    premise_data: dict[str, float],
    move_flag: bool,
    work_flag: bool,
) -> tuple[int, dict[str, float]]:
    """
    NPC自动工作或娱乐\n
    Keyword arguments:\n
    character_id -- 角色id\n
    premise_data -- 前提数据\n
    move_flag -- 是否移动\n
    work_flag -- 是否工作\n
    Return arguments:\n
    int -- 状态机id\n
    Dict[str, float] -- 新的前提数据\n
    """

    # 工作
    if work_flag:
        # 当前工作数据
        work_type_id = chara_life.work_type(character_id)
        work_type_data = game_config.config_work_type[work_type_id]
        tem_premise_data = {"work_time"}
        # 进行工作
        if move_flag:
            tem_premise_data.add("normal_all")
            target_data = work_type_data.auto_ai_move
        else:
            tem_premise_data.add("normal_all_except_special_hypnosis")
            target_data = work_type_data.auto_ai_work
    # 娱乐
    else:
        enter_time = game_time.judge_entertainment_time(character_id) - 1
        entertainment_type_id = chara_life.entertainment_type(character_id)[
            enter_time
        ]
        entermainment_type_data = game_config.config_entertainment[
            entertainment_type_id
        ]
        tem_premise_data = {"all_entertainment_time"}
        # 进行娱乐
        if move_flag:
            tem_premise_data.add("normal_all")
            target_data = entermainment_type_data.auto_ai_move
        else:
            tem_premise_data.add("normal_all_except_special_hypnosis")
            target_data = entermainment_type_data.auto_ai_entertainment
    # 进行判断
    if "|" in target_data:
        state_machine_id = int(target_data.split("|")[0])
        extra_premise = target_data.split("|")[1]
        tem_premise_data.add(extra_premise)
    else:
        state_machine_id = int(target_data)
    judge = True
    # 开始遍历前提。按前提id排序后判断，使判断前提时抽的随机数不随集合的遍历顺序变化。
    for premise in sorted(tem_premise_data):
        premise_judge: float = 0
        if premise in premise_data:
            premise_judge = premise_data[premise]
        else:
            premise_judge = handle_premise.handle_premise(premise, character_id)
            premise_judge = max(premise_judge, 0)
            premise_data[premise] = premise_judge
        if not premise_judge:
            judge = False
            break
    # 如果前提都满足，则返回状态机id
    if judge:
        return state_machine_id, premise_data
    return 0, premise_data


def judge_student_leave_truncate(character_id: int) -> bool:
    """
    学生岗赶去上课：到了应离开的时刻（class_ai.get_student_leave_time）就结束当前的工作 / 娱乐行为
    Keyword arguments:
    character_id -- 角色id
    Return arguments:
    bool -- 是否结束了当前行为
    功能: 待赴实操课提前退场（口径 62），没课的节次到了下一节开课前收手，人已在上课地点或今天已翘课的到开课那一刻收手。
          由 time_hooks 在时间流逝（time_elapse）时判定
    """
    # 这一分钟刚开始的行为不判，否则"结束→AI重选同一行为→再结束"会使NPC行为循环永不收敛
    if (
        game_time.judge_date_big_or_small(
            game_time.now(), activity.start_datetime(character_id)
        )
        != 1
    ):
        return False
    from Script.System.Education_System import class_ai

    leave_time = class_ai.get_student_leave_time(character_id)
    if leave_time is None or game_time.now() < leave_time:
        return False
    return True


def get_salutation_wake_time(character_id: int) -> datetime.datetime | None:
    """
    早安问候的助理睡觉时该醒的时刻：玩家计划起床的时刻\n
    Keyword arguments:
    character_id -- 角色id\n
    Return arguments:
    datetime | None -- 睡觉中、早安问候服务开启、今日未问候、没吃安眠药，
        行动结束时间晚于游戏时间且晚于玩家起床时刻、行动还是 480 分钟（未截过）时为玩家起床的时刻，否则为 None
    """
    if not (
        handle_premise.handle_action_sleep(character_id)
        and handle_premise.handle_self_not_sleep_pills(character_id)
        and handle_premise.handle_assistant_morning_salutation_on(character_id)
        and handle_premise.handle_morning_salutation_flag_0(character_id)
        and handle_premise.handle_chara_behavior_end_time_lateer_than_game_time(
            character_id
        )
        and activity.duration(character_id) == 480
    ):
        return None
    end_time = game_time.get_sub_date(
        minute=activity.duration(character_id),
        old_date=activity.start_datetime(character_id),
    )
    wake_hour, wake_minute = action_info.get(0, "plan_to_wake_time")[:2]
    wake_up_time = end_time.replace(hour=wake_hour, minute=wake_minute)
    if not game_time.judge_date_big_or_small(end_time, wake_up_time):
        return None
    return wake_up_time


def judge_interrupt_character_behavior(character_id: int) -> int:
    """
    判断是否需要打断角色的当前行动\n
    Keyword arguments:
    character_id -- 角色id\n
    Return arguments:
    int -- 是否打断，1为打断
    功能: 休息、睡觉与工作 / 娱乐中到了淋浴时间，以及早安问候的助理到了玩家起床的时刻，返回 1 交由调用方发出打断。
          学生岗赶去上课在 judge_student_leave_truncate
    """

    # 本轮内刚赋予的行为（开始时间不早于当前游戏时间）不做打断判定，
    # 否则"打断→AI重选同一行为→再打断"会使NPC行为循环永不收敛
    if (
        game_time.judge_date_big_or_small(
            game_time.now(), activity.start_datetime(character_id)
        )
        != 1
    ):
        return 0

    # 休息中的相关判断
    if handle_premise.handle_action_rest(character_id):
        # 疲劳归零，且HP、MP满值时，则立刻结束休息
        if (
            handle_premise.handle_tired_le_0(character_id)
            and handle_premise.handle_hp_max(character_id)
            and handle_premise.handle_mp_max(character_id)
        ):
            return 1

    # 睡觉中的相关判断，需要没有被安眠药
    elif handle_premise.handle_action_sleep(
        character_id
    ) and handle_premise.handle_self_not_sleep_pills(character_id):
        # ①睡觉中，早安问候服务开启中，今日未问候：到了玩家起床的时刻就醒
        wake_up_time = get_salutation_wake_time(character_id)
        if wake_up_time is not None:
            if game_time.now() >= wake_up_time:
                return 1

        # ②睡觉中，疲劳归零，且HP、MP满值时，当前非睡觉时间，未醉酒，角色行动结束时间晚于游戏时间，则立刻结束睡觉
        # 醉酒豁免与settle_sleep自然醒的豁免保持一致，否则烂醉爆睡的角色会被立刻叫醒后又立刻重新爆睡，形成死循环
        if (
            handle_premise.handle_tired_le_0(character_id)
            and handle_premise.handle_hp_max(character_id)
            and handle_premise.handle_mp_max(character_id)
            and not handle_premise.handle_game_time_is_sleep_time(character_id)
            and handle_premise.handle_drunk_level_0(character_id)
            and handle_premise.handle_chara_behavior_end_time_lateer_than_game_time(
                character_id
            )
        ):
            return 1

    # 工作或娱乐中的相关判断
    elif handle_premise.handle_action_work_or_entertainment(character_id):
        # 今日未洗澡，到了淋浴时间，距离行动结束时间还有至少30分钟，正常状态下，则立刻结束工作或娱乐
        if (
            handle_premise.handle_shower_flag_0(character_id)
            and handle_premise.handle_shower_time(character_id)
            and handle_premise.handle_still_30_minutes_before_end(character_id)
            and handle_premise.handle_normal_all(character_id)
        ):
            return 1

    return 0


def judge_same_position_npc_follow() -> None:
    """
    玩家移动时，同位置智能跟随的NPC跟着走：移动（或在门外等待）排进它的计划队列并打断它当前的行动；\n
    隐奸携带模式中被携带的角色直接随玩家换场景\n
    Keyword arguments:\n
    无
    """
    from Script.Modules.npc_action_choice import goals

    for character_id in roster.active():
        character_data: identity.Identity = identity.of(character_id)
        # 跳过不在同一位置的NPC
        if activity.position(character_id) != activity.position(0):
            continue
        # 智能跟随、异常状态267正常
        if flags.get(
            character_data.cid, "is_follow"
        ) == 1 and handle_premise.handle_normal_267(character_id):

            # 变成移动状态，目标为玩家位置
            _move_type, _path, move_path, move_time = (
                character_move.character_move(
                    character_id, activity.move_final_target(0)
                )
            )
            move_flag, wait_flag = (
                character_move.judge_character_move_to_private(
                    character_id, move_path
                )
            )
            if move_flag:
                goals.set_move(
                    character_id,
                    move_time,
                    move_path,
                    activity.move_final_target(0),
                )
                action_info.set(character_data.cid, "follow_wait_time", 0)
            elif wait_flag:
                goals.set_wait(character_id, 5)
                action_info.add(character_data.cid, "follow_wait_time", 5)
        elif flags.get(character_data.cid, "hidden_sex_mode") == 5:
            if len(activity.move_target(0)) and activity.position(
                character_id
            ) != activity.move_target(0):
                map_handle.character_move_scene(
                    activity.position(character_id),
                    activity.move_target(0),
                    character_id,
                )


def get_chara_entertainment(character_id: int) -> None:
    """
    刷新角色的娱乐活动\n
    Keyword arguments:\n
    character_id -- 角色id
    """
    week_day = game_time.now().weekday()
    if character_id:
        # 重置基础数据
        flags.set(character_id, swim=0)

        # 如果当天有派对的话，则全员当天娱乐为该娱乐
        if entertainment.party_day(week_day):
            for i in range(3):
                chara_life.entertainment_type.set_item(
                    character_id, i, entertainment.party_day(week_day)
                )

        # 否则随机当天的娱乐活动
        else:
            # 教育系统的常量从配置现算，必须在函数内延迟 import（与本文件里 class_ai 的延迟 import 同款）
            from Script.System.Education_System import education_constant
            from Script.System.Pregnancy_System import pregnancy_constant

            entertainment_list = [i for i in game_config.config_entertainment]
            entertainment_list.remove(0)
            # 照料卵娱乐不进入随机池，仅由每日替换钩子分配给持卵的卵生角色
            if (
                pregnancy_constant.TEND_EGGS_ENTERTAINMENT_ID
                in entertainment_list
            ):
                entertainment_list.remove(
                    pregnancy_constant.TEND_EGGS_ENTERTAINMENT_ID
                )
            # 上课（无课时自习）是孩子的日程专用活动，
            # 只由日程模板指派，随机抽给成年干员没有意义；编号统一取 education_constant.SCHEDULE_ONLY_ENTERTAINMENT_SET
            for (
                schedule_only_id
            ) in education_constant.SCHEDULE_ONLY_ENTERTAINMENT_SET:
                if schedule_only_id in entertainment_list:
                    entertainment_list.remove(schedule_only_id)
            # 循环获得上午、下午、晚上的三个娱乐活动
            for i in range(3):

                # 进入主循环
                while 1:
                    # 开始随机
                    choice_entertainment_id = random.choice(entertainment_list)
                    entertainment_data = game_config.config_entertainment[
                        choice_entertainment_id
                    ]
                    # if choice_entertainment_id in {92, 151}:
                    #     print(f"debug {character_data.name}: {choice_entertainment_id}")
                    # 首先检查娱乐地点的场所是否开放
                    if (
                        entertainment_data.place
                        in game_config.config_facility_open_name_set
                    ):
                        facility_open_cid = (
                            game_config.config_facility_open_name_to_cid[
                                entertainment_data.place
                            ]
                        )
                        # 如果该娱乐活动的场所未开放，则去掉该id后重新随机
                        if facility.is_open(facility_open_cid) == 0:
                            entertainment_list.remove(choice_entertainment_id)
                            continue
                    # 品酒只能在晚上进行
                    if choice_entertainment_id == 62 and i != 2:
                        continue
                    # 检查该娱乐活动是否需要特定的条件
                    if entertainment_data.need == "无":
                        break
                    else:
                        need_data_all = entertainment_data.need
                        # 整理需要的条件
                        if "&" not in need_data_all:
                            need_data_list = [need_data_all]
                        else:
                            need_data_list = need_data_all.split("&")
                        judge, __ = attr_calculation.judge_require(
                            need_data_list, character_id
                        )
                        # 如果满足条件则选择该娱乐活动，否则去掉该id后重新随机
                        if judge:
                            break
                        else:
                            entertainment_list.remove(choice_entertainment_id)
                            continue

                # 跳出循环后，将该娱乐活动赋值给角色
                chara_life.entertainment_type.set_item(
                    character_id, i, choice_entertainment_id
                )
                entertainment_list.remove(
                    choice_entertainment_id
                )  # 从列表中去掉该娱乐活动，防止重复


def has_free_character(character_id: int) -> bool:
    """判断同场景内是否存在除自己外可交互的空闲角色。"""
    return room_interaction.interactions(character_id).has_free(character_id)


def select_random_free_character(character_id: int) -> int:
    """选择在场的一位空闲的随机角色，无可选角色时返回 -1。"""
    return room_interaction.interactions(character_id).choose(character_id)
