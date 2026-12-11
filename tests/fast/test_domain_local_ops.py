# -*- coding: UTF-8 -*-
"""
高频领域账本的局部持久化读写测试
================================
验证 relations、library、history、maintenance、kitchen 与 economy 的单键局部读写、
空写跳过、稀疏借阅清理及嵌套映射结构共享。
"""

from collections.abc import Mapping
from types import SimpleNamespace
from typing import cast
from unittest import mock

from immutables import Map

from Script.Config import game_config
from Script.Core import game_type, save_handle
from Script.Kernel import state as kernel_state
from Script.Modules.domains import (
    economy,
    history,
    kitchen,
    library,
    maintenance,
    relations,
)
from Script.Modules.domains import _store
from tests import kernel_data
from Script.Modules.save_load import upgrade
from tests.fast.base import FastTestCase


def _make_food(name: str, recipe: int, quality: int = 4) -> game_type.Food:
    """
    构造一份用于食堂局部更新测试的食物对象
    Keyword arguments:
    name -- 食物名称
    recipe -- 食谱编号
    quality -- 品质，默认为 4
    Return arguments:
    game_type.Food -- 食物对象
    """
    item = game_type.Food()
    item.name = name
    item.recipe = recipe
    item.quality = quality
    return item


class DomainLocalOpsTest(FastTestCase):
    """验证高频领域账本的单键局部持久化读写与结构共享"""

    def setUp(self) -> None:
        """以当前 GameState 为底开启缓冲区"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(kernel_data.scratch())

    def test_relations_single_item_ops_and_noop_skip(self) -> None:
        """favor/ensure_favor/set_favor/add_favor 与 CharaKey.set_item 单键读写及同值跳过"""
        self.assertEqual(relations.favor(1, 0), 0)
        relations.ensure_favor(1, 0)
        self.assertEqual(relations.favorability(1), {0: 0})
        with mock.patch.object(
            _store, "set_family_entry", wraps=_store.set_family_entry
        ) as set_entry:
            relations.ensure_favor(1, 0)
            relations.set_favor(1, 0, 0)
            self.assertEqual(set_entry.call_count, 0)

        relations.set_favor(1, 2, 35)
        self.assertEqual(relations.favor(1, 2), 35)
        self.assertEqual(relations.favor(1, 0), 0)
        self.assertTrue(
            kernel_state.is_persistent_map(
                _store.get("1", relations.favorability.key)
            )
        )

        self.assertEqual(relations.add_favor(1, 2, 99990, cap=100000), 100000)
        self.assertEqual(relations.favor(1, 2), 100000)
        with mock.patch.object(
            _store, "set_family_entry", wraps=_store.set_family_entry
        ) as set_entry:
            self.assertEqual(relations.add_favor(1, 2, 50, cap=100000), 100000)
            self.assertEqual(set_entry.call_count, 0)

        with mock.patch.object(
            _store, "set_family_entry", wraps=_store.set_family_entry
        ) as set_entry:
            relations.favorability.set_item(1, 2, 100000)
            self.assertEqual(set_entry.call_count, 0)
            relations.favorability.set_item(1, 3, 12)
            self.assertEqual(set_entry.call_count, 1)
        self.assertEqual(relations.favorability(1), {0: 0, 2: 100000, 3: 12})

        with self.assertRaises(TypeError):
            relations.favorability.set_item(1, [1, 2], 5)
        with self.assertRaises(TypeError):
            relations.favorability.set_item(1, True, 5)

    def test_library_sparse_holders_and_legacy_cleanup(self) -> None:
        """base.book_holders 仅稀疏保存已借出书籍；归还删键；读档清理遗留 FREE 与配置外书号"""
        first_book, second_book = list(game_config.config_book)[:2]
        self.assertEqual(library.holder(first_book), library.FREE)
        self.assertEqual(_store.get(None, library.HOLDERS), Map())

        with mock.patch.object(_store, "put", wraps=_store.put) as put:
            library.set_holder(first_book, library.FREE)
            self.assertEqual(put.call_count, 0)

        library.set_holder(first_book, 5)
        library.set_holder(second_book, 0)
        stored = cast(Mapping[str, int], _store.get(None, library.HOLDERS))
        self.assertTrue(kernel_state.is_persistent_map(stored))
        self.assertEqual(
            dict(stored), {str(first_book): 5, str(second_book): 0}
        )
        self.assertEqual(library.holder(first_book), 5)
        self.assertEqual(library.holder(second_book), 0)

        with mock.patch.object(_store, "put", wraps=_store.put) as put:
            library.set_holder(first_book, 5)
            self.assertEqual(put.call_count, 0)

        library.set_holder(first_book, library.FREE)
        stored_after = cast(
            Mapping[str, int], _store.get(None, library.HOLDERS)
        )
        self.assertEqual(dict(stored_after), {str(second_book): 0})
        self.assertEqual(library.holder(first_book), library.FREE)
        self.assertEqual(list(library.holders()), list(game_config.config_book))

        _store.put(
            None,
            library.HOLDERS,
            kernel_state.frozen_data(
                {str(first_book): library.FREE, str(second_book): 7}
            ),
        )
        self.assertEqual(
            library.adopt_old_save(
                {"rhodes_island": SimpleNamespace()}, upgrade.CURRENT
            ),
            0,
        )
        self.assertEqual(
            dict(cast(Mapping[str, int], _store.get(None, library.HOLDERS))),
            {str(second_book): 7},
        )

        unknown_book = max(game_config.config_book) + 999
        _store.put(
            None,
            library.HOLDERS,
            kernel_state.frozen_data(
                {
                    str(first_book): library.FREE,
                    str(second_book): 7,
                    str(unknown_book): library.FREE,
                }
            ),
        )
        self.assertIn(unknown_book, library.holders())
        self.assertEqual(library.holder(first_book), library.FREE)
        dropped = save_handle._drop_unknown_books({"character_data": {}})
        self.assertEqual(dropped, 1)
        cleaned = cast(Mapping[str, int], _store.get(None, library.HOLDERS))
        self.assertEqual(dict(cleaned), {str(second_book): 7})

        library.remap({7: 70})
        self.assertEqual(library.holder(second_book), 70)
        self.assertEqual(
            dict(cast(Mapping[str, int], _store.get(None, library.HOLDERS))),
            {str(second_book): 70},
        )

    def test_history_incremental_map_and_noop_skip(self) -> None:
        """history.trigger / trigger_today 产出持久化 Map 且重复触发跳过写入"""
        history.trigger("ev_a")
        history.trigger_today("ev_a")
        self.assertTrue(
            kernel_state.is_persistent_map(_store.get(None, history.TRIGGERED))
        )
        self.assertTrue(
            kernel_state.is_persistent_map(_store.get(None, history.TODAY))
        )
        with mock.patch.object(_store, "put", wraps=_store.put) as put:
            history.trigger("ev_a")
            history.trigger_today("ev_a")
            self.assertEqual(put.call_count, 0)
        history.trigger("ev_b")
        self.assertEqual(history.triggered_ids(), {"ev_a", "ev_b"})
        history.clear_today()
        self.assertIs(_store.get(None, history.TODAY), kernel_state.EMPTY_DATA)

    def test_maintenance_local_ops_and_single_readers(self) -> None:
        """maintenance 单键读写与删除走持久化 Map 局部更新，同值与缺键删除不触发写入"""
        maintenance.set_damage("区域A", 2)
        maintenance.set_place(5, "区域A")
        maintenance.set_repair(7, 9)
        maintenance.set_setting(3, 1)
        self.assertEqual(maintenance.damage_of("区域A"), 2)
        self.assertEqual(maintenance.damage_of("缺失区域"), 0)
        self.assertEqual(maintenance.place_of(5), "区域A")
        self.assertEqual(maintenance.repair_of(7), 9)
        self.assertIsNone(maintenance.repair_of(8))
        self.assertTrue(maintenance.has_setting(3))
        self.assertFalse(maintenance.has_setting(99))
        self.assertEqual(maintenance.setting(3, 0), 1)
        self.assertEqual(maintenance.setting(99, 4), 4)
        for key in (
            maintenance.DAMAGE,
            maintenance.PLACES,
            maintenance.REPAIRS,
            maintenance.SETTING,
        ):
            self.assertTrue(
                kernel_state.is_persistent_map(_store.get(None, key))
            )

        with mock.patch.object(_store, "put", wraps=_store.put) as put:
            maintenance.set_damage("区域A", 2)
            maintenance.set_damage("缺失区域", 0)
            maintenance.set_place(5, "区域A")
            maintenance.drop_place(99)
            maintenance.set_repair(7, 9)
            maintenance.drop_repair(99)
            maintenance.set_setting(3, 1)
            self.assertEqual(put.call_count, 0)

        maintenance.set_damage("区域A", 0)
        maintenance.drop_place(5)
        maintenance.drop_repair(7)
        self.assertEqual(maintenance.damage_of("区域A"), 0)
        self.assertIsNone(maintenance.place_of(5))
        self.assertIsNone(maintenance.repair_of(7))

    def test_kitchen_nested_structural_sharing(self) -> None:
        """食堂上架与取餐仅更新目标食谱分支，未改动食谱货架保持同一 Map 对象"""
        first = _make_food("甲餐", 1)
        second = _make_food("乙餐", 2)
        kitchen.stock("1", first)
        kitchen.stock("2", second)
        before = cast(
            Mapping[str, Mapping[str, object]], _store.get(None, kitchen.KEY)
        )
        self.assertTrue(kernel_state.is_persistent_map(before))
        self.assertTrue(kernel_state.is_persistent_map(before["1"]))
        self.assertTrue(kernel_state.is_persistent_map(before["2"]))

        third = _make_food("甲餐二号", 1)
        kitchen.stock("1", third)
        after_stock = cast(
            Mapping[str, Mapping[str, object]], _store.get(None, kitchen.KEY)
        )
        self.assertTrue(kernel_state.same_map(after_stock["2"], before["2"]))

        taken = kitchen.take("1", str(first.uid))
        self.assertEqual(taken.uid, first.uid)
        after_take = cast(
            Mapping[str, Mapping[str, object]], _store.get(None, kitchen.KEY)
        )
        self.assertTrue(kernel_state.same_map(after_take["2"], before["2"]))
        self.assertNotIn(str(first.uid), after_take["1"])
        self.assertIn(str(third.uid), after_take["1"])

        kitchen.take("1", str(third.uid))
        empty_shelf = cast(
            Mapping[str, Mapping[str, object]], _store.get(None, kitchen.KEY)
        )
        self.assertTrue(kernel_state.is_persistent_map(empty_shelf["1"]))
        self.assertEqual(empty_shelf["1"], Map())
        self.assertTrue(kernel_state.same_map(empty_shelf["2"], before["2"]))

    def test_economy_shelves_three_level_structural_sharing(self) -> None:
        """商店货架 take 仅更新目标商店与目标食谱两层，未改动商店与未改动食谱保持同一 Map 对象"""
        recipe_a, recipe_b = [
            str(r) for r in list(game_config.config_recipes)[:2]
        ]
        uid_a = "00000000-0000-0000-0000-000000000001"
        uid_b = "00000000-0000-0000-0000-000000000002"
        uid_other = "00000000-0000-0000-0000-000000000003"
        economy.stock(1, {recipe_a: {uid_a: 5}, recipe_b: {uid_b: 6}})
        economy.stock(economy.STALL, {recipe_a: {uid_other: 4}})

        before = cast(
            Mapping[str, Mapping[str, Mapping[str, int]]],
            _store.get(None, economy.SHELVES),
        )
        self.assertTrue(kernel_state.is_persistent_map(before))
        self.assertTrue(kernel_state.is_persistent_map(before["1"]))
        self.assertTrue(kernel_state.is_persistent_map(before["1"][recipe_b]))
        self.assertTrue(kernel_state.is_persistent_map(before[economy.STALL]))

        taken = economy.take(1, recipe_a, uid_a)
        assert taken is not None
        self.assertEqual((str(taken.uid), taken.quality), (uid_a, 5))

        after = cast(
            Mapping[str, Mapping[str, Mapping[str, int]]],
            _store.get(None, economy.SHELVES),
        )
        self.assertTrue(
            kernel_state.same_map(after[economy.STALL], before[economy.STALL])
        )
        self.assertTrue(
            kernel_state.same_map(after["1"][recipe_b], before["1"][recipe_b])
        )
        self.assertTrue(kernel_state.is_persistent_map(after["1"][recipe_a]))
        self.assertEqual(after["1"][recipe_a], Map())

        with mock.patch.object(_store, "put", wraps=_store.put) as put:
            self.assertIsNone(economy.take(1, recipe_a, uid_a))
            self.assertEqual(put.call_count, 0)
