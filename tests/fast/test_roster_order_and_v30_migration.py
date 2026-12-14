"""
在编名册跨哈希种子迭代顺序与版本 30 存档停放合并回归测试
==========================================================
验证两项单一数据源名册回归约束：
- roster.active() 在不同 PYTHONHASHSEED 进程中保持完全一致的迭代与随机抽取顺序，
  无论直接读取 GameState 还是读取包含暂存增删的缓冲区；
- 版本 30 升版本 31 迁移将非在编角色移回 roster.offstage 时，保留已有停放记录中的不冲突键，
  并在两处存在重复键或停放结构损坏时以 SaveRefused 拒绝存档且不破坏当前状态。
"""

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from typing import Any, cast
from unittest import mock

from Script.Core import num, save_handle
from Script.Kernel import core
from Script.Modules.domains import (
    _store,
    country,
    dirty,
    needs,
    playthrough,
)
from tests import hunger_level as hunger
from Script.Modules.save_load import index, upgrade
from tests import kernel_data, npc_templates
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import ROOT

_HASH_SEED_PROBE = """
import json
import random
from Script.Kernel import core
from Script.Modules.domains import _store, roster

cids = (1, 9, 17, 25, 33, 41, 49, 57)
mut = core.EMPTY_CHARACTERS.mutate()
mut["0"] = core.Character(
    core.Action("0", core.idle.name, None, 0, 0), core.EMPTY_DATA
)
for cid in cids:
    who = str(cid)
    mut[who] = core.Character(
        core.Action(who, core.idle.name, None, 0, 0), core.EMPTY_DATA
    )
state = core.GameState(0, mut.finish(), core.EMPTY_DATA)
direct = list(roster.active(state))
picked = random.Random(42).choice(direct)
core.reset_state(state)
with core.world().speculate():
    _store.park_character(core.world(), "17")
    _store.unpark_character(core.world(), "65")
    buffered = list(roster.active())
print(json.dumps({"direct": direct, "picked": picked, "buffered": buffered}))
"""


class RosterActiveOrderTest(FastTestCase):
    """验证 roster.active() 在不同 PYTHONHASHSEED 下保持确定性迭代与抽取顺序"""

    def test_active_iteration_and_choice_match_across_hash_seeds(self) -> None:
        """不同 PYTHONHASHSEED 子进程对冲突整型干员 ID 的 roster.active() 迭代与随机抽取一致"""
        expected_direct = list(set((1, 9, 17, 25, 33, 41, 49, 57)))
        expected_buffered = list(set((1, 9, 25, 33, 41, 49, 57, 65)))
        outputs: list[dict[str, Any]] = []
        for seed in ("1", "5"):
            result = subprocess.run(
                [sys.executable, "-c", _HASH_SEED_PROBE],
                cwd=ROOT,
                env={**os.environ, "PYTHONHASHSEED": seed},
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])
            outputs.append(json.loads(result.stdout.strip()))
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0]["direct"], expected_direct)
        self.assertEqual(outputs[0]["buffered"], expected_buffered)


class V30OffstageMigrationMergeTest(FastTestCase):
    """验证版本 30 升版本 31 迁移合并角色与停放区不冲突键并拒绝重复键冲突"""

    SLOT = "roster_v30_offstage_merge"

    def setUp(self) -> None:
        """搭建最小合成世界与临时存档目录"""
        super().setUp()
        self.enterContext(npc_templates.only(npc_templates.template()))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))
        self.enterContext(mock.patch.object(core, "_events", []))
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        core.reset_state(kernel_data.reprojected(core.world()))
        kernel_data.written(country.fill)
        kernel_data.written(playthrough.reset_difficulty_and_birth)

    def _rewrite(self, mutator: Any) -> None:
        path = index.file(self.SLOT, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        mutator(payload)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    def test_v30_migration_merges_disjoint_offstage_and_refuses_conflicts(
        self,
    ) -> None:
        """漂移的 v30 存档同时含 characters 与 offstage 字段时合并互不冲突键，冲突或损坏时拒绝读档"""
        save_handle.establish_save(self.SLOT)

        def make_disjoint(payload: dict[str, Any]) -> None:
            payload["version"] = 30
            payload["data"]["roster.active"] = [2]
            char_data = payload["characters"]["1"]["data"]
            char_data.pop(needs.LEGACY_KEY, None)
            char_data[dirty.KEY] = {"mouth": 7}
            char_data["open"] = True
            offstage = payload["data"].setdefault(_store.OFFSTAGE, {})
            offstage["1"] = {needs.LEGACY_KEY: {"hunger": 55}}

        self._rewrite(make_disjoint)
        save_handle.input_load_save(self.SLOT)
        state = core.world().snapshot_with_index()
        self.assertNotIn("1", state.characters)
        offstage = cast(
            Mapping[str, Mapping[str, Any]],
            core.value(state, None, _store.OFFSTAGE),
        )
        self.assertIn("1", offstage)
        self.assertEqual(offstage["1"][hunger.KEY], num.from_int(55))
        self.assertEqual(offstage["1"][dirty.KEY]["mouth"], 7)
        self.assertNotIn("open", offstage["1"])

        def make_conflict(payload: dict[str, Any]) -> None:
            payload["version"] = 30
            payload["data"]["roster.active"] = [2]
            payload["characters"]["1"]["data"][needs.LEGACY_KEY] = {
                "hunger": 10
            }
            offstage_map = payload["data"].setdefault(_store.OFFSTAGE, {})
            offstage_map["1"] = {needs.LEGACY_KEY: {"hunger": 55}}

        self._rewrite(make_conflict)
        before = core.world().snapshot_with_index()
        with self.assertRaises(index.SaveRefused):
            save_handle.input_load_save(self.SLOT)
        self.assertEqual(core.world().snapshot_with_index(), before)

    def test_v30_migration_refuses_malformed_offstage_shapes(self) -> None:
        """版本 30 迁移遇到非字典的 roster.offstage 或损坏的角色停放条目时抛 SaveRefused"""
        bad_entry: dict[str, Any] = {
            "version": 30,
            "clock": 0,
            "characters": {
                "0": {"action": {}, "data": {}},
                "1": {"action": {}, "data": {dirty.KEY: {"mouth": 1}}},
            },
            "data": {
                "roster.active": [],
                _store.OFFSTAGE: {"1": "corrupted"},
            },
        }
        with self.assertRaises(index.SaveRefused):
            upgrade.migrate_v30_roster_active(bad_entry)

        bad_table: dict[str, Any] = {
            "version": 30,
            "clock": 0,
            "characters": {
                "0": {"action": {}, "data": {}},
                "1": {"action": {}, "data": {dirty.KEY: {"mouth": 1}}},
            },
            "data": {
                "roster.active": [],
                _store.OFFSTAGE: ["not", "a", "dict"],
            },
        }
        with self.assertRaises(index.SaveRefused):
            upgrade.migrate_v30_roster_active(bad_table)
