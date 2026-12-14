"""
NPC AI 目标规则 GateFilter 迁移等价性与剪枝测试
===============================================
- 线性参考预言机等价性：对比原逐层线性扫描与 GateFilter 分层索引在多样角色状态下的命中目标集合、精确权重与最终状态机。
- 严格惰性分层与跨层缓存：验证高优先级分层命中后不查询低优先级分层，且同一次决策内共享 attr_cache 与 pred_cache。
- 剪枝工作量断言：验证普通清醒 NPC 调用 choose_state_machine 时的 handle_premise 调用次数较线性扫描大幅下降。
- 边界与缓存失效：验证尿意/饥饿/娱乐时段边界条件，以及原地修改 config_target 时的索引自动重建。
"""

import datetime
import random
from unittest import mock

from Script.Config import config_def, game_config
from Script.Core import constant, num
from Script.Kernel import core
from Script.Design import (
    game_time,
    handle_npc_ai,
    handle_premise,
    npc_ai_target_filter,
)
from Script.Modules.domains import (
    action_info,
    activity,
    chara_life,
    flags,
    h_state,
    hypnosis,
    modes,
    needs,
    relations,
)
from tests import hunger_level as hunger
from tests import kernel_data
from tests.chara_activity import aim, place, stand
from tests.fast.base import FastTestCase
from tests.world import DEFAULT_SCENE


def _linear_choose_state_machine(character_id: int) -> int | None:
    """原 choose_state_machine 逐层线性扫描参考实现，用于与 GateFilter 路径做等价性比对。"""
    all_targets = list(game_config.config_target.keys())
    premise_data: dict[str, float] = {}
    weight_data: dict[str, float] = {}
    null_set: set[str] = set()

    if hypnosis.of(character_id)[
        "blockhead"
    ] and handle_premise.handle_normal_6(character_id):
        return None
    if flags.get(character_id, "is_h") and not (
        handle_premise.handle_group_sex_mode_on(character_id)
        and handle_premise.handle_masturebate_flag_3(character_id)
    ):
        return None

    def _scan(tlist: list, first: bool = False) -> tuple[str, int]:
        nonlocal premise_data
        t, __, j, premise_data = handle_npc_ai.search_target(
            character_id, tlist, null_set, premise_data, weight_data, first
        )
        null_set.update(tlist)
        return t, j

    def _auto(move: bool, work: bool) -> int:
        nonlocal premise_data
        sm, premise_data = handle_npc_ai.npc_auto_work_or_entertainment(
            character_id, premise_data, move_flag=move, work_flag=work
        )
        return sm

    idx = game_config.config_target_type_index
    target, judge = _scan(idx[0])
    if judge == 0 and not handle_premise.handle_normal_1(character_id):
        target, judge = _scan(idx[12], first=True)
    if judge == 0 and handle_premise.handle_unnormal_27(character_id):
        target, judge = _scan(idx[13], first=True)
    if judge == 0:
        target, judge = _scan(idx[11], first=True)
    if judge == 0 and handle_premise.handle_is_assistant(character_id):
        if handle_premise.handle_assistant_salutation_of_ai_disable(
            character_id
        ):
            target, judge = _scan(idx[42])
        if judge == 0:
            target, judge = _scan(idx[43])
        if judge == 0:
            target, judge = _scan(idx[41])
    if judge == 0 and handle_premise.handle_have_work(character_id):
        wt = game_config.config_work_type[chara_life.work_type(character_id)]
        if wt.auto_ai and (
            handle_premise.common_place_judge_by_SceneName(
                character_id, wt.place
            )
            or handle_premise.common_place_judge_by_SceneTag(
                character_id, wt.place_tag
            )
        ):
            judge = _auto(False, True)
        else:
            target, judge = _scan(idx[22])
        if judge == 0:
            if wt.auto_ai:
                judge = _auto(True, True)
            else:
                target, judge = _scan(idx[21])
    if judge == 0 and handle_premise.handle_all_entertainment_time(
        character_id
    ):
        et_id = chara_life.entertainment_type(character_id)[
            game_time.judge_entertainment_time(character_id) - 1
        ]
        et = game_config.config_entertainment[et_id]
        if et.auto_ai and (
            handle_premise.common_place_judge_by_SceneName(
                character_id, et.place
            )
            or handle_premise.common_place_judge_by_SceneTag(
                character_id, et.place_tag
            )
        ):
            judge = _auto(False, False)
        else:
            target, judge = _scan(idx[32])
        if judge == 0:
            target, judge = _scan(idx[33])
        if judge == 0:
            if et.auto_ai:
                judge = _auto(True, False)
            else:
                target, judge = _scan(idx[31])
    if judge == 0:
        target, judge = _scan(all_targets)
    if not judge:
        return None
    return (
        game_config.config_target[target].state_machine_id
        if judge == 1
        else judge
    )


