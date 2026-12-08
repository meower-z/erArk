"""
行为口上池自适应门控索引与守卫快速测试（test_talk_pools_index）
=============================================================
验证无意识与口球守卫（含技艺与口球行为豁免）门控候选集与旧版一致、
CVP 固定权重截断与动态 high_* 及多特殊标签叠乘、多角色池 O(1) 剪枝、
等权子组合并与索引/线性平衡抽样逐种子等价。
"""

from __future__ import annotations

import random
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, constant_promise
from Script.Design import handle_premise, talk
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import talk_pools
from plugins import working_buffer as working
from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrEq,
    DialoguePool,
    PriorityLayer,
)
from Script.Modules.gameplay_resolution.talk_pool_decompose import (
    EXCLUSIVE_TAG,
    decompose_config_talk,
)
from tests import talk_rows
from tests.fast.base import FastTestCase


class TalkPoolsIndexTest(FastTestCase):
    """口上池声明式门控、无意识/口球守卫、标签拆解与剪枝索引测试。"""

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

    def _assert_gate_filtering_parity(
        self,
        character_id: int,
        behavior_id: str,
        *,
        unconscious_pass_flag: bool = False,
    ) -> None:
        """断言口上池与旧版 handle_talk_sub 的候选集与前提缓存子集完全一致。"""
        legacy_data, legacy_cache = talk.handle_talk_sub(
            character_id,
            behavior_id,
            {},
            unconscious_pass_flag=unconscious_pass_flag,
        )
        legacy_cids = {cid for cids in legacy_data.values() for cid in cids}
        seen: set[str] = set()
        for seed in range(25):
            text, tid, cbid, pool_cache = talk_pools.sample_talk(
                character_id,
                behavior_id,
                {},
                unconscious_pass_flag=unconscious_pass_flag,
                rng=random.Random(seed),
            )
            self.assertIsNone(cbid)
            self.assertLessEqual(pool_cache.items(), legacy_cache.items())
            if legacy_cids:
                self.assertIn(tid, legacy_cids)
                self.assertTrue(text)
                seen.add(tid)
            else:
                self.assertEqual((text, tid), ("", ""))
        self.assertEqual(seen, legacy_cids)

    def test_unconscious_guard_and_exemptions_filtering(self) -> None:
        """无意识状态拦截普通口上、放行 unconscious 前提、平然催眠、pass 标记与技艺标签行为。"""
        bid = constant.Behavior.CHAT
        activity.update_behavior(0, behavior_id=bid)
        unconscious_prem = "test_unconscious_ok"
        row = talk_rows.row
        rows = (
            row(bid, "普通", premise="high_1&sys_0", cid="u_norm"),
            row(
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
                handle_premise, "handle_unconscious_flag_ge_1", return_value=1
            ),
            mock.patch.object(
                handle_premise, "handle_unconscious_flag_4", return_value=0
            ),
        ):
            self._assert_gate_filtering_parity(0, bid)
            self.assertEqual(
                talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))[0],
                "无意识专属",
            )
            self._assert_gate_filtering_parity(
                0, bid, unconscious_pass_flag=True
            )
            with mock.patch.object(
                handle_premise, "handle_unconscious_flag_4", return_value=1
            ):
                self._assert_gate_filtering_parity(0, bid)
            orig_tag = game_config.config_behavior[bid].tag
            with mock.patch.object(
                game_config.config_behavior[bid], "tag", f"{orig_tag}技艺"
            ):
                self._assert_gate_filtering_parity(0, bid)

    def test_gag_guards_and_exempt_behaviors_filtering(self) -> None:
        """自身与目标戴口球仅放行对应口球前提口上，口球相关行为豁免拦截。"""
        bid, row = constant.Behavior.CHAT, talk_rows.row
        rows = (
            row(bid, "普通", premise="high_1&sys_0", cid="g_norm"),
            row(bid, "自口球", premise="high_1&self_now_gag", cid="g_self"),
            row(
                bid, "目标口球", premise="high_1&target_now_gag", cid="g_target"
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {"self_now_gag": lambda _c: 1, "target_now_gag": lambda _c: 1},
                clear=False,
            ),
        ):
            activity.update_behavior(0, behavior_id=bid)
            for gag_cid, expected in ((0, "自口球"), (1, "目标口球")):
                with mock.patch.object(
                    handle_premise,
                    "handle_self_now_gag",
                    side_effect=lambda cid, t=gag_cid: 1 if cid == t else 0,
                ):
                    self._assert_gate_filtering_parity(0, bid)
                    self.assertEqual(
                        talk_pools.sample_talk(
                            0, bid, {}, rng=random.Random(1)
                        )[0],
                        expected,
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
                    self._assert_gate_filtering_parity(0, bid)

    def test_cvp_fixed_weight_dynamic_high_and_special_tag_decompose(
        self,
    ) -> None:
        """CVP 固定权重映射拦截/下限/零权、动态 high_* 与多组特殊标签拆解准确。"""
        g_sex = constant_promise.Premise.GROUP_SEX_MODE_ON
        g_hotel = constant_promise.Premise.H_IN_LOVE_HOTEL

        d_cap = decompose_config_talk(
            0, 1, frozenset({"high_1", "sys_0", "CVP_A1_Weight|0_E_1500"})
        )
        self.assertEqual(d_cap.weight, 999.0)
        self.assertEqual(d_cap.layer, PriorityLayer.INTERCEPT)

        d_floor = decompose_config_talk(
            0, 1, frozenset({"high_1", "sys_0", "CVP_A1_Weight|0_E_0"})
        )
        self.assertEqual(d_floor.weight, 1.0)
        self.assertEqual(d_floor.layer, PriorityLayer.NORMAL)

        d_zero = decompose_config_talk(
            0, 1, frozenset({"CVP_A1_Weight|0_E_200"})
        )
        self.assertEqual(d_zero.weight, 0.0)

        d_stack = decompose_config_talk(
            8001, 1, frozenset({"high_2", g_sex, g_hotel})
        )
        self.assertEqual(d_stack.weight, 4.0)
        self.assertEqual(
            d_stack.tags,
            frozenset(
                {EXCLUSIVE_TAG, "special:group_sex", "special:love_hotel"}
            ),
        )

        bid, row = constant.Behavior.CHAT, talk_rows.row
        rows = (
            row(bid, "动态高权", premise="high_77&sys_0", cid="w_dyn"),
            row(
                bid,
                "固定权下限",
                premise="high_1&sys_0&CVP_A1_Weight|0_E_0",
                cid="w_fl",
            ),
            row(
                bid, "仅固定权无效", premise="CVP_A1_Weight|0_E_200", cid="w_z"
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {"high_77": lambda _cid: 77},
                clear=False,
            ),
        ):
            rng = random.Random(7)
            picks = [
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1]
                for _ in range(200)
            ]
            self.assertNotIn("w_z", picks)
            self.assertGreater(picks.count("w_dyn"), 185)

    def test_multi_character_pruning_subgroup_merge_and_gate_register(
        self,
    ) -> None:
        """多角色池命中三级索引 O(1) 剪枝，被剪枝角色前提零求值，同权专属条目合并子组。"""
        bid = constant.Behavior.CHAT
        pruned_calls: list[str] = []
        active_calls: list[str] = []

        def make_spy(name: str, bucket: list[str]):
            def _fn(_cid: int) -> int:
                bucket.append(name)
                return 1

            return _fn

        handlers: dict[str, object] = {}
        row = talk_rows.row
        rows = [
            row(bid, f"通用{i}", premise="high_1&sys_0", cid=f"g_{i}")
            for i in (1, 2)
        ] + [
            row(
                bid,
                f"阿米娅{i}",
                premise="high_2&active_p",
                adv_id=8001,
                cid=f"a_{i}",
            )
            for i in (1, 2)
        ]
        handlers["active_p"] = make_spy("active_p", active_calls)
        for adv in range(9001, 9025):
            pname = f"pruned_p_{adv}"
            handlers[pname] = make_spy(pname, pruned_calls)
            rows.append(
                row(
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
            self.assertIsInstance(by_id["a_1"].weight, float)
            self.assertEqual(by_id["a_1"].weight, by_id["a_2"].weight)
            self.assertEqual(by_id["a_1"].tags, frozenset({EXCLUSIVE_TAG}))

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
        bid, bad_p = constant.Behavior.CHAT, "high_1&CVP_A1_Weight|0_E_oops"
        bad_other = talk_rows.row(bid, "他员异常", premise=bad_p, adv_id=9999)
        ok_row = talk_rows.row(
            bid, "正常通用", premise="high_1&sys_0", cid="ok_row"
        )
        with talk_rows.only(bad_other, ok_row):
            self.assertEqual(talk_pools.register_config_talks(), 2)
            text, tid = talk_pools.sample_talk(
                0, bid, {}, rng=random.Random(1)
            )[:2]
            self.assertEqual((text, tid), ("正常通用", "ok_row"))

        bad_active = talk_rows.row(bid, "活跃异常", premise=bad_p, adv_id=8001)
        with talk_rows.only(bad_active):
            self.assertEqual(talk_pools.register_config_talks(), 1)
            with self.assertRaises(ValueError):
                talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))

    def test_indexed_vs_linear_balanced_equivalence_on_talk_snapshot(
        self,
    ) -> None:
        """真实 TalkSnapshot 上，线性快路径与自适应索引路径平衡抽样逐种子完全一致。"""
        bid = constant.Behavior.CHAT
        snap = talk_pools.build_talk_snapshot(0, bid, {})
        lin: DialoguePool[talk_pools.TalkSnapshot, str] = DialoguePool(
            "lin_t", tag_registry=talk_pools.ACTION_POOLS.tag_registry
        )
        idx: DialoguePool[talk_pools.TalkSnapshot, str] = DialoguePool(
            "idx_t", tag_registry=talk_pools.ACTION_POOLS.tag_registry
        )
        specs = (
            ("g1", 2.0, PriorityLayer.NORMAL, (), False),
            ("e1", 3.0, PriorityLayer.NORMAL, (EXCLUSIVE_TAG,), False),
            ("pd", 1.0, PriorityLayer.NORMAL, ("paper_doll",), True),
            ("fb", 1.0, PriorityLayer.FALLBACK, (), True),
        )
        for p in (lin, idx):
            for eid, w, layer, tags, fs in specs:
                p.register(
                    lambda _s, v=w: v,
                    lambda _s, t=eid: t,
                    entry_id=eid,
                    layer=layer,
                    tags=tags,
                    full_saturation=fs,
                )
        idx.register(
            1.0,
            lambda _s: "off",
            entry_id="off",
            gates=(AttrEq("use_generic_talk", False),),
        )
        for seed in range(25):
            self.assertEqual(
                lin.sample_balanced_match(snap, random.Random(seed)),
                idx.sample_balanced_match(snap, random.Random(seed)),
            )
        self.assertIsNotNone(lin._linear)
        self.assertIsNotNone(idx._index)
