"""内核 pick-draft 与 reset_world 缺陷回归测试（#1663/#1664/#1666/#1667）。"""

from collections.abc import Sequence
from typing import cast
from unittest import mock

from Script.Kernel import core, schema
from Script.Kernel.state import frozen_action
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class KernelPickDraftAndResetFixesTest(KernelTestCase):
    """覆盖 #1663、#1664、#1666、#1667 的回归与边界用例"""

    def test_pick_exception_clears_read_only_depth_on_world_step_path(
        self,
    ) -> None:
        """#1667: 选行动期活跃草稿抛异常后，World 与 WorldRuntime 只读锁归零且后续可写可步进"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("val")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        should_boom = [True]
        step_failed_seen: list[tuple[bool, int]] = []

        def _keep_world_step(
            w: core.World, feed: object, roster: object, cause: object
        ) -> None:
            return None

        core.on_world_commit(tables=(k_val,))(toy.own(_keep_world_step))

        @toy.input_hook(core.pick_next_action)
        def _pick(
            who: str,
        ) -> tuple[str] | core.Intercept[core.Action]:
            if should_boom[0]:
                core.begin_pick_draft()
                core.world().set_table(None, k_val, 77)
                raise ValueError("pick boom")
            return core.Intercept(core.new_action(core.idle, who, 5))

        @toy.input_hook(core.step_failed)
        def _on_failed() -> tuple[()]:
            step_failed_seen.append(
                (core.in_pick_draft(), core.world().read_only_depth)
            )
            return ()

        base = core.with_value(game(10, {"1": 10}), None, k_val, 5)
        self.start(base, toy)
        with self.assertRaisesRegex(ValueError, "pick boom"):
            core.step()
        self.assertEqual(step_failed_seen, [(False, 0)])
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(core.world().read_only_depth, 0)
        self.assertEqual(core._world_rt._read_only_depth, 0)
        self.assertEqual(core.world().get_table(None, k_val), 5)

        core.world().set_table(None, k_val, 12)
        self.assertEqual(core.world().get_table(None, k_val), 12)
        should_boom[0] = False
        core.step()
        self.assertEqual(core.world().get_table(None, k_val), 12)
        self.assertEqual(core.world().action("1").duration, 5)

    def test_nested_read_only_exit_restores_outer_depth_on_unclosed_draft(
        self,
    ) -> None:
        """#1667: 嵌套只读锁内未闭合草稿抛异常时仅解除内层锁，外层退出后归零"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("nested_val")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        self.start(core.with_value(game(10, {"1": 20}), None, k_val, 3), toy)
        rt = core._world_rt
        w = core.world()

        def _inner() -> None:
            core.begin_pick_draft()
            w.set_table(None, k_val, 99)
            raise ValueError("nested boom")

        outer_tok = rt.enter_read_only()
        try:
            self.assertEqual(rt._read_only_depth, 1)
            self.assertEqual(w.read_only_depth, 1)
            with self.assertRaisesRegex(ValueError, "nested boom"):
                rt.call_read_only(core.state(), 0, _inner)
            self.assertFalse(core.in_pick_draft())
            self.assertEqual(rt._read_only_depth, 1)
            self.assertEqual(w.read_only_depth, 1)
            self.assertEqual(w.get_table(None, k_val), 3)
        finally:
            rt.exit_read_only(outer_tok)

        self.assertEqual(rt._read_only_depth, 0)
        self.assertEqual(w.read_only_depth, 0)
        w.set_table(None, k_val, 8)
        self.assertEqual(w.get_table(None, k_val), 8)

    def test_legacy_step_exception_with_active_pick_draft_unmasks_and_clears(
        self,
    ) -> None:
        """#1663: Rust 惰性步路径选行动期活跃草稿抛异常不掩盖原异常、StepFailed 见已清草稿且只读锁归零"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("legacy_val")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        should_boom = [True]
        failed_in_draft: list[bool] = []

        @toy.input_hook(core.pick_next_action)
        def _pick(
            who: str,
        ) -> tuple[str] | core.Intercept[core.Action]:
            if should_boom[0]:
                core.begin_pick_draft()
                core.world().set_table(None, k_val, 88)
                raise ValueError("legacy pick boom")
            return core.Intercept(core.new_action(core.idle, who, 4))

        @toy.input_hook(core.step_failed)
        def _on_failed() -> tuple[()]:
            failed_in_draft.append(core.in_pick_draft())
            return ()

        base = core.with_value(game(10, {"1": 10}), None, k_val, 5)
        self.start(base, toy)
        self.assertFalse(
            core._world_rt.needs_world_step(core._event_table, core._events)
        )
        with self.assertRaisesRegex(ValueError, "legacy pick boom"):
            core.step()
        self.assertEqual(failed_in_draft, [False])
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(core._world_rt._read_only_depth, 0)
        self.assertEqual(core.world().read_only_depth, 0)
        self.assertEqual(core.world().get_table(None, k_val), 5)

        core.world().set_table(None, k_val, 14)
        self.assertEqual(core.world().get_table(None, k_val), 14)
        should_boom[0] = False
        core.step()
        self.assertEqual(core.world().get_table(None, k_val), 14)
        self.assertEqual(core.world().action("1").duration, 4)

    def test_legacy_step_rollback_discards_draft_started_in_settle(
        self,
    ) -> None:
        """#1663: 即使草稿在非只读阶段开启后步内抛异常，sync_legacy_step_rollback 仍在分离前清草稿"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("settle_val")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        failed_in_draft: list[bool] = []

        work = toy.action("Work")(lambda act: ())

        @toy.input_hook(core.pick_next_action)
        def _pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(work, who, 5))

        @toy.input_hook(core.start_action)
        def _boom_start(act: core.Action) -> tuple[core.Action]:
            core.begin_pick_draft()
            core.world().set_table(None, k_val, 55)
            raise ValueError("start boom")

        @toy.input_hook(core.step_failed)
        def _on_failed() -> tuple[()]:
            failed_in_draft.append(core.in_pick_draft())
            return ()

        self.start(core.with_value(game(10, {"1": 10}), None, k_val, 2), toy)
        with self.assertRaisesRegex(ValueError, "start boom"):
            core.step()
        self.assertEqual(failed_in_draft, [False])
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(core._world_rt._read_only_depth, 0)
        self.assertEqual(core.world().read_only_depth, 0)
        self.assertEqual(core.world().get_table(None, k_val), 2)

    def test_reset_world_preserves_output_hook_direct_world_writes(
        self,
    ) -> None:
        """#1664: 输入钩子改写 World 或返回新 GameState 后，输出钩子直接写 World 不被回滚"""
        toy = Toy()
        reg = schema.Schema()
        k_in = toy.name("in_key")
        k_out = toy.name("out_key")
        reg.declare_scalar(k_in, "global", schema.Int(0))
        reg.declare_scalar(k_out, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        mode = {"in": "world", "out": "world"}
        seen_in_world: list[object] = []

        @toy.input_hook(core.reset)
        def _in_hook(
            new: core.GameState, why: core.Data
        ) -> tuple[core.GameState, core.Data]:
            if mode["in"] == "world":
                core.world().set_table(None, k_in, 10)
                return (new, why)
            if mode["in"] == "state":
                return (core.with_value(new, None, k_in, 11), why)
            return (new, why)

        @toy.output_hook(core.reset)
        def _out_hook(result: core.GameState) -> core.GameState:
            if mode["out"] == "world":
                seen_in_world.append(core.world().get_table(None, k_in))
                core.world().set_table(None, k_out, 20)
                return result
            if mode["out"] == "state":
                return core.with_value(result, None, k_out, 30)
            return result

        mode["in"] = "none"
        mode["out"] = "none"
        self.start(game(10, {"0": 20}), toy)

        mode["in"] = "world"
        mode["out"] = "world"
        w1 = core.World.from_game_state(game(20, {"0": 25}), reg)
        core.reset_world(w1, {"cause": "direct_in_direct_out"})
        self.assertIs(core.world(), w1)
        self.assertEqual(seen_in_world[-1], 10)
        self.assertEqual(core.world().get_table(None, k_in), 10)
        self.assertEqual(core.world().get_table(None, k_out), 20)
        self.assertEqual(core.state().data.get(k_in), 10)
        self.assertEqual(core.state().data.get(k_out), 20)

        mode["in"] = "state"
        mode["out"] = "world"
        w2 = core.World.from_game_state(game(30, {"0": 35}), reg)
        core.reset_world(w2, {"cause": "state_in_direct_out"})
        self.assertIs(core.world(), w2)
        self.assertEqual(seen_in_world[-1], 11)
        self.assertEqual(core.world().get_table(None, k_in), 11)
        self.assertEqual(core.world().get_table(None, k_out), 20)
        self.assertEqual(core.state().data.get(k_in), 11)
        self.assertEqual(core.state().data.get(k_out), 20)

        mode["in"] = "state"
        mode["out"] = "state"
        w3 = core.World.from_game_state(game(40, {"0": 45}), reg)
        core.reset_world(w3, {"cause": "state_in_state_out"})
        self.assertIs(core.world(), w3)
        self.assertEqual(core.world().get_table(None, k_in), 11)
        self.assertEqual(core.world().get_table(None, k_out), 30)
        self.assertEqual(core.state().data.get(k_in), 11)
        self.assertEqual(core.state().data.get(k_out), 30)

    def test_pick_draft_carries_and_replays_actions_and_added_char_action(
        self,
    ) -> None:
        """#1666: pick-draft 精确携带 OBJ_ACTION 与新增/重加角色行动，重放与草稿状态逐位一致"""
        toy = Toy()
        work = toy.action("Work")(lambda act: ())
        rest = toy.action("Rest")(lambda act: ())
        reg = schema.Schema()
        k_score = toy.name("score")
        reg.declare_scalar(k_score, "character", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))

        self.start(
            game(
                10,
                {"1": 20, "2": 20, "4": 20},
                {"1": {k_score: 1}, "2": {k_score: 2}, "4": {k_score: 4}},
            ),
            toy,
        )
        w = core.world()
        orig_act_1 = w.action("1")
        orig_act_2 = w.action("2")
        orig_act_4 = w.action("4")

        custom_act_1 = core.Action(
            "1",
            work.name,
            {"tag": "x", "nums": (1, 2)},
            10,
            15,
            core.ActionStatus.IN_PROGRESS,
            None,
            False,
        )
        temp_act_2 = core.Action(
            "2",
            rest.name,
            None,
            10,
            5,
            core.ActionStatus.IN_PROGRESS,
            None,
            False,
        )
        custom_act_3 = core.Action(
            "3",
            work.name,
            {"role": "guest"},
            10,
            25,
            core.ActionStatus.IN_PROGRESS,
            None,
            False,
        )
        custom_act_4 = core.Action(
            "4",
            rest.name,
            {"readded": True},
            10,
            12,
            core.ActionStatus.INTERRUPTED,
            11,
            False,
        )

        with w.read_only_guard():
            draft = core.begin_pick_draft()
            w.set_action("1", custom_act_1)
            w.set_action("2", temp_act_2)
            w.set_action("2", orig_act_2)
            w.add_character("3", custom_act_3)
            w.set_table("3", k_score, 33)
            w.remove_character("4")
            w.add_character("4", custom_act_4)
            w.set_table("4", k_score, 44)
            draft_snap = w.snapshot_with_index()
            carried, interrupts = core.end_pick_draft(draft)

        self.assertEqual(w.action("1"), orig_act_1)
        self.assertEqual(w.action("2"), orig_act_2)
        self.assertFalse(w.has_character("3"))
        self.assertEqual(w.action("4"), orig_act_4)
        self.assertEqual(interrupts, ())
        self.assertFalse(
            any(
                isinstance(entry, dict)
                and entry.get("op") == "set_action"
                and entry.get("who") == "2"
                for entry in carried
            )
        )

        frozen_carried = cast(Sequence[core.JSON], core.frozen(carried))
        core.replay_pick_draft(frozen_carried, interrupts)
        self.assertEqual(w.snapshot_with_index(), draft_snap)
        self.assertEqual(w.action("1"), frozen_action(custom_act_1))
        self.assertEqual(w.action("3"), frozen_action(custom_act_3))
        self.assertEqual(w.action("4"), frozen_action(custom_act_4))

        w.set_action("1", orig_act_1)
        stale_carried: tuple[core.JSON, ...] = (
            {
                "op": "set",
                "who": "3",
                "key": k_score,
                "old_present": True,
                "old": 33,
                "new": 99,
            },
            {
                "op": "set_action",
                "who": "1",
                "old": {
                    "who": "1",
                    "action_id": rest.name,
                    "action_data": None,
                    "start": 10,
                    "duration": 5,
                    "status": "in_progress",
                    "interrupted_at": None,
                    "end_settled": False,
                },
                "new": {
                    "who": "1",
                    "action_id": work.name,
                    "action_data": None,
                    "start": 10,
                    "duration": 8,
                    "status": "in_progress",
                    "interrupted_at": None,
                    "end_settled": False,
                },
            },
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow the pick"):
            core.replay_pick_draft(stale_carried)
        self.assertEqual(w.get_table("3", k_score), 33)
        self.assertEqual(w.action("1"), orig_act_1)

    def test_try_legacy_step_rust_rollback_order_and_detached_draft(
        self,
    ) -> None:
        """#1663: 模拟 Rust engine.step() 回滚与 StepFailed 时序，验证原异常不掩盖且不卡只读锁"""
        toy = Toy()
        reg = schema.Schema()
        k_val = toy.name("sim_val")
        reg.declare_scalar(k_val, "global", schema.Int(0))
        self.enterContext(mock.patch.object(core._world_rt, "_schema", reg))
        base = core.with_value(game(10, {"1": 10}), None, k_val, 5)
        self.start(base, toy)

        rt = core._world_rt
        failed_in_draft: list[bool] = []

        class _FakePickBoomEngine:
            def step(self) -> None:
                before = core._context.state
                tok = rt.enter_read_only()
                try:
                    core.begin_pick_draft()
                    core.world().set_table(None, k_val, 77)
                    raise ValueError("rust pick boom")
                except BaseException:
                    rt.exit_read_only(tok)
                    rt.sync_legacy_step_rollback(before)
                    failed_in_draft.append(core.in_pick_draft())
                    raise

        with self.assertRaisesRegex(ValueError, "rust pick boom"):
            rt.try_legacy_step(
                _FakePickBoomEngine(),
                core._context,
                core._event_table,
                core._events,
            )
        self.assertEqual(failed_in_draft, [False])
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(rt._read_only_depth, 0)
        self.assertEqual(core.world().read_only_depth, 0)
        self.assertEqual(core.world().get_table(None, k_val), 5)

        class _FakeSettleBoomEngine:
            def step(self) -> None:
                before = core._context.state
                try:
                    core.begin_pick_draft()
                    core.world().set_table(None, k_val, 66)
                    raise ValueError("rust settle boom")
                except BaseException:
                    rt.sync_legacy_step_rollback(before)
                    failed_in_draft.append(core.in_pick_draft())
                    raise

        with self.assertRaisesRegex(ValueError, "rust settle boom"):
            rt.try_legacy_step(
                _FakeSettleBoomEngine(),
                core._context,
                core._event_table,
                core._events,
            )
        self.assertEqual(failed_in_draft, [False, False])
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(rt._read_only_depth, 0)
        self.assertEqual(core.world().read_only_depth, 0)
        self.assertEqual(core.world().get_table(None, k_val), 5)

        w_det = core.world()
        draft = core.begin_pick_draft()
        w_det.set_table(None, k_val, 99)
        w_det.mark_detached()
        core._wd.discard_active_draft(rt)
        self.assertFalse(draft.active)
        self.assertFalse(core.in_pick_draft())
        self.assertEqual(rt._read_only_depth, 0)
