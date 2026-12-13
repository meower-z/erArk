"""
内核契约运行时与字段校验回归测试
================================
覆盖空闲 submit 回流、VEC 元素与 NaN 校验、提交后 Emit 阶段与异常处理、
命令边界/事务/epoch 递增、原子挂载与核心冲突保护、回滚免重建索引，
以及派生索引链式与时钟/行动/遗留直接写入刷新。
"""

from __future__ import annotations

import itertools
import sys
from types import ModuleType
from typing import Any, cast

from Script.Kernel import contract, core, world_access
from Script.Kernel._contract_fields import clamp_numeric
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from tests.fast.base import FastTestCase

_serial = itertools.count()


def _toy_module(prefix: str) -> ModuleType:
    mod = ModuleType(f"tests.fast.{prefix}_{next(_serial)}")
    sys.modules[mod.__name__] = mod
    return mod


def _idle_game(clock: int = 10, chars: tuple[str, ...] = ("1",)) -> GameState:
    return GameState(
        clock,
        core.EMPTY_CHARACTERS.update(
            {
                who: Character(
                    Action(
                        who,
                        core.idle.name,
                        None,
                        clock,
                        0,
                        ActionStatus.FINISHED,
                        None,
                        True,
                    ),
                    core.EMPTY_DATA,
                )
                for who in chars
            }
        ),
        core.EMPTY_DATA,
    )


