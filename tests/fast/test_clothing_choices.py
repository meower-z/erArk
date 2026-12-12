import random
from unittest import mock

from Script.Config import game_config
from Script.Design import attr_calculation, clothing
from Script.Modules.domains import player_collection, wardrobe
from tests import chara_abilities, kernel_data
from tests.fast.base import FastTestCase


class ClothingChoicesTest(FastTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0)
        self.world.chara(1, adv=42, naked=True)
        self.enterContext(
            mock.patch.object(game_config, "config_clothing_tem", {})
        )
        self.enterContext(
            mock.patch.object(game_config, "clothing_choices", None)
        )

    def test_draws_keep_order_after_same_size_reload(self) -> None:
        rows = [
            dict(
                cid=part * 100 + suffix, clothing_type=part, npc=owner, tag=tag
            )
            for part in (6, 9, 10)
            for suffix, owner, tag in (
                (8, 42, 0),
                (7, 0, 0),
                (6, 77, 0),
                (5, 42, 0),
                (4, 0, 0),
                (3, 0, 2),
                (2, 42, 2),
                (1, 42, 6),
            )
        ]
        with mock.patch.object(
            game_config, "config_data", {"ClothingTem": {"data": rows}}
        ):
            rows[0]["npc"] = 77
            game_config.load_clothing_tem()
            rows[0] = dict(rows[0], npc=42)
            game_config.load_clothing_tem()

        kernel_data.put(player_collection.init_zero)
        kernel_data.put(player_collection.set_bonus, 102, True)
        expected = random.Random(314)
        random.seed(314)
        with (
            mock.patch.object(
                attr_calculation, "get_character_fall_level", return_value=2
            ),
            mock.patch.object(
                game_config, "config_clothing_tem", mock.NonCallableMock()
            ),
            kernel_data.writing(),
        ):
            for _ in range(32):
                self.assertEqual(
                    clothing.get_random_underwear(),
                    (
                        expected.choice(range(608, 600, -1)),
                        expected.choice(range(908, 900, -1)),
                    ),
                )
                for part in (6, 9):
                    wardrobe.set_part(1, "cloth_wear", part, [])
                clothing.get_underwear(1)
                clothing.get_socks(1)
                wear = wardrobe.of(1).cloth_wear
                for part, candidates in (
                    (6, [608, 607, 605, 604, 603, 602]),
                    (9, [908, 907, 905, 904, 903, 902]),
                    (10, [1008, 1007, 1005, 1004, 1003, 1002, 1001]),
                ):
                    self.assertEqual(
                        list(wear[part]), [expected.choice(candidates)]
                    )
        self.assertEqual(random.getstate(), expected.getstate())

    def test_empty_draws_keep_prior_effects(self) -> None:
        rows = [dict(cid=601, clothing_type=6, npc=0, tag=0)]
        with mock.patch.object(
            game_config, "config_data", {"ClothingTem": {"data": rows}}
        ):
            game_config.load_clothing_tem()

        expected = random.Random()
        expected.setstate(random.getstate())
        expected.choice([601])
        with self.assertRaises(IndexError):
            clothing.get_random_underwear()
        self.assertEqual(random.getstate(), expected.getstate())

        chara_abilities.talent(1)[102] = 1
        with kernel_data.writing():
            wardrobe.set_part(1, "cloth_wear", 10, [1001])
            with self.assertRaises(IndexError):
                clothing.get_socks(1)
            self.assertFalse(wardrobe.of(1).cloth_wear[10])
            clothing.get_underwear(1, part_flag=2)
            with self.assertRaises(IndexError):
                clothing.get_underwear(1)
