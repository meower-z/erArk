"""
Phase 3 Slice 2e-hunger 饥饿前提、状态标识与 34/35 结算效果快速测试
====================================================================
覆盖纯 SyntheticView 下的 hunger.ge_80 / le_79 / le_20 边界与连续权重、
<饿> 状态标识（玩家与非玩家饭点及 legacy_reads 守卫）、34/35 结算效果、
会话启停隔离与离线 manifest [premises] 软引用，以及各遗留调用点与数据行联动。
"""

from __future__ import annotations

import datetime
from unittest import mock

from plugins import (
    action_effect_registry,
    hunger as hunger_plugin,
    premise_registry,
    status_tag_registry,
)
from Script.Config import game_config, normal_config
from Script.Core import (
    constant,
    constant_effect,
    constant_promise,
    game_type,
    num,
)
from Script.Design import (
    game_time,
    handle_chat_ai,
    handle_premise,
    npc_ai_target_filter as targets,
    settle_behavior,
)
from Script.Kernel import contract
from Script.Modules import load_order, plugins
from Script.Modules.domains import (
    activity,
    flags,
    hunger,
    inventory,
    needs,
    roster,
)
from Script.Modules.gameplay_resolution import (
    canteen_service,
    intent,
    npc_starters,
    status_tag_service,
)
from Script.Settle import default as settle_default
from Script.System.Cooking_System import cooking
from Script.System.Sex_System import drunk_sex_common
from tests import kernel_data
from tests.chara_activity import aim, behave
from tests.fast.base import FastTestCase


