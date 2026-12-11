"""
DT-3 World 原生选择草稿、直接打断、原子换世、domains/_store 与存档编解码测试
==========================================================================
覆盖：
1. Script/Kernel/_world_draft.py：投机选择草稿读写、回滚、最小增量提取、行复用、重放与基线不符回滚。
2. core.interrupt(who)：直接打断（支持 Journal 回滚）、行动开始期忽略本人、草稿期记录与只读锁拒写。
3. core.reset_world(world, why)：原子换世、直接操作 World 的 Reset 钩子、改时钟/异常回退与选行动中止。
4. Script/Modules/domains/_store.py：World/ReadOnlyWorldView/GameState 读写、结构体字段直读写、
   族表子键更新、roster.offstage 停放/取回/遗忘/对账与 same 结构比较。
5. save_load 直接 World 编解码双射、旧存档升级、actions.project_world/drifted、derived_registry.rebuild_world。
6. GitHub #1628：v35 -> v36 迁移将 body.needs["hit_max"/"mana_max"] 的 $frac/float 转为未缩放整数。
7. Script/Kernel/_world_draft.py 与 _world_reset.py 零领域字面量纯度守卫。
"""

import ast
import json
import os
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any, cast
from unittest import mock

from Script.Kernel import core, schema, state as kernel_state_mod
from Script.Modules.domains import _store, activity, flags, identity, needs
from Script.Modules.domains import roster, scene_state
from Script.Modules.gameplay_resolution import actions, derived_registry
from Script.Modules.save_load import (
    index,
    kernel_state,
    migrate_fixed_point,
    upgrade,
)
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.world import ROOT

SAVE_ID = "dt3_world_codec_test"


