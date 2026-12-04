"""玩家选动作期间 Map 载荷存档往返重放、派生键路径拒绝与旧版本升级剥离 map_paths 测试。"""

import json
import os
import tempfile
from collections.abc import Callable
from fractions import Fraction
from unittest import mock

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
    """验证含 Map 载荷的 Edit 往返重放、派生键 map_paths 拦截与跨版本升级兼容。"""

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

    def test_map_paths_under_derived_key_are_refused(self) -> None:
        """篡改 map_paths 指向派生全局键或其子路径时必须拒绝读取而非静默丢弃。"""
        core.reset_state(game(100, {"0": 100}))
        _write_slot()
        path = index.file(SAVE_ID, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            good = json.load(f)

        derived_key = next(iter(sorted(derived_registry.derived_keys())))
        for name, target in (
            ("derived_root", ["data", derived_key]),
            ("derived_child", ["data", derived_key, "injected"]),
        ):
            with self.subTest(name):
                doc = json.loads(json.dumps(good))
                doc["data"][derived_key] = {"injected": {}}
                doc[kernel_state.MAP_PATHS] = [
                    *doc[kernel_state.MAP_PATHS],
                    target,
                ]
                with self.assertRaises(index.SaveRefused):
                    kernel_state.decode(doc, tagged=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(doc, f, ensure_ascii=False)
                with self.assertRaisesRegex(index.SaveRefused, SAVE_ID):
                    kernel_state.read(SAVE_ID)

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
