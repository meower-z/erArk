"""
存档 v35 升 v36 定点数迁移与 v2 需求默认值解耦测试
================================================
覆盖 migrate_v35_fixed_point 的五域缩放、舍入边界、非缩放字段保护、
异常结构容错，以及 fill_v2_needs 与 needs.DEFAULT 的解耦。
"""

import math
from fractions import Fraction
from typing import Any
from unittest import mock

from Script.Modules.domains import needs
from Script.Modules.save_load import migrate_fixed_point, upgrade
from tests.fast.base import FastTestCase


class SaveV36FixedPointMigrationTest(FastTestCase):
    """验证 v35 定点数迁移函数与 v2 需求补齐的独立性"""

    def test_current_version_is_v36_and_step_registered(self) -> None:
        """v36 启用后 upgrade.CURRENT 为 36，STEPS[35] 指向 migrate_v35_fixed_point"""
        self.assertEqual(upgrade.CURRENT, 36)
        self.assertIs(upgrade.STEPS[35], upgrade.migrate_v35_fixed_point)
        self.assertIn("migrate_v35_fixed_point", upgrade.__all__)

    def test_div_round_half_even_matches_fraction_round(self) -> None:
        """纯整数四舍六入五留双在正负分子分母与半数平局上与 round(Fraction) 完全一致"""
        for a in range(-25, 26):
            for b in (-8, -4, -3, -2, -1, 1, 2, 3, 4, 5, 6, 8):
                self.assertEqual(
                    migrate_fixed_point._div_round_half_even(a, b),
                    round(Fraction(a, b)),
                    (a, b),
                )

    def test_scalar_conversions_ties_bools_and_invalid_values(self) -> None:
        """覆盖整数、浮点、分数、半数留双、负值、非有限浮点、布尔与非法标签"""
        cases: list[tuple[str, Any, Any]] = [
            ("zero_int", 0, 0),
            ("pos_int", 42, 420_000),
            ("neg_int", -7, -70_000),
            ("exact_float", 1.25, 12_500),
            ("neg_float", -0.5, -5_000),
            ("neg_zero_float", -0.0, 0),
            ("binary_float_0_1", 0.1, 1_000),
            ("float_tie_even_down", 0.03125, 312),
            ("float_tie_even_up", 0.09375, 938),
            ("neg_float_tie_even_up", -0.03125, -312),
            ("neg_float_tie_even_down", -0.09375, -938),
            ("frac_npc_tired", {"$frac": "7/72"}, 972),
            ("frac_player_tired", {"$frac": "11/60"}, 1_833),
            ("frac_neg_half", {"$frac": "-1/2"}, -5_000),
            ("frac_one_third", {"$frac": "1/3"}, 3_333),
            ("frac_two_thirds", {"$frac": "2/3"}, 6_667),
            ("frac_neg_two_thirds", {"$frac": "-2/3"}, -6_667),
            ("frac_int_string", {"$frac": "3"}, 30_000),
            ("frac_tie_0_5", {"$frac": "1/20000"}, 0),
            ("frac_tie_1_5", {"$frac": "3/20000"}, 2),
            ("frac_tie_2_5", {"$frac": "5/20000"}, 2),
            ("frac_tie_neg_0_5", {"$frac": "-1/20000"}, 0),
            ("frac_tie_neg_1_5", {"$frac": "-3/20000"}, -2),
            ("frac_tie_neg_2_5", {"$frac": "-5/20000"}, -2),
        ]
        status_in = {name: raw for name, raw, _ in cases}
        doc: dict[str, Any] = {
            "version": 35,
            "clock": 100,
            "characters": {"0": {"data": {"body.status": status_in}}},
            "data": {},
        }
        returned = upgrade.migrate_v35_fixed_point(doc)
        self.assertIs(returned, doc)
        status_out = doc["characters"]["0"]["data"]["body.status"]
        for name, _, expected in cases:
            with self.subTest(name):
                self.assertEqual(status_out[name], expected)
                self.assertIs(type(status_out[name]), int)

        untouched_status: dict[str, Any] = {
            "bool_true": True,
            "bool_false": False,
            "pos_inf": float("inf"),
            "neg_inf": float("-inf"),
            "nan_val": float("nan"),
            "bad_frac_text": {"$frac": "not_a_fraction"},
            "bad_frac_zero_den": {"$frac": "1/0"},
            "non_str_frac": {"$frac": [3, 4]},
            "two_key_frac": {"$frac": "1/2", "extra": 1},
            "none_val": None,
            "str_val": "12",
            "list_val": [1, 2],
        }
        doc_edge: dict[str, Any] = {
            "version": 35,
            "clock": 100,
            "characters": {"0": {"data": {"body.status": untouched_status}}},
            "data": {},
        }
        upgrade.migrate_v35_fixed_point(doc_edge)
        out_edge = doc_edge["characters"]["0"]["data"]["body.status"]
        self.assertIs(out_edge["bool_true"], True)
        self.assertIs(out_edge["bool_false"], False)
        self.assertTrue(math.isinf(out_edge["pos_inf"]))
        self.assertGreater(out_edge["pos_inf"], 0)
        self.assertTrue(math.isinf(out_edge["neg_inf"]))
        self.assertLess(out_edge["neg_inf"], 0)
        self.assertTrue(math.isnan(out_edge["nan_val"]))
        self.assertEqual(out_edge["bad_frac_text"], {"$frac": "not_a_fraction"})
        self.assertEqual(out_edge["bad_frac_zero_den"], {"$frac": "1/0"})
        self.assertEqual(out_edge["non_str_frac"], {"$frac": [3, 4]})
        self.assertEqual(out_edge["two_key_frac"], {"$frac": "1/2", "extra": 1})
        self.assertIsNone(out_edge["none_val"])
        self.assertEqual(out_edge["str_val"], "12")
        self.assertEqual(out_edge["list_val"], [1, 2])

    def test_onstage_and_offstage_all_five_domains_and_exclusions(self) -> None:
        """在编与停放角色的五个连续域均按规缩放，非缩放字段与无关域保持原值"""

        def make_char_data() -> dict[str, Any]:
            return {
                "body.needs": {
                    "tired": {"$frac": "11/60"},
                    "hunger": 240,
                    "urine": 12.5,
                    "milk": {"$frac": "7/72"},
                    "hit": 95,
                    "hit_max": 100,
                    "mana": {"$frac": "1/3"},
                    "mana_max": 80,
                    "sanity": {"$frac": "-1/2"},
                    "sanity_max": 100,
                    "angry": 15,
                    "sleep": 33.25,
                    "desire": 60,
                    "drunk": 4,
                },
                "h.meters": {
                    "eja": {"$frac": "7/72"},
                    "eja_max": 1000,
                    "semen": 88.5,
                    "semen_max": 100,
                    "extra_semen": 25,
                },
                "body.status": {
                    "1": 50,
                    "2": {"$frac": "11/60"},
                    "3": 0.25,
                    "4": True,
                },
                "player.ability": {
                    "follow_count": 3,
                    "jj_size": 2,
                    "hormone": True,
                    "visual": False,
                    "tactile": True,
                    "today_sanity_point_cost": {"$frac": "1/3"},
                    "hypnosis_type": 1,
                    "air_hypnosis_position": ["base", "hall"],
                    "carry_chara_id_in_time_stop": 7,
                    "free_in_time_stop_chara_id": 9,
                },
                "body.dirty": {
                    "absorbed_total_semen": {"$frac": "11/60"},
                    "body_semen": {
                        "1": [{"$frac": "7/72"}, 2, 45],
                        "7": [15, 3, 120],
                        "9": [0.5, 1, 10],
                        "short": [5, 1],
                    },
                    "cloth_semen": {"2": [18, 2, 50]},
                    "cloth_locker_semen": {"3": [9, 1, 9]},
                    "locker_init": True,
                    "body_semen_in_unconscious": [1, 7],
                    "a_clean": 12,
                    "enema_capacity": 40,
                    "semen_flow": [
                        {
                            "source": {"part": 7, "rate": 2},
                            "targets": [
                                {"part": 8, "remaining_volume": 3.25},
                                {
                                    "part": 9,
                                    "remaining_volume": {"$frac": "1/3"},
                                },
                                {"part": 10},
                            ],
                        },
                        {"source": {"part": 1}},
                    ],
                },
                "relations.trust": 12.5,
                "wardrobe.equipment_condition": {"1": 0.75},
            }

        doc: dict[str, Any] = {
            "version": 35,
            "clock": 500,
            "characters": {
                "0": {
                    "action": {"action_id": "kernel.Idle"},
                    "data": make_char_data(),
                },
                "1": {"action": {"action_id": "kernel.Idle"}, "data": {}},
            },
            "data": {
                "roster.offstage": {
                    "12": make_char_data(),
                },
                "economy.supply": {"food": 1.5, "ore": 20},
            },
        }

        upgrade.migrate_v35_fixed_point(doc)

        for label, cdata in (
            ("onstage", doc["characters"]["0"]["data"]),
            ("offstage", doc["data"]["roster.offstage"]["12"]),
        ):
            with self.subTest(label):
                self.assertEqual(
                    cdata["body.needs"],
                    {
                        "tired": 1_833,
                        "hunger": 2_400_000,
                        "urine": 125_000,
                        "milk": 972,
                        "hit": 950_000,
                        "hit_max": 100,
                        "mana": 3_333,
                        "mana_max": 80,
                        "sanity": -5_000,
                        "sanity_max": 100,
                        "angry": 15,
                        "sleep": 332_500,
                        "desire": 60,
                        "drunk": 40_000,
                    },
                )
                self.assertEqual(
                    cdata["h.meters"],
                    {
                        "eja": 972,
                        "eja_max": 1000,
                        "semen": 885_000,
                        "semen_max": 100,
                        "extra_semen": 25,
                    },
                )
                self.assertEqual(
                    cdata["body.status"],
                    {"1": 500_000, "2": 1_833, "3": 2_500, "4": True},
                )
                self.assertIs(cdata["body.status"]["4"], True)
                self.assertEqual(
                    cdata["player.ability"],
                    {
                        "follow_count": 3,
                        "jj_size": 2,
                        "hormone": True,
                        "visual": False,
                        "tactile": True,
                        "today_sanity_point_cost": 3_333,
                        "hypnosis_type": 1,
                        "air_hypnosis_position": ["base", "hall"],
                        "carry_chara_id_in_time_stop": 7,
                        "free_in_time_stop_chara_id": 9,
                    },
                )
                dirty = cdata["body.dirty"]
                self.assertEqual(dirty["absorbed_total_semen"], 1_833)
                self.assertEqual(
                    dirty["body_semen"],
                    {
                        "1": [972, 2, 45],
                        "7": [150_000, 3, 120],
                        "9": [5_000, 1, 10],
                        "short": [5, 1],
                    },
                )
                self.assertEqual(dirty["cloth_semen"], {"2": [18, 2, 50]})
                self.assertEqual(dirty["cloth_locker_semen"], {"3": [9, 1, 9]})
                self.assertIs(dirty["locker_init"], True)
                self.assertEqual(dirty["body_semen_in_unconscious"], [1, 7])
                self.assertEqual(dirty["a_clean"], 12)
                self.assertEqual(dirty["enema_capacity"], 40)
                self.assertEqual(
                    dirty["semen_flow"],
                    [
                        {
                            "source": {"part": 7, "rate": 2},
                            "targets": [
                                {"part": 8, "remaining_volume": 32_500},
                                {"part": 9, "remaining_volume": 3_333},
                                {"part": 10},
                            ],
                        },
                        {"source": {"part": 1}},
                    ],
                )
                self.assertEqual(cdata["relations.trust"], 12.5)
                self.assertEqual(
                    cdata["wardrobe.equipment_condition"], {"1": 0.75}
                )

        self.assertEqual(doc["characters"]["1"]["data"], {})
        self.assertEqual(
            doc["data"]["economy.supply"], {"food": 1.5, "ore": 20}
        )

    def test_malformed_containers_are_ignored_safely(self) -> None:
        """缺失或类型损坏的容器不会触发异常，交由后续解码与校验拒绝"""
        samples: list[dict[str, Any]] = [
            {},
            {"characters": None, "data": None},
            {
                "characters": {"0": "bad", "1": {"data": "bad"}},
                "data": {"roster.offstage": "bad"},
            },
            {
                "characters": {
                    "0": {
                        "data": {
                            "body.needs": "bad",
                            "h.meters": [],
                            "body.status": 1,
                            "player.ability": None,
                            "body.dirty": {
                                "body_semen": "bad",
                                "semen_flow": [
                                    "bad",
                                    {"targets": "bad"},
                                    {"targets": ["bad"]},
                                ],
                            },
                        }
                    }
                },
                "data": {"roster.offstage": {"2": "bad"}},
            },
        ]
        for idx, sample in enumerate(samples):
            with self.subTest(idx):
                self.assertIs(upgrade.migrate_v35_fixed_point(sample), sample)

    def test_fill_v2_needs_uses_unscaled_zero_independent_of_needs_default(
        self,
    ) -> None:
        """fill_v2_needs 使用字面量 0，不受 needs.DEFAULT 缩放变化影响且保留既有值"""
        scaled_default = {
            key: (2_400_000 if key == "hunger" else 990_000)
            for key in needs.DEFAULT
        }
        v2_doc: dict[str, Any] = {
            "version": 2,
            "clock": 10,
            "characters": {
                "0": {
                    "data": {
                        "body.needs": {
                            "tired": 5,
                            "hunger": 180,
                            "urine": 2,
                            "milk": 0,
                            "hit": 42,
                        }
                    }
                },
                "1": {"data": {}},
            },
            "data": {
                "roster.offstage": {
                    "7": {
                        "body.needs": {
                            "tired": {"$frac": "7/72"},
                            "hunger": 200,
                            "urine": 0,
                            "milk": 1,
                        }
                    }
                }
            },
        }
        with mock.patch.object(needs, "DEFAULT", scaled_default):
            out = upgrade.fill_v2_needs(v2_doc)

        self.assertIs(out, v2_doc)
        expected_zero_fields = {
            stat: 0 for stat in upgrade.PICKLED_NEEDS.values()
        }
        self.assertEqual(
            v2_doc["characters"]["0"]["data"]["body.needs"],
            {
                **expected_zero_fields,
                "tired": 5,
                "hunger": 180,
                "urine": 2,
                "milk": 0,
                "hit": 42,
            },
        )
        self.assertEqual(v2_doc["characters"]["1"]["data"], {})
        self.assertEqual(
            v2_doc["data"]["roster.offstage"]["7"]["body.needs"],
            {
                **expected_zero_fields,
                "tired": {"$frac": "7/72"},
                "hunger": 200,
                "urine": 0,
                "milk": 1,
            },
        )