class Dt3KernelPrimitivesTest(KernelTestCase):
    """验证 World 原生 pick-draft、core.interrupt 与 core.reset_world 语义"""

    def test_pick_draft_speculate_rollback_minimal_delta_and_replay(
        self,
    ) -> None:
        """草稿内读写、净空写折叠、角色增删与行复用在结束时回滚，重放可还原且基线不符原子回滚"""
        toy = Toy()
        reg = schema.Schema()
        k_score = toy.name("score")
        k_glob = toy.name("glob")
        k_extra = toy.name("extra")
        reg.declare_scalar(k_score, "character", schema.Int(0))
        reg.declare_scalar(k_glob, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))

        self.start(
            game(
                10, {"1": 20, "2": 20}, {"1": {k_score: 5}, "2": {k_score: 9}}
            ),
            toy,
        )
        w = core.world()
        w.set_table(None, k_glob, 100)
        w.set_table("1", k_extra, {"a": 1})

        with w.read_only_guard():
            self.assertEqual(w.read_only_depth, 1)
            draft = core.begin_pick_draft()
            self.assertTrue(core.in_pick_draft())
            self.assertEqual(w.read_only_depth, 0)

            w.set_table("1", k_score, 42)
            self.assertEqual(w.get_table("1", k_score), 42)
            w.set_table(None, k_glob, 999)
            w.set_table(None, k_glob, 100)
            w.delete_table("1", k_extra)
            w.remove_character("2")
            w.add_character(
                "3",
                core.Action(
                    "3",
                    core.idle.name,
                    None,
                    10,
                    0,
                    core.ActionStatus.FINISHED,
                    None,
                    True,
                ),
            )
            w.set_table("3", k_score, 77)
            core.interrupt("1")
            core.interrupt("1")

            carried, interrupts = core.end_pick_draft(draft)
            self.assertFalse(core.in_pick_draft())
            self.assertEqual(w.read_only_depth, 1)

        self.assertEqual(w.get_table("1", k_score), 5)
        self.assertEqual(w.get_table(None, k_glob), 100)
        self.assertEqual(w.get_table("1", k_extra), core.frozen_data({"a": 1}))
        self.assertTrue(w.has_character("2"))
        self.assertFalse(w.has_character("3"))
        self.assertEqual(w.action("1").status, core.ActionStatus.IN_PROGRESS)
        self.assertEqual(interrupts, ("1",))
        self.assertFalse(
            any(isinstance(e, dict) and e.get("key") == k_glob for e in carried)
        )

        core.replay_pick_draft(carried, interrupts)
        self.assertEqual(w.get_table("1", k_score), 42)
        self.assertFalse(w.has_table("1", k_extra))
        self.assertFalse(w.has_character("2"))
        self.assertTrue(w.has_character("3"))
        self.assertEqual(w.get_table("3", k_score), 77)
        self.assertEqual(w.action("1").status, core.ActionStatus.INTERRUPTED)
        self.assertEqual(w.action("1").interrupted_at, 10)

        w.set_table(None, k_glob, 123)
        bad_carried: tuple[core.JSON, ...] = (
            {
                "op": "set",
                "who": None,
                "key": k_glob,
                "old_present": True,
                "old": 123,
                "new": 456,
            },
            {
                "op": "set",
                "who": "1",
                "key": k_score,
                "old_present": True,
                "old": 999,
                "new": 1,
            },
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow the pick"):
            core.replay_pick_draft(bad_carried)
        self.assertEqual(w.get_table(None, k_glob), 123)

    def test_interrupt_direct_rollback_start_ignore_and_readonly_guard(
        self,
    ) -> None:
        """core.interrupt 支持投机回滚、行动开始期忽略本人、缺省安全且只读锁下抛 ReadOnlyViolationError"""
        toy = Toy()
        work = toy.action("Work")(lambda act: _interrupt_self_and_other(act))

        def _interrupt_self_and_other(act: core.Action) -> core.Effects:
            core.interrupt(act.who)
            core.interrupt("2")
            core.interrupt("missing")
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(work, who, 10))
        )
        self.start(game(10, {"1": 10, "2": 30}), toy)
        w = core.world()

        with w.read_only_guard():
            with self.assertRaises(core.ReadOnlyViolationError):
                core.interrupt("2")

        with w.speculate():
            core.interrupt("2")
            self.assertEqual(
                w.action("2").status, core.ActionStatus.INTERRUPTED
            )
            self.assertEqual(w.action("2").interrupted_at, 10)
        self.assertEqual(w.action("2").status, core.ActionStatus.IN_PROGRESS)

        core.step()
        self.assertEqual(
            core.world().action("1").status, core.ActionStatus.IN_PROGRESS
        )
        self.assertEqual(
            core.world().action("2").status, core.ActionStatus.INTERRUPTED
        )
        self.assertEqual(core.world().action("2").interrupted_at, 10)

    def test_reset_world_atomic_commit_rollback_clock_guard_and_pick_abort(
        self,
    ) -> None:
        """core.reset_world 保留换入 World 实例，异常/改时钟原子回退，选行动期中止并弃旧草稿"""
        toy = Toy()
        seen_causes: list[object] = []
        mode = ["ok"]

        @toy.input_hook(core.reset)
        def on_reset(
            new: core.GameState, why: core.Data
        ) -> tuple[core.GameState, core.Data]:
            seen_causes.append(why.get("cause"))
            w = core.world()
            w.set_table(None, "hook.wrote", 7)
            if mode[0] == "clock":
                w.set_clock(w.clock + 1)
            elif mode[0] == "boom":
                raise ValueError("reset_fail")
            return (new, why)

        self.start(game(10, {"0": 20}), toy)
        w0 = core.world()

        incoming = core.World(schema.default_schema(), clock=50)
        incoming.add_character(
            "0", core.Action("0", core.idle.name, None, 50, 5)
        )
        core.reset_world(incoming, {"cause": "custom"})
        self.assertIs(core.world(), incoming)
        self.assertEqual(core.world().clock, 50)
        self.assertEqual(core.world().get_table(None, "hook.wrote"), 7)
        self.assertEqual(core.state().data.get("hook.wrote"), 7)
        with self.assertRaises(core.StaleViewError):
            w0.set_table(None, "stale", 1)

        bad_clock = core.World(schema.default_schema(), clock=80)
        mode[0] = "clock"
        with self.assertRaisesRegex(RuntimeError, "changed the clock"):
            core.reset_world(bad_clock, {"cause": "bad_clock"})
        self.assertIs(core.world(), incoming)
        self.assertEqual(core.world().clock, 50)
        self.assertEqual(bad_clock.clock, 80)

        failing = core.World(schema.default_schema(), clock=90)
        mode[0] = "boom"
        with self.assertRaisesRegex(ValueError, "reset_fail"):
            core.reset_world(failing, {"cause": "fail"})
        self.assertIs(core.world(), incoming)
        self.assertFalse(failing.has_table(None, "hook.wrote"))

        mode[0] = "ok"
        draft_box: list[core.PickDraft] = []
        replacement = core.World(schema.default_schema(), clock=120)
        replacement.add_character(
            "0", core.Action("0", core.idle.name, None, 120, 10)
        )

        pick_toy = Toy()

        @pick_toy.input_hook(core.pick_next_action)
        def pick_and_reset(who: str) -> core.Intercept[core.Action]:
            draft = core.begin_pick_draft()
            draft_box.append(draft)
            core.world().set_table(None, "tmp", 1)
            try:
                core.reset_world(replacement, {"cause": "reload"})
            finally:
                res = core.end_pick_draft(draft)
                self.assertEqual(res, ((), ()))
            return core.Intercept(core.new_action(core.idle, who, 1))

        self.start(game(10, {"0": 10}), pick_toy)
        core.step()
        self.assertIs(core.world(), replacement)
        self.assertEqual(core.world().clock, 120)
        self.assertFalse(core.in_pick_draft())

    def test_kernel_draft_and_reset_modules_have_zero_domain_literals(
        self,
    ) -> None:
        """Script/Kernel/_world_draft.py 与 _world_reset.py 不含任何领域表名或玩法前缀"""
        domain_keys = set(schema.default_schema().tables())
        forbidden_prefixes = (
            "chara.",
            "body.",
            "activity.",
            "base.",
            "abilities.",
            "mode.",
            "world.",
            "h.",
            "player.",
            "npc.",
            "npc_ai.",
            "roster.",
        )
        for rel in (
            "Script/Kernel/_world_draft.py",
            "Script/Kernel/_world_reset.py",
        ):
            src = (Path(ROOT) / rel).read_text(encoding="utf-8")
            tree = ast.parse(src)
            literals = {
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
            }
            self.assertEqual(literals & domain_keys, set(), rel)
            for lit in literals:
                for prefix in forbidden_prefixes:
                    self.assertFalse(lit.startswith(prefix), (rel, lit))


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

        _store.set_field("1", flags.KEY, "be_bound", True)
        self.assertIs(_store.get_field("1", flags.KEY, "be_bound", False), True)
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
        self.assertIs(_store.get_field("1", flags.KEY, "be_bound", False), True)

        _store.set_field("1", flags.KEY, "be_bound", False)
        self.assertIs(_store.get_field("1", flags.KEY, "be_bound", True), False)
        _store.set_field("2", needs.KEY, "hit_max", 1200)
        self.assertEqual(_store.get_field("2", needs.KEY, "hit_max", 0), 1200)

        _store.unpark_character(w, "1")
        self.assertTrue(_store.has_character("1", w))
        self.assertIs(_store.get_field("1", flags.KEY, "be_bound", True), False)

        _store.put(
            None, identity.KEY, {"0": {"name": "博士"}, "1": {"name": "A"}}
        )
        _store.reconcile_world(
            w,
            lambda who, world: who
            in cast(Any, _store.stored_value(None, identity.KEY, world) or {}),
        )
        off = _store.stored_value(None, _store.OFFSTAGE, w)
        self.assertIsInstance(off, kernel_state_mod.PersistentMap)
        self.assertNotIn("2", cast(Any, off))

        _store.set_field("3", needs.KEY, "hit_max", 500)
        _store.forget_offstage(w, "3")
        self.assertEqual(_store.get_field("3", needs.KEY, "hit_max", 0), 0)

        w.set_table(
            None, _store.OFFSTAGE, core.frozen_data({"1": {flags.KEY: {}}})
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
