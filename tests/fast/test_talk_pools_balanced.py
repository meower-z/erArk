"""
行为口上池多标签平衡抽样与原生纸娃娃测试（test_talk_pools_balanced）
==================================================================
验证 high_999 与 CVP_Weight>=999 强制拦截、单句专属 50% 饱和上限、
丰富专属防过惩且纸娃娃优雅退让、纸娃娃各档位（r=3/5/0/10）与通用开关、
特殊情境标签激活与未激活不拆桶，以及外部插件自定义动态权重/标签/分层集成。
"""

from __future__ import annotations

from collections import Counter
import random
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, constant_promise
from Script.Design import handle_premise
from Script.Modules.domains import activity, roster
from Script.Modules.gameplay_resolution import talk_pools, talk_special_bonus
from tests import kernel_data
from Script.Modules.gameplay_resolution.dialogue_pool import PriorityLayer
from Script.Modules.gameplay_resolution.talk_pool_decompose import (
    SPECIAL_TALK_TAGS,
)
from tests import talk_rows
from tests.fast.base import FastTestCase


class TalkPoolsBalancedTest(FastTestCase):
    """验证 erArk talk_pools 迁移至多标签平衡抽样与原生纸娃娃后的全部语义。"""

    def setUp(self) -> None:
        """构造玩家与干员角色并隔离显示设置与全局口上池状态。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅", adv=8001)
        self.enterContext(kernel_data.scratch())
        roster.add_character("0")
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

    def test_intercept_999_overrides_normal_exclusive_and_max_paper_doll(
        self,
    ) -> None:
        """high_999 与 CVP_Weight>=999 在 paper_doll_rate=10 时仍严格拦截全部普通与纸娃娃。"""
        bid = constant.Behavior.CHAT
        for cid, prem in (
            ("int_h999", "high_999&sys_0"),
            ("int_cvp", "high_1&sys_0&CVP_A1_Weight|0_E_999"),
        ):
            with self.subTest(cid=cid):
                rows = (
                    talk_rows.row(bid, "拦截", premise=prem, cid=cid),
                    talk_rows.row(
                        bid,
                        "专属",
                        premise="high_10&sys_0",
                        adv_id=8001,
                        cid="ex",
                    ),
                    talk_rows.row(bid, "通用", premise="high_1&sys_0", cid="g"),
                )
                with (
                    talk_rows.only(*rows),
                    mock.patch.dict(
                        normal_config.system_setting.draw_setting,
                        {13: 10},
                        clear=False,
                    ),
                    mock.patch.dict(
                        game_config.config_talk_common_cid_list_by_type,
                        {bid: ["dummy_common"]},
                        clear=False,
                    ),
                ):
                    rng = random.Random(11)
                    for _ in range(50):
                        text, tid, cbid, _ = talk_pools.sample_talk(
                            0, bid, {}, rng=rng
                        )
                        self.assertEqual((text, tid, cbid), ("拦截", cid, None))

        rows_collide = (
            talk_rows.row(
                bid,
                "专属拦截",
                premise="high_999&sys_0",
                adv_id=8001,
                cid="ex9",
            ),
            talk_rows.row(bid, "通用拦截", premise="high_999&sys_0", cid="g9"),
        )
        with talk_rows.only(*rows_collide):
            rng = random.Random(12)
            ex_hits = sum(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1] == "ex9"
                for _ in range(4000)
            )
            self.assertAlmostEqual(ex_hits / 4000, 10.0 / 11.0, delta=0.025)

        rows_override = (
            talk_rows.row(
                bid,
                "降权覆写",
                premise="high_999&sys_0&CVP_A1_Weight|0_E_10",
                cid="low_ov",
            ),
            talk_rows.row(bid, "普通", premise="high_1&sys_0", cid="norm_g"),
        )
        with talk_rows.only(*rows_override):
            rng = random.Random(13)
            seen = {
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1]
                for _ in range(200)
            }
            self.assertEqual(seen, {"low_ov", "norm_g"})

    def test_single_exclusive_capped_at_half_and_rich_exclusive_unpenalized(
        self,
    ) -> None:
        """单句专属被 50% 硬上限压制；丰富专属不被过惩且纸娃娃 r=3 退让至约 3.75%。"""
        bid = constant.Behavior.CHAT
        generics = tuple(
            talk_rows.row(bid, f"通用{i}", premise="high_1&sys_0", cid=f"g{i}")
            for i in range(10)
        )
        ex1 = talk_rows.row(
            bid, "独句专属", premise="high_1&sys_0", adv_id=8001, cid="ex1"
        )
        with talk_rows.only(ex1, *generics):
            rng = random.Random(21)
            hits = Counter(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1] == "ex1"
                for _ in range(4000)
            )
            self.assertAlmostEqual(hits[True] / 4000, 0.5, delta=0.03)

        ex_many = tuple(
            talk_rows.row(
                bid,
                f"专属{i}",
                premise="high_1&sys_0",
                adv_id=8001,
                cid=f"e{i}",
            )
            for i in range(4)
        )
        with talk_rows.only(*ex_many, *generics):
            rng = random.Random(22)
            hits_no_pd = Counter(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1].startswith("e")
                for _ in range(4000)
            )
            self.assertAlmostEqual(
                hits_no_pd[True] / 4000, 10.0 / 11.0, delta=0.025
            )

        with (
            talk_rows.only(*ex_many, *generics),
            mock.patch.dict(
                game_config.config_talk_common_cid_list_by_type,
                {bid: ["dummy_common"]},
                clear=False,
            ),
        ):
            rng = random.Random(23)
            pd_count = sum(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[2] == bid
                for _ in range(6000)
            )
            self.assertAlmostEqual(pd_count / 6000, 3.0 / 80.0, delta=0.015)

    def test_paper_doll_rates_fallback_and_generic_toggle(self) -> None:
        """无专属时纸娃娃按 r=3(30%)/r=5(50%)/r=0(0%且空池100%回退)工作，关通用则彻底关闭。"""
        bid = constant.Behavior.CHAT
        generics = tuple(
            talk_rows.row(bid, f"通用{i}", premise="high_1&sys_0", cid=f"g{i}")
            for i in range(6)
        )
        with mock.patch.dict(
            game_config.config_talk_common_cid_list_by_type,
            {bid: ["dummy_common"]},
            clear=False,
        ):
            with talk_rows.only(*generics):
                for rate, expected in ((3, 0.3), (5, 0.5), (0, 0.0)):
                    with (
                        self.subTest(rate=rate),
                        mock.patch.dict(
                            normal_config.system_setting.draw_setting,
                            {13: rate},
                            clear=False,
                        ),
                    ):
                        rng = random.Random(30 + rate)
                        pd = sum(
                            talk_pools.sample_talk(0, bid, {}, rng=rng)[2]
                            == bid
                            for _ in range(4000)
                        )
                        if rate == 0:
                            self.assertEqual(pd, 0)
                        else:
                            self.assertAlmostEqual(
                                pd / 4000, expected, delta=0.03
                            )

            with (
                talk_rows.only(),
                mock.patch.dict(
                    normal_config.system_setting.draw_setting,
                    {13: 0, 2: 1},
                    clear=False,
                ),
            ):
                self.assertEqual(
                    talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))[
                        :3
                    ],
                    ("{" + bid + "}", "", bid),
                )

            with (
                talk_rows.only(),
                mock.patch.dict(
                    normal_config.system_setting.draw_setting,
                    {13: 5, 2: 0},
                    clear=False,
                ),
            ):
                self.assertEqual(
                    talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))[
                        :3
                    ],
                    ("", "", None),
                )

    def test_special_tag_active_boosts(self) -> None:
        """激活态特殊标签按倍率建桶并提升抽中概率。"""
        self.assertEqual(
            len(SPECIAL_TALK_TAGS), len(talk_special_bonus.SPECIAL_TALK_GROUPS)
        )
        bid = constant.Behavior.CHAT
        p_bath = constant_promise.Premise.H_IN_BATHROOM

        bath_rows = tuple(
            talk_rows.row(
                bid, f"浴室{i}", premise=f"high_1&{p_bath}", cid=f"b{i}"
            )
            for i in range(4)
        )
        plain_rows = tuple(
            talk_rows.row(bid, f"普通{i}", premise="high_1&sys_0", cid=f"p{i}")
            for i in range(4)
        )
        with (
            talk_rows.only(*bath_rows, *plain_rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {p_bath: lambda _c: 1},
                clear=False,
            ),
            mock.patch.object(
                handle_premise, "handle_h_in_bathroom", return_value=1
            ),
        ):
            rng = random.Random(41)
            bath_hits = sum(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1].startswith("b")
                for _ in range(4000)
            )
            self.assertAlmostEqual(bath_hits / 4000, 5.0 / 6.0, delta=0.03)

    def test_special_tag_inactive_does_not_split(self) -> None:
        """未激活态特殊标签（如非女儿）返回 None 不拆桶，与普通条目等权共享池。"""
        bid = constant.Behavior.CHAT
        p_not_d = constant_promise.Premise.SELF_NOT_PLAYER_DAUGHTER
        plain_rows = tuple(
            talk_rows.row(bid, f"普通{i}", premise="high_1&sys_0", cid=f"p{i}")
            for i in range(4)
        )
        not_d_row = talk_rows.row(
            bid, "非女儿", premise=f"high_1&{p_not_d}", cid="nd0"
        )
        with (
            talk_rows.only(not_d_row, *plain_rows),
            mock.patch.dict(
                constant.handle_premise_data,
                {p_not_d: lambda _c: 1},
                clear=False,
            ),
            mock.patch.object(
                handle_premise, "handle_self_is_player_daughter", return_value=0
            ),
            mock.patch.object(
                handle_premise,
                "handle_target_is_player_daughter",
                return_value=0,
            ),
        ):
            rng = random.Random(42)
            nd_hits = sum(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1] == "nd0"
                for _ in range(4000)
            )
            self.assertAlmostEqual(nd_hits / 4000, 1.0 / 5.0, delta=0.03)

    def test_external_plugin_custom_tag_and_layers_coexist(self) -> None:
        """外部插件可登记自定义动态标签与 INTERCEPT/FALLBACK 分层，重载配置后完整保留。"""
        bid = constant.Behavior.CHAT
        tag = "mod_test:custom_boost"
        talk_pools.ACTION_POOLS.register_tag(
            tag, lambda s: 20.0 if s.target_adv == 8001 else 0.0
        )
        self.addCleanup(talk_pools.ACTION_POOLS.unregister_tag, tag)

        talk_pools.register(
            bid,
            lambda _s: 1.0,
            lambda _s: "插件兜底",
            entry_id="mod:fb",
            source="mod_custom",
            layer=PriorityLayer.FALLBACK,
        )
        talk_pools.register(
            bid,
            lambda s: 1.0 if s.unconscious_pass_flag else 0.0,
            lambda _s: "插件拦截",
            entry_id="mod:int",
            source="mod_custom",
            layer=PriorityLayer.INTERCEPT,
        )
        for i in range(4):
            talk_pools.register(
                bid,
                lambda _s: 1.0,
                lambda _s, k=i: f"插件高权{k}",
                entry_id=f"mod:b{i}",
                source="mod_custom",
                tags=(tag,),
            )

        generics = tuple(
            talk_rows.row(bid, f"通用{i}", premise="high_1&sys_0", cid=f"g{i}")
            for i in range(4)
        )
        with talk_rows.only(*generics):
            talk_pools.register_config_talks()
            self.assertEqual(
                talk_pools.sample_talk(
                    0, bid, {}, unconscious_pass_flag=True, rng=random.Random(1)
                )[:2],
                ("插件拦截", "mod:int"),
            )
            rng = random.Random(51)
            mod_hits = sum(
                talk_pools.sample_talk(0, bid, {}, rng=rng)[1].startswith(
                    "mod:"
                )
                for _ in range(4000)
            )
            self.assertAlmostEqual(mod_hits / 4000, 20.0 / 21.0, delta=0.02)

            talk_pools.invalidate(bid)
            with mock.patch.dict(
                normal_config.system_setting.draw_setting, {2: 0}, clear=False
            ):
                talk_pools.ACTION_POOLS.register_tag(tag, 0.0)
                self.assertEqual(
                    talk_pools.sample_talk(0, bid, {}, rng=random.Random(2))[
                        :2
                    ],
                    ("插件兜底", "mod:fb"),
                )