class ContractRuntimeRegressionsTest(FastTestCase):
    """验证内核契约运行时、字段校验与派生索引维护的审查回归用例"""

    def tearDown(self) -> None:
        contract.set_strict_watch(False)
        contract.set_stale_read_check(False)
        contract.unmount_plugins()
        super().tearDown()

    def test_draft_starts_after_pending_writes_and_replays_net_changes(
        self,
    ) -> None:
        plugin = contract.Plugin("draft")
        total = plugin.global_field("total", contract.ValueKind.INT, 0)
        value = plugin.character_field("value", contract.ValueKind.INT, 0)
        items = plugin.character_map("items", contract.ValueKind.INT, 0)
        index = plugin.index(
            "count", sources=(total,), build=lambda v: v.get(total)
        )
        core.load(())
        contract.mount_plugins((plugin,))
        core.reset_state(_idle_game())
        contract.submit((total.add(2), items.put("1", "old", 3)))
        draft = core.begin_pick_draft()
        try:
            contract.submit((total.add(1), value.set("1", 6)))
            contract.submit((value.set("1", 7), items.put("1", "new", 4)))
            contract.submit(
                (items.delete("1", "old"), items.put("1", "new", 5))
            )
            with contract.stale_read_guard():
                self.assertEqual(
                    world_access.stored_value(core.world(), "1", value.key), 7
                )
            self.assertEqual(contract.view().get(total), 3)
            self.assertEqual(contract.view().lookup(index), 3)
            self.assertEqual(dict(contract.view().map(items, "1")), {"new": 5})
            with self.assertRaises(contract.ConflictingWrites):
                contract.submit((value.set("1", 8), value.set("1", 9)))
        finally:
            carried, interrupts = core.end_pick_draft(draft)
        self.assertEqual(contract.view().lookup(index), 2)
        self.assertEqual(contract.view().get(value, "1"), 0)
        self.assertEqual(contract.view().get(total), 2)
        self.assertEqual(dict(contract.view().map(items, "1")), {"old": 3})
        with self.assertRaises(RuntimeError):
            core.replay_pick_draft((*carried, {"op": "bad"}))
        self.assertEqual(contract.view().get(total), 2)
        core.replay_pick_draft(carried, interrupts)
        self.assertEqual(contract.view().get(total), 3)
        self.assertEqual(contract.view().get(value, "1"), 7)
        self.assertEqual(dict(contract.view().map(items, "1")), {"new": 5})
        self.assertEqual(contract.view().lookup(index), 3)
        with self.assertRaises(RuntimeError):
            core.replay_pick_draft(carried, interrupts)

    def test_replay_rejects_bad_emits_without_leaking_earlier_writes(
        self,
    ) -> None:
        plugin = contract.Plugin("draft")
        total = plugin.global_field("total", contract.ValueKind.INT, 0)
        seen: list[contract.Emit] = []
        plugin.on_emit("event", seen.append)
        core.load(())
        contract.mount_plugins((plugin,))
        core.reset_state(_idle_game())
        event = plugin.emit("event", {"who": "1"})
        draft = core.begin_pick_draft()
        contract.submit((total.set(1), event))
        effects, _ = core.end_pick_draft(draft)
        good = effects[-1]
        assert isinstance(good, dict)
        for bad in (
            None,
            {"op": "contract", "change": ("set", "draft", total.key, None, 2)},
            {"op": "emit", "topic": "event", "owner": plugin.id},
            {**good, "owner": 1},
            {**good, "topic": ""},
            {**good, "payload": cast(Any, object())},
        ):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                core.replay_pick_draft((*effects, bad))
            self.assertEqual(contract.view().get(total), 0)
            self.assertEqual(seen, [])
        core.replay_pick_draft((good,))
        with self.assertRaises(RuntimeError):
            core.replay_pick_draft((good, {"op": "bad"}))
        core.state()
        self.assertEqual(seen, [event])

    def test_abandoned_draft_drops_contract_interrupt(self) -> None:
        core.load(())
        core.reset_state(_idle_game())
        w = core.world()
        w.set_action("1", core.new_action(core.idle, "1", 5))

        def pick() -> None:
            core.begin_pick_draft()
            contract.submit((contract.interrupt("1"),))

        core._world_rt.call_read_only(core.state(), 0, pick)
        self.assertIs(
            core.state().characters["1"].action.status, ActionStatus.IN_PROGRESS
        )
        draft = core.begin_pick_draft()
        contract.submit((contract.interrupt("1"),))
        self.assertIs(
            contract.view().action("1").status, ActionStatus.INTERRUPTED
        )
        carried, interrupts = core.end_pick_draft(draft)
        self.assertIs(
            core.state().characters["1"].action.status, ActionStatus.IN_PROGRESS
        )
        core.replay_pick_draft(carried, interrupts)
        self.assertIs(
            core.state().characters["1"].action.status, ActionStatus.INTERRUPTED
        )

    def test_idle_submit_flushes_on_read_and_before_next_step(self) -> None:
        """空闲态 submit 在读状态或下一步前即回流并派发 Emit，不随下一步失败回滚"""
        p = contract.Plugin("idle_sub")
        x = p.global_field("x", contract.ValueKind.INT, 0)
        seen_emits: list[tuple[Any, Any]] = []
        p.on_emit(
            "idle_ev",
            lambda ev: seen_emits.append(
                (ev.payload, core.state().data.get(x.key))
            ),
        )
        p.event(
            "fail_step",
            watch=(x,),
            trigger=lambda tv: "go" if tv.get(x) == 5 else None,
            handler=lambda view, data: (),
        )
        core.load(())
        contract.mount_plugins((p,))
        core.reset_state(_idle_game())

        contract.submit((x.set(5), p.emit("idle_ev", "ok")))
        self.assertEqual(core.state().data.get(x.key), 5)
        self.assertEqual(seen_emits, [("ok", 5)])

        core.world().set_table(None, x.key, 0)
        _ = core.state()
        contract.submit((x.set(5),))
        with self.assertRaises(core.EventStillTrue):
            core.step()
        self.assertEqual(core.state().data.get(x.key), 5)

    def test_vec_element_validation_and_nan_rejection(self) -> None:
        """VEC 校验元素类型并禁止嵌套映射；NUM 拒绝 NaN 与 Inf"""
        p = contract.Plugin("type_guard")
        vec_i = p.character_field(
            "ints",
            contract.ValueKind.VEC,
            (1, 2),
            item_kind=contract.ValueKind.INT,
        )
        vec_map = p.global_map(
            "vmap", contract.ValueKind.VEC, item_kind=contract.ValueKind.INT
        )
        num_f = p.global_field(
            "ratio",
            contract.ValueKind.NUM,
            0.0,
            min_value=0.0,
            max_value=1.0,
        )

        with self.assertRaises(TypeError):
            vec_i.set("1", ({"bad": 1},))
        with self.assertRaises(TypeError):
            vec_i.set("1", ("not_int",))
        with self.assertRaises(TypeError):
            vec_map.put("k", ({"bad": 1},))
        with self.assertRaises(TypeError):
            p.global_field(
                "bad_vec_def",
                contract.ValueKind.VEC,
                ({"bad": 1},),
                item_kind=contract.ValueKind.VEC,
            )
        with self.assertRaises(ValueError):
            num_f.set(float("nan"))
        with self.assertRaises(ValueError):
            num_f.add(float("nan"))
        with self.assertRaises(ValueError):
            clamp_numeric(float("nan"), 0.0, 1.0)
        with self.assertRaises(ValueError):
            p.global_field(
                "nan_bound",
                contract.ValueKind.NUM,
                0.0,
                min_value=float("nan"),
                max_value=1.0,
            )

    def test_post_commit_emit_runs_idle_and_exception_keeps_state_consistent(
        self,
    ) -> None:
        """步后 Emit 在 idle 阶段且最新边界运行；订阅者抛错不触发崩溃回滚且状态保持已提交"""
        p = contract.Plugin("emit_phase")
        x = p.global_field("x", contract.ValueKind.INT, 0)
        p.command("bump", lambda view, amt: (x.add(amt),))
        observed: dict[str, Any] = {}
        should_raise = False

        def on_done(ev: contract.Emit) -> None:
            observed["in_settlement"] = core.in_settlement()
            observed["state_x"] = core.state().data.get(x.key)
            if should_raise:
                raise RuntimeError("subscriber boom")
            contract.run_command("emit_phase.bump", 10)

        p.on_emit("done", on_done)
        p.event(
            "fire",
            watch=(x,),
            trigger=lambda tv: "go" if tv.get(x) in (1, 2) else None,
            handler=lambda view, data: (
                x.set(100 if view.get(x) == 1 else 200),
                p.emit("done", data),
            ),
        )
        core.load(())
        contract.mount_plugins((p,))
        core.reset_state(_idle_game())
        core.world().set_table(None, x.key, 1)
        core.step()
        self.assertFalse(observed["in_settlement"])
        self.assertEqual(observed["state_x"], 100)
        self.assertEqual(core.world().get_table(None, x.key), 110)

        should_raise = True
        core.world().set_table(None, x.key, 2)
        with self.assertRaisesRegex(RuntimeError, "subscriber boom"):
            core.step()
        self.assertEqual(core.world().get_table(None, x.key), 200)
        self.assertEqual(core.state().data.get(x.key), 200)

    def test_run_command_guards_atomicity_and_epoch_bump(self) -> None:
        """run_command 禁止 pick 与草稿期调用、索引失败时整体回滚、空变更亦使视图失效"""
        p = contract.Plugin("cmd_guard")
        x = p.global_field("x", contract.ValueKind.INT, 0)
        captured: list[contract.View] = []
        fail_idx = False

        def build_idx(view: contract.BaseView) -> int:
            if fail_idx:
                raise RuntimeError("index boom")
            val = view.get(x)
            assert isinstance(val, int)
            return val

        p.index("x_idx", sources=(x,), build=build_idx)

        def noop_cmd(view: contract.View, args: Any) -> contract.Changes:
            captured.append(view)
            return ()

        p.command("noop", noop_cmd)
        p.command("set_x", lambda view, amt: (x.set(amt), p.emit("t", amt)))
        emits: list[Any] = []
        p.on_emit("t", lambda ev: emits.append(ev.payload))

        toy = _toy_module("pick_cmd_call")

        def pick_hook(who: str) -> core.Intercept[Action]:
            contract.run_command("cmd_guard.noop")
            return core.Intercept(Action(who, core.idle.name, None, 0, 1))

        pick_hook.__module__ = toy.__name__
        core.input_hook(core.pick_next_action)(pick_hook)

        core.load((toy,))
        contract.mount_plugins((p,))
        core.reset_state(_idle_game(chars=("1",)))

        contract.run_command("cmd_guard.noop")
        with self.assertRaises(contract.StaleViewError):
            _ = captured[0].clock

        draft = core.begin_pick_draft()
        try:
            with self.assertRaises(RuntimeError):
                contract.run_command("cmd_guard.set_x", 5)
        finally:
            core.end_pick_draft(draft)
        self.assertEqual(emits, [])

        with self.assertRaises(RuntimeError):
            core.step()

        fail_idx = True
        with self.assertRaisesRegex(RuntimeError, "index boom"):
            contract.run_command("cmd_guard.set_x", 7)
        self.assertEqual(core.world().get_table(None, x.key), 0)
        self.assertEqual(emits, [])

    def test_mount_plugins_atomic_and_blocks_core_collisions(self) -> None:
        """挂载冲突不破坏已挂载插件也不删核心行动，生命周期转换期禁止挂载"""
        p_ok = contract.Plugin("ok_mount")
        p_ok.global_field("v", contract.ValueKind.INT, 1)
        p_bad = contract.Plugin("kernel")
        p_bad.action("Idle", start=lambda view, act: ())

        core.load(())
        contract.mount_plugins((p_ok,))
        with self.assertRaises(ValueError):
            contract.mount_plugins((p_bad,))
        self.assertEqual(contract.active_plugins(), (p_ok,))
        self.assertIn(core.idle.name, core.active_actions())

        toy = _toy_module("lifecycle_mount_guard")
        errors: list[Exception] = []

        def on_load_try() -> None:
            try:
                contract.mount_plugins((p_ok,))
            except RuntimeError as exc:
                errors.append(exc)

        on_load_try.__module__ = toy.__name__
        core.on_load(on_load_try)
        core.load((toy,))
        self.assertEqual(len(errors), 1)

    def test_rollback_restores_index_without_invoking_build(self) -> None:
        """步回滚靠 Journal 精确复原索引而不调用 build，防止遮蔽原异常或跳过 StepFailed"""
        p = contract.Plugin("rb_idx")
        x = p.global_field("x", contract.ValueKind.INT, 0)
        fail_build = False
        build_calls = 0

        def build_x(view: contract.BaseView) -> int:
            nonlocal build_calls
            build_calls += 1
            if fail_build:
                raise RuntimeError("build should not run on rollback")
            val = view.get(x)
            assert isinstance(val, int)
            return val

        idx = p.index("x_val", sources=(x,), build=build_x)
        p.event(
            "stuck",
            watch=(x,),
            trigger=lambda tv: "hit" if tv.get(x) == 1 else None,
            handler=lambda view, data: (),
        )
        toy = _toy_module("step_failed_probe")
        step_failed_ran: list[bool] = []

        def on_failed() -> tuple[()]:
            step_failed_ran.append(True)
            return ()

        on_failed.__module__ = toy.__name__
        core.input_hook(core.step_failed)(on_failed)

        core.load((toy,))
        contract.mount_plugins((p,))
        core.reset_state(_idle_game())
        core.world().set_table(None, x.key, 1)
        _ = core.state()
        calls_before = build_calls
        fail_build = True
        with self.assertRaises(core.EventStillTrue):
            core.step()
        self.assertEqual(build_calls, calls_before)
        self.assertEqual(step_failed_ran, [True])
        self.assertEqual(core.world().get_index(idx.key), 1)

    def test_refresh_indexes_derived_chain_and_clock_action_legacy_writes(
        self,
    ) -> None:
        """派生索引链式传播且在时钟推进、行动变更与遗留直接写入时自动刷新"""
        p = contract.Plugin("chain_idx")
        base_f = p.global_field("base", contract.ValueKind.INT, 1)
        idx_a = p.index("a", sources=(base_f,), build=lambda v: v.get(base_f))

        def build_b(v: contract.BaseView) -> int:
            raw = v.lookup(idx_a)
            return raw * 10 if isinstance(raw, int) else 0

        idx_b = p.index("b", sources=(idx_a,), build=build_b)
        idx_clk = p.index(
            "clk", sources=(contract.CLOCK,), build=lambda v: v.clock
        )
        idx_act = p.index(
            "act",
            sources=(contract.ACTIONS,),
            build=lambda v: {w: v.action(w).action_id for w in v.characters()},
        )
        idx_leg = p.index(
            "leg",
            sources=("legacy.tag",),
            build=lambda v: (
                core.world().get_table(None, "legacy.tag")
                if core.world().has_table(None, "legacy.tag")
                else 0
            ),
        )
        p.command("set_base", lambda v, n: (base_f.set(n),))

        core.load(())
        contract.mount_plugins((p,))
        core.reset_state(_idle_game(clock=10, chars=("1",)))
        contract.refresh_indexes(core.world(), force_rebuild=True)

        contract.run_command("chain_idx.set_base", 3)
        self.assertEqual(core.world().get_index(idx_a.key), 3)
        self.assertEqual(core.world().get_index(idx_b.key), 30)

        core.step()
        self.assertEqual(
            core.world().get_index(idx_act.key),
            core.frozen_data({"1": core.idle.name}),
        )
        core.step()
        self.assertEqual(core.world().get_index(idx_clk.key), 11)

        core.world().set_table(None, "legacy.tag", 77)
        _ = core.state()
        self.assertEqual(core.world().get_index(idx_leg.key), 77)
