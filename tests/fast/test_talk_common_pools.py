"""
通用占位符预编译替换与自适应索引快速测试（test_talk_common_pools）
===================================================================
验证无花括号快路径、未知占位符保护、交互对象临时切换与跨遍前提缓存共享、
任意加载序嵌套展开与最大遍数上限、部位/非部位空候选语义、动作分段详细度与换行、
短词并入 common_s、无意识与口球守卫、weight_all_to_1_flag 权重规则、
原位配置改动自动同步、显式 invalidate 及大规模自适应索引剪枝。
"""

from __future__ import annotations

from collections.abc import Iterable
import random
from unittest import mock

from Script.Config import config_def, game_config, normal_config
from Script.Core import constant
from Script.Design import handle_premise, talk
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import talk_common_pools
from plugins import working_buffer as working
from tests.fast.base import FastTestCase


def _make_row(
    cid: str, type_id: str, context: str, premise: str = "sys_0"
) -> config_def.Talk_Common:
    """构造单条合成 Talk_Common 配置对象。"""
    row = config_def.Talk_Common()
    row.cid = cid
    row.type_id = type_id
    row.adv_id = 0
    row.premise = premise
    row.context = context
    return row


class TalkCommonPoolsTest(FastTestCase):
    """通用口上预编译占位符替换与 DialoguePool 索引等价性测试。"""

    def setUp(self) -> None:
        """初始化测试角色、状态工作区并隔离通用口上全局配置表与索引缓存。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅", adv=8001)
        self.world.chara(2, "杜宾", adv=8002)
        self.enterContext(working.based_on(core.state()))
        activity.set_target(0, 1)
        activity.update_behavior(0, behavior_id=constant.Behavior.CHAT)
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.draw_setting,
                {20: 2},
                clear=False,
            )
        )
        self.enterContext(
            mock.patch.dict(game_config.config_talk_common_data, {}, clear=True)
        )
        self.enterContext(
            mock.patch.dict(
                game_config.config_talk_common_cid_list_by_type, {}, clear=True
            )
        )
        self.enterContext(
            mock.patch.dict(
                game_config.config_talk_common_cid_list_by_part, {}, clear=True
            )
        )
        self.enterContext(
            mock.patch.dict(
                game_config.config_talk_common_premise_data, {}, clear=True
            )
        )
        self.enterContext(
            mock.patch.object(
                game_config, "config_talk_common_action_part_type_set", set()
            )
        )
        self.addCleanup(talk_common_pools.invalidate)
        talk_common_pools.invalidate()

    def _install_rows(self, rows: Iterable[config_def.Talk_Common]) -> None:
        """按 load_talk_common 规则将合成行写入通用口上配置表。"""
        for row in rows:
            game_config.config_talk_common_data[row.cid] = row
            real_type = row.type_id
            if "part" in real_type:
                part_id = real_type[-1]
                real_type = real_type.split("part_")[-1][:-2]
                game_config.config_talk_common_cid_list_by_part.setdefault(
                    real_type, {}
                ).setdefault(part_id, []).append(row.cid)
                if row.type_id.startswith("action_"):
                    game_config.config_talk_common_action_part_type_set.add(
                        real_type
                    )
            game_config.config_talk_common_cid_list_by_type.setdefault(
                real_type, []
            ).append(row.cid)
            pset = game_config.config_talk_common_premise_data.setdefault(
                row.cid, set()
            )
            for token in (
                row.premise.split("&") if "&" in row.premise else (row.premise,)
            ):
                pset.add(token)

    def test_fast_skip_without_braces_and_unknown_tokens(self) -> None:
        """无花括号文本与仅含未知占位符文本不触发交互对象切换且保持原文。"""
        self._install_rows([_make_row("m1", "mouth", "小嘴")])
        with (
            mock.patch.object(
                activity, "set_target", wraps=activity.set_target
            ) as set_target_mock,
            mock.patch.object(
                handle_premise,
                "handle_in_player_scene",
                return_value=True,
            ) as scene_mock,
        ):
            self.assertEqual(
                talk.talk_common_judge("普通纯文本", 2), "普通纯文本"
            )
            self.assertEqual(
                talk.talk_common_judge("{Name}看着{TargetName}", 2),
                "{Name}看着{TargetName}",
            )
            set_target_mock.assert_not_called()
            scene_mock.assert_not_called()
        self.assertEqual(activity.target(0), 1)

    def test_target_switch_semantics(self) -> None:
        """命中已知占位符且同场景时切换玩家目标，不同场景时不切换。"""
        self._install_rows([_make_row("m1", "mouth", "唇瓣", "p_target_is_2")])
        with mock.patch.dict(
            constant.handle_premise_data,
            {
                "p_target_is_2": lambda cid: (
                    1 if activity.target(cid) == 2 else 0
                )
            },
            clear=False,
        ):
            with mock.patch.object(
                handle_premise, "handle_in_player_scene", return_value=False
            ):
                self.assertEqual(
                    talk.talk_common_judge("{mouth}", 2), "{mouth}"
                )
                self.assertEqual(activity.target(0), 1)
            with mock.patch.object(
                handle_premise, "handle_in_player_scene", return_value=True
            ):
                self.assertEqual(talk.talk_common_judge("{mouth}", 2), "唇瓣")
                self.assertEqual(activity.target(0), 2)

    def test_nested_order_independent_cross_pass_cache_and_cycle_limit(
        self,
    ) -> None:
        """逆序嵌套展开完全收敛、跨遍前提只算一次，循环引用在最大遍数安全停止。"""
        calls = 0

        def _shared_ok(_cid: int) -> int:
            nonlocal calls
            calls += 1
            return 1

        self._install_rows(
            [
                _make_row("in1", "inner_tok", "最终词", "p_shared"),
                _make_row("mid1", "mid_tok", "中[{inner_tok}]", "p_shared"),
                _make_row("out1", "outer_tok", "外({mid_tok})", "p_shared"),
                _make_row("cyc_a", "loop_a", "{loop_b}"),
                _make_row("cyc_b", "loop_b", "{loop_a}"),
            ]
        )
        with mock.patch.dict(
            constant.handle_premise_data, {"p_shared": _shared_ok}, clear=False
        ):
            self.assertEqual(
                talk.talk_common_judge_one_pass("{outer_tok}", 0),
                "外({mid_tok})",
            )
            calls = 0
            self.assertEqual(
                talk.talk_common_judge("{outer_tok}", 0),
                "外(中[最终词])",
            )
            self.assertEqual(calls, 1)

        self.assertEqual(talk.TALK_COMMON_MAX_PASS, 10)
        self.assertEqual(talk.talk_common_judge("{loop_a}", 0), "{loop_a}")

    def test_part_detail_levels_newline_and_empty_candidate_semantics(
        self,
    ) -> None:
        """动作分段遵循详细度档位与 A->B->C 顺序并追加换行，空候选时部位清空而非部位保留。"""
        self._install_rows(
            [
                _make_row("act_c", "action_part_act_C", "段C"),
                _make_row("act_a", "action_part_act_A", "段A"),
                _make_row("act_b", "action_part_act_B", "段B"),
                _make_row("bp_a", "body_part_empty_p_A", "无", "p_false"),
                _make_row("np_1", "empty_np", "无", "p_false"),
            ]
        )
        with mock.patch.dict(
            constant.handle_premise_data, {"p_false": lambda _c: 0}, clear=False
        ):
            normal_config.system_setting.draw_setting[20] = 2
            self.assertEqual(
                talk.talk_common_judge("{act}", 0), "段A\n段B\n段C\n"
            )
            normal_config.system_setting.draw_setting[20] = 1
            seen_mid = {talk.talk_common_judge("{act}", 0) for _ in range(30)}
            self.assertTrue(seen_mid.issubset({"段A\n段B\n", "段A\n段C\n"}))
            self.assertGreaterEqual(len(seen_mid), 1)
            normal_config.system_setting.draw_setting[20] = 0
            seen_low = {talk.talk_common_judge("{act}", 0) for _ in range(40)}
            self.assertTrue(seen_low.issubset({"段A\n", "段B\n", "段C\n"}))

            self.assertEqual(talk.talk_common_judge("前{empty_p}后", 0), "前后")
            self.assertEqual(
                talk.talk_common_judge("前{empty_np}后", 0), "前{empty_np}后"
            )

    def test_short_word_merges_common_s_excluding_penis_and_hair(self) -> None:
        """普通 *_s 短词 A 段并入 common_s A 段，penis_s 与 hair_s 不并入。"""
        self._install_rows(
            [
                _make_row("cs_a", "body_part_common_s_A", "通用修饰", "p_cs"),
                _make_row("ms_a", "body_part_mouth_s_A", "唇修饰", "p_ms"),
                _make_row("ms_b", "body_part_mouth_s_B", "小嘴"),
                _make_row("ps_a", "body_part_penis_s_A", "肉棒修饰", "p_ms"),
                _make_row("hs_a", "body_part_hair_s_A", "长发修饰", "p_ms"),
            ]
        )
        with mock.patch.dict(
            constant.handle_premise_data,
            {"p_cs": lambda _c: 1, "p_ms": lambda _c: 0},
            clear=False,
        ):
            self.assertEqual(
                talk.talk_common_judge("{mouth_s}", 0), "通用修饰小嘴"
            )
            self.assertEqual(talk.talk_common_judge("{penis_s}", 0), "")
            self.assertEqual(talk.talk_common_judge("{hair_s}", 0), "")

    def test_unconscious_and_gag_guards(self) -> None:
        """动作行受无意识守卫拦截、部位行豁免无意识，口球守卫对两者生效并受口球行为豁免。"""
        self._install_rows(
            [
                _make_row("a_norm", "action_part_act_A", "普通动作"),
                _make_row(
                    "a_unc",
                    "action_part_act_A",
                    "无意识动作",
                    "p_unconscious_ok",
                ),
                _make_row("b_norm", "body_part_bp_A", "部位词"),
                _make_row("b_sgag", "body_part_bp_A", "自口球", "self_now_gag"),
                _make_row(
                    "b_tgag", "body_part_bp_A", "目口球", "target_now_gag"
                ),
            ]
        )
        with (
            mock.patch.dict(
                constant.handle_premise_data,
                {
                    "p_unconscious_ok": lambda _c: 1,
                    "self_now_gag": lambda _c: 0,
                    "target_now_gag": lambda _c: 0,
                },
                clear=False,
            ),
            mock.patch.object(
                handle_premise, "handle_unconscious_flag_ge_1", return_value=1
            ),
            mock.patch.object(
                handle_premise, "handle_unconscious_flag_4", return_value=0
            ),
        ):
            self.assertEqual(talk.talk_common_judge("{act}", 0), "无意识动作\n")
            self.assertEqual(talk.talk_common_judge("{bp}", 0), "部位词")

            with mock.patch.object(
                handle_premise, "handle_unconscious_flag_4", return_value=1
            ):
                got_calm = {
                    talk.talk_common_judge("{act}", 0) for _ in range(30)
                }
                self.assertIn("普通动作\n", got_calm)

            arts_bid = next(
                bid
                for bid, bdata in game_config.config_behavior.items()
                if "技艺" in bdata.tag
            )
            activity.update_behavior(0, behavior_id=arts_bid)
            got_arts = {talk.talk_common_judge("{act}", 0) for _ in range(30)}
            self.assertIn("普通动作\n", got_arts)
            activity.update_behavior(0, behavior_id=constant.Behavior.CHAT)

        with mock.patch.object(
            handle_premise,
            "handle_self_now_gag",
            side_effect=lambda cid: 1 if cid == 0 else 0,
        ):
            with mock.patch.dict(
                constant.handle_premise_data,
                {"self_now_gag": lambda _c: 1, "target_now_gag": lambda _c: 0},
                clear=False,
            ):
                self.assertEqual(talk.talk_common_judge("{bp}", 0), "自口球")
                activity.update_behavior(
                    0, behavior_id=constant.Behavior.GAG_ON
                )
                got_exempt = {
                    talk.talk_common_judge("{bp}", 0) for _ in range(30)
                }
                self.assertIn("部位词", got_exempt)

    def test_weight_all_to_1_high_dynamic_and_cvp_fixed(self) -> None:
        """非 high 前提统一折算为 1，内置/动态 high_* 与 CVP Weight|0 含延后非法字面量等价。"""
        self._install_rows(
            [
                _make_row("w_norm", "wtest", "常一", "p_heavy"),
                _make_row("w_high", "wtest", "高权", "p_heavy&high_999"),
                _make_row("w_dyn", "wdyn", "动态高", "p_heavy&high_custom"),
                _make_row(
                    "w_fix", "wfix", "固定权", "p_heavy&CVP_A1_Weight|0_50"
                ),
                _make_row(
                    "w_bad_off",
                    "wbad",
                    "失活坏权",
                    "p_false&CVP_A1_Weight|0_bad",
                ),
                _make_row("w_bad_ok", "wbad", "正常行", "p_heavy"),
                _make_row(
                    "w_bad_on",
                    "wbad_on",
                    "激活坏权",
                    "p_heavy&CVP_A1_Weight|0_bad",
                ),
            ]
        )
        with mock.patch.dict(
            constant.handle_premise_data,
            {
                "p_heavy": lambda _c: 500,
                "p_false": lambda _c: 0,
                "high_custom": lambda _c: 20,
            },
            clear=False,
        ):
            pool = talk_common_pools._get_type_pool(
                "wtest",
                game_config.config_talk_common_cid_list_by_type["wtest"],
            )
            weights = {e.entry_id: e.weight for e in pool.entries}
            self.assertEqual(weights, {"w_norm": 1.0, "w_high": 1000.0})

            pool_fix = talk_common_pools._get_type_pool(
                "wfix",
                game_config.config_talk_common_cid_list_by_type["wfix"],
            )
            self.assertEqual(pool_fix.entries[0].weight, 50.0)

            self.assertEqual(talk.talk_common_judge("{wdyn}", 0), "动态高")
            self.assertEqual(talk.talk_common_judge("{wbad}", 0), "正常行")
            with self.assertRaises(ValueError):
                talk.talk_common_judge("{wbad_on}", 0)

    def test_auto_sync_on_mutations_and_explicit_invalidate(self) -> None:
        """配置表原位改写与 common_s 变更自动同步，显式 invalidate 可清理缓存。"""
        self._install_rows(
            [
                _make_row("cs1", "body_part_common_s_A", "旧通用", "p_a"),
                _make_row("ms1", "body_part_mouth_s_A", "旧嘴", "p_b"),
                _make_row("np1", "mut_np", "旧非部位", "p_a"),
            ]
        )
        with mock.patch.dict(
            constant.handle_premise_data,
            {"p_a": lambda _c: 1, "p_b": lambda _c: 0},
            clear=False,
        ):
            self.assertEqual(talk.talk_common_judge("{mut_np}", 0), "旧非部位")
            self.assertEqual(talk.talk_common_judge("{mouth_s}", 0), "旧通用")

            game_config.config_talk_common_premise_data["np1"].clear()
            game_config.config_talk_common_premise_data["np1"].add("p_b")
            self.assertEqual(talk.talk_common_judge("{mut_np}", 0), "{mut_np}")

            game_config.config_talk_common_data["cs1"].context = "新通用"
            self.assertEqual(talk.talk_common_judge("{mouth_s}", 0), "新通用")

            cs2 = _make_row("cs2", "body_part_common_s_A", "新添通用", "p_a")
            game_config.config_talk_common_data["cs2"] = cs2
            game_config.config_talk_common_premise_data["cs2"] = {"p_a"}
            game_config.config_talk_common_cid_list_by_part["common_s"]["A"] = [
                "cs2"
            ]
            self.assertEqual(talk.talk_common_judge("{mouth_s}", 0), "新添通用")

            talk_common_pools.invalidate("common_s")
            self.assertNotIn(("mouth_s", "A"), talk_common_pools._part_pools)
            talk_common_pools.invalidate()
            self.assertEqual(len(talk_common_pools._part_pools), 0)
            self.assertEqual(len(talk_common_pools._type_pools), 0)

    def test_large_pool_adaptive_index_pruning(self) -> None:
        """大规模通用口上池构建三级自适应索引并在查询时大幅剪枝非命中前提。"""
        eval_counts: dict[str, int] = {}
        rows: list[config_def.Talk_Common] = []
        handlers: dict[str, object] = {}
        for grp in range(25):
            gate_name = f"p_group_{grp}"
            is_active = grp == 7

            def _make_handler(flag: bool, name: str):
                def _fn(_cid: int) -> int:
                    eval_counts[name] = eval_counts.get(name, 0) + 1
                    return 1 if flag else 0

                return _fn

            handlers[gate_name] = _make_handler(is_active, gate_name)
            for idx in range(20):
                sub_name = f"p_sub_{grp}_{idx % 4}"
                if sub_name not in handlers:
                    handlers[sub_name] = _make_handler(True, sub_name)
                rows.append(
                    _make_row(
                        f"big_{grp}_{idx}",
                        "big_pool",
                        f"命中_{grp}_{idx}",
                        f"{gate_name}&{sub_name}",
                    )
                )
        self._install_rows(rows)
        with mock.patch.dict(
            constant.handle_premise_data, handlers, clear=False
        ):
            random.seed(42)
            out = talk.talk_common_judge("{big_pool}", 0)
            self.assertTrue(out.startswith("命中_7_"))
            sub_evals = sum(
                cnt
                for name, cnt in eval_counts.items()
                if name.startswith("p_sub_")
            )
            self.assertLessEqual(sub_evals, 4)
            pool = talk_common_pools._type_pools["big_pool"][1]
            self.assertIsNotNone(pool._index)
