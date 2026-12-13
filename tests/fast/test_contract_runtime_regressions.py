from __future__ import annotations

import itertools
import sys
from types import ModuleType
from typing import Any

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
        contract.mount_plugins(())
        super().tearDown()

    def test_draft_replays_only_net_writes(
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
        world = core.world()
        handle = contract.WriteHandle(world)
        handle.add(total, 2)
        handle.put(items, "old", 3, "1")
        epoch = world.epoch
        with world.read_only_guard():
            draft = core.begin_pick_draft()
            try:
                handle.add(total, 1)
                handle.set(value, 6, "1")
                handle.set(value, 7, "1")
                handle.put(items, "new", 4, "1")
                handle.delete(items, "old", "1")
                handle.put(items, "new", 5, "1")
                self.assertEqual(world.epoch, epoch)
                self.assertEqual(
                    world_access.stored_value(world, "1", value.key), 7
                )
                self.assertEqual(handle.get(total), 3)
                self.assertEqual(handle.lookup(index), 3)
                world.set_table(None, total.key, 4)
                self.assertEqual(handle.lookup(index.key), 4)
                self.assertEqual(dict(handle.map(items, "1")), {"new": 5})
            finally:
                carried, interrupts = core.end_pick_draft(draft)
        reader = contract.ReadView(world)
        self.assertEqual(reader.get(value, "1"), 0)
        self.assertEqual(reader.get(total), 2)
        self.assertEqual(dict(reader.map(items, "1")), {"old": 3})
        with self.assertRaises(RuntimeError):
            core.replay_pick_draft((*carried, {"op": "bad"}))
        self.assertEqual(world.get_table(None, total.key), 2)
        core.replay_pick_draft(carried, interrupts)
        self.assertEqual(world.get_table(None, total.key), 4)
        self.assertEqual(world.get_table("1", value.key), 7)
        self.assertEqual(
            dict(contract.ReadView(world).map(items, "1")), {"new": 5}
        )
        core.state()
        self.assertEqual(world.get_index(index.key), 4)
        with self.assertRaises(RuntimeError):
            core.replay_pick_draft(carried, interrupts)

    def test_abandoned_draft_drops_contract_interrupt(self) -> None:
        core.load(())
        core.reset_state(_idle_game())
        w = core.world()
        w.set_action("1", core.new_action(core.idle, "1", 5))

        def pick() -> None:
            core.begin_pick_draft()
            contract.WriteHandle(w).interrupt("1")

        core._world_rt.call_read_only(core._context.state, 0, pick)
        self.assertIs(
            core.state().characters["1"].action.status, ActionStatus.IN_PROGRESS
        )
        draft = core.begin_pick_draft()
        contract.WriteHandle(w).interrupt("1")
        carried, interrupts = core.end_pick_draft(draft)
        self.assertIs(
            core.state().characters["1"].action.status, ActionStatus.IN_PROGRESS
        )
        core.replay_pick_draft(carried, interrupts)
        self.assertIs(
            core.state().characters["1"].action.status, ActionStatus.INTERRUPTED
        )

    def test_separate_worlds_and_transaction_scope(self) -> None:
        plugin = contract.Plugin("separate")
        x = plugin.global_field("x", contract.ValueKind.INT, 0)
        one = core.World()
        two = core.World()
        with one.speculate():
            contract.WriteHandle(one).set(x, 8)
            self.assertEqual(contract.ReadView(one).get(x), 8)
            self.assertEqual(contract.ReadView(two).get(x), 0)
        self.assertEqual(contract.ReadView(one).get(x), 0)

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

        handle = contract.WriteHandle(core.World())
        with self.assertRaises(TypeError):
            handle.set(vec_i, ({"bad": 1},), "1")
        with self.assertRaises(TypeError):
            handle.set(vec_i, ("not_int",), "1")
        with self.assertRaises(TypeError):
            handle.put(vec_map, "k", ({"bad": 1},))
        with self.assertRaises(TypeError):
            p.global_field(
                "bad_vec_def",
                contract.ValueKind.VEC,
                ({"bad": 1},),
                item_kind=contract.ValueKind.VEC,
            )
        with self.assertRaises(ValueError):
            handle.set(num_f, float("nan"))
        with self.assertRaises(ValueError):
            handle.add(num_f, float("nan"))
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

    def test_command_guards_and_index_failure_propagation(self) -> None:
        p = contract.Plugin("cmd_guard")
        x = p.global_field("x", contract.ValueKind.INT, 0)
        captured: list[contract.WriteHandle] = []
        fail_idx = False

        def build_idx(view: contract.BaseView) -> int:
            if fail_idx:
                raise RuntimeError("index boom")
            val = view.get(x)
            assert isinstance(val, int)
            return val

        p.index("x_idx", sources=(x,), build=build_idx)

        def noop_cmd(view: contract.WriteHandle, args: Any) -> None:
            captured.append(view)

        p.command("noop", noop_cmd)
        p.command("set_x", lambda view, amt: view.set(x, amt))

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

        with self.assertRaises(RuntimeError):
            core.step()

        fail_idx = True
        with self.assertRaisesRegex(RuntimeError, "index boom"):
            contract.run_command("cmd_guard.set_x", 7)
        self.assertEqual(core.world().get_table(None, x.key), 7)

    def test_mount_plugins_atomic_and_blocks_core_collisions(self) -> None:
        """挂载冲突不破坏已挂载插件也不删核心行动，生命周期转换期禁止挂载"""
        p_ok = contract.Plugin("ok_mount")
        p_ok.global_field("v", contract.ValueKind.INT, 1)
        p_bad = contract.Plugin("kernel")
        p_bad.action("Idle", start=lambda view, act: None)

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

    def test_speculate_rollback_restores_index_without_invoking_build(
        self,
    ) -> None:
        """Journal 投机回滚精确复原索引而不调用 build；EventStillTrue 直接向上抛出"""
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
            handler=lambda view, data: None,
        )
        core.load(())
        contract.mount_plugins((p,))
        core.reset_state(_idle_game())
        core.world().set_table(None, x.key, 1)
        _ = core.state()
        calls_before = build_calls
        fail_build = True
        with core.world().speculate() as sw:
            sw.set_index(idx.key, 99)
            self.assertEqual(sw.get_index(idx.key), 99)
        self.assertEqual(build_calls, calls_before)
        self.assertEqual(core.world().get_index(idx.key), 1)
        with self.assertRaises(core.EventStillTrue):
            core.step()
        self.assertEqual(build_calls, calls_before)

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
        p.command("set_base", lambda v, n: v.set(base_f, n))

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
