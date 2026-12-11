"""DT-3 World 原生选择草稿、直接打断、原子换世与内核纯度测试。"""

import ast
from pathlib import Path
from unittest import mock

from Script.Kernel import core, schema
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.world import ROOT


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
        self.assertEqual(core.world().global_data().get("hook.wrote"), 7)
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
            "Script/Kernel/_world_draft_replay.py",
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

    def test_step_exception_with_active_pick_draft_unwinds_cleanly(
        self,
    ) -> None:
        """选行动期抛异常未调用 end_pick_draft 时回滚草稿标记并恢复步前世界"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("val")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        failed = 0

        def _keep_world_step(
            w: core.World, feed: object, roster: object, cause: object
        ) -> None:
            return None

        core.on_world_commit(tables=(k_val,))(toy.own(_keep_world_step))

        @toy.input_hook(core.pick_next_action)
        def _boom_in_draft(who: str) -> tuple[str]:
            core.begin_pick_draft()
            core.world().set_table(None, k_val, 77)
            raise ValueError("pick boom")

        @toy.input_hook(core.step_failed)
        def _note_failed() -> tuple[()]:
            nonlocal failed
            failed += 1
            return ()

        base = core.with_value(game(10, {"1": 10}), None, k_val, 5)
        self.start(base, toy)
        with self.assertRaisesRegex(ValueError, "pick boom"):
            core.step()
        self.assertEqual(failed, 1)
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(core.world().get_table(None, k_val), 5)
        self.assertEqual(core.world().journal.mark_depth, 0)
        self.assertEqual(core.world().read_only_depth, 0)
        self.assertEqual(core._world_rt._read_only_depth, 0)

    def test_failed_reset_keeps_incoming_writable_and_intercept_rolls_back(
        self,
    ) -> None:
        """失败的 reset_world 不脱离 incoming 且 input_hook 返回 Intercept 会回滚直接写"""
        toy = Toy()
        reg = schema.Schema()
        k_flag = toy.name("flag")
        reg.declare_scalar(k_flag, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        mode = {"op": "pass"}
        alt = core.with_value(game(20, {"1": 25}), None, k_flag, 9)

        @toy.input_hook(core.reset)
        def _hook(
            new: core.GameState, why: object
        ) -> tuple[core.GameState, object] | core.Intercept[core.GameState]:
            if mode["op"] == "pass":
                return (new, why)
            core.world().set_table(None, k_flag, 33)
            if mode["op"] == "fail":
                raise RuntimeError("reset fail")
            return core.Intercept(alt)

        self.start(core.with_value(game(10, {"1": 15}), None, k_flag, 1), toy)
        incoming = core.World.from_game_state(
            core.with_value(game(20, {"1": 25}), None, k_flag, 2), reg
        )
        mode["op"] = "fail"
        with self.assertRaisesRegex(RuntimeError, "reset fail"):
            core.reset_world(incoming)
        self.assertEqual(incoming.get_table(None, k_flag), 2)
        incoming.set_table(None, k_flag, 4)
        self.assertEqual(incoming.get_table(None, k_flag), 4)

        mode["op"] = "intercept"
        core.reset_world(incoming)
        self.assertEqual(core.world().get_table(None, k_flag), 9)
        self.assertEqual(core.world().global_data()[k_flag], 9)

    def test_patch_map_minimal_payload_and_stale_rejection(self) -> None:
        """映射表草稿仅携带改动子键 patch_map，基线漂移与非法补丁时原子拒绝并回滚"""
        toy = Toy()
        reg = schema.Schema()
        k_bag = toy.name("bag")
        k_char_bag = toy.name("cbag")
        reg.declare_bag(k_bag, "global")
        reg.declare_bag(k_char_bag, "character")
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        init = core.frozen_data(
            {"nested": {"keep": 1, "drop": 2, "edit": 3}, "untouched": 99}
        )
        base = core.with_value(game(10, {"1": 15}), None, k_bag, init)
        base = core.with_value(
            base, "1", k_char_bag, core.frozen_data({"a": 1, "b": 2})
        )
        self.start(base, toy)

        draft = core.begin_pick_draft()
        core.world().set_table(
            None,
            k_bag,
            {
                "nested": {"keep": 1, "edit": 30, "add": 4},
                "untouched": 99,
            },
        )
        core.world().set_table("1", k_char_bag, {"a": 1, "b": 20})
        carried, interrupts = core.end_pick_draft(draft)
        self.assertEqual(interrupts, ())
        self.assertEqual(len(carried), 2)

        by_key = {
            entry["key"]: entry for entry in carried if isinstance(entry, dict)
        }
        entry = by_key[k_bag]
        self.assertEqual(entry["op"], "patch_map")
        entries = entry["entries"]
        assert isinstance(entries, dict)
        self.assertNotIn("untouched", entries)
        nested_patch = entries["nested"]
        assert isinstance(nested_patch, dict)
        nested_entries = nested_patch["entries"]
        assert isinstance(nested_entries, dict)
        self.assertNotIn("keep", nested_entries)
        self.assertEqual(set(nested_entries), {"edit", "add", "drop"})

        char_entry = by_key[k_char_bag]
        self.assertEqual(char_entry["op"], "patch_map")
        char_entries = char_entry["entries"]
        assert isinstance(char_entries, dict)
        self.assertEqual(set(char_entries), {"b"})

        core.replay_pick_draft(carried)
        expected_bag = core.frozen_data(
            {
                "nested": {"keep": 1, "edit": 30, "add": 4},
                "untouched": 99,
            }
        )
        self.assertEqual(core.world().get_table(None, k_bag), expected_bag)
        self.assertEqual(
            core.world().get_table("1", k_char_bag),
            core.frozen_data({"a": 1, "b": 20}),
        )

        with self.assertRaisesRegex(RuntimeError, "does not follow the pick"):
            core.replay_pick_draft(carried)
        self.assertEqual(core.world().get_table(None, k_bag), expected_bag)

        partial_stale: tuple[core.JSON, ...] = (
            {
                "op": "patch_map",
                "who": "1",
                "key": k_char_bag,
                "entries": {"a": {"op": "set", "old": 1, "new": 999}},
            },
            {
                "op": "patch_map",
                "who": None,
                "key": k_bag,
                "entries": {
                    "nested": {
                        "op": "patch",
                        "entries": {"edit": {"op": "set", "old": 3, "new": 40}},
                    }
                },
            },
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow the pick"):
            core.replay_pick_draft(partial_stale)
        self.assertEqual(
            core.world().get_table("1", k_char_bag),
            core.frozen_data({"a": 1, "b": 20}),
        )

        bad_op: tuple[core.JSON, ...] = (
            {
                "op": "patch_map",
                "who": None,
                "key": k_bag,
                "entries": {"untouched": {"op": "bogus"}},
            },
        )
        with self.assertRaisesRegex(RuntimeError, "invalid map patch op"):
            core.replay_pick_draft(bad_op)
        self.assertEqual(core.world().get_table(None, k_bag), expected_bag)

    def test_flush_if_idle_skips_uncommitted_writes_during_active_pick_draft(
        self,
    ) -> None:
        """idle 阶段活跃选择草稿内读取 core.state/read_state/instant 不把未提交写入回流到 boundary/state"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("v")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        base = core.with_value(game(10, {"1": 15}), None, k_val, 1)
        self.start(base, toy)

        draft_revert = core.begin_pick_draft()
        core.world().set_table(None, k_val, 99)
        self.assertEqual(core.world().get_table(None, k_val), 99)
        self.assertEqual(core.state().data[k_val], 1)
        self.assertEqual(core.read_state().data[k_val], 1)
        self.assertEqual(core.instant(), (10, 0))
        core.world().set_table(None, k_val, 1)
        carried_empty, interrupts_empty = core.end_pick_draft(draft_revert)
        self.assertEqual((carried_empty, interrupts_empty), ((), ()))
        self.assertEqual(core.world().get_table(None, k_val), 1)
        self.assertEqual(core.state().data[k_val], 1)

        draft_edit = core.begin_pick_draft()
        core.world().set_table(None, k_val, 42)
        self.assertEqual(core.state().data[k_val], 1)
        carried, interrupts = core.end_pick_draft(draft_edit)
        self.assertEqual(interrupts, ())
        self.assertEqual(len(carried), 1)
        self.assertEqual(core.world().get_table(None, k_val), 1)
        self.assertEqual(core.state().data[k_val], 1)

        core.replay_pick_draft(carried)
        self.assertEqual(core.world().get_table(None, k_val), 42)
        self.assertEqual(core.state().data[k_val], 42)

    def test_scratch_restores_on_world_replace_and_keeps_stale_error(
        self,
    ) -> None:
        """scratch(base=None) 块内替换 World 后正常或异常退出均恢复原状态，且不吞 StaleViewError"""
        from tests import kernel_data

        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("v")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        base = core.with_value(game(10, {"1": 15}), None, k_val, 1)
        alt = core.with_value(game(20, {"1": 25}), None, k_val, 2)
        self.start(base, toy)

        with kernel_data.scratch():
            core.reset_state(alt)
            self.assertEqual(core.world().get_table(None, k_val), 2)
        self.assertEqual(core.world().get_table(None, k_val), 1)

        with self.assertRaises(ValueError), kernel_data.scratch():
            core.reset_state(alt)
            raise ValueError("boom")
        self.assertEqual(core.world().get_table(None, k_val), 1)

        with self.assertRaises(core.StaleViewError), kernel_data.scratch() as w:
            view = w.read_only_view()
            w.bump_epoch()
            view.get_table(None, k_val)
        self.assertEqual(core.world().get_table(None, k_val), 1)
