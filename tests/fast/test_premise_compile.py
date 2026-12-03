# -*- coding: UTF-8 -*-
"""
静态前提预编译、上下文提升、素质获得索引与不可变标签表回归测试
==============================================================
验证预编译前提描述符的字典序、标记位、随机状态一致性、注册表热更新重绑、
循环外不变量提升等价性、素质获得按类型索引等价性，以及静态成员表的不可变与索引不变量。
"""

from __future__ import annotations

import random
from unittest import mock

from Script.Config import game_config
from Script.Core import constant, premise_compile
from Script.Design import event, handle_npc_ai, handle_premise, handle_talent
from Script.Design.handle_premise import compiled_eval
from Script.Modules.domains import abilities, activity, flags, h_state
from tests import kernel_data
from tests.fast.base import FastTestCase

PLAYER = 0
""" 玩家角色编号 """
TARGET = 1
""" 测试干员编号 """
PREMISE_DRAW = "_test_pc_a_draw"
""" 字典序靠前、会消耗随机数的测试前提 """
PREMISE_FAIL = "_test_pc_b_fail"
""" 字典序靠后、恒返回 0 的测试前提 """
PREMISE_PASS = "_test_pc_c_pass"
""" 恒返回 2 的测试前提 """
PREMISE_HIGH = "high__test_pc_d"
""" high_ 前缀测试前提 """


