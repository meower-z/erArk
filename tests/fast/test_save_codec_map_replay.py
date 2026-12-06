"""玩家选动作期间 Map 载荷存档往返重放、派生键路径剥离重建与跨版本升级兼容测试。"""

import json
import os
import tempfile
from collections.abc import Callable
from fractions import Fraction
from types import MappingProxyType
from unittest import mock

from immutables import Map

from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    body_manage,
    flags,
    fridge,
    inventory,
    status,
)
from Script.Modules.gameplay_resolution import derived_registry, edits, working
from Script.Modules.save_load import index, kernel_state, upgrade
from tests.fast.base import FastTestCase
from tests.fast.test_save_load_kernel_state import game

SAVE_ID = "map_replay_test"
""" 测试用的临时存档槽位编号。 """


def _write_slot() -> None:
    """将当前内核状态与最小存档头写入临时测试槽位。"""
    when = "2026-06-01T08:00:00"
    kernel_state.write(SAVE_ID, {"game_time": when, "save_time": when})


class MapOperandReplayTest(FastTestCase):
    """验证含 Map 载荷的 Edit 往返重放、派生键 map_paths 剥离重建与跨版本升级兼容。"""

    def setUp(self) -> None:
        """为每条测试隔离临时存档目录。"""
        super().setUp()
        self.save_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", self.save_dir))

    def test_edit_picks_round_trip_and_replay_identically(self) -> None:
        """十类玩家选择 Edit 与离场能力表经真实槽位存读后动作、状态与基线重放均完全一致。"""
        seed = game(100, {"0": 100, "1": 200})
        with working.based_on(seed) as setup_buf:
            abilities.ability(0).replace({1: 1, 2: 2})
            abilities.talent(0).replace({5: 1})
            abilities.ability(1).replace({1: 8, 3: 6})
            abilities.experience(1).replace({2: 9})
            abilities.ability(7).replace({1: 4})
            status.replace(0, {1: 1, 2: Fraction(1, 2)})
            inventory.replace_items(0, {10: 1})
            fridge.add(fridge.MILK, 1, 80)
            flags.set(0, rest=True)
            body_manage.set(0, 1, 1)
            base = core.preview(seed, setup_buf.effects())

        ab, st, inv, fr = abilities, status, inventory, fridge
        cases: tuple[tuple[str, Callable[[], object]], ...] = (
            ("ability_input", lambda: ab.ability(0).replace({1: 3, 2: 5})),
            ("ability_table", lambda: ab.ability(0).replace(ab.ability(1))),
            ("ability_empty", lambda: ab.ability(0).replace({})),
            ("abilities_clear", lambda: ab.clear(0)),
            ("abilities_copy", lambda: ab.copy_tables(1, 0)),
            (
                "status_replace",
                lambda: st.replace(0, {1: 4, 2: Fraction(3, 2)}),
            ),
            ("inventory_replace", lambda: inv.replace_items(0, {10: 2, 20: 7})),
            (
                "fridge_ops",
                lambda: (fr.take(fr.MILK, 1), fr.add(fr.URINE, 1, 30)),
            ),
            ("flags_set", lambda: flags.set(0, tired=True, is_follow=2)),
            ("whole_value", lambda: body_manage.set(0, 1, 2)),
            ("offstage_ability", lambda: ab.ability(7).replace({1: 9, 4: 2})),
        )

        def replay_on(
            base_s: core.GameState, act: core.Action
        ) -> core.GameState:
            """在指定基线状态上重放单个 Edit 动作并返回预演结果状态。"""
            with working.based_on(base_s) as replay_buf:
                core._bodies[edits.EDIT](act)
                return core.preview(base_s, replay_buf.effects())

        for name, mutate in cases:
            with self.subTest(name):
                core.reset_state(base)
                buf = working.open_pick()
                mutate()
                carried, interrupts = working.finish_pick(buf)
                core.reset_state(
                    core.with_action(
                        base, "0", edits.edit_action(name, interrupts, carried)
                    )
                )
                saved_state = core.state()
                act = saved_state.characters["0"].action
                _write_slot()
                loaded, version = kernel_state.read(SAVE_ID)
                self.assertEqual(
                    (loaded, version), (saved_state, upgrade.CURRENT)
                )
                assert loaded is not None
                loaded_act = loaded.characters["0"].action
                self.assertEqual(loaded_act, act)
                post = replay_on(base, loaded_act)
                self.assertEqual(post, replay_on(base, act))
                self.assertNotEqual(post, base)

    def test_map_paths_under_derived_key_are_stripped_and_rebuilt(self) -> None:
        """曾落盘为持久化 Map 的全局键在转为派生键后，读档应剥离其旧值与 map_paths 并重建。"""
        base = game(100, {"0": 100})
        persisted_state = core.with_value(
            core.with_value(
                core.with_value(
                    base,
                    None,
                    "plugin.formerly_persisted",
                    core.frozen_data({"outer": core.frozen_data({"stale": 1})}),
                ),
                None,
                "plugin.transient_map",
                core.frozen_data({"drop": 2}),
            ),
            None,
            "plugin.kept_map",
            core.frozen_data({"keep": 7}),
        )
        with mock.patch.dict(derived_registry._derived, {}, clear=True):
            core.reset_state(persisted_state)
            _write_slot()
            path = index.file(SAVE_ID, index.SAVE_FILE)
            with open(path, encoding="utf-8") as f:
                saved_doc = json.load(f)

            self.assertIn("plugin.formerly_persisted", saved_doc["data"])
            self.assertIn(
                ["data", "plugin.formerly_persisted"],
                saved_doc[kernel_state.MAP_PATHS],
            )
            self.assertIn(
                ["data", "plugin.formerly_persisted", "outer"],
                saved_doc[kernel_state.MAP_PATHS],
            )
            self.assertIn(
                ["data", "plugin.transient_map"],
                saved_doc[kernel_state.MAP_PATHS],
            )

            def rebuild_formerly_persisted(
                state: core.GameState,
            ) -> core.GameState:
                """按角色数量重建曾落盘的派生全局键。"""
                return core.with_value(
                    state,
                    None,
                    "plugin.formerly_persisted",
                    core.frozen_data({"rebuilt": len(state.characters)}),
                )

            derived_registry.register_derived("plugin.transient_map")
            derived_registry.register_derived(
                "plugin.formerly_persisted", rebuild_formerly_persisted
            )

            loaded, version = kernel_state.read(SAVE_ID)
            self.assertEqual(version, upgrade.CURRENT)
            assert loaded is not None
            self.assertNotIn("plugin.transient_map", loaded.data)
            rebuilt = loaded.data["plugin.formerly_persisted"]
            self.assertIs(type(rebuilt), Map)
            assert isinstance(rebuilt, Map)
            self.assertEqual(dict(rebuilt), {"rebuilt": 1})
            kept = loaded.data["plugin.kept_map"]
            self.assertIs(type(kept), Map)
            assert isinstance(kept, Map)
            self.assertEqual(dict(kept), {"keep": 7})

            absent_doc = json.loads(json.dumps(saved_doc))
            absent_doc["data"].pop("plugin.formerly_persisted")
            decoded_absent = kernel_state.decode(absent_doc, tagged=True)
            rebuilt_absent = decoded_absent.data["plugin.formerly_persisted"]
            self.assertIs(type(rebuilt_absent), Map)
            assert isinstance(rebuilt_absent, Map)
            self.assertEqual(dict(rebuilt_absent), {"rebuilt": 1})

            dup_doc = json.loads(json.dumps(saved_doc))
            dup_doc[kernel_state.MAP_PATHS].append(
                ["data", "plugin.formerly_persisted"]
            )
            with self.assertRaises(index.SaveRefused):
                kernel_state.decode(dup_doc, tagged=True)

    def test_v33_upgrade_to_future_version_preserves_map_paths(self) -> None:
        """v33 升至未来版本时保留 map_paths 并还原各类 Map，而低于 v33 升级仍剥离旧表。"""
        seed = game(100, {"0": 100, "1": 200})
        with working.based_on(seed) as setup_buf:
            abilities.ability(0).replace({1: 1, 2: 2})
            base = core.preview(seed, setup_buf.effects())
        base = core.with_value(
            core.with_value(
                core.with_value(
                    base,
                    "0",
                    "custom.char_map",
                    core.frozen_data({"c": 1}),
                ),
                None,
                "custom.global_map",
                core.frozen_data({"nested": core.frozen_data({"n": 2})}),
            ),
            None,
            "custom.plain",
            {"p": 3},
        )
        core.reset_state(base)
        buf = working.open_pick()
        abilities.ability(0).replace({1: 3, 2: 5})
        carried, interrupts = working.finish_pick(buf)
        saved_state = core.with_action(
            base, "0", edits.edit_action("upgrade_v34", interrupts, carried)
        )
        core.reset_state(saved_state)
        _write_slot()

        path = index.file(SAVE_ID, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            v33_doc = json.load(f)
        self.assertEqual(v33_doc["version"], kernel_state.MAP_PATHS_SINCE)
        self.assertTrue(
            any(
                p[:4] == ["characters", "0", "action", "action_data"]
                for p in v33_doc[kernel_state.MAP_PATHS]
            )
        )

        future_steps = {
            **upgrade.STEPS,
            33: lambda d: {**d, "version": 34},
        }
        with (
            mock.patch.object(upgrade, "CURRENT", 34),
            mock.patch.object(upgrade, "STEPS", future_steps),
        ):
            loaded, version = kernel_state.read(SAVE_ID)
            self.assertEqual(version, 34)
            self.assertEqual(loaded, saved_state)
            assert loaded is not None
            self.assertEqual(
                loaded.characters["0"].action,
                saved_state.characters["0"].action,
            )
            self.assertIs(
                type(loaded.characters["0"].data["custom.char_map"]), Map
            )
            got_global = loaded.data["custom.global_map"]
            self.assertIs(type(got_global), Map)
            assert isinstance(got_global, Map)
            self.assertIs(type(got_global["nested"]), Map)
            self.assertIs(type(loaded.data["custom.plain"]), MappingProxyType)

            v30_doc = json.loads(json.dumps(v33_doc))
            v30_doc["version"] = 30
            v30_doc["data"]["roster.active"] = [0]
            v30_doc["characters"]["1"]["data"][abilities.ABILITY] = {"1": 5}
            v30_doc[kernel_state.MAP_PATHS] = [
                *v30_doc[kernel_state.MAP_PATHS],
                ["characters", "1", "data", abilities.ABILITY],
            ]
            with open(path, "w", encoding="utf-8") as f:
                json.dump(v30_doc, f, ensure_ascii=False)
            loaded_v30, version_v30 = kernel_state.read(SAVE_ID)
            self.assertEqual(version_v30, 34)
            assert loaded_v30 is not None
            self.assertNotIn("1", loaded_v30.characters)

    def test_pre_v33_upgrade_strips_stale_map_paths(self) -> None:
        """旧版本号存档若携带过时 map_paths，升级路径先剥离该字段再按旧格式平滑迁移。"""
        core.reset_state(game(100, {"0": 100, "1": 200}))
        _write_slot()
        path = index.file(SAVE_ID, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        self.assertIn(kernel_state.MAP_PATHS, doc)
        doc["version"] = 30
        doc["data"]["roster.active"] = [0]
        doc["characters"]["1"]["data"][abilities.ABILITY] = {"1": 5}
        doc[kernel_state.MAP_PATHS] = [
            *doc[kernel_state.MAP_PATHS],
            ["characters", "1", "data", abilities.ABILITY],
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)

        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertNotIn("1", loaded.characters)
        self.assertTrue(os.path.isfile(path))
