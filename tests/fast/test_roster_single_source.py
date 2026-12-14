"""
在编名册单一数据源、存档升级与每步规模缩放测试
================================================
验证以 GameState.characters（排除 0 号玩家）为在编干员唯一数据源后的核心不变量：
- 名册增删、批量替换与净差量抵消直接同步到 GameState.characters，不写 roster.active，且绝不触碰 0 号玩家；
- 离场停放与回岛恢复、同一步 102->103 成长资格校验、玩家选择草稿（carried/replay）及陈旧选择拒收；
- 同一步离场后丢弃其打断并保留他人打断，且已移除旧的 roster_changes / actions.roster / plan_queue.drain 桥接；
- 版本 30（正常、漂移、畸形）与版本 0 旧存档无损升级至版本 31 并清除 roster.active；
- N=20 与 N=200 在编干员下每步提交零名册扫描、零资格重检且耗时呈常数阶。
"""

import json
import os
import tempfile
import time
from collections.abc import Mapping
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Core import num, save_handle
from Script.Kernel import core
from Script.Modules.domains import (
    _store,
    abilities,
    country,
    needs,
    playthrough,
    roster,
    scene_state,
)
from tests import hunger_level as hunger
from Script.Modules.gameplay_resolution import actions, edits
from Script.Modules.save_load import index, upgrade
from Script.Modules.tk_ui import player_pick
from tests import chara_projection, kernel_data, legacy_save, npc_templates
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy


