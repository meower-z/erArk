"""食堂插件的依赖关系、有序索引、旧档迁移、关闭降级与停放存档测试。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
import random
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from plugins import canteen, hunger as hunger_plugin, premise_registry
from Script.Config import game_config
from Script.Core import constant, constant_promise, game_type
from Script.Design import handle_premise, map_handle
from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus
from Script.Modules.domains import (
    _store,
    action_info,
    activity,
    economy,
    inventory,
)
from Script.Modules.domains import flags, kitchen
from Script.Modules.gameplay_resolution import (
    canteen_service,
    instruct_filter,
    npc_starters,
)
from Script.Modules.npc_action_choice import choice
from Script.Modules.plugins import (
    ManifestCatalog,
    PluginSelection,
    discover_plugins,
)
from Script.Modules.save_load import (
    kernel_state,
    plugin_migrations,
    plugin_saves,
)
from Script.StateMachine import default as state_machine_default
from Script.System.Cooking_System import cooking
from Script.System.Instruct_System import handle_instruct
from tests import hunger_level as hunger, kernel_data
from tests.fast.base import FastTestCase
from tests.step_oracle_projections import (
    CANTEEN_ITEMS_KEY,
    CANTEEN_SOLD_OUT_KEY,
    project_global_mapping,
)

UID_A = "00000000-0000-0000-0000-00000000000a"
UID_B = "00000000-0000-0000-0000-00000000000b"
UID_C = "00000000-0000-0000-0000-00000000000c"
UID_D = "00000000-0000-0000-0000-00000000000d"
UID_E = "00000000-0000-0000-0000-00000000000e"


def _record(quality: int, maker: str = "") -> canteen.Record:
    return ("", "饭", quality, maker, 1, 0, 0, 0, 0)


def _food(recipe: int) -> game_type.Food:
    food = game_type.Food()
    food.name = "饭"
    food.recipe = recipe
    food.quality = 3
    return food


def _closed() -> Any:
    return mock.patch.object(contract, "active_plugin", return_value=None)


@contextmanager
def _canteen_premise_closed() -> Generator[None]:
    """模拟食堂插件未挂载时的前提表与活跃插件状态。"""
    name = constant_promise.Premise.CANTEEN_ENABLED
    without = {
        k: v for k, v in constant.handle_premise_data.items() if k != name
    }
    with (
        mock.patch.dict(constant.handle_premise_data, without, clear=True),
        _closed(),
        mock.patch.object(
            handle_premise.premise_registry.core,
            "loaded_plugins",
            return_value=(),
        ),
    ):
        yield


class CanteenPluginTest(FastTestCase):
    """验证食堂插件启用与关闭时的前提、索引、迁移、补货与 NPC 购餐行为。"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.enterContext(kernel_data.scratch())

    def test_dag_auto_enables_hunger_for_canteen(self) -> None:
        """启用 canteen 自动带起依赖 hunger，两者关闭时前提回落为 0。"""
        catalog = ManifestCatalog(discover_plugins())
        on = catalog.resolve_activations(
            PluginSelection(enabled={"canteen": True, "hunger": False})
        )
        self.assertEqual(on["canteen"].state, "explicit_on")
        self.assertEqual(on["hunger"].state, "auto_on")
        self.assertIn("canteen", on["hunger"].required_by)
        off = catalog.resolve_activations(
            PluginSelection(enabled={"canteen": False, "hunger": False})
        )
        self.assertFalse(off["canteen"].is_active)
        self.assertFalse(off["hunger"].is_active)
        self.assertEqual(
            catalog.premise_off_value("canteen", canteen.PREMISE_ENABLED), 0
        )

    def test_premise_enabled_on_and_off(self) -> None:
        """canteen.enabled 前提由食堂插件拥有，启用返 1、关闭返 0。"""
        name = constant_promise.Premise.CANTEEN_ENABLED
        self.assertEqual(name, canteen.PREMISE_ENABLED)
        entry = premise_registry.get_premise(name)
        assert entry is not None
        self.assertEqual(entry.owner, canteen.PLUGIN.id)
        self.assertEqual(handle_premise.handle_premise(name, 0), 1)
        with _canteen_premise_closed():
            self.assertEqual(handle_premise.handle_premise(name, 0), 0)

    def test_buy_food_hidden_in_take_food_area_when_canteen_disabled(
        self,
    ) -> None:
        """食堂关闭时取餐区隐藏 buy_food，共享 in_food_shop/not_in_food_shop 与餐馆小贩不受影响。"""
        self.assertEqual(
            handle_instruct.PANEL_INSTRUCTS[constant.Instruct.BUY_FOOD],
            constant.Panel.FOOD_SHOP,
        )
        buy_premises = constant.instruct_premise_data[
            constant.Instruct.BUY_FOOD
        ]
        self.assertIn(constant_promise.Premise.IN_FOOD_SHOP, buy_premises)
        self.assertIn(
            constant_promise.Premise.NOT_IN_CLOSED_CANTEEN, buy_premises
        )
        take_food = map_handle.get_map_system_path_for_str(
            constant.place_data["Take_Food_Area"][0]
        )
        restaurant = map_handle.get_map_system_path_for_str(
            constant.place_data["Restaurant"][0]
        )
        stall = map_handle.get_map_system_path_for_str(
            constant.place_data["Stall_Vendor"][0]
        )
        dining_hall = map_handle.get_map_system_path_for_str(
            constant.place_data["Dining_hall"][0]
        )

        def can_buy() -> bool:
            return bool(
                instruct_filter.judge_single_instruct_filter(
                    constant.Instruct.BUY_FOOD,
                    {},
                    constant.InstructType.DAILY,
                )[0]
            )

        def check(in_shop: int, not_closed: int, expected: bool) -> None:
            self.assertEqual(
                handle_premise.handle_premise(
                    constant_promise.Premise.IN_FOOD_SHOP, 0
                ),
                in_shop,
            )
            self.assertEqual(
                handle_premise.handle_premise(
                    constant_promise.Premise.NOT_IN_FOOD_SHOP, 0
                ),
                1 - in_shop,
            )
            self.assertEqual(
                handle_premise.handle_premise(
                    constant_promise.Premise.NOT_IN_CLOSED_CANTEEN, 0
                ),
                not_closed,
            )
            self.assertIs(can_buy(), expected)

        activity.set_position(0, take_food)
        check(1, 1, True)

        with _canteen_premise_closed():
            check(1, 0, False)
            for open_shop in (restaurant, stall):
                activity.set_position(0, open_shop)
                check(1, 1, True)
            activity.set_position(0, dining_hall)
            check(0, 1, False)

    def test_index_orders_shelves_and_foods(self) -> None:
        """派生索引按食谱编号、品质、自制优先与 uid 排序并保留售罄空架。"""
        handle = contract.WriteHandle(_store.writable_world())
        canteen.stock(handle, "x", UID_D, _record(1))
        canteen.stock(handle, "10", UID_A, _record(3))
        canteen.stock(handle, "2", UID_B, _record(3))
        canteen.stock(handle, "2", UID_C, _record(3, "博士"))
        canteen.stock(handle, "2", UID_E, _record(5))
        result = canteen.shelves(contract.ReadView(core.world()))
        self.assertEqual([s for s, _ in result], ["2", "10", "x"])
        self.assertEqual([u for u, _ in result[0][1]], [UID_E, UID_C, UID_B])
        self.assertEqual(result[0][1][1][1]["maker"], "博士")
        handle = contract.WriteHandle(_store.writable_world())
        canteen.take(handle, UID_A)
        result = canteen.shelves(contract.ReadView(core.world()))
        self.assertEqual([s for s, _ in result], ["2", "10", "x"])
        self.assertEqual(result[1][1], ())

    def test_stock_reassigning_uid_marks_emptied_prior_shelf_sold_out(
        self,
    ) -> None:
        """同 uid 改架时：旧货架清空则标记售罄，仍有余货则不误标，同架覆盖不误标。"""
        handle = contract.WriteHandle(_store.writable_world())
        canteen.stock(handle, "1", UID_A, _record(2))
        canteen.stock(handle, "2", UID_B, _record(3))
        canteen.stock(handle, "2", UID_C, _record(4))
        canteen.stock(handle, "3", UID_D, _record(1))
        canteen.take(handle, UID_D)

        canteen.stock(handle, "3", UID_A, _record(5))
        result = dict(canteen.shelves(contract.ReadView(core.world())))
        self.assertEqual(result["1"], ())
        self.assertEqual([u for u, _ in result["3"]], [UID_A])
        self.assertEqual(result["3"][0][1]["quality"], 5)

        canteen.stock(handle, "3", UID_B, _record(4))
        result = dict(canteen.shelves(contract.ReadView(core.world())))
        self.assertEqual([u for u, _ in result["2"]], [UID_C])
        self.assertEqual([u for u, _ in result["3"]], [UID_A, UID_B])
        self.assertEqual(
            dict(cast(Any, _store.stored_value(None, CANTEEN_SOLD_OUT_KEY))),
            {"1": True},
        )

        canteen.stock(handle, "2", UID_C, _record(6))
        result = dict(canteen.shelves(contract.ReadView(core.world())))
        self.assertEqual(result["2"][0][1]["quality"], 6)
        self.assertEqual(
            dict(cast(Any, _store.stored_value(None, CANTEEN_SOLD_OUT_KEY))),
            {"1": True},
        )

    def test_migration_preserves_existing_plugin_data_and_skips_corrupt_shelves(
        self,
    ) -> None:
        """已有插件数据时迁移跳过写入但清理旧键；非 Mapping 损坏货架不误标售罄。"""
        corrupt_hall = {
            "1": "corrupt",
            "2": None,
            "3": 123,
            "4": ["bad"],
            "5": {},
            "6": {UID_A: {"name": "饭", "quality": 4, "recipe": 6}},
        }
        _store.put(None, kitchen.KEY, cast(Any, corrupt_hall))
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertIsNone(_store.get(None, kitchen.KEY))
        self.assertEqual(list(kitchen.shelves()), ["5", "6"])
        self.assertEqual(kitchen.shelves()["5"], {})
        food = kitchen.find("6", UID_A)
        assert food is not None
        self.assertEqual(food.quality, 4)

        _store.put(
            None,
            kitchen.KEY,
            {"9": {UID_B: {"name": "旧饭", "quality": 1, "recipe": 9}}},
        )
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertIsNone(_store.get(None, kitchen.KEY))
        self.assertEqual(list(kitchen.shelves()), ["5", "6"])
        self.assertIsNone(kitchen.find("9", UID_B))

        handle = contract.WriteHandle(_store.writable_world())
        canteen.clear(handle)
        canteen.stock(handle, "7", UID_C, _record(2))
        canteen.take(handle, UID_C)
        core.world().delete_table(None, CANTEEN_ITEMS_KEY)
        _store.put(
            None,
            kitchen.KEY,
            {"8": {UID_D: {"name": "旧菜", "quality": 3, "recipe": 8}}},
        )
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertIsNone(_store.get(None, kitchen.KEY))
        self.assertEqual(list(kitchen.shelves()), ["7"])
        self.assertEqual(kitchen.shelves()["7"], {})

    def test_plugin_does_not_export_raw_table_keys(self) -> None:
        """plugins.canteen 不对外导出原始 World 表键常量。"""
        for name in ("ITEMS_KEY", "SOLD_OUT_KEY"):
            self.assertFalse(hasattr(canteen, name))
            self.assertNotIn(name, canteen.__all__)

    def test_migration_moves_items_and_empty_shelves_idempotently(
        self,
    ) -> None:
        """旧键 base.dining_hall 幂等迁移至扁平映射并保留空货架后删除旧键。"""
        hall = {
            "10": {},
            "2": {UID_A: {"name": "饭", "quality": 4, "recipe": 2}},
        }
        _store.put(None, kitchen.KEY, hall)
        plugin_migrations.run_claim_and_adopt(core.world())
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertIsNone(_store.get(None, kitchen.KEY))
        self.assertEqual(list(kitchen.shelves()), ["2", "10"])
        self.assertEqual(kitchen.shelves()["10"], {})
        food = kitchen.find("2", UID_A)
        assert food is not None
        self.assertEqual((food.name, food.quality), ("饭", 4))

    def test_closed_canteen_skips_writes_and_rng(self) -> None:
        """食堂关闭时跳过读写与补货且不消耗随机数状态。"""
        kitchen.stock("1", _food(1))
        with _closed():
            self.assertFalse(kitchen.is_open())
            self.assertEqual(kitchen.shelves(), {})
            kitchen.stock("1", _food(1))
            kitchen.clear()
            state = random.getstate()
            cooking.restock_canteen(clear=True)
            self.assertEqual(random.getstate(), state)
        self.assertEqual(len(kitchen.shelves()["1"]), 1)

    def test_restock_shop_canteen_and_restaurant_paths(self) -> None:
        """restock_shop 对 -1 同时补食堂与全部餐厅，对其余编号仅补对应餐厅。"""
        with (
            mock.patch.object(cooking, "restock_canteen") as canteen_mock,
            mock.patch.object(cooking, "restock_restaurants") as rest_mock,
        ):
            npc_starters.restock_shop(1, cast(Any, {"args": {"shop": -1}}))
            canteen_mock.assert_called_once_with()
            rest_mock.assert_called_once_with()
            canteen_mock.reset_mock()
            rest_mock.reset_mock()
            npc_starters.restock_shop(1, cast(Any, {"args": {"shop": 3}}))
            canteen_mock.assert_not_called()
            rest_mock.assert_called_once_with(3)

    def test_closed_canteen_keeps_selfmade_food_in_bag(self) -> None:
        """食堂关闭时放菜入口直接返回，玩家背包中的自制食物不受影响。"""
        food = _food(1)
        inventory.put_food(0, food)
        with _closed():
            canteen_service.put_selfmade_food_in()
        self.assertIn(food.uid, inventory.foods(0))

    def test_closed_canteen_start_eat_without_restaurants(self) -> None:
        """食堂关闭且无营业餐厅时直接进入进食阶段 2 且不消耗随机数。"""
        with (
            _closed(),
            mock.patch.object(economy, "shops_open", return_value=()),
        ):
            state = random.getstate()
            plan = state_machine_default.character_start_eat_food(1)
            self.assertEqual(random.getstate(), state)
        fields = plan.intent["fields"]
        self.assertEqual(fields["action_info.eat_food_restaurant"], -1)
        self.assertEqual(fields["hunger.eat_phase"], 2)

    def test_closed_canteen_buy_reroutes_or_gives_up(self) -> None:
        """食堂关闭时购餐改派营业餐厅，无餐厅营业则清除代购与餐厅目标并结束寻食。"""
        action_info.set(1, "eat_food_restaurant", -1)
        hunger.set_eat_phase(1, 1)
        restaurants = {7: SimpleNamespace(name="店")}
        with (
            _closed(),
            mock.patch.dict(game_config.config_restaurant, restaurants),
            mock.patch.object(economy, "shops_open", return_value=("店",)),
            mock.patch.object(economy, "shelf", return_value={}),
        ):
            plan = state_machine_default.character_buy_rand_food_at_foodshop(1)
        self.assertEqual(
            plan.intent["fields"]["action_info.eat_food_restaurant"], 7
        )
        self.assertEqual(plan.intent["args"]["shop"], 7)

        flags.set(1, help_buy_food=1)
        with (
            _closed(),
            mock.patch.object(economy, "shops_open", return_value=()),
        ):
            plan = state_machine_default.character_buy_rand_food_at_foodshop(1)
        fields = plan.intent["fields"]
        self.assertEqual(fields["sp_flag.help_buy_food"], 0)
        self.assertEqual(fields["action_info.eat_food_restaurant"], -1)
        self.assertEqual(fields["hunger.eat_phase"], 2)

    def test_closed_canteen_failed_move_ends_shopping(self) -> None:
        """食堂关闭且前往餐厅寻路失败时清除代购与餐厅目标并结束寻食，不再命中购餐前提。"""
        action_info.set(1, "eat_food_restaurant", 7)
        hunger.set_eat_phase(1, 1)
        flags.set(1, help_buy_food=1)
        restaurants = {7: SimpleNamespace(name="店", tag_name="T")}
        with (
            _closed(),
            mock.patch.dict(game_config.config_restaurant, restaurants),
            mock.patch.dict(constant.place_data, {"T": ["x"]}),
            mock.patch.object(
                state_machine_default.map_handle,
                "get_map_system_path_for_str",
                return_value=["x"],
            ),
            mock.patch.object(choice.Plan, "move", return_value=False),
        ):
            plan = state_machine_default.character_move_to_foodshop(1)
        fields = plan.intent["fields"]
        self.assertEqual(fields["sp_flag.help_buy_food"], 0)
        self.assertEqual(fields["action_info.eat_food_restaurant"], -1)
        self.assertEqual(fields["hunger.eat_phase"], 2)
        flags.set(1, help_buy_food=0)
        action_info.set(1, "eat_food_restaurant", -1)
        hunger.set_eat_phase(1, 2)
        for premise in (
            constant_promise.Premise.NORMAL_1267,
            constant_promise.Premise.AI_EAT_IN_RESTAURANT,
        ):
            self.assertEqual(handle_premise.handle_premise(premise, 1), 0)

    def test_projection_rebuilds_legacy_dining_hall(self) -> None:
        """全局投影将 canteen.items 与 canteen.sold_out 还原为旧键 base.dining_hall。"""
        data = {
            CANTEEN_ITEMS_KEY: {UID_A: ("2", *_record(4))},
            CANTEEN_SOLD_OUT_KEY: {"10": True},
            "other": 1,
        }
        out = project_global_mapping(data)
        self.assertEqual(out["other"], 1)
        self.assertNotIn(CANTEEN_ITEMS_KEY, out)
        self.assertEqual(out[kitchen.KEY]["10"], {})
        self.assertEqual(out[kitchen.KEY]["2"][UID_A]["quality"], 4)
        empty = project_global_mapping(
            {CANTEEN_ITEMS_KEY: {}, CANTEEN_SOLD_OUT_KEY: {}}
        )
        self.assertNotIn(kitchen.KEY, empty)


