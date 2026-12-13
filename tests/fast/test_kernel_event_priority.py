# -*- coding: UTF-8 -*-
"""
内核事件静态整数优先级与惰性静默收敛测试
========================================
验证 @core.event(..., priority=...) 的静态整数优先级契约：数值越大越先触发，同优先级按插件载入序与
登记序及主角序平手，高优先级波段须完全静默后才求值低优先级触发器，并校验读追踪失效、EventStillTrue、
参数类型校验以及 Rust 引擎与纯 Python 回退的严格一致性。
"""

from dataclasses import replace
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import (
    _native,
    core,
    plugins as kernel_plugins,
    triggers as kernel_triggers,
)
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class _IntSubclass(int):
    """用于验证优先级拒绝 int 子类的测试整型子类"""


def _char(
    who: str,
    dur: int = 10,
    data: core.StateData = core.EMPTY_DATA,
) -> core.Character:
    """构造测试用不可变角色快照"""
    return core.Character(core.Action(who, core.idle.name, None, 0, dur), data)


class KernelEventPriorityTest(KernelTestCase):
    """内核事件静态整数优先级端到端行为测试"""

    def test_higher_priority_fires_first_regardless_of_load_or_reg_order(
        self,
    ) -> None:
        """高优先级无视插件载入序与登记序先触发，支持负数与任意精度大整数"""
        early_mod, late_mod = Toy(), Toy()
        fired: list[str] = []
        huge = 10**30
        neg_huge = -(10**30)

        def reg(mod: Toy, tag: str, prio: int | None) -> None:
            def check(v: core.ReadOnlyWorldView) -> str | None:
                return tag if v.get_table(None, tag) is True else None

            def body(_d: str) -> core.Effects:
                fired.append(tag)
                return (core.StateChange(None, tag, True, False),)

            if prio is None:
                mod.event(tag, check)(body)
            else:
                mod.event(tag, check, priority=prio)(body)

        reg(early_mod, "neg_huge", neg_huge)
        reg(early_mod, "low", -100)
        reg(early_mod, "default", None)
        reg(late_mod, "high", 100)
        reg(late_mod, "huge", huge)

        init = core.with_data(
            game(0, {"a": 10}),
            {k: True for k in ("neg_huge", "low", "default", "high", "huge")},
        )
        self.start(init, early_mod, late_mod)
        for _ in range(5):
            core.step()
        self.assertEqual(fired, ["huge", "high", "default", "low", "neg_huge"])
        self.assertEqual(core.world().clock, 0)
        core.step()
        self.assertEqual(core.world().clock, 10)

    def test_equal_priority_tie_breaks_by_load_reg_and_protagonist_order(
        self,
    ) -> None:
        """同优先级严格按插件载入序、同模块登记序及 per-protagonist 主角序平手"""
        mod_a, mod_b = Toy(), Toy()
        fired: list[str] = []

        def reg_global(mod: Toy, tag: str, prio: int) -> None:
            @mod.event(
                tag,
                lambda v: tag if v.get_table(None, tag) else None,
                priority=prio,
            )
            def body(_d: str) -> core.Effects:
                fired.append(tag)
                return (core.StateChange(None, tag, True, False),)

        reg_global(mod_a, "a1", 50)
        reg_global(mod_a, "a2", 50)
        reg_global(mod_b, "b1", 50)

        @core.event(
            mod_b.name("pb"),
            lambda v, w: w if v.get_table(w, "pb") else None,
            scope="per-protagonist",
            order_key=int,
            priority=50,
        )
        @mod_b.own
        def on_pb(who: str) -> core.Effects:
            fired.append(f"pb:{who}")
            return (core.StateChange(who, "pb", True, False),)

        reg_global(mod_a, "low", 10)
        reg_global(mod_b, "top", 90)

        init = core.GameState(
            0,
            Map(
                {
                    "10": _char("10", 10, Map({"pb": True})),
                    "2": _char("2", 10, Map({"pb": True})),
                }
            ),
            Map({"a1": True, "a2": True, "b1": True, "low": True, "top": True}),
        )
        self.start(init, mod_a, mod_b)
        for _ in range(7):
            core.step()
        self.assertEqual(
            fired, ["top", "a1", "a2", "b1", "pb:2", "pb:10", "low"]
        )

        fired.clear()
        self.start(init, mod_b, mod_a)
        for _ in range(7):
            core.step()
        self.assertEqual(
            fired, ["top", "b1", "pb:2", "pb:10", "a1", "a2", "low"]
        )

    def test_lazy_evaluation_and_cascading_quiescence_with_reentry(
        self,
    ) -> None:
        """高优先级完全静默前绝不求值低优先级触发器，低优先级唤醒高优先级时立刻抢占"""
        toy = Toy()
        evals: list[str] = []
        fired: list[str] = []
        always_flag = [True]

        def make_check(tag: str, key: str) -> core.Trigger[str]:
            def check(v: core.ReadOnlyWorldView) -> str | None:
                evals.append(tag)
                return tag if v.get_table(None, key) else None

            return check

        def check_always(_v: core.ReadOnlyWorldView) -> str | None:
            evals.append("AlwaysLow")
            return "AlwaysLow" if always_flag[0] else None

        @toy.event("A", make_check("A", "a"), priority=100)
        def on_a(_d: str) -> core.Effects:
            fired.append("A")
            if core.world().global_data().get("spawn_b"):
                return (
                    core.StateChange(None, "a", True, False),
                    core.StateChange(None, "spawn_b", True, False),
                    core.StateChange(None, "b", False, True),
                )
            return (core.StateChange(None, "a", True, False),)

        @toy.event("B", make_check("B", "b"), priority=50)
        def on_b(_d: str) -> core.Effects:
            fired.append("B")
            return (core.StateChange(None, "b", True, False),)

        @toy.event("C", make_check("C", "c"), priority=0)
        def on_c(_d: str) -> core.Effects:
            fired.append("C")
            return (
                core.StateChange(None, "c", True, False),
                core.StateChange(None, "a", False, True),
            )

        @toy.event("D", make_check("D", "d"), priority=-10)
        def on_d(_d: str) -> core.Effects:
            fired.append("D")
            return (core.StateChange(None, "d", True, False),)

        @toy.event("AlwaysLow", check_always, priority=-20)
        def on_always(_d: str) -> core.Effects:
            fired.append("AlwaysLow")
            always_flag[0] = False
            return ()

        init = core.with_data(
            game(0, {"a": 10}),
            {"a": True, "spawn_b": True, "b": False, "c": True, "d": True},
        )
        self.start(init, toy)

        core.step()
        self.assertEqual(fired, ["A"])
        self.assertTrue(set(evals).isdisjoint({"B", "C", "D", "AlwaysLow"}))

        core.step()
        self.assertEqual(fired, ["A", "B"])
        self.assertTrue(set(evals).isdisjoint({"C", "D", "AlwaysLow"}))

        core.step()
        self.assertEqual(fired, ["A", "B", "C"])
        self.assertTrue(set(evals).isdisjoint({"D", "AlwaysLow"}))

        core.step()
        self.assertEqual(fired, ["A", "B", "C", "A"])
        self.assertTrue(set(evals).isdisjoint({"D", "AlwaysLow"}))

        core.step()
        self.assertEqual(fired, ["A", "B", "C", "A", "D"])
        self.assertNotIn("AlwaysLow", evals)

        core.step()
        self.assertEqual(fired, ["A", "B", "C", "A", "D", "AlwaysLow"])

    def test_read_tracking_event_still_true_and_reregistration(self) -> None:
        """高优先级保留读追踪精准失效、EventStillTrue 回滚与动态改优先级重编"""
        toy = Toy()
        evals: list[str] = []
        fired: list[str] = []

        @toy.event(
            "Watcher",
            lambda v: (
                evals.append("W"),
                "W" if v.get_table(None, "w") else None,
            )[1],
            priority=20,
        )
        def on_w(_d: str) -> core.Effects:
            fired.append("W")
            return (core.StateChange(None, "w", True, False),)

        @toy.event(
            "Other",
            lambda v: (
                evals.append("O"),
                "O" if v.get_table(None, "o") else None,
            )[1],
            priority=-5,
        )
        def on_o(_d: str) -> core.Effects:
            fired.append("O")
            return (core.StateChange(None, "o", True, False),)

        @toy.action("FlipO")
        def flip_o(_act: core.Action) -> core.Effects:
            return (core.StateChange(None, "o", False, True),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(flip_o, who, 10))

        init = core.with_data(game(0, {"a": 0}), {"w": False, "o": False})
        self.start(init, toy)
        core.step()
        self.assertEqual(evals, ["W", "O"])
        evals.clear()
        core.step()
        self.assertEqual(fired, ["O"])
        self.assertEqual(evals, ["O", "O"])

        stuck_toy = Toy()

        @stuck_toy.event(
            "StuckHigh",
            lambda v: "stuck" if v.get_table(None, "stuck") else None,
            priority=50,
        )
        def on_stuck(_d: str) -> core.Effects:
            return ()

        stuck_state = core.with_data(game(0, {"a": 10}), {"stuck": True})
        self.start(stuck_state, stuck_toy)
        before = core.world().snapshot_with_index()
        with self.assertRaises(core.EventStillTrue):
            core.step()
        self.assertEqual(core.world().snapshot_with_index(), before)

        dyn = Toy()
        ev_lo = dyn.event("DynLo", lambda _g: None, priority=1)(lambda _d: ())
        ev_hi = dyn.event("DynHi", lambda _g: None, priority=10)(lambda _d: ())
        core.load((dyn.module,))
        self.assertEqual(core._events, [ev_hi.name, ev_lo.name])
        core.event(ev_lo.name, lambda _g: None, priority=20)(
            dyn.own(lambda _d: ())
        )
        self.assertEqual(core._events, [ev_lo.name, ev_hi.name])

    def test_priority_validation_rejects_non_exact_int(self) -> None:
        """非精确 int（含 bool、float、str、None、int 子类）在登记与构造 EventSpec 时立即抛 TypeError"""
        ev_fn: Any = core.event
        spec_cls: Any = kernel_triggers.EventSpec
        bad_values: tuple[object, ...] = (
            True,
            False,
            1.5,
            "10",
            None,
            _IntSubclass(5),
        )
        for bad in bad_values:
            with self.assertRaises(TypeError):
                ev_fn("bad.prio", lambda _g: None, priority=bad)
            with self.assertRaises(TypeError):
                spec_cls("bad.prio", "global", priority=bad)