class HungerSlice2eSyntheticTest(FastTestCase):
    """零内核启动纯合成视图校验：饥饿前提、状态标识与 34/35 结算效果"""

    def test_hunger_premises_exact_thresholds_and_weights(self) -> None:
        """le_20 / le_79 / ge_80 精确还原阈值、79%-80% 负权重边界、80% 零值与缺省满饥饿"""
        sv = contract.SyntheticView(
            clock=720,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={
                "1": {hunger_plugin.LEVEL: 0},
                "2": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_LE_20_THRESHOLD
                },
                "3": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_LE_20_THRESHOLD
                    + 1
                },
                "4": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_LE_79_THRESHOLD
                },
                "5": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_LE_79_THRESHOLD
                    + 1
                },
                "6": {hunger_plugin.LEVEL: hunger_plugin.HUNGER_GE_80_BASE},
                "7": {hunger_plugin.LEVEL: hunger_plugin.HUNGER_MAX},
                "8": {},
            },
        )
        self.assertEqual(hunger_plugin.premise_le_20(sv, "1"), 1)
        self.assertEqual(hunger_plugin.premise_le_20(sv, "2"), 1)
        self.assertEqual(hunger_plugin.premise_le_20(sv, "3"), 0)

        self.assertEqual(hunger_plugin.premise_le_79(sv, "4"), 1)
        self.assertEqual(hunger_plugin.premise_le_79(sv, "5"), 0)
        self.assertEqual(hunger_plugin.premise_le_79(sv, "8"), 0)

        self.assertEqual(hunger_plugin.premise_ge_80(sv, "4"), 0)
        self.assertLess(hunger_plugin.premise_ge_80(sv, "5"), 0.0)
        self.assertEqual(hunger_plugin.premise_ge_80(sv, "6"), 0.0)
        self.assertEqual(hunger_plugin.premise_ge_80(sv, "7"), 240.0)
        self.assertEqual(hunger_plugin.premise_ge_80(sv, "8"), 240.0)

    def test_hungry_status_tag_player_npc_meal_hours_and_legacy_guard(
        self,
    ) -> None:
        """hungry_status_tag 玩家直接显示，非玩家按饭点小时过滤并强制 legacy_reads 校验"""
        noon_min = 12 * 60
        ten_am_min = 10 * 60
        sv = contract.SyntheticView(
            clock=noon_min,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={
                "0": {hunger_plugin.LEVEL: hunger_plugin.HUNGER_MAX},
                "1": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_MAX,
                    "activity.behavior": {"start_time": noon_min},
                },
                "2": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_MAX,
                    "activity.behavior": {"start_time": ten_am_min},
                },
                "3": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_LE_79_THRESHOLD,
                    "activity.behavior": {"start_time": noon_min},
                },
                "4": {hunger_plugin.LEVEL: hunger_plugin.HUNGER_MAX},
            },
            legacy_reads=(hunger_plugin.BEHAVIOR_LEGACY_KEY,),
        )
        expected_tip = "肚子饿了，想要吃点东西"
        self.assertEqual(
            hunger_plugin.hungry_status_tag(sv, "0"),
            status_tag_registry.StatusTag(" <饿>", "beige", expected_tip),
        )
        self.assertEqual(
            hunger_plugin.hungry_status_tag(sv, "1"),
            status_tag_registry.StatusTag(" <饿>", "beige", expected_tip),
        )
        self.assertEqual(
            hunger_plugin.hungry_status_tag(sv, "2"),
            status_tag_registry.StatusTag("", "beige", expected_tip),
        )
        self.assertEqual(
            hunger_plugin.hungry_status_tag(sv, "3"),
            status_tag_registry.StatusTag("", "beige", expected_tip),
        )
        self.assertEqual(
            hunger_plugin.hungry_status_tag(sv, "4"),
            status_tag_registry.StatusTag("", "beige", expected_tip),
        )

        sv_undeclared = contract.SyntheticView(
            clock=noon_min,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={
                "1": {
                    hunger_plugin.LEVEL: hunger_plugin.HUNGER_MAX,
                    "activity.behavior": {"start_time": noon_min},
                }
            },
        )
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            hunger_plugin.hungry_status_tag(sv_undeclared, "1")

    def test_effects_34_and_35_return_exact_sate_changes(self) -> None:
        """行为效果 34/35 仅在 add_time > 0 时产出对应角色的 hunger.level 归零变更"""
        sv = contract.SyntheticView(
            clock=600,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={"0": {}, "1": {}},
        )
        ctx_zero = action_effect_registry.ActionEffectContext(
            "0", add_time=0, target="1"
        )
        ctx_pos = action_effect_registry.ActionEffectContext(
            "0", add_time=10, target="1"
        )
        ctx_no_target = action_effect_registry.ActionEffectContext(
            "0", add_time=10, target=None
        )
        ctx_offstage = action_effect_registry.ActionEffectContext(
            "99", add_time=10, target="99"
        )
        self.assertEqual(hunger_plugin.effect_hunger_zero(sv, ctx_zero), ())
        self.assertEqual(hunger_plugin.effect_hunger_zero(sv, ctx_offstage), ())
        self.assertEqual(
            hunger_plugin.effect_hunger_zero(sv, ctx_pos),
            (hunger_plugin.LEVEL.set("0", 0),),
        )
        self.assertEqual(
            hunger_plugin.effect_target_hunger_zero(sv, ctx_zero), ()
        )
        self.assertEqual(
            hunger_plugin.effect_target_hunger_zero(sv, ctx_no_target), ()
        )
        self.assertEqual(
            hunger_plugin.effect_target_hunger_zero(sv, ctx_offstage), ()
        )
        self.assertEqual(
            hunger_plugin.effect_target_hunger_zero(sv, ctx_pos),
            (hunger_plugin.LEVEL.set("1", 0),),
        )