def _evaluate_exact_weights(
    character_id: int, target_ids: list[str]
) -> dict[str, float]:
    """按原 search_target 规则计算给定目标列表中全部通过目标及其精确权重。"""
    passed: dict[str, float] = {}
    for tid in target_ids:
        if tid not in game_config.config_target_premise_data:
            passed[tid] = 1
            continue
        weight: float = 0
        ok = True
        for prem in game_config.sorted_target_premises(tid):
            val = max(handle_premise.handle_premise(prem, character_id), 0)
            if val:
                weight += val
            else:
                ok = False
                break
        if ok:
            passed[tid] = weight
    return passed


class NpcAiGateFilterTest(FastTestCase):
    """验证 NPC AI 目标选择迁移到 GateFilter 后的等价性、懒加载分层与剪枝效果。"""

    def setUp(self) -> None:
        """初始化玩家与测试 NPC，设定当日已起床与基础白天时刻。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        self.enterContext(kernel_data.scratch())
        self.enterContext(
            mock.patch.object(npc_ai_target_filter, "_target_tier_filters", {})
        )
        self._set_time(game_time.now().replace(hour=10, minute=0))
        for cid in (0, 1, 2):
            place(cid, DEFAULT_SCENE)
            stand(cid, constant.Behavior.SHARE_BLANKLY)
            action_info.set(cid, "wake_time", game_time.now())
            needs.set(
                cid,
                hit=num.from_int(100),
                hit_max=100,
                mana=num.from_int(100),
                mana_max=100,
                tired=num.from_int(10),
                urine=num.from_int(20),
                milk=num.from_int(0),
                desire=10,
                drunk=num.from_int(0),
            )
            hunger.set(cid, num.from_int(50))
        aim(1, 0)

    def _set_time(self, dt: datetime.datetime) -> None:
        """设置当前游戏时钟并将角色 1 的行动开始时间同步到该时刻。"""
        m = game_time.minutes(dt)
        w = core.world()
        w.set_clock(m)
        w.set_table(None, "ticked", m)
        w.set_table(None, "settled_day", game_time.day(m))
        activity.update_behavior(1, start_time=dt)

    def _assert_all_tiers_and_winner_match(self, cid: int, label: str) -> None:
        """验证全部分层与兜底的命中目标集合、精确权重及多随机种子下的最终状态机一致。"""
        all_tiers: list[int | None] = [
            0,
            12,
            13,
            11,
            42,
            43,
            41,
            22,
            21,
            32,
            33,
            31,
            1,
            3,
            None,
        ]
        snap = npc_ai_target_filter.TargetSnapshot(cid, {})
        a_cache: dict[str, object] = {}
        pr_cache: dict[str, bool] = {}

        for tier in all_tiers:
            tids = (
                list(game_config.config_target.keys())
                if tier is None
                else list(game_config.config_target_type_index[tier])
            )
            expected_weights = _evaluate_exact_weights(cid, tids)
            matched = npc_ai_target_filter.get_target_filter(tier).match(
                snap,
                npc_ai_target_filter.eval_target_pred,
                attr_cache=a_cache,
                pred_cache=pr_cache,
            )
            matched.sort()
            actual_weights = _evaluate_exact_weights(
                cid, [tid for _, tid in matched]
            )
            self.assertEqual(
                actual_weights,
                expected_weights,
                msg=f"[{label}] tier={tier} 目标集合或精确权重不一致",
            )

        for seed in (0, 7, 42):
            random.seed(seed)
            expected = _linear_choose_state_machine(cid)
            random.seed(seed)
            actual = handle_npc_ai.choose_state_machine(cid)
            self.assertEqual(
                actual,
                expected,
                msg=f"[{label}] seed={seed} choose_state_machine 结果不一致",
            )

    def test_equivalence_across_diverse_npc_states(self) -> None:
        """在闲置、移动、跟随、睡眠、醉酒、需求边界、H/群交、助理、工作与娱乐等状态下验证等价。"""
        self._assert_all_tiers_and_winner_match(1, "normal_idle")

        activity.update_behavior(1, move_final_target=["0", "0"])
        self._assert_all_tiers_and_winner_match(1, "moving")
        activity.update_behavior(1, move_final_target=[])

        for follow_val in (1, 3, 4):
            flags.set(1, is_follow=follow_val)
            self._assert_all_tiers_and_winner_match(1, f"follow_{follow_val}")
        flags.set(1, is_follow=0)

        flags.set(1, sleep=1)
        self._assert_all_tiers_and_winner_match(1, "sleep_flag_1")
        flags.set(1, sleep=0, sleep_h_awake=1)
        self._assert_all_tiers_and_winner_match(1, "sleep_h_awake_1")
        flags.set(1, sleep_h_awake=0)
        h_state.set_body_item(1, 9, True)
        self._assert_all_tiers_and_winner_match(1, "sleep_pills")
        h_state.set_body_item(1, 9, False)

        needs.set(1, drunk=num.from_int(120))
        self._assert_all_tiers_and_winner_match(1, "drunk_120")
        needs.set(1, drunk=num.from_int(0), tired=num.from_int(160))
        self._assert_all_tiers_and_winner_match(1, "tired_100")
        needs.set(1, tired=num.from_int(145))
        self._assert_all_tiers_and_winner_match(1, "tired_ge_85")
        needs.set(1, tired=num.from_int(10), urine=num.from_int(190))
        self._assert_all_tiers_and_winner_match(1, "urine_190_boundary")
        needs.set(1, urine=num.from_int(220))
        self._assert_all_tiers_and_winner_match(1, "urine_220")
        needs.set(1, urine=num.from_int(360))
        self._assert_all_tiers_and_winner_match(1, "urine_360")
        needs.set(1, urine=num.from_int(0))
        hunger.set(1, num.from_int(192))
        self._set_time(game_time.now().replace(hour=12, minute=0))
        self._assert_all_tiers_and_winner_match(1, "hunger_192_boundary")
        hunger.set(1, num.from_int(230))
        self._assert_all_tiers_and_winner_match(1, "hunger_230")
        hunger.set(1, num.from_int(50))
        needs.set(
            1,
            mana=num.from_int(0),
            desire=120,
        )
        self._assert_all_tiers_and_winner_match(1, "mana_0_desire_120")
        needs.set(1, mana=num.from_int(100), desire=10)

        flags.set(1, is_h=1)
        self._assert_all_tiers_and_winner_match(1, "is_h_normal")
        modes.set_group_sex(True)
        flags.set(1, masturebate=3)
        self._assert_all_tiers_and_winner_match(1, "is_h_group_sex_masturbate")
        flags.set(1, is_h=0, masturebate=0, go_to_join_group_sex=1)
        self._assert_all_tiers_and_winner_match(1, "go_to_join_group_sex")
        flags.set(1, go_to_join_group_sex=0)
        modes.set_group_sex(False)

        relations.assistant_character_id.set(0, 1)
        flags.set(1, help_buy_food=2)
        self._assert_all_tiers_and_winner_match(1, "assistant_buy_food_2")
        flags.set(1, help_buy_food=0, morning_salutation=1)
        self._assert_all_tiers_and_winner_match(
            1, "assistant_morning_salutation"
        )
        flags.set(1, morning_salutation=0)
        relations.assistant_character_id.set(0, 0)

        self._set_time(game_time.now().replace(hour=10, minute=0))
        for wt in (101, 21, 62, 31):
            chara_life.work_type.set(1, wt)
            self._assert_all_tiers_and_winner_match(1, f"work_type_{wt}")
        chara_life.work_type.set(1, 0)

        chara_life.entertainment_type.set(1, [91, 171, 172])
        flags.set(1, bathhouse_entertainment=2, swim=2)
        self._set_time(game_time.now().replace(hour=19, minute=30))
        self._assert_all_tiers_and_winner_match(1, "entertainment_hour_19")
        self._set_time(game_time.now().replace(hour=18, minute=30))
        self._assert_all_tiers_and_winner_match(1, "entertainment_hour_18_edge")
        flags.set(1, bathhouse_entertainment=0, swim=0)

        kernel_data.put(hypnosis.set, 1, blockhead=True)
        self._assert_all_tiers_and_winner_match(1, "blockhead")

    def test_lazy_tier_short_circuit_and_premise_work_reduction(self) -> None:
        """验证高优先级大类命中后短路不查低层，且普通 NPC 前提调用次数大幅下降。"""
        activity.update_behavior(1, move_final_target=["0", "0"])
        queried_tiers: list[int | None] = []
        orig_get_filter = npc_ai_target_filter.get_target_filter

        def _spy_get_filter(tier: int | None):
            queried_tiers.append(tier)
            return orig_get_filter(tier)

        with (
            mock.patch.object(
                npc_ai_target_filter,
                "get_target_filter",
                side_effect=_spy_get_filter,
            ),
            mock.patch.object(
                handle_premise,
                "handle_premise",
                wraps=handle_premise.handle_premise,
            ) as spy_new,
        ):
            res_new = handle_npc_ai.choose_state_machine(1)
        self.assertEqual(queried_tiers, [0])

        with mock.patch.object(
            handle_premise,
            "handle_premise",
            wraps=handle_premise.handle_premise,
        ) as spy_old:
            res_old = _linear_choose_state_machine(1)
        self.assertEqual(res_new, res_old)
        self.assertLess(spy_new.call_count, spy_old.call_count)
        self.assertLessEqual(spy_new.call_count, 3)

        activity.update_behavior(1, move_final_target=[])
        random.seed(123)
        with mock.patch.object(
            handle_premise,
            "handle_premise",
            wraps=handle_premise.handle_premise,
        ) as spy_new_idle:
            idle_new = handle_npc_ai.choose_state_machine(1)
        random.seed(123)
        with mock.patch.object(
            handle_premise,
            "handle_premise",
            wraps=handle_premise.handle_premise,
        ) as spy_old_idle:
            idle_old = _linear_choose_state_machine(1)
        self.assertEqual(idle_new, idle_old)
        self.assertLess(spy_new_idle.call_count * 3, spy_old_idle.call_count)

    def test_shared_cache_across_tiers_and_inplace_config_invalidation(
        self,
    ) -> None:
        """验证单次决策跨层共享属性与谓词缓存，且原地修改 config_target 时索引自动重建。"""
        snap = npc_ai_target_filter.TargetSnapshot(1, {})
        a_cache: dict[str, object] = {}
        p_cache: dict[str, bool] = {}
        with mock.patch.object(
            handle_premise,
            "handle_premise",
            wraps=handle_premise.handle_premise,
        ) as spy_hp:
            for tier in (0, 12, 13, 11, 42, 43, 41, 22, 21, 32, 33, 31, None):
                npc_ai_target_filter.get_target_filter(tier).match(
                    snap,
                    npc_ai_target_filter.eval_target_pred,
                    attr_cache=a_cache,
                    pred_cache=p_cache,
                )
        self.assertGreater(len(a_cache), 5)
        called_preds = [call.args[0] for call in spy_hp.call_args_list]
        self.assertEqual(len(called_preds), len(set(called_preds)))

        random.seed(77)
        with (
            mock.patch.object(flags, "of", wraps=flags.of) as spy_new_of,
            mock.patch.object(flags, "get", wraps=flags.get) as spy_new_get,
        ):
            handle_npc_ai.choose_state_machine(1)
        random.seed(77)
        with (
            mock.patch.object(flags, "of", wraps=flags.of) as spy_old_of,
            mock.patch.object(flags, "get", wraps=flags.get) as spy_old_get,
        ):
            _linear_choose_state_machine(1)
        self.assertLess(
            spy_new_of.call_count + spy_new_get.call_count,
            spy_old_of.call_count + spy_old_get.call_count,
        )

        custom_id = "test_gate_filter_custom_target"
        custom_target = config_def.Target()
        custom_target.__dict__ = {
            "cid": custom_id,
            "state_machine_id": constant.StateMachine.WAIT_10_MIN,
            "premise_id": "",
            "type": 1,
            "remarks": "",
        }
        _ = npc_ai_target_filter.get_target_filter(None)
        with mock.patch.dict(
            game_config.config_target, {custom_id: custom_target}
        ):
            gf = npc_ai_target_filter.get_target_filter(None)
            matched_ids = [
                tid
                for _, tid in gf.match(
                    npc_ai_target_filter.TargetSnapshot(1, {}),
                    npc_ai_target_filter.eval_target_pred,
                )
            ]
            self.assertIn(custom_id, matched_ids)