class SingleSourceRosterTest(FastTestCase):
    """单一数据源名册读写、离场停放、玩家选择重放与同一步打断丢弃"""

    def setUp(self) -> None:
        """搭建玩家 0 与两名初始在编干员并投影为含 0 号玩家的完整内核状态"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        core.reset_state(kernel_data.reprojected(core.world()))

    def test_single_source_crud_never_writes_key_or_touches_player(
        self,
    ) -> None:
        """全部名册写操作直接更新 GameState.characters，不写 roster.active，且绝不移出玩家 0"""
        self.assertNotIn(roster.ACTIVE, core.world().global_data())
        self.assertEqual(list(core.world().character_keys()), ["0", "1", "2"])
        self.assertFalse(roster.has(0))
        self.assertTrue(roster.has(1))
        self.assertEqual(roster.count(), 2)
        self.assertEqual(roster.active_sorted(), (1, 2))

        kernel_data.put(roster.discard, 0)
        self.assertIn("0", core.world().character_keys())
        with self.assertRaises(KeyError):
            kernel_data.put(roster.remove, 0)

        kernel_data.put(roster.clear_active)
        self.assertEqual(list(core.world().character_keys()), ["0"])
        self.assertEqual(roster.active_sorted(), ())
        self.assertNotIn(roster.ACTIVE, core.world().global_data())

        kernel_data.put(roster.set_active, [2, 1])
        self.assertEqual(list(core.world().character_keys()), ["0", "1", "2"])
        kernel_data.put(roster.drop_active, {0, 1})
        self.assertEqual(list(core.world().character_keys()), ["0", "2"])

        before_snap = core.world().snapshot_with_index()
        with kernel_data.scratch():
            roster.remove(2)
            roster.add(2)
            roster.add(1)
            roster.remove(1)
            self.assertEqual(sorted(core.world().character_keys()), ["0", "2"])
        self.assertEqual(core.world().snapshot_with_index(), before_snap)

    def test_offstage_round_trip_and_same_step_growth_eligibility(
        self,
    ) -> None:
        """离场停放与回岛恢复完整保留角色数据，同一步 102->103 成长通过资格校验，101/102 仍被拒"""
        kernel_data.put(hunger.set, 2, num.from_int(77))
        kernel_data.put(roster.remove, 2)
        self.assertNotIn("2", core.world().character_keys())
        offstage = cast(
            Mapping[str, Mapping[str, core.JSON]],
            core.world().global_data().get(_store.OFFSTAGE),
        )
        self.assertIn("2", offstage)
        self.assertEqual(hunger.get(2), num.from_int(77))

        kernel_data.put(roster.add, 2)
        self.assertIn("2", core.world().character_keys())
        self.assertEqual(hunger.get(2), num.from_int(77))
        offstage_after = cast(
            Mapping[str, Mapping[str, core.JSON]],
            core.world().global_data().get(_store.OFFSTAGE) or {},
        )
        self.assertNotIn("2", offstage_after)

        self.world.chara(9301, "幼童")
        with kernel_data.writing():
            abilities.talent(9301)[102] = 1
            roster.discard(9301)
        self.assertNotIn("9301", core.world().character_keys())
        with self.assertRaises(ValueError):
            kernel_data.put(roster.add, 9301)
        with kernel_data.writing():
            abilities.talent(9301)[102] = 0
            abilities.talent(9301)[103] = 1
            roster.add(9301)
        self.assertIn("9301", core.world().character_keys())

    def test_pick_draft_carries_and_replays_roster_mutations(self) -> None:
        """玩家选择草稿里的名册增删编码进 Edit 行动并在重放时生效，状态漂移时重放报 RuntimeError"""
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("roster_panel"),
        ):
            roster.discard(2)
        act = chosen.exception.action
        self.assertEqual(act.action_id, edits.EDIT)
        carried = cast(Mapping[str, Any], act.action_data)["effects"]
        self.assertIn({"op": "remove_character", "who": "2"}, carried)

        with kernel_data.scratch():
            core.replay_pick_draft(carried, ())
            after = core.world().snapshot_with_index()
        self.assertNotIn("2", after.characters)
        self.assertIsNone(scene_state.room_of(2, after))

        with (
            kernel_data.scratch(after),
            self.assertRaisesRegex(RuntimeError, "does not follow"),
        ):
            core.replay_pick_draft(carried, ())

        core.reset_state(after)
        with (
            self.assertRaises(player_pick.Chosen) as rejoin,
            player_pick.picking(),
            player_pick.drafting("roster_panel"),
        ):
            roster.add(2)
        rejoin_carried = cast(
            Mapping[str, Any], rejoin.exception.action.action_data
        )["effects"]
        self.assertTrue(
            any(
                eff.get("op") == "add_character" and eff.get("who") == "2"
                for eff in rejoin_carried
            )
        )
        with kernel_data.scratch():
            core.replay_pick_draft(rejoin_carried, ())
            joined = core.world().snapshot_with_index()
        self.assertIn("2", joined.characters)
        self.assertIsNotNone(scene_state.room_of(2, joined))

    def test_legacy_reconciliation_bridge_removed_and_interrupts_respect_leaves(
        self,
    ) -> None:
        """旧的 actions.roster 已删除，同一步离场后丢弃其打断并保留他人打断"""
        self.assertFalse(hasattr(actions, "roster"))
        with kernel_data.scratch() as w:
            for who in ("1", "2"):
                w.set_action(
                    who,
                    core.Action(
                        who,
                        core.idle.name,
                        None,
                        w.clock,
                        10,
                        core.ActionStatus.IN_PROGRESS,
                    ),
                )
            roster.discard(2)
            core.interrupt("1")
            core.interrupt("2")
            self.assertEqual(
                w.action("1").status, core.ActionStatus.INTERRUPTED
            )
            self.assertFalse(w.has_character("2"))


class RosterSaveMigrationTest(FastTestCase):
    """版本 30 存档升版本 31 与版本 0 旧存档载入的单一数据源迁移测试"""

    SLOT = "roster_v31_migration"

    def setUp(self) -> None:
        """配置临时存档目录与极简合成模板，避免触发全量配置加载"""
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

    def test_v30_clean_and_drifted_saves_migrate_to_v31(self) -> None:
        """版本 30 存档升级到 31 时清除 roster.active 并把漂移名单、停放数据与残留 0 号玩家整理到位"""
        kernel_data.put(hunger.set, 2, num.from_int(66))
        kernel_data.put(roster.discard, 2)
        save_handle.establish_save(self.SLOT)
        saved_doc = index.document(self.SLOT)
        self.assertEqual((saved_doc["version"], upgrade.CURRENT), (36, 36))
        self.assertNotIn("roster.active", saved_doc["data"])

        def make_drifted_v30(payload: dict[str, Any]) -> None:
            payload["version"] = 30
            payload.pop("plugins", None)
            payload["data"]["roster.active"] = [0, 2]
            payload["data"][_store.OFFSTAGE]["2"].setdefault(
                needs.LEGACY_KEY, {}
            )["hunger"] = 66

        self._rewrite(make_drifted_v30)
        save_handle.input_load_save(self.SLOT)
        state = core.world().snapshot_with_index()
        self.assertNotIn("roster.active", state.data)
        self.assertEqual(sorted(state.characters), ["0", "2"])
        self.assertEqual(roster.active_sorted(state), (2,))
        self.assertEqual(hunger.get(2), num.from_int(66))
        offstage = cast(
            Mapping[str, Mapping[str, core.JSON]],
            core.value(state, None, _store.OFFSTAGE),
        )
        self.assertIn("1", offstage)
        self.assertNotIn("2", offstage)

    def test_v30_malformed_data_is_refused(self) -> None:
        """版本 30 存档的 data 字段畸形时读档抛 SaveRefused 且内核状态不变"""
        save_handle.establish_save(self.SLOT)

        def corrupt(payload: dict[str, Any]) -> None:
            payload["version"] = 30
            payload["data"] = []

        self._rewrite(corrupt)
        before = core.world().snapshot_with_index()
        with self.assertRaisesRegex(index.SaveRefused, self.SLOT):
            save_handle.input_load_save(self.SLOT)
        self.assertEqual(core.world().snapshot_with_index(), before)

    def test_v0_pickle_save_loads_without_roster_active_key(self) -> None:
        """版本 0 旧 pickle 存档的 npc_id_got（含残留 0）载入后直接投影到 characters 且不残留 roster.active"""
        save_handle.establish_save(self.SLOT)
        head = index.head(self.SLOT)
        os.remove(index.file(self.SLOT, index.SAVE_FILE))
        legacy_save.write_head(self.SLOT, head)
        legacy = legacy_save.old(
            "Cache",
            npc_id_got={0, 1},
            forbidden_npc_id={2},
            npc_name_data={"博士", "干员甲"},
            character_data=chara_projection.pickled_characters(),
        )
        legacy_save.write_cache(self.SLOT, legacy)
        save_handle.input_load_save(self.SLOT)
        state = core.world().snapshot_with_index()
        self.assertNotIn("roster.active", state.data)
        self.assertEqual(sorted(state.characters), ["0", "1"])
        self.assertEqual(roster.active_sorted(state), (1,))
        self.assertEqual(roster.forbidden(state), {2})


class RosterStepScalingTest(KernelTestCase):
    """验证移除每步全量名册对账后，ApplyEffects 阶段不再随在编干员数 N 增长"""

    def _build_state(self, n_npcs: int) -> core.GameState:
        chars_mut = core.EMPTY_CHARACTERS.mutate()
        chars_mut["0"] = core.Character(
            core.Action("0", core.idle.name, None, 0, 1000),
            Map({"go": False}),
        )
        for cid in range(1, n_npcs + 1):
            who = str(cid)
            chars_mut[who] = core.Character(
                core.Action(who, core.idle.name, None, 0, 1000),
                core.EMPTY_DATA,
            )
        return core.GameState(0, chars_mut.finish(), core.EMPTY_DATA)

    def _time_apply_steps(self, n_npcs: int, rounds: int) -> tuple[float, int]:
        toy = Toy()
        key = toy.name("counter")
        state = self._build_state(n_npcs)
        core.load((roster, toy.module))
        core.reset_state(state)
        w = core.world()

        with mock.patch.object(
            roster, "require_eligible", wraps=roster.require_eligible
        ) as check_mock:
            t0 = time.process_time()
            for i in range(rounds):
                with w.transaction():
                    w.set_table("0", key, i + 1)
                core.instant()
            elapsed = time.process_time() - t0
            calls = check_mock.call_count
        self.assertEqual(core.world().character_data("0").get(key), rounds)
        return elapsed, calls

    def test_commit_scales_o1_from_20_to_200_characters(self) -> None:
        """20 名与 200 名在编干员各跑 600 次事务提交，资格校验调用次数恒为 0 且耗时比远低于线性"""
        t_small, calls_small = self._time_apply_steps(20, 600)
        t_large, calls_large = self._time_apply_steps(200, 600)
        self.assertEqual((calls_small, calls_large), (0, 0))
        self.assertLess(
            t_large / max(t_small, 1e-6),
            3.0,
            f"commit scaled with N: t_20={t_small:.6f}s, t_200={t_large:.6f}s",
        )