class PremiseCompileTest(FastTestCase):
    """静态前提预编译与配置表优化的行为回归测试。"""

    def setUp(self) -> None:
        """创建测试用玩家与干员，并初始化交互目标与默认行为。"""
        super().setUp()
        self.world.chara(PLAYER, "博士")
        self.world.chara(TARGET, "测试干员", adv=9001)
        kernel_data.put(activity.set_target, TARGET, PLAYER)
        kernel_data.put(activity.set_target, PLAYER, TARGET)
        kernel_data.put(
            activity.update_behavior, TARGET, behavior_id=constant.Behavior.CHAT
        )
        kernel_data.put(
            activity.update_behavior, PLAYER, behavior_id=constant.Behavior.CHAT
        )

    def tearDown(self) -> None:
        """清理测试注册的临时前提处理器。"""
        for name in (PREMISE_DRAW, PREMISE_FAIL, PREMISE_PASS, PREMISE_HIGH):
            constant.handle_premise_data.pop(name, None)
        super().tearDown()

    def test_compiled_premises_order_flags_and_frozenset_interop(self) -> None:
        """验证预编译前提去重、字典序固化、CVP 权重夹逼、标记位与集合运算互操作。"""
        raw_a = [
            "self_now_gag",
            "CVP_A1_Weight|0_E_1200",
            "high_3",
            "target_unconscious_flag_1",
            "this_event_in_triggered_record",
            "high_3",
        ]
        raw_b = list(reversed(raw_a))
        compiled_a = premise_compile.compile_premises(raw_a)
        compiled_b = premise_compile.compile_premises(raw_b)

        self.assertIsInstance(compiled_a, frozenset)
        self.assertEqual(compiled_a, set(raw_a))
        self.assertTrue({"high_3", "self_now_gag"} <= compiled_a)
        self.assertEqual(compiled_a & {"high_3", "missing"}, {"high_3"})
        self.assertEqual(
            tuple(item.name for item in compiled_a.items),
            tuple(sorted(set(raw_a))),
        )
        self.assertEqual(
            tuple(item.name for item in compiled_a.items),
            tuple(item.name for item in compiled_b.items),
        )

        weight_item = next(
            item
            for item in compiled_a.items
            if item.name == "CVP_A1_Weight|0_E_1200"
        )
        self.assertEqual(weight_item.kind, premise_compile.PREMISE_KIND_WEIGHT)
        self.assertEqual(weight_item.fixed_weight, 999)
        high_item = next(
            item for item in compiled_a.items if item.name == "high_3"
        )
        self.assertTrue(high_item.is_high)

    def test_compiled_eval_matches_raw_and_preserves_rng_order(self) -> None:
        """验证预编译前提与原始集合在口上权重与目标搜索中结果及随机状态完全一致。"""

        def draw_handler(cid: int) -> float:
            """消耗一次随机数并返回 1。"""
            return 1.0 if random.random() >= 0.0 else 0.0

        def fail_handler(cid: int) -> float:
            """恒返回 0，使遍历在当前项中止。"""
            return 0.0

        def pass_handler(cid: int) -> float:
            """恒返回 2.0。"""
            return 2.0

        def high_handler(cid: int) -> float:
            """返回 high_ 前提权重 5.0。"""
            return 5.0

        constant.handle_premise_data[PREMISE_DRAW] = draw_handler
        constant.handle_premise_data[PREMISE_FAIL] = fail_handler
        constant.handle_premise_data[PREMISE_PASS] = pass_handler
        constant.handle_premise_data[PREMISE_HIGH] = high_handler

        raw_fail_pair = [PREMISE_FAIL, PREMISE_DRAW]
        compiled_fail_pair = premise_compile.compile_premises(raw_fail_pair)

        random.seed(1234)
        w_raw, cache_raw = handle_premise.get_weight_from_premise_dict(
            raw_fail_pair, TARGET, {}
        )
        rng_raw = random.getstate()

        random.seed(1234)
        w_comp, cache_comp = handle_premise.get_weight_from_premise_dict(
            compiled_fail_pair, TARGET, {}
        )
        rng_comp = random.getstate()

        self.assertEqual(w_raw, 0)
        self.assertEqual(w_comp, w_raw)
        self.assertEqual(cache_comp, cache_raw)
        self.assertEqual(rng_comp, rng_raw)

        compiled_weight = premise_compile.compile_premises(
            (PREMISE_PASS, PREMISE_HIGH, "CVP_A1_Weight|0_E_15")
        )
        w_fixed, _ = handle_premise.get_weight_from_premise_dict(
            compiled_weight, TARGET, {}, weight_all_to_1_flag=True
        )
        self.assertEqual(w_fixed, 15)

        compiled_no_fixed = premise_compile.compile_premises(
            (PREMISE_PASS, PREMISE_HIGH)
        )
        w_all1, _ = handle_premise.get_weight_from_premise_dict(
            compiled_no_fixed, TARGET, {}, weight_all_to_1_flag=True
        )
        self.assertEqual(w_all1, 6.0)

        target_id = "_test_pc_target"
        with mock.patch.dict(
            game_config.config_target_premise_data,
            {target_id: compiled_fail_pair},
        ):
            random.seed(5678)
            res_comp = handle_npc_ai.search_target(
                TARGET, [target_id], set(), {}, {}
            )[:3]
            rng_t_comp = random.getstate()
        with mock.patch.dict(
            game_config.config_target_premise_data,
            {target_id: {PREMISE_FAIL, PREMISE_DRAW}},
        ):
            random.seed(5678)
            res_raw = handle_npc_ai.search_target(
                TARGET, [target_id], set(), {}, {}
            )[:3]
            rng_t_raw = random.getstate()

        self.assertEqual(res_comp, res_raw)
        self.assertEqual(rng_t_comp, rng_t_raw)

    def test_registry_mutation_rebinds_handler_automatically(self) -> None:
        """验证更新 handle_premise_data 后已缓存的 CompiledPremises 自动绑定新处理器。"""
        constant.handle_premise_data[PREMISE_PASS] = lambda cid: 3.0
        compiled = premise_compile.compile_premises((PREMISE_PASS,))
        w1, _ = handle_premise.get_weight_from_premise_dict(
            compiled, TARGET, {}
        )
        self.assertEqual(w1, 3.0)

        constant.handle_premise_data[PREMISE_PASS] = lambda cid: 7.0
        w2, _ = handle_premise.get_weight_from_premise_dict(
            compiled, TARGET, {}
        )
        self.assertEqual(w2, 7.0)

    def test_hoisted_context_matches_unhoisted_for_gag_and_unconscious(
        self,
    ) -> None:
        """验证循环外提升的口球与无意识上下文与未提升路径判定结果一致。"""
        constant.handle_premise_data[PREMISE_PASS] = lambda cid: 1.0
        normal_set = premise_compile.compile_premises((PREMISE_PASS,))
        self_gag_set = premise_compile.compile_premises(
            (PREMISE_PASS, "self_now_gag")
        )
        unconscious_set = premise_compile.compile_premises(
            (PREMISE_PASS, "target_unconscious_flag_1")
        )

        with kernel_data.writing():
            h_state.set_body_item(TARGET, 14, True)
        ctx_gag = compiled_eval.build_eval_context(TARGET)
        self.assertTrue(ctx_gag.self_gagged)
        for pset in (normal_set, self_gag_set):
            w_direct, _ = handle_premise.get_weight_from_premise_dict(
                pset, TARGET, {}
            )
            w_hoisted, _ = handle_premise.get_weight_from_premise_dict(
                pset, TARGET, {}, eval_ctx=ctx_gag
            )
            self.assertEqual(w_hoisted, w_direct)

        kernel_data.put(
            activity.update_behavior,
            TARGET,
            behavior_id=constant.Behavior.GAG_ON,
        )
        ctx_exempt = compiled_eval.build_eval_context(TARGET)
        self.assertFalse(ctx_exempt.self_gagged)
        w_ex_direct, _ = handle_premise.get_weight_from_premise_dict(
            normal_set, TARGET, {}
        )
        w_ex_hoisted, _ = handle_premise.get_weight_from_premise_dict(
            normal_set, TARGET, {}, eval_ctx=ctx_exempt
        )
        self.assertEqual(w_ex_hoisted, 1.0)
        self.assertEqual(w_ex_hoisted, w_ex_direct)

        with kernel_data.writing():
            h_state.set_body_item(TARGET, 14, False)
            flags.set(PLAYER, unconscious_h=1)
        kernel_data.put(
            activity.update_behavior, TARGET, behavior_id=constant.Behavior.CHAT
        )
        ctx_uncon = compiled_eval.build_eval_context(
            TARGET, unconscious_pass_flag=False
        )
        self.assertTrue(ctx_uncon.unconscious_blocked)
        for pset in (normal_set, unconscious_set):
            w_direct, _ = handle_premise.get_weight_from_premise_dict(
                pset, TARGET, {}
            )
            w_hoisted, _ = handle_premise.get_weight_from_premise_dict(
                pset, TARGET, {}, eval_ctx=ctx_uncon
            )
            self.assertEqual(w_hoisted, w_direct)

        with mock.patch.object(event, "_event_index", {}):
            res = event.handle_event(TARGET, False)
            self.assertIsNone(res)

    def test_indexed_talent_gain_matches_full_table_semantics(self) -> None:
        """验证按获得类型索引的素质结算在类型 0、1、3 下与全表扫描语义一致。"""
        self.assertNotIn(0, game_config.config_talent_gain_by_type)
        self.assertIn(3, game_config.config_talent_gain_by_type)
        self.assertIn(201, game_config.config_talent_gain_by_talent)
        for rows in game_config.config_talent_gain_by_type.values():
            for row, need_tuple in rows:
                self.assertIsInstance(need_tuple, tuple)
                self.assertEqual(
                    need_tuple, premise_compile.split_gain_need(row.gain_need)
                )

        with kernel_data.writing():
            handle_talent.gain_talent(TARGET, 0)
        self.assertEqual(abilities.talent(TARGET)[201], 0)

        with kernel_data.writing():
            handle_talent.gain_talent(TARGET, 1, 201)
        self.assertEqual(abilities.talent(TARGET)[201], 1)

    def test_static_membership_tables_are_immutable_and_indexed(self) -> None:
        """验证静态成员表转为不可变 frozenset/OrderedFrozenSet 且保持既有索引语义。"""
        self.assertIsInstance(constant.special_end_H_list, frozenset)
        self.assertIn(
            constant.Behavior.H_INTERRUPT, constant.special_end_H_list
        )

        self.assertIsInstance(
            game_config.config_behavior_must_settle_cid_list,
            premise_compile.OrderedFrozenSet,
        )
        self.assertIsInstance(
            game_config.config_behavior_must_show_cid_list,
            premise_compile.OrderedFrozenSet,
        )
        self.assertIsInstance(
            game_config.config_behavior_must_settle_cid_list, frozenset
        )
        self.assertGreater(
            len(game_config.config_behavior_must_settle_cid_list), 0
        )
        first_settle = game_config.config_behavior_must_settle_cid_list[0]
        self.assertIn(
            first_settle, game_config.config_behavior_must_settle_cid_list
        )

        self.assertGreater(len(game_config.config_behavior_tags), 0)
        for bid, tags in list(game_config.config_behavior_tags.items())[:20]:
            self.assertIsInstance(tags, frozenset)
            expected = (
                frozenset(game_config.config_behavior[bid].tag.split("|"))
                if game_config.config_behavior[bid].tag
                else frozenset()
            )
            self.assertEqual(tags, expected)

        self.assertGreater(len(constant.scene_data), 0)
        for scene in list(constant.scene_data.values())[:20]:
            self.assertIsInstance(scene.scene_tag, frozenset)

        self.assertGreater(len(game_config.config_target_premise_data), 0)
        for premises in list(game_config.config_target_premise_data.values())[
            :20
        ]:
            self.assertIsInstance(premises, premise_compile.CompiledPremises)