class CanteenParkedSaveTest(FastTestCase):
    """验证食堂插件启用、停放关闭再重新启用后的货架存档无损往返。"""

    def tearDown(self) -> None:
        contract.mount_plugins(())
        super().tearDown()

    def test_parked_canteen_roundtrip(self) -> None:
        """canteen 数据在 ON -> OFF 停放 -> ON 读档后完整保留食物与售罄空架。"""
        core.load(())
        plugins_on = (hunger_plugin.PLUGIN, canteen.PLUGIN)
        contract.mount_plugins(plugins_on)
        w_on = core.World(schema.default_schema(), clock=0)
        w_on.add_character(
            "0",
            Action(
                "0",
                core.idle.name,
                None,
                0,
                0,
                ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        handle = contract.WriteHandle(w_on)
        canteen.stock(handle, "2", UID_A, _record(4))
        canteen.take(handle, UID_A)
        canteen.stock(handle, "3", UID_B, _record(2))
        doc_on = kernel_state.encode_world(w_on)
        self.assertIn("canteen", doc_on["plugins"])

        contract.mount_plugins((hunger_plugin.PLUGIN,))
        w_off = kernel_state.decode_world(doc_on, tagged=True)
        self.assertIn("canteen", plugin_saves.parked_plugins(w_off))
        doc_off = kernel_state.encode_world(w_off)
        self.assertEqual(
            doc_off["plugins"]["canteen"], doc_on["plugins"]["canteen"]
        )

        contract.mount_plugins(plugins_on)
        w_back = kernel_state.decode_world(doc_off, tagged=True)
        shelves = canteen.shelves(contract.ReadView(w_back))
        self.assertEqual([s for s, _ in shelves], ["2", "3"])
        self.assertEqual(shelves[0][1], ())
        self.assertEqual([u for u, _ in shelves[1][1]], [UID_B])
