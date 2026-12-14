"""食堂关闭时 _give_up_shopping 在饥饿停用、非进食助理与午饭代购场景下的回归测试。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest import mock

from plugins import hunger as hunger_plugin
from Script.Config import game_config
from Script.Core import constant, constant_promise
from Script.Core.num import Num
from Script.Design import game_time, handle_premise
from Script.Kernel import contract
from Script.Modules.domains import (
    action_info,
    activity,
    economy,
    flags,
    relations,
)
from Script.Modules.gameplay_resolution import intent, npc_starters, starts
from Script.Modules.npc_action_choice import choice
from Script.StateMachine import default as state_machine_default
from tests import hunger_level as hunger, kernel_data
from tests.fast.base import FastTestCase

_RESTAURANTS = {7: SimpleNamespace(name="店", tag_name="T")}


def _closed() -> Any:
    return mock.patch.object(contract, "active_plugin", return_value=None)


@contextmanager
def _hunger_and_canteen_closed() -> Generator[None]:
    """模拟饥饿与食堂插件均未挂载时的前提表与活跃插件状态。"""
    closed_names = {
        constant_promise.Premise.CANTEEN_ENABLED,
        constant_promise.Premise.EAT_FOOD_FLAG_1,
        constant_promise.Premise.EAT_FOOD_FLAG_2,
        constant_promise.Premise.HUNGER_EAT_ACTIVE,
        constant_promise.Premise.HUNGER_GE_80,
    }
    without = {
        k: v
        for k, v in constant.handle_premise_data.items()
        if k not in closed_names
    }
    with (
        mock.patch.dict(constant.handle_premise_data, without, clear=True),
        _closed(),
        mock.patch.object(contract, "active_plugins", return_value=()),
        mock.patch.object(
            handle_premise.premise_registry.core,
            "loaded_plugins",
            return_value=(),
        ),
    ):
        yield


@contextmanager
def _failed_restaurant_move() -> Generator[None]:
    """构造食堂关闭且目标餐厅 7 寻路失败的运行环境。"""
    with (
        mock.patch.dict(game_config.config_restaurant, _RESTAURANTS),
        mock.patch.dict(constant.place_data, {"T": ["x"]}),
        mock.patch.object(
            state_machine_default.map_handle,
            "get_map_system_path_for_str",
            return_value=["x"],
        ),
        mock.patch.object(choice.Plan, "move", return_value=False),
    ):
        yield


def _apply_plan(plan: choice.Plan) -> None:
    """将计划里的 fields 与 hunger_zero 启动器落入当前测试 World。"""
    for path, value in plan.intent.get("fields", {}).items():
        starts.write_field(plan.character_id, path, value)
    if plan.action_kind == "hunger_zero":
        npc_starters.hunger_zero(plan.character_id, plan.intent)


class CanteenGiveUpShoppingTest(FastTestCase):
    """验证 _give_up_shopping 兼顾饥饿停用安全、非进食隔离与防午饭代购死循环。"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.enterContext(kernel_data.scratch())

    def _run_give_up_plans(self) -> list[choice.Plan]:
        plans: list[choice.Plan] = []
        action_info.set(1, "eat_food_restaurant", -1)
        flags.set(1, help_buy_food=1)
        with mock.patch.object(economy, "shops_open", return_value=()):
            plans.append(
                state_machine_default.character_buy_rand_food_at_foodshop(1)
            )
        flags.set(1, help_buy_food=2)
        with mock.patch.object(economy, "shops_open", return_value=()):
            plans.append(state_machine_default.character_move_to_foodshop(1))
        action_info.set(1, "eat_food_restaurant", 7)
        flags.set(1, help_buy_food=1)
        with _failed_restaurant_move():
            plans.append(state_machine_default.character_move_to_foodshop(1))
        return plans

    def test_skips_eat_phase_and_hunger_zero_when_not_hungry_or_hunger_off(
        self,
    ) -> None:
        """非饥饿助理（含 79.5% 负权边界）与停用饥饿插件时仅清代购与餐厅目标。"""
        for level in (Num(0), Num(240 * 7950), Num(240 * 8000)):
            hunger.set(1, level)
            hunger.set_eat_phase(1, 0)
            with _closed():
                for plan in self._run_give_up_plans():
                    fields = plan.intent["fields"]
                    self.assertEqual(fields["sp_flag.help_buy_food"], 0)
                    self.assertEqual(
                        fields["action_info.eat_food_restaurant"], -1
                    )
                    self.assertNotIn("hunger.eat_phase", fields)
                    self.assertEqual(plan.action_kind, "Behavior")

        hunger.set(1, Num(hunger_plugin.HUNGER_MAX))
        hunger.set_eat_phase(1, 1)
        with _hunger_and_canteen_closed():
            self.assertFalse(
                intent.can_write_plugin_character_field("hunger.eat_phase")
            )
            for plan in self._run_give_up_plans():
                fields = plan.intent["fields"]
                self.assertEqual(fields["sp_flag.help_buy_food"], 0)
                self.assertEqual(fields["action_info.eat_food_restaurant"], -1)
                self.assertNotIn("hunger.eat_phase", fields)
                self.assertEqual(plan.action_kind, "Behavior")

    def test_hungry_lunch_assistant_exits_without_eat_phase_or_retry_loop(
        self,
    ) -> None:
        """午饭代购助理在无营业餐厅或寻路失败时归零饥饿且不进 eat_phase=2，410100 不再复触。"""
        prem = constant_promise.Premise
        lunch_time = game_time.CALENDAR_ANCHOR.replace(hour=12)
        relations.assistant_services.set(1, {4: 1})
        activity.set_behavior(
            1,
            behavior_id=constant.Behavior.SHARE_BLANKLY,
            start_time=lunch_time,
            duration=1,
        )

        for label, build_plan in (
            (
                "no_open_shop_move",
                lambda: state_machine_default.character_move_to_foodshop(1),
            ),
            (
                "no_open_shop_buy",
                lambda: (
                    state_machine_default.character_buy_rand_food_at_foodshop(1)
                ),
            ),
            (
                "failed_restaurant_move",
                lambda: state_machine_default.character_move_to_foodshop(1),
            ),
        ):
            with self.subTest(case=label):
                hunger.set(1, Num(hunger_plugin.HUNGER_MAX))
                hunger.set_eat_phase(1, 0)
                flags.set(1, help_buy_food=0)
                action_info.set(1, "eat_food_restaurant", -1)
                self.assertGreater(
                    handle_premise.handle_premise(prem.HUNGER_GE_80, 1), 0
                )
                self.assertEqual(
                    handle_premise.handle_premise(prem.LAUNCH_TIME, 1), 1
                )
                self.assertEqual(
                    handle_premise.handle_premise(
                        prem.ASSISTANT_SEND_FOOD_1_ABLE, 1
                    ),
                    1,
                )

                _apply_plan(state_machine_default.character_help_buy_food(1))
                self.assertEqual(flags.get(1, "help_buy_food"), 1)
                self.assertEqual(hunger.get_eat_phase(1), 0)

                with _closed():
                    if label == "failed_restaurant_move":
                        with (
                            mock.patch.object(
                                economy, "shops_open", return_value=("店",)
                            ),
                            _failed_restaurant_move(),
                        ):
                            give_up = build_plan()
                    else:
                        with mock.patch.object(
                            economy, "shops_open", return_value=()
                        ):
                            give_up = build_plan()

                fields = give_up.intent["fields"]
                self.assertEqual(fields["sp_flag.help_buy_food"], 0)
                self.assertEqual(fields["action_info.eat_food_restaurant"], -1)
                self.assertNotIn("hunger.eat_phase", fields)
                self.assertEqual(give_up.action_kind, "hunger_zero")

                _apply_plan(give_up)
                self.assertEqual(flags.get(1, "help_buy_food"), 0)
                self.assertEqual(hunger.get_eat_phase(1), 0)
                self.assertEqual(hunger.get(1), Num(0))
                self.assertEqual(
                    handle_premise.handle_premise(prem.HUNGER_GE_80, 1), 0
                )

    def test_eat_phase_2_failed_restaurant_move_preserves_dining_fallback(
        self,
    ) -> None:
        """已处进食阶段 2 前往餐厅失败时仅退回食堂目标，不误清饥饿阻断背包进食。"""
        hunger.set(1, Num(hunger_plugin.HUNGER_MAX))
        hunger.set_eat_phase(1, 2)
        flags.set(1, help_buy_food=0)
        action_info.set(1, "eat_food_restaurant", 7)
        with _closed(), _failed_restaurant_move():
            plan = state_machine_default.character_move_to_foodshop(1)
        fields = plan.intent["fields"]
        self.assertEqual(fields["action_info.eat_food_restaurant"], -1)
        self.assertNotIn("hunger.eat_phase", fields)
        self.assertEqual(plan.action_kind, "Behavior")
