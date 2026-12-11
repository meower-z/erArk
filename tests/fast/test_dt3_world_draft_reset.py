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
