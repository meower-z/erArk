"""
行为口上池自适应门控索引与守卫等价性快速测试（test_talk_pools_index）
===================================================================
验证无意识与口球守卫（含技艺与口球行为豁免）、CVP 固定权重与多组特殊加成
叠乘等价性、动态未内置 high_* 前提，以及多角色多前提池的 O(1) 剪枝、
等权子组合并与显式 invalidate 契约。
"""

from __future__ import annotations

import random
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, constant_promise
from Script.Design import handle_premise, talk
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import talk_pools, working
from Script.Modules.gameplay_resolution.dialogue_pool import AttrEq
from tests import talk_rows
from tests.fast.base import FastTestCase


class TalkPoolsIndexTest(FastTestCase):
    """口上池声明式门控、无意识/口球守卫、权重折叠与剪枝索引测试。"""

    def setUp(self) -> None:
        """构造玩家与干员角色并隔离显示设置及全局口上池状态。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅", adv=8001)
        self.enterContext(working.based_on(core.state()))
        activity.set_target(0, 1)
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.draw_setting,
                {2: 1, 13: 3, 14: 10, 15: 5},
                clear=False,
            )
        )
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.character_text_version,
                {8001: 1},
                clear=False,
            )
        )
        self.addCleanup(talk_pools.ACTION_POOLS.clear)
        self.addCleanup(talk_pools.invalidate)

    def _assert_parity(
        self,
        character_id: int,
        behavior_id: str,
        seed: int,
        *,
        unconscious_pass_flag: bool = False,
    ) -> None:
        """在相同随机种子下断言口上池与旧版选句输出、缓存子集及 RNG 状态一致。"""
        random.seed(seed)
        legacy_data, legacy_cache = talk.handle_talk_sub(
            character_id,
            behavior_id,
            {},
            unconscious_pass_flag=unconscious_pass_flag,
        )
        legacy_pick = talk.choice_talk_from_talk_data(legacy_data, behavior_id)
        legacy_state = random.getstate()

        random.seed(seed)
        text, tid, common_bid, pool_cache = talk_pools.sample_talk(
            character_id,
            behavior_id,
            {},
            unconscious_pass_flag=unconscious_pass_flag,
        )
        self.assertEqual((text, tid, common_bid), legacy_pick)
        self.assertLessEqual(pool_cache.items(), legacy_cache.items())
        self.assertEqual(random.getstate(), legacy_state)

    def test_unconscious_guard_and_exemptions_parity(self) -> None:
        """无意识状态拦截普通口上、放行 unconscious 前提、平然催眠、pass 标记与技艺标签行为。"""
        bid = constant.Behavior.CHAT
        activity.update_behavior(0, behavior_id=bid)
        unconscious_prem = "test_unconscious_ok"
        rows = (
            talk_rows.row(bid, "普通", premise="high_1&sys_0", cid="u_norm"),
            talk_rows.row(
                bid,
                "无意识专属",
                premise=f"high_1&{unconscious_prem}",
                cid="u_only",
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {unconscious_prem: lambda _cid: 1},
                clear=False,
            ),
            mock.patch.object(
                handle_premise,
                "handle_unconscious_flag_ge_1",
                return_value=1,
            ),
            mock.patch.object(
                handle_premise,
                "handle_unconscious_flag_4",
                return_value=0,
            ),
        ):
            for seed in range(6):
                self._assert_parity(0, bid, seed)
            self.assertEqual(
                talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))[0],
                "无意识专属",
            )
            for seed in range(6):
                self._assert_parity(0, bid, seed, unconscious_pass_flag=True)

            with mock.patch.object(
                handle_premise,
                "handle_unconscious_flag_4",
                return_value=1,
            ):
                for seed in range(6):
                    self._assert_parity(0, bid, seed)

            orig_tag = game_config.config_behavior[bid].tag
            with mock.patch.object(
                game_config.config_behavior[bid],
                "tag",
                f"{orig_tag}技艺",
            ):
                for seed in range(6):
                    self._assert_parity(0, bid, seed)

    def test_gag_guards_and_exempt_behaviors_parity(self) -> None:
        """自身与目标戴口球仅放行对应口球前提口上，口球相关行为豁免拦截。"""
        bid = constant.Behavior.CHAT
        rows = (
            talk_rows.row(bid, "普通", premise="high_1&sys_0", cid="g_norm"),
            talk_rows.row(
                bid,
                "自口球",
                premise="high_1&self_now_gag",
                cid="g_self",
            ),
            talk_rows.row(
                bid,
                "目标口球",
                premise="high_1&target_now_gag",
                cid="g_target",
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {
                    "self_now_gag": lambda _cid: 1,
                    "target_now_gag": lambda _cid: 1,
                },
                clear=False,
            ),
        ):
            activity.update_behavior(0, behavior_id=bid)
            with mock.patch.object(
                handle_premise,
                "handle_self_now_gag",
                side_effect=lambda cid: 1 if cid == 0 else 0,
            ):
                for seed in range(6):
                    self._assert_parity(0, bid, seed)
                self.assertEqual(
                    talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))[0],
                    "自口球",
                )

            with mock.patch.object(
                handle_premise,
                "handle_self_now_gag",
                side_effect=lambda cid: 1 if cid == 1 else 0,
            ):
                for seed in range(6):
                    self._assert_parity(0, bid, seed)
                self.assertEqual(
                    talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))[0],
                    "目标口球",
                )

            for exempt_bid in (
                constant.Behavior.GAG_ON,
                constant.Behavior.GAG_OFF,
                constant.SecondBehavior.GAG,
            ):
                activity.update_behavior(0, behavior_id=exempt_bid)
                with mock.patch.object(
                    handle_premise, "handle_self_now_gag", return_value=1
                ):
                    for seed in range(6):
                        self._assert_parity(0, bid, seed)

    def test_cvp_fixed_weight_dynamic_high_and_special_bonus_stacking(
        self,
    ) -> None:
        """CVP 固定权重裁剪、仅固定权重零权、动态 high_* 与多组特殊加成叠乘与旧版一致。"""
        bid = constant.Behavior.CHAT
        g_sex = constant_promise.Premise.GROUP_SEX_MODE_ON
        g_hotel = constant_promise.Premise.H_IN_LOVE_HOTEL
        rows = (
            talk_rows.row(
                bid,
                "固定权封顶",
                premise="high_1&sys_0&CVP_A1_Weight|0_E_1500",
                cid="w_cap",
            ),
            talk_rows.row(
                bid,
                "固定权下限",
                premise="high_1&sys_0&CVP_A1_Weight|0_E_0",
                cid="w_floor",
            ),
            talk_rows.row(
                bid,
                "仅固定权无效",
                premise="CVP_A1_Weight|0_E_200",
                cid="w_zero",
            ),
            talk_rows.row(
                bid,
                "动态高权",
                premise="high_77&sys_0",
                cid="w_dyn",
            ),
            talk_rows.row(
                bid,
                "双特殊叠乘",
                premise=f"high_2&{g_sex}&{g_hotel}",
                adv_id=8001,
                cid="w_stack",
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {
                    "high_77": lambda _cid: 77,
                    g_sex: lambda _cid: 1,
                    g_hotel: lambda _cid: 1,
                },
                clear=False,
            ),
            mock.patch.object(
                handle_premise, "handle_group_sex_mode_on", return_value=1
            ),
            mock.patch.object(
                handle_premise, "handle_h_in_love_hotel", return_value=1
            ),
        ):
            for seed in range(25):
                self._assert_parity(0, bid, seed)

    def test_multi_character_pruning_subgroup_merge_and_gate_register(
        self,
    ) -> None:
        """多角色池命中三级索引 O(1) 剪枝，被剪枝角色的前提零求值，同权条目合并等权子组。"""
        bid = constant.Behavior.CHAT
        pruned_calls: list[str] = []
        active_calls: list[str] = []

        def make_spy(name: str, bucket: list[str]):
            def _fn(_cid: int) -> int:
                bucket.append(name)
                return 1

            return _fn

        handlers: dict[str, object] = {}
        rows = [
            talk_rows.row(bid, "通用甲", premise="high_1&sys_0", cid="g_1"),
            talk_rows.row(bid, "通用乙", premise="high_1&sys_0", cid="g_2"),
            talk_rows.row(
                bid,
                "阿米娅甲",
                premise="high_2&active_p",
                adv_id=8001,
                cid="a_1",
            ),
            talk_rows.row(
                bid,
                "阿米娅乙",
                premise="high_2&active_p",
                adv_id=8001,
                cid="a_2",
            ),
        ]
        handlers["active_p"] = make_spy("active_p", active_calls)
        for adv in range(9001, 9025):
            pname = f"pruned_p_{adv}"
            handlers[pname] = make_spy(pname, pruned_calls)
            rows.append(
                talk_rows.row(
                    bid,
                    f"他员{adv}",
                    premise=f"high_1&{pname}",
                    adv_id=adv,
                    cid=f"o_{adv}",
                )
            )

        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                constant.handle_premise_data, handlers, clear=False
            ),
        ):
            talk_pools.sample_talk(0, bid, {}, rng=random.Random(2))
            self.assertEqual(pruned_calls, [])
            self.assertEqual(active_calls, ["active_p"])

            pool_obj = talk_pools.get_pool(bid)
            assert pool_obj is not None
            self.assertIsNone(pool_obj._linear)
            self.assertIsNotNone(pool_obj._index)

            by_id = {e.entry_id: e for e in pool_obj.entries}
            self.assertIsInstance(by_id["g_1"].weight, float)
            self.assertEqual(by_id["g_1"].weight, by_id["g_2"].weight)
            self.assertIs(by_id["a_1"].weight, by_id["a_2"].weight)

            talk_pools.register(
                bid,
                500.0,
                lambda _s: "门控插件",
                entry_id="plug_gated",
                source="mod_gate",
                gates=(AttrEq("use_generic_talk", True),),
            )
            talk_pools.invalidate(bid)
            self.assertEqual(
                [(e.entry_id, e.source) for e in pool_obj.entries],
                [("plug_gated", "mod_gate")],
            )
            talk_pools.sample_talk(0, bid, {}, rng=random.Random(3))
            self.assertIn("plug_gated", [e.entry_id for e in pool_obj.entries])

    def test_malformed_cvp_fixed_weight_deferred_to_matching_sample(
        self,
    ) -> None:
        """非活跃角色的非法 CVP 固定权重不中断登记，仅当该行通过门控求权时才报 ValueError。"""
        bid = constant.Behavior.CHAT
        bad_other = talk_rows.row(
            bid,
            "他员异常权重",
            premise="high_1&CVP_A1_Weight|0_E_oops",
            adv_id=9999,
            cid="bad_other",
        )
        ok_row = talk_rows.row(
            bid, "正常通用", premise="high_1&sys_0", cid="ok_row"
        )
        with talk_rows.only(bad_other, ok_row):
            self.assertEqual(talk_pools.register_config_talks(), 2)
            text, tid = talk_pools.sample_talk(
                0, bid, {}, rng=random.Random(1)
            )[:2]
            self.assertEqual((text, tid), ("正常通用", "ok_row"))

        bad_active = talk_rows.row(
            bid,
            "活跃异常权重",
            premise="high_1&CVP_A1_Weight|0_E_oops",
            adv_id=8001,
            cid="bad_active",
        )
        with talk_rows.only(bad_active):
            self.assertEqual(talk_pools.register_config_talks(), 1)
            with self.assertRaises(ValueError):
                talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))
