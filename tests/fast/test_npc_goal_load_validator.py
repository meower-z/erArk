"""
干员私有目标（npc_ai.goal）禁用插件读档校验快速测试
===================================================
验证 goals.validate_goals_for_load 在读档校验阶段拒绝指向禁用或缺失插件行动的待执行
npc_ai.goal（抛 PluginSaveRefused 并点名插件），在对应插件启用或常规旧版目标时放行，
以及经 kernel_state.load 拒载时不修改活 World。
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from unittest import mock

from Script.Core import constant
from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus
from Script.Modules import backend_load_order
from Script.Modules.domains import _store as domain_store
from Script.Modules.npc_action_choice import goals
from Script.Modules.plugins import (
    ManifestCatalog,
    PluginManifest,
    PythonComponent,
)
from Script.Modules.save_load import index, kernel_state, plugin_saves, upgrade
from tests.fast.base import FastTestCase


class NpcGoalLoadValidatorTest(FastTestCase):
    """读档校验：npc_ai.goal 引用禁用插件行动时抛 PluginSaveRefused 并点名插件"""

    def tearDown(self) -> None:
        contract.mount_plugins(())
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        super().tearDown()

    def _idle_world_with_goal(self, kind: str, behavior_id: str) -> core.World:
        w = core.World(schema.default_schema(), clock=60)
        w.add_character(
            "1",
            Action(
                "1",
                core.idle.name,
                None,
                60,
                0,
                ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        w.set_table(
            "1",
            goals.KEY,
            {
                "kind": kind,
                "intent": {"behavior_id": behavior_id, "minutes": 15},
            },
        )
        return w

    def test_refuses_disabled_plugin_queued_goals_and_allows_when_active(
        self,
    ) -> None:
        """eat_bag_food/hunger_zero/buy_food 与含点 kind 均按运行时真实 action_id 校验。"""
        hunger_manifest = PluginManifest(
            id="hunger_mock",
            version="0.1.0",
            display_name="饥饿系统",
            root=Path("/tmp/hunger_mock"),
            kind="gameplay",
            python=PythonComponent(package="plugins.hunger_mock"),
            actions=(
                "gameplay_resolution.eat_bag_food",
                "gameplay_resolution.hunger_zero",
                "gameplay_resolution.buy_food",
                "gameplay_resolution.hunger_mock.eat_bag_food",
            ),
        )
        cat = ManifestCatalog((hunger_manifest,))

        for kind, beh in (
            ("eat_bag_food", "eat_food"),
            ("Behavior", constant.Behavior.MOVE),
            ("hunger_mock.eat_bag_food", "eat_food"),
        ):
            w_check = self._idle_world_with_goal(kind, beh)
            runtime_act = goals.action_for(1, w_check)
            assert runtime_act is not None
            self.assertEqual(
                goals._goal_action_id(
                    kind, {"behavior_id": beh, "minutes": 15}
                ),
                runtime_act.action_id,
            )

        with mock.patch.object(
            core, "active_actions", return_value=frozenset({core.idle.name})
        ):
            for kind, beh in (
                ("eat_bag_food", "eat_food"),
                ("hunger_zero", "eat_food"),
                ("buy_food", "buy_food"),
                ("hunger_mock.eat_bag_food", "eat_food"),
            ):
                with self.subTest(kind=kind):
                    w = self._idle_world_with_goal(kind, beh)
                    with self.assertRaises(
                        plugin_saves.PluginSaveRefused
                    ) as raised:
                        plugin_saves.validate_world_for_load(
                            w, save_id="slot_g", catalog=cat
                        )
                    msg = str(raised.exception)
                    self.assertIn("饥饿系统", msg)
                    self.assertIn("hunger_mock", msg)

            w_legacy = self._idle_world_with_goal(
                "move", constant.Behavior.MOVE
            )
            plugin_saves.validate_world_for_load(
                w_legacy, save_id="slot_ok", catalog=cat
            )

        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        w_unknown = self._idle_world_with_goal("removed_mod.eat", "eat_food")
        with self.assertRaisesRegex(
            plugin_saves.PluginSaveRefused, "removed_mod\\.eat"
        ):
            plugin_saves.validate_world_for_load(
                w_unknown, save_id="slot_u", catalog=cat
            )

        plug = contract.Plugin("hunger_mock")
        plug.action("eat_bag_food", start=lambda _v, _a: None)
        contract.mount_plugins((plug,))
        w_dotted = self._idle_world_with_goal(
            "hunger_mock.eat_bag_food", "eat_food"
        )
        with self.assertRaisesRegex(
            plugin_saves.PluginSaveRefused,
            "gameplay_resolution\\.hunger_mock\\.eat_bag_food",
        ):
            plugin_saves.validate_world_for_load(
                w_dotted, save_id="slot_mismatch", catalog=cat
            )

        w_active = self._idle_world_with_goal("eat_bag_food", "eat_food")
        plugin_saves.validate_world_for_load(
            w_active, save_id="slot_on", catalog=cat
        )

    def test_refuses_disabled_plugin_goal_for_offstage_character(self) -> None:
        """停放在 roster.offstage 的离场角色携带禁用插件 npc_ai.goal 时同样拒载。"""
        manifest = PluginManifest(
            id="hunger_offstage",
            version="0.1.0",
            display_name="饥饿系统",
            root=Path("/tmp/hunger_offstage"),
            kind="gameplay",
            python=PythonComponent(package="plugins.hunger_offstage"),
            actions=("gameplay_resolution.eat_bag_food",),
        )
        cat = ManifestCatalog((manifest,))
        w = self._idle_world_with_goal("eat_bag_food", "eat_food")
        domain_store.park_character(w, "1")
        self.assertFalse(w.has_character("1"))
        self.assertTrue(w.has_table(None, domain_store.OFFSTAGE))

        with mock.patch.object(
            core, "active_actions", return_value=frozenset({core.idle.name})
        ):
            with self.assertRaisesRegex(
                plugin_saves.PluginSaveRefused,
                "饥饿系统.*hunger_offstage",
            ):
                plugin_saves.validate_world_for_load(
                    w, save_id="slot_off", catalog=cat
                )

        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        plugin_saves.validate_world_for_load(
            w, save_id="slot_off_ok", catalog=cat
        )

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(index, "SAVE_DIR", tmp),
                mock.patch.object(
                    plugin_saves, "mounted_catalog", return_value=cat
                ),
            ):
                save_dir = Path(tmp) / "offstage_goal_refuse"
                save_dir.mkdir(parents=True, exist_ok=True)
                doc = {
                    "version": upgrade.CURRENT,
                    "clock": 100,
                    "characters": {},
                    "data": {
                        domain_store.OFFSTAGE: {
                            "1": {
                                goals.KEY: {
                                    "kind": "eat_bag_food",
                                    "intent": {
                                        "behavior_id": "eat_food",
                                        "minutes": 15,
                                    },
                                }
                            }
                        }
                    },
                    "head": {},
                }
                (save_dir / index.SAVE_FILE).write_text(
                    json.dumps(doc), encoding="utf-8"
                )
                core.reset_state(
                    core.GameState(12, core.EMPTY_CHARACTERS, core.EMPTY_DATA)
                )
                before_world = core.world()
                with mock.patch.object(
                    core,
                    "active_actions",
                    return_value=frozenset({core.idle.name}),
                ):
                    with self.assertRaisesRegex(
                        index.SaveRefused, "饥饿系统.*hunger_offstage"
                    ):
                        kernel_state.load("offstage_goal_refuse")
                self.assertIs(core.world(), before_world)
                self.assertEqual(core.clock(), 12)

    def test_kernel_state_load_refuses_disabled_goal_without_mutating_live_world(
        self,
    ) -> None:
        """经 kernel_state.load 读入含禁用插件待执行目标的存档时拒载且不改活 World。"""
        manifest = PluginManifest(
            id="hunger_disabled",
            version="0.1.0",
            display_name="饥饿玩法",
            root=Path("/tmp/hunger_disabled"),
            kind="gameplay",
            python=PythonComponent(package="plugins.hunger_disabled"),
            actions=("gameplay_resolution.eat_bag_food",),
        )
        cat = ManifestCatalog((manifest,))
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(index, "SAVE_DIR", tmp),
                mock.patch.object(
                    plugin_saves, "mounted_catalog", return_value=cat
                ),
            ):
                save_dir = Path(tmp) / "goal_refuse_slot"
                save_dir.mkdir(parents=True, exist_ok=True)
                doc = {
                    "version": upgrade.CURRENT,
                    "clock": 100,
                    "characters": {
                        "1": {
                            "action": {
                                "action_id": core.idle.name,
                                "action_data": None,
                                "start": 100,
                                "duration": 0,
                                "status": "finished",
                                "interrupted_at": None,
                                "end_settled": True,
                            },
                            "data": {
                                goals.KEY: {
                                    "kind": "eat_bag_food",
                                    "intent": {
                                        "behavior_id": "eat_food",
                                        "minutes": 15,
                                    },
                                }
                            },
                        }
                    },
                    "data": {},
                    "head": {},
                }
                (save_dir / index.SAVE_FILE).write_text(
                    json.dumps(doc), encoding="utf-8"
                )
                core.reset_state(
                    core.GameState(12, core.EMPTY_CHARACTERS, core.EMPTY_DATA)
                )
                before_world = core.world()
                with mock.patch.object(
                    core,
                    "active_actions",
                    return_value=frozenset({core.idle.name}),
                ):
                    with self.assertRaisesRegex(
                        index.SaveRefused, "饥饿玩法.*hunger_disabled"
                    ):
                        kernel_state.load("goal_refuse_slot")
                self.assertIs(core.world(), before_world)
                self.assertEqual(core.clock(), 12)
