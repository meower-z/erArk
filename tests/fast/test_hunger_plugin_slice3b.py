"""Phase 3 Slice 3b：进食阶段状态迁移、前提、效果 311-313 与 #1881/#1883 快速测试。"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
import types
from typing import Any, cast
from unittest import mock

from immutables import Map

from plugins import action_effect_registry, hunger as hunger_plugin
from plugins import premise_registry
from plugins.game_state_invariant_check.checks import check_observable
from plugins.game_state_invariant_check.context import CheckContext
from Script.Config import game_config
from Script.Core import (
    constant,
    constant_effect,
    constant_promise,
    game_type,
    num,
)
from Script.Design import (
    behavior_effect_registry,
    handle_premise,
    npc_ai_target_filter as targets,
)
from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from Script.Modules.domains import (
    _store,
    action_info,
    activity,
    flags,
    identity,
    kitchen,
    relations,
    roster,
)
from Script.Modules.gameplay_resolution import (
    debug_chara_edit,
    debug_chara_view,
    debug_world_service,
    npc_starters,
    roster_lifecycle_service,
)
from Script.Modules.save_load import plugin_migrations
from Script.StateMachine import default as state_machine_default
from tests import hunger_level as hunger, kernel_data
from tests.fast.base import FastTestCase
from tests.legacy_save import old
from tests.step_oracle_digest import canonical_digest, diff_states


def _idle_action(who: str, clock: int = 0) -> Action:
    return Action(
        who,
        core.idle.name,
        None,
        clock,
        0,
        ActionStatus.FINISHED,
        None,
        True,
    )


class HungerPluginSlice3bTest(FastTestCase):
    """校验 Slice 3b 进食阶段字段迁移、前提、效果 311-313 与离线回退行为。"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.live = self.enterContext(kernel_data.scratch())

    def test_eat_phase_migration_clamps_and_is_idempotent(self) -> None:
        """旧档 chara.flags['eat_food'] 在编与离场单遍迁至 hunger.eat_phase 并夹紧越界值。"""
        w = core.World(schema.default_schema(), clock=0)
        for who in ("0", "1", "2", "3", "4"):
            w.add_character(who, _idle_action(who))
        w.set_table("0", flags.KEY, {"eat_food": 2, "sleep": True})
        w.set_table("1", flags.KEY, {"eat_food": 0})
        w.set_table("2", hunger.EAT_PHASE_KEY, 9)
        w.set_table("3", hunger.EAT_PHASE_KEY, 1)
        w.set_table("3", flags.KEY, {"eat_food": 2})
        w.set_table(
            None,
            _store.OFFSTAGE,
            {
                "5": {flags.KEY: {"eat_food": 1, "rest": True}},
                "6": {flags.KEY: {"eat_food": -3}},
                "7": {hunger.EAT_PHASE_KEY: True},
                "8": {flags.KEY: {"sleep": True}},
            },
        )
        plugin_migrations.run_claim_and_adopt(w)

        self.assertEqual(w.get_table("0", hunger.EAT_PHASE_KEY), 2)
        self.assertEqual(
            dict(cast(Mapping[str, Any], w.get_table("0", flags.KEY))),
            {"sleep": True},
        )
        self.assertFalse(w.has_table("1", hunger.EAT_PHASE_KEY))
        self.assertFalse(w.has_table("1", flags.KEY))
        self.assertEqual(w.get_table("2", hunger.EAT_PHASE_KEY), 2)
        self.assertEqual(w.get_table("3", hunger.EAT_PHASE_KEY), 1)
        self.assertFalse(w.has_table("3", flags.KEY))
        self.assertFalse(w.has_table("4", hunger.EAT_PHASE_KEY))

        off = cast(
            Mapping[str, Mapping[str, Any]], w.get_table(None, _store.OFFSTAGE)
        )
        self.assertEqual(
            off["5"],
            Map({flags.KEY: Map({"rest": True}), hunger.EAT_PHASE_KEY: 1}),
        )
        self.assertEqual(off["6"], Map())
        self.assertEqual(off["7"], Map({hunger.EAT_PHASE_KEY: 0}))
        self.assertIs(type(off["7"][hunger.EAT_PHASE_KEY]), int)
        self.assertEqual(off["8"], Map({flags.KEY: Map({"sleep": True})}))

        before = w.to_game_state()
        plugin_migrations.run_claim_and_adopt(w)
        self.assertEqual(w.to_game_state(), before)

    def test_v0_adopt_old_save_hands_eat_food_to_hunger_migration(self) -> None:
        """v0 旧档 sp_flag.eat_food 经 flags.adopt_old_save 暂留后由 hunger 认领至 hunger.eat_phase。"""
        sp = types.SimpleNamespace(eat_food=2, sleep=True)
        legacy_char = old("Character", sp_flag=sp)
        flags.adopt_old_save({"character_data": {1: legacy_char}})
        self.assertFalse(hasattr(legacy_char, "sp_flag"))
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertEqual(hunger.get_eat_phase(1), 2)
        self.assertEqual(dict(flags.of(1)), {"sleep": True})

    def test_eat_phase_premises_and_normal_1_on_and_off(self) -> None:
        """进食阶段前提、eat_food_flag_ge_1 与 normal_1 在开启和离线回退下均正确。"""
        p = constant_promise.Premise
        for name in (
            hunger_plugin.PREMISE_IS_FULL,
            hunger_plugin.PREMISE_EAT_PHASE_1,
            hunger_plugin.PREMISE_EAT_PHASE_2,
            hunger_plugin.PREMISE_EAT_ACTIVE,
        ):
            entry = premise_registry.get_premise(name)
            assert entry is not None
            self.assertEqual(entry.owner, hunger_plugin.PLUGIN.id)

        hunger.set_eat_phase(1, 0)
        self.assertEqual(handle_premise.handle_premise(p.EAT_FOOD_FLAG_1, 1), 0)
        self.assertEqual(handle_premise.handle_premise(p.EAT_FOOD_FLAG_2, 1), 0)
        self.assertEqual(
            handle_premise.handle_premise(p.HUNGER_EAT_ACTIVE, 1), 0
        )
        self.assertEqual(
            handle_premise.handle_premise(p.EAT_FOOD_FLAG_GE_1, 1), 0
        )
        self.assertEqual(handle_premise.handle_normal_1(1), 1)

        hunger.set_eat_phase(1, 1)
        self.assertEqual(
            handle_premise.handle_premise(p.EAT_FOOD_FLAG_1, 1), 400
        )
        self.assertEqual(handle_premise.handle_premise(p.EAT_FOOD_FLAG_2, 1), 0)
        self.assertEqual(
            handle_premise.handle_premise(p.HUNGER_EAT_ACTIVE, 1), 1
        )
        self.assertEqual(
            handle_premise.handle_premise(p.EAT_FOOD_FLAG_GE_1, 1), 1
        )
        self.assertEqual(handle_premise.handle_normal_1(1), 0)

        hunger.set_eat_phase(1, 2)
        self.assertEqual(handle_premise.handle_premise(p.EAT_FOOD_FLAG_1, 1), 0)
        self.assertEqual(
            handle_premise.handle_premise(p.EAT_FOOD_FLAG_2, 1), 400
        )
        self.assertEqual(
            handle_premise.handle_premise(p.HUNGER_EAT_ACTIVE, 1), 1
        )
        self.assertEqual(handle_premise.handle_normal_1(1), 0)

        offline_keys = {
            p.HUNGER_IS_FULL,
            p.EAT_FOOD_FLAG_1,
            p.EAT_FOOD_FLAG_2,
            p.HUNGER_EAT_ACTIVE,
        }
        without_hunger = {
            k: v
            for k, v in constant.handle_premise_data.items()
            if k not in offline_keys
        }
        with (
            mock.patch.dict(
                constant.handle_premise_data, without_hunger, clear=True
            ),
            mock.patch.object(contract, "active_plugin", return_value=None),
            mock.patch.object(
                handle_premise.premise_registry.core,
                "loaded_plugins",
                return_value=(),
            ),
        ):
            self.assertEqual(
                handle_premise.handle_premise(p.HUNGER_IS_FULL, 1), 0
            )
            self.assertEqual(
                handle_premise.handle_premise(p.EAT_FOOD_FLAG_1, 1), 0
            )
            self.assertEqual(
                handle_premise.handle_premise(p.EAT_FOOD_FLAG_2, 1), 0
            )
            self.assertEqual(
                handle_premise.handle_premise(p.HUNGER_EAT_ACTIVE, 1), 0
            )
            self.assertEqual(
                handle_premise.handle_premise(p.EAT_FOOD_FLAG_GE_1, 1), 0
            )
            self.assertEqual(handle_premise.handle_normal_1(1), 1)
            flags.set(1, help_buy_food=1)
            self.assertEqual(
                handle_premise.handle_premise(p.EAT_FOOD_FLAG_GE_1, 1), 1
            )
            self.assertEqual(handle_premise.handle_normal_1(1), 0)

    def test_effects_311_to_313_on_line_reset_and_hunger_zero(self) -> None:
        """结算效果 311-313、角色上线钩子与 hunger_zero 正确更新 hunger.eat_phase。"""
        fx = constant_effect.BehaviorEffect
        now = datetime.datetime(2020, 12, 22, 10)
        change = game_type.CharacterStatusChange()
        for effect_id, expected in (
            (fx.EAT_FOOD_FLAG_TO_1, 1),
            (fx.EAT_FOOD_FLAG_TO_2, 2),
            (fx.EAT_FOOD_FLAG_TO_0, 0),
        ):
            hunger.set_eat_phase(1, 2 if expected != 2 else 0)
            before = hunger.get_eat_phase(1)
            self.assertTrue(
                behavior_effect_registry.run_behavior_effect(
                    effect_id, 1, 0, change, now
                )
            )
            self.assertEqual(hunger.get_eat_phase(1), before)
            self.assertTrue(
                behavior_effect_registry.run_behavior_effect(
                    effect_id, 1, 5, change, now
                )
            )
            self.assertEqual(hunger.get_eat_phase(1), expected)

        hunger.set(1, num.from_int(200))
        hunger.set_eat_phase(1, 2)
        npc_starters.hunger_zero(
            1,
            {"behavior_id": constant.Behavior.SHARE_BLANKLY, "minutes": 1},
        )
        self.assertEqual(hunger.get(1), num.Num(0))
        self.assertEqual(hunger.get_eat_phase(1), 0)

        hunger.set(1, num.from_int(180))
        hunger.set_eat_phase(1, 1)
        roster_lifecycle_service.chara_on_line(1, now)
        self.assertEqual(hunger.get(1), num.Num(0))
        self.assertEqual(hunger.get_eat_phase(1), 0)

    def test_trigger_view_eat_phase_tracks_reads_and_raises_absent(
        self,
    ) -> None:
        """严格 TriggerView 读取在场角色 eat_phase 记读槽，缺席角色抛 KeyError。"""
        hunger.set_eat_phase(1, 2)
        reads: set[tuple[str, ...]] = set()
        view = contract.TriggerView(
            self.live,
            reads=reads,
            watch=contract.compile_watch((hunger_plugin.EAT_PHASE_KEY,)),
            strict_watch=True,
        )
        self.assertEqual(hunger_plugin.eat_phase(view, "1"), 2)
        self.assertIn(("e", "1"), reads)
        with self.assertRaises(KeyError):
            hunger_plugin.eat_phase(view, "999")
        self.assertEqual(
            hunger_plugin.premise_eat_phase_1(
                contract.ReadView(self.live), "999"
            ),
            0,
        )

    def test_state_machines_and_target_filter_use_eat_phase(self) -> None:
        """状态机 75/76 写 hunger.eat_phase，ConditionFilter 通用初筛插件前提。"""
        plan_start = state_machine_default.character_start_eat_food(1)
        self.assertEqual(plan_start.intent["fields"]["hunger.eat_phase"], 1)

        action_info.set(1, "eat_food_restaurant", -1)
        food = game_type.Food()
        food.id = "1"
        food.name = "饭"
        food.recipe = 1
        kitchen.stock("1", food)
        recipe = type("Recipe", (), {"type": 1})()
        with mock.patch.dict(game_config.config_recipes, {1: recipe}):
            hunger.set_eat_phase(1, 1)
            plan_buy = (
                state_machine_default.character_buy_rand_food_at_foodshop(1)
            )
            self.assertEqual(plan_buy.intent["fields"]["hunger.eat_phase"], 2)

            flags.set(1, help_buy_food=1)
            plan_assist = (
                state_machine_default.character_buy_rand_food_at_foodshop(1)
            )
            self.assertEqual(
                plan_assist.intent["fields"]["sp_flag.help_buy_food"], 2
            )
            self.assertNotIn("hunger.eat_phase", plan_assist.intent["fields"])

        premises = {
            "p1": {"hunger.eat_phase_1"},
            "p2": {"hunger.eat_phase_2"},
        }
        with (
            mock.patch.object(targets, "_target_tier_filters", {}),
            mock.patch.object(
                game_config, "config_target_premise_data", premises
            ),
            mock.patch.object(
                game_config, "config_target_type_index", {12: ["p1", "p2"]}
            ),
        ):
            hunger.set_eat_phase(1, 1)
            self.assertEqual(
                targets.match_target_tier(
                    12, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
                ),
                ["p1"],
            )
            hunger.set_eat_phase(1, 2)
            self.assertEqual(
                targets.match_target_tier(
                    12, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
                ),
                ["p2"],
            )

    def test_debug_flag_row_reads_writes_and_hides_when_inactive(self) -> None:
        """调试面板 020 页 [010] 项读写在编/离场 hunger.eat_phase、拦截越界并随插件停用隐藏。"""
        roster.add_character("0")
        roster.add_character("1")
        self.assertTrue(debug_chara_edit.edit(20, 1, [10, 2], 0))
        self.assertEqual(hunger.get_eat_phase(1), 2)
        self.assertIn(
            "[010]:吃饭状态，int [0无,1要取餐,2要吃饭]：2\n",
            debug_chara_view.SCREENS[20][1](1)[0],
        )
        self.assertFalse(debug_chara_edit.edit(20, 1, [10, 5], 0))
        self.assertEqual(hunger.get_eat_phase(1), 2)
        self.assertTrue(debug_chara_edit.edit(20, 99, [10, 2], 0))
        self.assertEqual(_store.get("99", hunger_plugin.EAT_PHASE_KEY), 2)
        self.assertTrue(debug_chara_edit.edit(20, 99, [10, 0], 0))
        self.assertEqual(_store.get("99", hunger_plugin.EAT_PHASE_KEY), 0)
        with mock.patch.object(contract, "active_plugins", return_value=()):
            self.assertNotIn(
                "[010]:吃饭状态", debug_chara_view.SCREENS[20][1](1)[0]
            )
            self.assertTrue(debug_chara_edit.edit(20, 1, [10, 0], 0))
        self.assertEqual(hunger.get_eat_phase(1), 2)

    def test_debug_reset_all_flags_also_resets_eat_phase(self) -> None:
        """调试常用更改 [011] 重置全角色特殊 flag 时同步清零 hunger.eat_phase。"""
        roster.add_character("0")
        roster.add_character("1")
        identity.update(1, adv=1, name="阿米娅")
        flags.set(1, rest=True)
        hunger.set_eat_phase(1, 2)
        debug_world_service.edit_player(11, 0)
        self.assertFalse(flags.get(1, "rest"))
        self.assertEqual(hunger.get_eat_phase(1), 0)
        hunger.set_eat_phase(1, 1)
        with mock.patch.object(contract, "active_plugins", return_value=()):
            debug_world_service.edit_player(11, 0)
        self.assertEqual(hunger.get_eat_phase(1), 1)

    def test_set_eat_phase_effect_rejects_non_int_payload(self) -> None:
        """hunger.eat_phase 效果处理器拒绝 bool 与字符串等非严格 int 载荷。"""
        roster.add_character("1")
        handle = contract.WriteHandle(core.world())
        for bad in (True, "1", None):
            with self.assertRaises(TypeError):
                action_effect_registry.run_effect(
                    hunger_plugin.EAT_PHASE_KEY,
                    handle,
                    action_effect_registry.ActionEffectContext(
                        who="1", payload=bad
                    ),
                )

    def test_obs12_reads_hunger_eat_phase_without_eat_food_keyerror(
        self,
    ) -> None:
        """OBS-12 不再读取已移除的 eat_food，按 hunger.eat_phase 判断助理进食豁免。"""
        ids = {
            "0": {"cid": 0, "name": "博士"},
            "1": {"cid": 1, "name": "阿米娅"},
        }

        def _state(extra: dict[str, core.JSON]) -> GameState:
            char1: dict[str, core.JSON] = {
                relations.assistant_services.key: {"2": 1},
                activity.BEHAVIOR: {
                    "behavior_id": constant.Behavior.SHARE_BLANKLY
                },
                **extra,
            }
            return GameState(
                clock=10,
                characters=Map(
                    {
                        "0": Character(
                            _idle_action("0", 10),
                            core.frozen_data(
                                {relations.assistant_character_id.key: 1}
                            ),
                        ),
                        "1": Character(
                            _idle_action("1", 10), core.frozen_data(char1)
                        ),
                    }
                ),
                data=core.frozen_data({identity.KEY: ids}),
            )

        with mock.patch.object(
            check_observable, "_sleep_level", return_value=0
        ):
            warnings = check_observable.check_observable_12(
                CheckContext(_state({}))
            )
            self.assertEqual([w.check_id for w in warnings], ["OBS-12"])
            self.assertEqual(
                check_observable.check_observable_12(
                    CheckContext(_state({hunger_plugin.EAT_PHASE_KEY: 1}))
                ),
                [],
            )

    def test_step_oracle_projection_matches_legacy_eat_food_and_action_fields(
        self,
    ) -> None:
        """step_oracle 稀疏投影使 hunger.eat_phase 与旧 chara.flags.eat_food 摘要完全一致。"""
        legacy_action = Action(
            "1",
            "gameplay_resolution.share_blankly",
            core.frozen_data(
                {
                    "behavior_id": "share_blankly",
                    "minutes": 1,
                    "fields": {"sp_flag.eat_food": 1},
                }
            ),
            10,
            1,
            ActionStatus.IN_PROGRESS,
            None,
            False,
        )
        migrated_action = Action(
            "1",
            "gameplay_resolution.share_blankly",
            core.frozen_data(
                {
                    "behavior_id": "share_blankly",
                    "minutes": 1,
                    "fields": {"hunger.eat_phase": 1},
                }
            ),
            10,
            1,
            ActionStatus.IN_PROGRESS,
            None,
            False,
        )
        legacy_state = GameState(
            clock=10,
            characters=Map(
                {
                    "0": Character(
                        _idle_action("0", 10),
                        core.frozen_data({flags.KEY: {}}),
                    ),
                    "1": Character(
                        legacy_action,
                        core.frozen_data(
                            {flags.KEY: {"eat_food": 1, "sleep": True}}
                        ),
                    ),
                    "2": Character(
                        _idle_action("2", 10),
                        core.frozen_data({flags.KEY: {"eat_food": 2}}),
                    ),
                }
            ),
            data=core.EMPTY_DATA,
        )
        migrated_state = GameState(
            clock=10,
            characters=Map(
                {
                    "0": Character(
                        _idle_action("0", 10),
                        core.frozen_data({hunger.EAT_PHASE_KEY: 0}),
                    ),
                    "1": Character(
                        migrated_action,
                        core.frozen_data(
                            {
                                flags.KEY: {"sleep": True},
                                hunger.EAT_PHASE_KEY: 1,
                            }
                        ),
                    ),
                    "2": Character(
                        _idle_action("2", 10),
                        core.frozen_data({hunger.EAT_PHASE_KEY: 2}),
                    ),
                }
            ),
            data=core.EMPTY_DATA,
        )
        self.assertEqual(
            canonical_digest(migrated_state), canonical_digest(legacy_state)
        )
        self.assertEqual(diff_states(migrated_state, legacy_state), [])