class HungerSlice2eRuntimeTest(FastTestCase):
    """集成校验：默认激活态、卸载态软引用离线值、调用点解耦与数据行切换"""

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(
            plugins.SESSION.enter_session,
            load_order.LOAD_ORDER,
            plugins.PluginSelection(),
        )

    def test_premises_tag_effects_and_callers_when_hunger_on(self) -> None:
        """hunger 挂载时前提、状态标识、34/35 效果、EAT_ADD_ADJUST 与各遗留调用点均保持等价"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.enterContext(kernel_data.scratch())
        roster.add_character("0")
        aim(0, 1)
        hunger.set(0, num.from_int(240))
        hunger.set(1, num.from_int(240))
        behave(1, start_time=game_time.now().replace(hour=12))

        self.assertIn("hunger.ge_80", constant.handle_premise_data)
        self.assertIn("hunger.le_79", constant.handle_premise_data)
        self.assertIn("hunger.le_20", constant.handle_premise_data)
        self.assertNotIn("hunger_ge_80", constant.handle_premise_data)
        self.assertNotIn("t_hunger_ge_80", constant.handle_premise_data)

        self.assertEqual(
            handle_premise.handle_premise("hunger.ge_80", 1), 240.0
        )
        self.assertEqual(
            handle_premise.handle_premise("target:hunger.ge_80", 0), 240.0
        )
        self.assertEqual(handle_premise.handle_premise("hunger.le_79", 1), 0)
        self.assertEqual(
            handle_premise.handle_premise("target:hunger.le_79", 0), 0
        )

        self.assertEqual(status_tag_registry.tag_names()[3], "hunger.hungry")
        self.assertEqual(status_tag_service.status_tags(1)[3].text, " <饿>")

        self.assertFalse(hasattr(settle_default, "handle_hunger_point_zero"))
        self.assertFalse(
            hasattr(settle_default, "handle_target_hunger_point_zero")
        )
        self.assertTrue(action_effect_registry.has_effect(34))
        self.assertTrue(action_effect_registry.has_effect(35))
        now = game_time.now()
        change = game_type.CharacterStatusChange()
        constant.settle_behavior_effect_data[35](0, 5, change, now)
        self.assertEqual(
            contract.view("hunger").get(hunger_plugin.LEVEL, "1"), 0
        )
        self.assertEqual(hunger.get(1), num.Num(0))
        self.assertEqual(
            handle_premise.handle_premise("target:hunger.le_79", 0), 1
        )
        self.assertEqual(handle_premise.handle_premise("hunger.le_20", 1), 1)

        hunger.set(0, num.from_int(240))
        constant.settle_behavior_effect_data[34](0, 5, change, now)
        self.assertEqual(
            contract.view("hunger").get(hunger_plugin.LEVEL, "0"), 0
        )
        self.assertEqual(hunger.get(0), num.Num(0))

        hunger.set(1, num.from_int(240))
        flags.set(1, eat_food=2)
        recipe_id = next(
            rid
            for rid, rec in game_config.config_recipes.items()
            if rid != -1 and rec.type in {0, 1, 5}
        )
        food = cooking.create_food("0", recipe_id)
        inventory.put_food(1, food)
        activity.update_behavior(1, target_food=food)
        aim(1, 1)
        constant.settle_behavior_effect_data[
            constant_effect.BehaviorEffect.EAT_ADD_ADJUST
        ](1, 30, game_type.CharacterStatusChange(), now)
        self.assertEqual(
            contract.view("hunger").get(hunger_plugin.LEVEL, "1"), 0
        )
        self.assertEqual(hunger.get(1), num.Num(0))

        hunger.set(1, num.from_int(240))
        npc_starters.hunger_zero(1, intent.Intent(behavior_id="eat", minutes=1))
        self.assertEqual(
            contract.view("hunger").get(hunger_plugin.LEVEL, "1"), 0
        )
        self.assertEqual(hunger.get(1), num.Num(0))

        for tid in ("default110200", "default410100", "default410200"):
            self.assertIn(
                "hunger.ge_80", game_config.config_target_premise_data[tid]
            )
            self.assertNotIn(
                "hunger_ge_80", game_config.config_target_premise_data[tid]
            )

    def test_soft_off_values_and_callers_when_hunger_unmounted(self) -> None:
        """hunger 卸载后前提回落至清单离线值，状态标识与 34/35 效果退出，遗留调用点安全降级"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        without_hunger = tuple(
            p for p in contract.active_plugins() if p.id != "hunger"
        )
        prev_reads = {
            p.id: contract.legacy_reads_of(p.id) for p in without_hunger
        }
        contract.mount_plugins(without_hunger, legacy_reads=prev_reads)

        self.assertFalse(premise_registry.has_premise("hunger.ge_80"))
        self.assertFalse(premise_registry.has_premise("hunger.le_79"))
        self.assertFalse(premise_registry.has_premise("hunger.le_20"))
        self.assertNotIn("hunger.hungry", status_tag_registry.tag_names())
        self.assertEqual(len(status_tag_registry.tag_names()), 17)
        self.assertFalse(action_effect_registry.has_effect(34))
        self.assertFalse(action_effect_registry.has_effect(35))
        self.assertNotIn(34, constant.settle_behavior_effect_data)
        self.assertNotIn(35, constant.settle_behavior_effect_data)

        self.assertEqual(handle_premise.handle_premise("hunger.ge_80", 1), 0)
        self.assertEqual(handle_premise.handle_premise("hunger.le_79", 1), 1)
        self.assertEqual(handle_premise.handle_premise("hunger.le_20", 1), 0)
        self.assertEqual(
            handle_premise.handle_premise("target:hunger.ge_80", 0), 0
        )
        self.assertEqual(
            handle_premise.handle_premise("target:hunger.le_79", 0), 1
        )

        with kernel_data.scratch():
            aim(0, 1)
            needs.set(0, urine=num.Num(0))
            needs.set(1, urine=num.Num(0), drunk=num.from_int(40))
            self.assertIsNone(canteen_service.eat_block("eat", False))

            drunk_sex_common.reduce_drunk_point(1, 5)
            self.assertEqual(
                needs.get(1, "drunk"), num.Num(40 * num.SCALE - 5000)
            )

            with mock.patch.dict(
                normal_config.ai_setting.send_data_flags, {31: True}
            ):
                ai_flags = handle_chat_ai.create_tem_sned_data_flags(1)
            self.assertFalse(ai_flags[31])

            with (
                mock.patch.object(targets, "_target_tier_filters", {}),
                mock.patch.object(
                    game_config,
                    "config_target_premise_data",
                    {"hungry": {"hunger.ge_80"}},
                ),
                mock.patch.object(
                    game_config, "config_target_type_index", {0: ["hungry"]}
                ),
            ):
                self.assertEqual(
                    targets.match_target_tier(
                        0, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
                    ),
                    [],
                )

    def test_settle_behavior_dispatches_effect_34_via_registry(self) -> None:
        """handle_instruct_data 经 settle_behavior_effect_data 触发 34 效果并归零饥饿度"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        with kernel_data.scratch():
            hunger.set(1, num.from_int(230))
            behave(1, behavior_id="taste_food_probe")
            aim(1, 0)
            now = game_time.now()
            with (
                mock.patch.dict(
                    game_config.config_behavior_effect_data,
                    {"taste_food_probe": [34]},
                ),
                mock.patch.object(settle_behavior.talk, "handle_talk"),
                mock.patch.object(
                    settle_behavior.second_behavior, "check_second_effect"
                ),
                mock.patch.object(settle_behavior, "extra_exp_settle"),
            ):
                settle_behavior.handle_instruct_data(
                    1,
                    "taste_food_probe",
                    now,
                    15,
                    game_type.CharacterStatusChange(),
                )
            self.assertEqual(
                contract.view("hunger").get(hunger_plugin.LEVEL, "1"), 0
            )
            self.assertEqual(
                constant_promise.Premise.HUNGER_GE_80, "hunger.ge_80"
            )
            self.assertEqual(
                constant_promise.Premise.TARGET_HUNGER_GE_80,
                "target:hunger.ge_80",
            )
            self.assertEqual(
                constant_promise.Premise.TARGET_HUNGER_LE_79,
                "target:hunger.le_79",
            )
            self.assertIsInstance(now, datetime.datetime)