class RustEventPriorityParityTest(FastTestCase):
    """验证 EventTable 与 TriggerTracker 在静态优先级上的 Rust 与纯 Python 严格一致性"""

    def test_event_table_and_trigger_tracker_priority_parity(self) -> None:
        """EventTable 编译序与 TriggerTracker 候选堆在 Rust 启用态与纯 Python 回退下完全一致"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")

        r_hits = [0]
        p_hits = [0]
        rust_et = kernel_plugins.EventTable(
            on_loaded_change=lambda: r_hits.__setitem__(0, r_hits[0] + 1)
        )
        with mock.patch.object(kernel_plugins, "_rust", None):
            py_et = kernel_plugins.EventTable(
                on_loaded_change=lambda: p_hits.__setitem__(0, p_hits[0] + 1)
            )
        self.assertIsNotNone(rust_et._core)
        self.assertIsNone(py_et._core)

        big = 10**30
        min_i64 = -(2**63)
        max_i64 = 2**63 - 1
        entries = (
            ("ev.min", "m1", min_i64),
            ("ev.z1", "m1", 0),
            ("ev.z2", "m2", 0),
            ("ev.hi", "m2", 10),
            ("ev.max", "m1", max_i64),
            ("ev.big", "m2", big),
        )
        spec_cls = kernel_triggers.EventSpec
        for et in (rust_et, py_et):
            for name, owner, prio in entries:
                et.add(name, owner, spec_cls(name, "global", priority=prio))
            et.load(("core", "m1", "m2"))
        self.assertEqual(
            rust_et.active,
            ["ev.big", "ev.max", "ev.hi", "ev.z1", "ev.z2", "ev.min"],
        )
        self.assertEqual(rust_et.active, py_et.active)

        for et in (rust_et, py_et):
            et.add("ev.z2", "m2", spec_cls("ev.z2", "global", priority=10))
        self.assertEqual(rust_et.active, py_et.active)
        self.assertEqual(r_hits, p_hits)

        rust_tt = kernel_triggers.TriggerTracker()
        with mock.patch.object(kernel_triggers, "_rust", None):
            py_tt = kernel_triggers.TriggerTracker()
        self.assertIsNotNone(rust_tt._core)
        self.assertIsNone(py_tt._core)

        events = ["ev.low", "ev.mid_p", "ev.high", "ev.huge"]
        specs = {
            "ev.low": spec_cls("ev.low", "global", priority=-5),
            "ev.mid_p": spec_cls(
                "ev.mid_p", "per-protagonist", order_key=int, priority=0
            ),
            "ev.high": spec_cls("ev.high", "global", priority=100),
            "ev.huge": spec_cls("ev.huge", "global", priority=big),
        }
        g0 = core.GameState(
            0, Map({"10": _char("10"), "2": _char("2")}), Map({"x": 0})
        )

        def drain(
            tt: kernel_triggers.TriggerTracker, g: core.GameState
        ) -> list[tuple[int, str | None]]:
            order: list[tuple[int, str | None]] = []

            def fake_eval(
                spec: kernel_triggers.EventSpec,
                who: str | None,
                _game: core.GameState,
            ) -> tuple[object, set[kernel_triggers.Slot]]:
                order.append((events.index(spec.name), who))
                return None, {("g", "x")}

            self.assertIsNone(tt.next_firing(g, events, specs, fake_eval))
            return order

        r_order = drain(rust_tt, g0)
        p_order = drain(py_tt, g0)
        self.assertTrue(rust_tt._use_core)
        self.assertFalse(py_tt._use_core)
        self.assertEqual(r_order, p_order)
        self.assertEqual(
            r_order,
            [(3, None), (2, None), (1, "2"), (1, "10"), (0, None)],
        )

        g1 = replace(g0, data=g0.data.set("x", 1))
        rust_tt.apply_delta(g0, g1, {("g", "x")}, set(), False)
        py_tt.apply_delta(g0, g1, {("g", "x")}, set(), False)

        def hit_first(
            tt: kernel_triggers.TriggerTracker, g: core.GameState
        ) -> tuple[int, str | None] | None:
            def fake_eval(
                _spec: kernel_triggers.EventSpec,
                _who: str | None,
                _game: core.GameState,
            ) -> tuple[object, set[kernel_triggers.Slot]]:
                return "hit", {("g", "x")}

            res = tt.next_firing(g, events, specs, fake_eval)
            return None if res is None else res[0]

        self.assertEqual(hit_first(rust_tt, g1), (3, None))
        self.assertEqual(hit_first(py_tt, g1), (3, None))
        rust_tt.after_fire(
            (3, None), specs["ev.huge"], g1, "again", {("g", "x")}
        )
        py_tt.after_fire((3, None), specs["ev.huge"], g1, "again", {("g", "x")})
        self.assertEqual(hit_first(rust_tt, g1), (3, None))
        self.assertEqual(hit_first(py_tt, g1), (3, None))
        self.assertTrue(rust_tt._use_core)
