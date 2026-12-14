"""校验饥饿插件登记的前提、头部状态标识与结算效果 34/35。"""

from __future__ import annotations

import datetime
from unittest import mock

from plugins import hunger as hunger_plugin
from plugins import premise_registry, status_tag_registry
from Script.Core import constant, constant_effect, constant_promise
from Script.Core import game_type, num
from Script.Design import handle_premise
from Script.Kernel import contract
from Script.Modules.domains import roster
from tests import hunger_level as hunger
from Script.Modules.gameplay_resolution import canteen_service, npc_starters
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase

LEVELS = (
    0,
    240 * 2000,
    240 * 2000 + 1,
    240 * 7900,
    240 * 7900 + 1,
    240 * 8000,
    240 * 8000 + 1,
    240 * 10000,
)


def legacy_ge_80(value: int) -> float:
    if value > 240 * 7900:
        return num.to_float(num.Num(value - 240 * 8000)) * 5
    return 0


class HungerSlice2eTest(FastTestCase):
    """饥饿插件前提、状态标识与结算效果测试"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.live = self.enterContext(kernel_data.scratch())
        aim(0, 1)

    def test_premises_match_legacy_thresholds(self) -> None:
        """核对各阈值边界与 target 组合器前提同旧版结果一致。"""
        premise = constant_promise.Premise
        for value in LEVELS:
            with self.subTest(value=value):
                hunger.set(1, num.Num(value))
                expected = {
                    premise.HUNGER_LE_20: int(value <= 240 * 2000),
                    premise.HUNGER_LE_79: int(value <= 240 * 7900),
                    premise.HUNGER_GE_80: legacy_ge_80(value),
                    premise.TARGET_HUNGER_LE_79: int(value <= 240 * 7900),
                    premise.TARGET_HUNGER_GE_80: int(value > 240 * 7900),
                }
                for name, weight in expected.items():
                    who = 0 if name.startswith("target:") else 1
                    self.assertEqual(
                        handle_premise.handle_premise(name, who), weight, name
                    )

    def test_premises_registered_to_plugin_owner(self) -> None:
        """核对前提归属 hunger 插件，且缺席角色按默认饥饿度求值。"""
        for name in (
            hunger_plugin.PREMISE_LE_20,
            hunger_plugin.PREMISE_LE_79,
            hunger_plugin.PREMISE_GE_80,
            hunger_plugin.PREMISE_IS_GE_80,
        ):
            entry = premise_registry.get_premise(name)
            assert entry is not None
            self.assertEqual(entry.owner, hunger_plugin.PLUGIN.id)
        view = contract.ReadView(self.live)
        with self.assertRaises(KeyError):
            hunger_plugin.level(view, "999")
        self.assertEqual(hunger_plugin.premise_is_ge_80(view, "999"), 1)

    def test_status_tag_entry_and_text(self) -> None:
        """核对饥饿状态标识的生理分组、排序、玩家常显与非玩家用餐时段文本输出。"""
        entries = {
            entry.name: entry for entry in status_tag_registry.active_tags()
        }
        entry = entries[hunger_plugin.STATUS_TAG_NAME]
        self.assertEqual(entry.owner, hunger_plugin.PLUGIN.id)
        self.assertEqual(entry.order, 40)
        self.assertEqual(entry.display_group, "vitals")
        view = contract.ReadView(self.live)
        hunger.set(0, num.from_int(240))
        hunger.set(1, num.from_int(240))
        expected_shown = status_tag_registry.StatusTag(
            " <饿>", "beige", "肚子饿了，想要吃点东西"
        )
        expected_empty = status_tag_registry.StatusTag(
            "", "beige", "肚子饿了，想要吃点东西"
        )
        self.assertEqual(
            hunger_plugin.hungry_status_tag(
                view,
                status_tag_registry.StatusTagContext("1", action_start=12 * 60),
            ),
            expected_shown,
        )
        for hour in range(24):
            with self.subTest(npc_hour=hour):
                got = hunger_plugin.hungry_status_tag(
                    view,
                    status_tag_registry.StatusTagContext(
                        "1", action_start=hour * 60
                    ),
                )
                self.assertEqual(
                    got,
                    (
                        expected_shown
                        if hour in hunger_plugin.MEAL_HOURS
                        else expected_empty
                    ),
                )
        self.assertEqual(
            hunger_plugin.hungry_status_tag(
                view, status_tag_registry.StatusTagContext("1")
            ),
            expected_empty,
        )
        for start in (None, 10 * 60):
            with self.subTest(player_start=start):
                self.assertEqual(
                    hunger_plugin.hungry_status_tag(
                        view,
                        status_tag_registry.StatusTagContext(
                            "0", is_player=True, action_start=start
                        ),
                    ),
                    expected_shown,
                )
        hunger.set(1, num.Num(240 * 8000))
        self.assertEqual(
            hunger_plugin.hungry_status_tag(
                view,
                status_tag_registry.StatusTagContext("1", action_start=12 * 60),
            ),
            expected_empty,
        )

    def test_sate_effects_dispatch_through_legacy_table(self) -> None:
        """核对结算效果 34 与 35 经结算表派发并在时长大于零时清空饥饿度。"""
        fx = constant_effect.BehaviorEffect
        now = datetime.datetime(2020, 12, 22, 10)
        for effect, who in (
            (fx.HUNGER_POINT_ZERO, 1),
            (fx.TARGET_HUNGER_POINT_ZERO, 0),
        ):
            with self.subTest(effect=effect):
                handler = constant.settle_behavior_effect_data[effect]
                hunger.set(1, num.from_int(200))
                handler(who, 0, game_type.CharacterStatusChange(), now)
                self.assertEqual(hunger.get(1), num.from_int(200))
                handler(who, 5, game_type.CharacterStatusChange(), now)
                self.assertEqual(hunger.get(1), num.Num(0))

    def test_level_reads_strict_trigger_view_without_roster_watch(self) -> None:
        """核对仅监听 hunger.level 的严格 TriggerView 读在场角色不要求 WATCH_ROSTER，缺席角色抛 KeyError。"""
        hunger.set(1, num.from_int(120))
        reads: set[tuple[str, ...]] = set()
        view = contract.TriggerView(
            self.live,
            reads=reads,
            watch=contract.compile_watch((hunger_plugin.KEY,)),
            strict_watch=True,
        )
        self.assertEqual(hunger_plugin.level(view, "1"), num.from_int(120))
        self.assertIn(("e", "1"), reads)
        with self.assertRaises(KeyError):
            hunger_plugin.level(view, "999")

    def test_inactive_hunger_does_not_block_eat_or_crash_starters(self) -> None:
        """核对饥饿插件停用时，eat_block 经 hunger.is_full 离线默认值不阻断且 hunger_zero 静默跳过。"""
        roster.add_character("0")
        aim(0, 0)
        hunger.set(0, num.Num(0))
        self.assertEqual(
            canteen_service.eat_block("eat", False),
            canteen_service.EatBlock(0, "full"),
        )
        without_is_full = {
            k: v
            for k, v in constant.handle_premise_data.items()
            if k != constant_promise.Premise.HUNGER_IS_FULL
        }
        with (
            mock.patch.dict(
                constant.handle_premise_data, without_is_full, clear=True
            ),
            mock.patch.object(contract, "active_plugin", return_value=None),
            mock.patch.object(
                handle_premise.premise_registry.core,
                "loaded_plugins",
                return_value=(),
            ),
        ):
            self.assertIsNone(canteen_service.eat_block("eat", False))
        without_hunger_fx = {
            k: v
            for k, v in constant.settle_behavior_effect_data.items()
            if k
            not in (
                constant_effect.BehaviorEffect.HUNGER_POINT_ZERO,
                constant_effect.BehaviorEffect.EAT_FOOD_FLAG_TO_0,
            )
        }
        with mock.patch.dict(
            constant.settle_behavior_effect_data, without_hunger_fx, clear=True
        ):
            npc_starters.hunger_zero(
                1,
                {
                    "behavior_id": constant.Behavior.SHARE_BLANKLY,
                    "minutes": 0,
                },
            )
