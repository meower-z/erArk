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
        self.assertEqual(
            hunger_plugin.level(view, "999"), hunger_plugin.DEFAULT_LEVEL
        )
        self.assertEqual(hunger_plugin.premise_is_ge_80(view, "999"), 1)

    def test_status_tag_entry_and_text(self) -> None:
        """核对饥饿状态标识的分组排序与文本输出。"""
        entries = {
            entry.name: entry for entry in status_tag_registry.active_tags()
        }
        entry = entries[hunger_plugin.STATUS_TAG_NAME]
        self.assertEqual(entry.owner, hunger_plugin.PLUGIN.id)
        self.assertEqual(entry.order, 40)
        self.assertEqual(entry.display_group, "meal")
        view = contract.ReadView(self.live)
        hunger.set(1, num.from_int(240))
        self.assertEqual(
            hunger_plugin.hungry_status_tag(view, "1"),
            status_tag_registry.StatusTag(
                " <饿>", "beige", "肚子饿了，想要吃点东西"
            ),
        )
        hunger.set(1, num.Num(240 * 8000))
        self.assertEqual(hunger_plugin.hungry_status_tag(view, "1").text, "")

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
        """核对仅监听 hunger.level 的严格 TriggerView 调用 level 不要求 WATCH_ROSTER。"""
        hunger.set(1, num.from_int(120))
        view = contract.TriggerView(
            self.live,
            watch=contract.compile_watch((hunger_plugin.KEY,)),
            strict_watch=True,
        )
        self.assertEqual(hunger_plugin.level(view, "1"), num.from_int(120))

    def test_inactive_hunger_does_not_block_eat_or_crash_starters(self) -> None:
        """核对饥饿前提或效果 34 未登记时，eat_block 不误判饱腹且 hunger_zero 不抛 KeyError。"""
        roster.add_character("0")
        aim(0, 0)
        hunger.set(0, num.Num(0))
        with mock.patch.object(
            premise_registry, "has_premise", return_value=False
        ):
            self.assertIsNone(canteen_service.eat_block("eat", False))
        without_sate = {
            k: v
            for k, v in constant.settle_behavior_effect_data.items()
            if k != constant_effect.BehaviorEffect.HUNGER_POINT_ZERO
        }
        with mock.patch.dict(
            constant.settle_behavior_effect_data, without_sate, clear=True
        ):
            npc_starters.hunger_zero(
                1,
                {
                    "behavior_id": constant.Behavior.SHARE_BLANKLY,
                    "minutes": 0,
                },
            )
