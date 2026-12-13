"""DT-3 domains/_store、直接 World 存档编解码、actions.project_world 与 #1628 测试。"""

import json
import os
import tempfile
from fractions import Fraction
from typing import Any, cast
from unittest import mock

from Script.Kernel import core, schema, state as kernel_state_mod
from Script.Modules.domains import (
    _store,
    activity,
    flags,
    identity,
    needs,
    roster,
    scene_state,
)
from Script.Modules.gameplay_resolution import actions, derived_registry
from Script.Modules.save_load import (
    index,
    kernel_state,
    migrate_fixed_point,
    reset,
    upgrade,
)
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import Toy

SAVE_ID = "dt3_world_codec_test"


class Dt3StoreSaveAndIssue1628Test(FastTestCase):
    """验证 domains/_store、直接 World 存读档双射、project_world 与 #1628 修复"""

    def setUp(self) -> None:
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))

    def test_domains_store_facade_onstage_offstage_and_reconcile(self) -> None:
        """domains/_store 支持活跃与离场字段/族表直读写、停放取回、遗忘与对账"""
        self.assertTrue(
            _store.same({"a": [1, 2]}, core.frozen_data({"a": (1, 2)}))
        )
        self.assertFalse(_store.same(True, 1))
        self.assertTrue(_store.same(Fraction(1, 2), Fraction(2, 4)))

        w = core.World(schema.default_schema(), clock=200)
        w.add_character("0", core.Action("0", core.idle.name, None, 200, 1))
        w.add_character("1", core.Action("1", core.idle.name, None, 200, 1))
        core.reset_world(w)
        self.assertIs(core.world(), w)

        with w.transaction():
            _store.set_field("1", flags.KEY, "be_bound", True)
            self.assertIs(
                _store.get_field("1", flags.KEY, "be_bound", False), True
            )
            self.assertIs(
                _store.get_field(
                    "1", flags.KEY, "be_bound", False, w.read_only_view()
                ),
                True,
            )
            self.assertEqual(
                _store.get_field("1", flags.KEY, "undeclared_flag", "fallback"),
                "fallback",
            )
            _store.set_family_entry("1", "body.status", "10", 50_000)
            self.assertEqual(
                cast(dict[str, Any], _store.get("1", "body.status")).get("10"),
                50_000,
            )
            _store.delete_family_entry("1", "body.status", "10")
            self.assertNotIn("10", cast(Any, _store.get("1", "body.status")))

            _store.park_character(w, "1")
            self.assertFalse(_store.has_character("1", w))
            self.assertIs(
                _store.get_field("1", flags.KEY, "be_bound", False), True
            )

            _store.set_field("1", flags.KEY, "be_bound", False)
            self.assertIs(
                _store.get_field("1", flags.KEY, "be_bound", True), False
            )
            _store.set_field("2", needs.KEY, "hit_max", 1200)
            self.assertEqual(
                _store.get_field("2", needs.KEY, "hit_max", 0), 1200
            )

            _store.unpark_character(w, "1")
            self.assertTrue(_store.has_character("1", w))
            self.assertIs(
                _store.get_field("1", flags.KEY, "be_bound", True), False
            )

            _store.put(
                None, identity.KEY, {"0": {"name": "博士"}, "1": {"name": "A"}}
            )
            _store.reconcile_world(
                w,
                lambda who, world: who
                in cast(
                    Any, _store.stored_value(None, identity.KEY, world) or {}
                ),
            )
            off = _store.stored_value(None, _store.OFFSTAGE, w)
            self.assertIsInstance(off, kernel_state_mod.PersistentMap)
            self.assertNotIn("2", cast(Any, off))

            _store.set_field("3", needs.KEY, "hit_max", 500)
            _store.forget_offstage(w, "3")
            self.assertEqual(_store.get_field("3", needs.KEY, "hit_max", 0), 0)

            w.set_table(
                None,
                _store.OFFSTAGE,
                core.frozen_data({"1": {flags.KEY: {}}}),
            )
            with self.assertRaisesRegex(RuntimeError, "in two places"):
                _store.reconcile_world(w)

    def test_direct_world_save_load_bijection_and_world_settled_slot(
        self,
    ) -> None:
        """encode_world/decode_world/write/read_world 保持完整双射且派生索引不落盘、读档就地重建"""
        w = core.World(schema.default_schema(), clock=420)
        w.add_character(
            "0",
            core.Action(
                "0",
                core.idle.name,
                {"tag": (1, 2)},
                420,
                5,
                core.ActionStatus.IN_PROGRESS,
                None,
                False,
            ),
        )
        w.add_character(
            "1",
            core.Action(
                "1",
                core.idle.name,
                None,
                400,
                30,
                core.ActionStatus.INTERRUPTED,
                415,
                False,
            ),
        )
        w.set_struct_field("0", needs.KEY, "tired", 12_345)
        w.set_struct_field("0", needs.KEY, "hit_max", 1500)
        w.set_table("0", activity.POSITION, ("base", "room_a"))
        w.set_table("1", activity.POSITION, ("base", "room_a"))
        w.set_table(None, "custom.note", {"k": (1, Fraction(3, 4))})
        derived_registry.rebuild_world(w)
        self.assertEqual(w.get_index(roster.ACTIVE_INDEX), (1,))
        self.assertIsNotNone(w.get_index(scene_state.BY_ROOM))

        core.reset_world(w)
        encoded = kernel_state.encode_world(w)
        self.assertNotIn(roster.ACTIVE_INDEX, encoded["data"])
        self.assertNotIn(scene_state.BY_ROOM, encoded["data"])

        decoded_w = kernel_state.decode_world(encoded, tagged=True)
        self.assertEqual(decoded_w.clock, 420)
        self.assertEqual(decoded_w.character_keys(), ("0", "1"))
        self.assertEqual(decoded_w.to_game_state(), w.to_game_state())
        self.assertEqual(decoded_w.get_index(roster.ACTIVE_INDEX), (1,))
        self.assertEqual(
            decoded_w.get_index(scene_state.BY_ROOM),
            w.get_index(scene_state.BY_ROOM),
        )

        prev_settled = kernel_state._settled
        prev_world_settled = kernel_state._world_settled
        try:
            kernel_state.on_settled_world(
                lambda target: target.set_table(None, "settled.mark", 99)
            )
            kernel_state.write(SAVE_ID, {"game_time": "2026-06-01T08:00:00"})
        finally:
            kernel_state._settled = prev_settled
            kernel_state._world_settled = prev_world_settled

        self.assertFalse(w.has_table(None, "settled.mark"))
        loaded_w, version = kernel_state.read_world(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        assert loaded_w is not None
        self.assertEqual(loaded_w.get_table(None, "settled.mark"), 99)
        self.assertEqual(
            loaded_w.get_struct_field("0", needs.KEY, "tired"), 12_345
        )
        self.assertEqual(
            loaded_w.get_struct_field("0", needs.KEY, "hit_max"), 1500
        )

    def test_issue_1628_v35_migration_converts_hit_max_and_mana_max_frac(
        self,
    ) -> None:
        """#1628：v35->v36 将在编与离场 body.needs 的 hit_max/mana_max $frac 与 float 转为未缩放 int"""
        doc: dict[str, Any] = {
            "version": 35,
            "clock": 300,
            "characters": {
                "0": {
                    "action": {
                        "action_id": core.idle.name,
                        "action_data": None,
                        "start": 300,
                        "duration": 0,
                        "status": core.ActionStatus.FINISHED.value,
                        "interrupted_at": None,
                        "end_settled": True,
                    },
                    "data": {
                        needs.KEY: {
                            "hit": {"$frac": "1500/1"},
                            "hit_max": {"$frac": "1500/1"},
                            "mana": {"$frac": "301/2"},
                            "mana_max": {"$frac": "301/2"},
                            "sanity_max": 100,
                        }
                    },
                }
            },
            "data": {
                _store.OFFSTAGE: {
                    "7": {
                        needs.KEY: {
                            "hit": 100,
                            "hit_max": 1200.5,
                            "mana": 50.25,
                            "mana_max": {"$frac": "303/2"},
                        }
                    },
                    "8": {
                        needs.KEY: {
                            "hit_max": 900,
                            "mana_max": 450,
                        }
                    },
                }
            },
            "head": {"game_time": "2026-06-01T08:00:00", "save_time": ""},
        }
        os.makedirs(index.path(SAVE_ID), exist_ok=True)
        with open(
            index.file(SAVE_ID, index.SAVE_FILE), "w", encoding="utf-8"
        ) as f:
            json.dump(doc, f, ensure_ascii=False)

        loaded_w, version = kernel_state.read_world(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        assert loaded_w is not None
        hit_max = loaded_w.get_struct_field("0", needs.KEY, "hit_max")
        mana_max = loaded_w.get_struct_field("0", needs.KEY, "mana_max")
        hit = loaded_w.get_struct_field("0", needs.KEY, "hit")
        mana = loaded_w.get_struct_field("0", needs.KEY, "mana")
        self.assertIs(type(hit_max), int)
        self.assertIs(type(mana_max), int)
        self.assertEqual(hit_max, 1500)
        self.assertEqual(mana_max, 150)
        self.assertEqual(hit, 15_000_000)
        self.assertEqual(mana, 1_505_000)

        offstage = cast(Any, loaded_w.get_table(None, _store.OFFSTAGE))
        off7 = offstage["7"][needs.KEY]
        self.assertIs(type(off7["hit_max"]), int)
        self.assertIs(type(off7["mana_max"]), int)
        self.assertEqual(off7["hit_max"], 1200)
        self.assertEqual(off7["mana_max"], 152)
        self.assertEqual(off7["hit"], 1_000_000)
        self.assertEqual(off7["mana"], 502_500)

        off8 = offstage["8"][needs.KEY]
        self.assertEqual(off8["hit_max"], 900)
        self.assertEqual(off8["mana_max"], 450)

        direct = migrate_fixed_point.migrate_v35_fixed_point(
            {
                "version": 35,
                "characters": {
                    "0": {
                        "data": {
                            needs.KEY: {
                                "hit_max": True,
                                "mana_max": float("inf"),
                            }
                        }
                    },
                    "1": {
                        "data": {
                            needs.KEY: {
                                "hit_max": {"$frac": "bad"},
                            }
                        }
                    },
                },
                "data": {},
            }
        )
        c0 = direct["characters"]["0"]["data"][needs.KEY]
        self.assertIs(c0["hit_max"], True)
        self.assertEqual(c0["mana_max"], float("inf"))
        self.assertEqual(
            direct["characters"]["1"]["data"][needs.KEY]["hit_max"],
            {kernel_state.FRAC: "bad"},
        )

    def test_project_world_and_drifted_operate_directly_on_world(self) -> None:
        """actions.project_world 清理 open 键且 actions.drifted 直接读取 World 行动"""
        w = core.World(schema.default_schema(), clock=500)
        w.add_character(
            "0", core.Action("0", actions.behave.name, None, 490, 10)
        )
        w.add_character(
            "1", core.Action("1", actions.behave.name, None, 495, 10)
        )
        w.set_table("0", actions.OPEN, False)
        w.set_table("1", actions.OPEN, True)

        out = actions.project_world(w)
        self.assertIs(out, w)
        self.assertEqual(w.action("0").action_id, core.idle.name)
        self.assertEqual(w.action("1").action_id, actions.behave.name)
        self.assertFalse(w.has_table("0", actions.OPEN))
        self.assertFalse(w.has_table("1", actions.OPEN))

    def test_world_derived_rebuilder_updates_and_deletes_index(
        self,
    ) -> None:
        """World 派生重建回调可直接就地更新并删除索引键"""
        w = core.World(schema.default_schema(), clock=10)
        w.set_index("p.drop_me", 1)

        def _rebuild(world: core.World) -> None:
            world.delete_index("p.drop_me")
            world.set_index("p.keep", 42)

        toy = Toy()
        self.enterContext(
            mock.patch.dict(
                derived_registry._derived,
                derived_registry._derived.copy(),
                clear=True,
            )
        )
        core.load((toy.module,))
        derived_registry.register_derived("p.keep", toy.own(_rebuild))
        derived_registry.rebuild_world(w)
        self.assertIsNone(w.get_index("p.drop_me"))
        self.assertEqual(w.get_index("p.keep"), 42)

    def test_reset_steps_isolate_world_pick_draft(self) -> None:
        """在打开的 World 选择草稿内触发 Reset 时，步骤写入不落入外层草稿也不丢失"""
        wrote: list[bool] = []

        def _write_step(w: core.World, _why: object) -> None:
            _store.put(None, roster.NAMES, ("ResetName",))
            wrote.append(True)

        step = reset.ResetStep("iso", frozenset({"dt3_iso"}), _write_step)
        with mock.patch.object(reset, "STEPS", (step,)):
            draft = core.begin_pick_draft()
            try:
                _store.put(None, roster.NAMES, ("DraftOnly",))
                w = core.World(schema.default_schema(), clock=100)
                core.reset_world(w, {"cause": "dt3_iso"})
            finally:
                core.end_pick_draft(draft)
        self.assertEqual(wrote, [True])
        self.assertEqual(
            core.world().get_table(None, roster.NAMES),
            ("ResetName",),
        )

    def test_write_during_pick_draft_and_settlement_encodes_committed_boundary(
        self,
    ) -> None:
        """kernel_state.write 在活跃选择草稿与结算期仅写出已提交边界状态，不落盘未提交写入"""
        w = core.World(schema.default_schema(), clock=100)
        w.add_character(
            "0",
            core.Action(
                "0",
                core.idle.name,
                None,
                100,
                0,
                core.ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        w.set_table(None, roster.NAMES, ("Committed",))
        core.reset_world(w, {"cause": "boot"})

        pick_saved: list[object] = []
        settle_saved: list[object] = []
        from tests.fast.kernel_toys import Toy

        toy = Toy()

        @toy.input_hook(core.pick_next_action)
        def _pick_hook(who: str) -> core.Intercept[core.Action]:
            draft = core.begin_pick_draft()
            try:
                _store.put(None, roster.NAMES, ("DraftLeak",))
                kernel_state.write("draft_slot", {})
                loaded, _ = kernel_state.read_world("draft_slot")
                assert loaded is not None
                pick_saved.append(loaded.get_table(None, roster.NAMES))
            finally:
                core.end_pick_draft(draft)
            return core.Intercept(
                core.Action(who, core.idle.name, None, 100, 1)
            )

        @toy.input_hook(core.idle)
        def _start_hook(act: core.Action) -> tuple[core.Action,]:
            _store.put(None, roster.NAMES, ("MidStepLeak",))
            kernel_state.write("settle_slot", {})
            loaded, _ = kernel_state.read_world("settle_slot")
            assert loaded is not None
            settle_saved.append(loaded.get_table(None, roster.NAMES))
            return (act,)

        core.load((toy.module,))
        core.step()
        self.assertEqual(pick_saved, [("Committed",)])
        self.assertEqual(settle_saved, [("Committed",)])

    def test_new_game_honors_rule_ownership_via_preview(self) -> None:
        """new_game 经 core.preview 应用初始效果，保留缺失角色移除的报错语义"""
        with self.assertRaises(RuntimeError):
            kernel_state.new_game(100, (core.RemoveCharacter("999"),))
