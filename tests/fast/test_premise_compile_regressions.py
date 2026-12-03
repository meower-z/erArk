# -*- coding: UTF-8 -*-
"""
预编译前提与配置索引后续缺陷回归测试
====================================
覆盖：
1. OBS-16 对 frozenset 类型 scene_tag 的洗浴/泳池设施矛盾检出（#864）；
2. 共享层 premise_compile 剥离单功能特判及 event 侧触发记录掩码与 sys_0/sys_1 分桶（#865）；
3. load_talent_gain_data 在重复 cid 时按后行覆盖去重后构建索引（#866）；
4. PremiseRegistry 的 |= 版本递增与 setdefault 标准 None 默认语义（#867）；
5. 多个独立 PremiseRegistry 实例之间不共享陈旧绑定处理器缓存（#869）。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from Script.Config import config_def, game_config
from Script.Core import constant, premise_compile
from Script.Design import event, handle_premise, map_handle
from Script.Modules.domains import activity, history
from Script.Test.Static_Check.checks.check_observable import check_observable_16
from tests import kernel_data
from tests.fast.base import FastTestCase

PLAYER = 0
""" 玩家角色编号 """
TARGET = 1
""" 测试干员编号 """
PREMISE_KEY = "_test_pc_reg_key"
""" 注册表行为回归测试用前提名 """


class PremiseCompileRegressionsTest(FastTestCase):
    """覆盖 #864、#865、#866、#867、#869 的快速回归测试。"""

    def setUp(self) -> None:
        """初始化玩家与测试干员，并设定默认交互目标与行为。"""
        super().setUp()
        self.world.chara(PLAYER, "博士", adv=9002)
        self.world.chara(TARGET, "测试干员", adv=9001)
        kernel_data.put(activity.set_target, TARGET, PLAYER)
        kernel_data.put(activity.set_target, PLAYER, TARGET)
        kernel_data.put(
            activity.update_behavior, TARGET, behavior_id=constant.Behavior.CHAT
        )
        kernel_data.put(
            activity.update_behavior, PLAYER, behavior_id=constant.Behavior.CHAT
        )

    def test_obs16_detects_bath_and_swim_violations_with_frozenset_scene_tag(
        self,
    ) -> None:
        """验证 scene_tag 为 frozenset 时 OBS-16 能检出洗浴/泳池失配并在合规设施放行。"""
        dorm_pos = ["0", "0"]
        bath_pos = ["0", "1"]
        dorm_key = map_handle.get_map_system_path_str_for_list(dorm_pos)
        bath_key = map_handle.get_map_system_path_str_for_list(bath_pos)
        fake_scenes = {
            dorm_key: SimpleNamespace(scene_tag=frozenset(("Dormitory",))),
            bath_key: SimpleNamespace(scene_tag=frozenset(("Bathroom",))),
        }

        with mock.patch.dict(constant.scene_data, fake_scenes, clear=True):
            kernel_data.put(activity.set_position, TARGET, dorm_pos)
            kernel_data.put(
                activity.update_behavior,
                TARGET,
                behavior_id=constant.Behavior.TAKE_SHOWER,
            )
            failures = check_observable_16()
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0].check_id, "OBS-16")
            self.assertEqual(failures[0].involved_character_ids, [TARGET])

            kernel_data.put(
                activity.update_behavior,
                TARGET,
                behavior_id=constant.Behavior.SWIMMING,
            )
            swim_failures = check_observable_16()
            self.assertEqual(len(swim_failures), 1)
            self.assertEqual(swim_failures[0].check_id, "OBS-16")
            self.assertEqual(swim_failures[0].involved_character_ids, [TARGET])

            kernel_data.put(activity.set_position, TARGET, bath_pos)
            kernel_data.put(
                activity.update_behavior,
                TARGET,
                behavior_id=constant.Behavior.TAKE_SHOWER,
            )
            self.assertEqual(check_observable_16(), [])

    def test_shared_premise_compile_has_no_feature_special_cases(self) -> None:
        """验证共享层 premise_compile 不再包含事件/口球/无意识/子事件专用属性或常量。"""
        compiled = premise_compile.compile_premises(
            (
                "self_now_gag",
                "target_now_gag",
                "target_unconscious_flag_1",
                "option_son",
                "CVP_A1_Son_E_1",
                "sys_0",
                "sys_1",
                "this_event_in_triggered_record",
            )
        )
        for attr in (
            "has_unconscious",
            "has_self_gag",
            "has_target_gag",
            "has_option_son",
            "has_sys0",
            "has_sys1",
            "record_flags",
        ):
            self.assertFalse(hasattr(compiled, attr))
        for const_name in (
            "RECORD_IN_TRIGGERED",
            "RECORD_NOT_IN_TRIGGERED",
            "RECORD_IN_TODAY",
            "RECORD_NOT_IN_TODAY",
        ):
            self.assertFalse(hasattr(premise_compile, const_name))

    def test_event_record_flags_and_sys_bucketing_work_in_event_module(
        self,
    ) -> None:
        """验证事件侧 _EventCandidate 正确执行触发记录掩码过滤与 sys_0/sys_1 分桶。"""
        ev_sys1_not_trig = SimpleNamespace(
            adv_id=9001,
            type=0,
            premise=premise_compile.compile_premises(
                ("sys_1", "this_event_not_in_triggered_record")
            ),
            text="ev_sys1",
            effect=(),
        )
        ev_sys0_today = SimpleNamespace(
            adv_id=9002,
            type=0,
            premise=premise_compile.compile_premises(
                ("sys_0", "this_event_in_today_triggered_record")
            ),
            text="ev_sys0_today",
            effect=(),
        )
        ev_wrong_adv = SimpleNamespace(
            adv_id=9999,
            type=0,
            premise=premise_compile.compile_premises(("sys_1",)),
            text="ev_wrong",
            effect=(),
        )
        ev_mutated = SimpleNamespace(
            adv_id=0,
            type=0,
            premise=premise_compile.compile_premises(
                ("this_event_in_triggered_record",)
            ),
            text="ev_mutated",
            effect=(),
        )
        fake_events = {
            "E_SYS1": ev_sys1_not_trig,
            "E_SYS0": ev_sys0_today,
            "E_WRONG": ev_wrong_adv,
            "E_MUT": ev_mutated,
        }
        fake_status = {
            constant.Behavior.CHAT: ["E_SYS1", "E_SYS0", "E_WRONG", "E_MUT"]
        }

        with (
            mock.patch.dict(game_config.config_event, fake_events, clear=True),
            mock.patch.dict(
                game_config.config_event_status_data, fake_status, clear=True
            ),
            mock.patch.object(event, "_event_index", {}),
            mock.patch.dict(
                constant.handle_premise_data,
                {
                    "sys_0": lambda cid: 1.0,
                    "sys_1": lambda cid: 1.0,
                    "this_event_in_triggered_record": lambda cid: 1.0,
                    "this_event_not_in_triggered_record": lambda cid: 1.0,
                    "this_event_in_today_triggered_record": lambda cid: 1.0,
                    "this_event_not_in_today_triggered_record": lambda cid: 1.0,
                },
            ),
        ):
            res1 = event.handle_event(TARGET, False)
            self.assertIsNotNone(res1)
            assert res1 is not None
            self.assertEqual(res1.event_id, "E_SYS1")

            with kernel_data.writing():
                history.trigger("E_SYS1")
            res2 = event.handle_event(TARGET, False)
            self.assertIsNone(res2)

            with kernel_data.writing():
                history.trigger_today("E_SYS0")
            res3 = event.handle_event(TARGET, False)
            self.assertIsNotNone(res3)
            assert res3 is not None
            self.assertEqual(res3.event_id, "E_SYS0")

            with kernel_data.writing():
                history.clear_today()
            ev_mutated.premise = premise_compile.compile_premises(
                ("this_event_not_in_today_triggered_record",)
            )
            res4 = event.handle_event(TARGET, False)
            self.assertIsNotNone(res4)
            assert res4 is not None
            self.assertEqual(res4.event_id, "E_MUT")

    def test_load_talent_gain_data_deduplicates_duplicate_cid_last_row_wins(
        self,
    ) -> None:
        """验证 load_talent_gain_data 面对重复 cid 时索引仅保留后行覆盖的最终配置。"""
        row_old = {
            "cid": 10,
            "talent_id": 201,
            "gain_type": 0,
            "gain_need": "old_need",
            "second_behavior_id": "",
            "replace_talent_id": 0,
        }
        row_new = {
            "cid": 10,
            "talent_id": 202,
            "gain_type": 3,
            "gain_need": "need_a&need_b",
            "second_behavior_id": "",
            "replace_talent_id": 0,
        }
        row_other = {
            "cid": 11,
            "talent_id": 202,
            "gain_type": 1,
            "gain_need": "manual_need",
            "second_behavior_id": "",
            "replace_talent_id": 0,
        }
        fake_table = {"data": [row_old, row_new, row_other], "translate": []}

        with (
            mock.patch.dict(
                game_config.config_data, {"TalentGain": fake_table}
            ),
            mock.patch.dict(game_config.config_talent_gain, {}, clear=True),
            mock.patch.dict(
                game_config.config_talent_gain_data, {}, clear=True
            ),
            mock.patch.dict(
                game_config.config_talent_gain_by_type, {}, clear=True
            ),
            mock.patch.dict(
                game_config.config_talent_gain_by_talent, {}, clear=True
            ),
        ):
            game_config.load_talent_gain_data()

            self.assertEqual(
                set(game_config.config_talent_gain.keys()), {10, 11}
            )
            self.assertNotIn(201, game_config.config_talent_gain_data)
            self.assertNotIn(201, game_config.config_talent_gain_by_talent)
            self.assertNotIn(0, game_config.config_talent_gain_by_type)

            by_202 = game_config.config_talent_gain_by_talent[202]
            self.assertEqual([r.cid for r in by_202], [10, 11])
            self.assertEqual(by_202[0].gain_need, "need_a&need_b")

            by_type_3 = game_config.config_talent_gain_by_type[3]
            self.assertEqual(len(by_type_3), 1)
            self.assertIsInstance(by_type_3[0][0], config_def.TalentGain)
            self.assertEqual(by_type_3[0][0].cid, 10)
            self.assertEqual(by_type_3[0][1], ("need_a", "need_b"))

    def test_premise_registry_ior_and_setdefault_none_semantics(self) -> None:
        """验证 PremiseRegistry 的 |= 递增版本重绑以及 setdefault 缺省 None 标准语义。"""
        reg = premise_compile.PremiseRegistry({PREMISE_KEY: lambda cid: 1.0})
        compiled = premise_compile.compile_premises((PREMISE_KEY,))
        bound_1 = compiled.resolve(reg)
        assert bound_1[0].handler is not None
        self.assertEqual(bound_1[0].handler(TARGET), 1.0)

        v_before_ior = reg.version
        reg |= {PREMISE_KEY: lambda cid: 9.0}
        self.assertGreater(reg.version, v_before_ior)
        bound_2 = compiled.resolve(reg)
        assert bound_2[0].handler is not None
        self.assertEqual(bound_2[0].handler(TARGET), 9.0)

        v_before_invalid = reg.version
        with self.assertRaises(TypeError):
            reg |= 123
        self.assertEqual(reg.version, v_before_invalid)

        v_before_sd_none = reg.version
        self.assertIsNone(reg.setdefault("_missing_none_key"))
        self.assertIn("_missing_none_key", reg)
        self.assertIsNone(reg["_missing_none_key"])
        self.assertGreater(reg.version, v_before_sd_none)

        v_after_sd_none = reg.version
        self.assertIsNone(reg.setdefault("_missing_none_key", lambda cid: 4.0))
        self.assertEqual(reg.version, v_after_sd_none)

        def fn_new(cid: int) -> float:
            """新增处理器，返回 6.0。"""
            return 6.0

        self.assertIs(reg.setdefault("_new_fn_key", fn_new), fn_new)
        self.assertGreater(reg.version, v_after_sd_none)

    def test_distinct_premise_registries_never_share_stale_bound_handlers(
        self,
    ) -> None:
        """验证不同 PremiseRegistry 实例即使初始构造也不共享陈旧已绑定处理器缓存。"""

        def handler_a(cid: int) -> float:
            """注册表 A 处理器，返回 2.0。"""
            return 2.0

        def handler_b(cid: int) -> float:
            """注册表 B 处理器，返回 8.0。"""
            return 8.0

        reg_a = premise_compile.PremiseRegistry({PREMISE_KEY: handler_a})
        reg_b = premise_compile.PremiseRegistry({PREMISE_KEY: handler_b})
        self.assertNotEqual(reg_a.version, reg_b.version)

        compiled_1 = premise_compile.compile_premises((PREMISE_KEY,))
        compiled_2 = premise_compile.compile_premises(
            (PREMISE_KEY, "_test_pc_zzz_extra")
        )
        self.assertIs(compiled_1.resolve(reg_a)[0].handler, handler_a)
        self.assertIs(compiled_1.resolve(reg_b)[0].handler, handler_b)
        self.assertIs(compiled_2.resolve(reg_a)[0].handler, handler_a)
        self.assertIs(compiled_2.resolve(reg_b)[0].handler, handler_b)

        with mock.patch.object(constant, "handle_premise_data", reg_a):
            w_a, _ = handle_premise.get_weight_from_premise_dict(
                compiled_1, TARGET, {}
            )
        with mock.patch.object(constant, "handle_premise_data", reg_b):
            w_b, _ = handle_premise.get_weight_from_premise_dict(
                compiled_1, TARGET, {}
            )
        self.assertEqual(w_a, 2.0)
        self.assertEqual(w_b, 8.0)
