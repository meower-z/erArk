"""
Rust 内核运行时引擎（调度器、钩子表、触发器、事件表与插件生命周期）一致性与端到端测试
==================================================================================
验证 ActionScheduler、HookTable、TriggerTracker、EventTable、PluginLifecycle 在 Rust 引擎与
纯 Python 回退下的逐项行为等价性，以及在 core.step() 完整循环中的调度、打断、读追踪唤醒、
输入输出钩子拦截与插件热重载回滚语义。
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from types import ModuleType
from unittest import mock

from immutables import Map

from Script.Kernel import (
    _native,
    core,
    hooks as kernel_hooks,
    plugins as kernel_plugins,
    scheduler as kernel_scheduler,
    triggers as kernel_triggers,
)
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy


def _make_char(
    who: str,
    action_id: str,
    end_time: int,
    *,
    start: int = 0,
    status: core.ActionStatus = core.ActionStatus.IN_PROGRESS,
    end_settled: bool = False,
    data: core.StateData = core.EMPTY_DATA,
) -> core.Character:
    """构造测试用不可变角色快照"""
    dur = max(0, end_time - start)
    act = core.Action(
        who,
        action_id,
        None,
        start,
        dur,
        status=status,
        end_settled=end_settled,
    )
    return core.Character(act, data)


class RustKernelRuntimeParityTest(FastTestCase):
    """验证五大内核运行时组件在 Rust 实现与纯 Python 回退间的严格一致性"""

    def _native_mod(self) -> ModuleType:
        """获取原生扩展模块，未编译且未开启强制要求时跳过"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_action_scheduler_parity_with_python_fallback(self) -> None:
        """ActionScheduler 在 Rust 与纯 Python 下的平手序、推进、回退、增量与压缩完全一致"""
        self._native_mod()
        rust_sched = kernel_scheduler.ActionScheduler()
        with mock.patch.object(kernel_scheduler, "_rust", None):
            py_sched = kernel_scheduler.ActionScheduler()
        self.assertIsNotNone(rust_sched._core)
        self.assertIsNone(py_sched._core)

        ends = {"work"}
        chars = Map(
            {
                "z": _make_char("z", "work", 5),
                "10": _make_char("10", "work", 5),
                "2": _make_char("2", "idle", 5),
                "a": _make_char("a", "idle", 9),
            }
        )
        g0 = core.GameState(0, chars)
        self.assertEqual(
            rust_sched.next_end(g0, ends), py_sched.next_end(g0, ends)
        )
        self.assertEqual(rust_sched.next_end(g0, ends), 5)

        g5_raw = replace(g0, clock=5)
        r_g5, r_exp = rust_sched.on_clock_change(g0, g5_raw, ends)
        p_g5, p_exp = py_sched.on_clock_change(g0, g5_raw, ends)
        self.assertEqual(r_exp, p_exp)
        self.assertEqual(r_exp, ["2"])
        self.assertEqual(r_g5, p_g5)
        self.assertEqual(
            rust_sched.peek_ready_end(r_g5, ends),
            py_sched.peek_ready_end(p_g5, ends),
        )
        self.assertEqual(rust_sched.peek_ready_end(r_g5, ends), "10")
        self.assertEqual(
            rust_sched.peek_ready_pick(r_g5, ends),
            py_sched.peek_ready_pick(p_g5, ends),
        )
        self.assertEqual(rust_sched.peek_ready_pick(r_g5, ends), "2")

        settled_10 = replace(
            r_g5.characters["10"].action,
            status=core.ActionStatus.FINISHED,
            end_settled=True,
        )
        r_g6 = core.with_action(r_g5, "10", settled_10)
        p_g6 = core.with_action(p_g5, "10", settled_10)
        rust_sched.on_action_change(r_g5, r_g6, "10", settled_10, ends)
        py_sched.on_action_change(p_g5, p_g6, "10", settled_10, ends)
        self.assertEqual(
            rust_sched.peek_ready_end(r_g6, ends),
            py_sched.peek_ready_end(p_g6, ends),
        )
        self.assertEqual(rust_sched.peek_ready_end(r_g6, ends), "z")

        r_g7 = replace(r_g6, characters=r_g6.characters.delete("a"))
        p_g7 = replace(p_g6, characters=p_g6.characters.delete("a"))
        rust_sched.apply_delta(r_g6, r_g7, {"a"}, False, ends)
        py_sched.apply_delta(p_g6, p_g7, {"a"}, False, ends)
        with self.assertRaises(ValueError):
            rust_sched.next_end(r_g7, ends)
        with self.assertRaises(ValueError):
            py_sched.next_end(p_g7, ends)

        g_rew = replace(r_g7, clock=2)
        r_rew, r_exp2 = rust_sched.on_clock_change(r_g7, g_rew, ends)
        p_rew, p_exp2 = py_sched.on_clock_change(p_g7, g_rew, ends)
        self.assertEqual(r_exp2, p_exp2)
        self.assertEqual(
            rust_sched.next_end(r_rew, ends), py_sched.next_end(p_rew, ends)
        )
        self.assertEqual(rust_sched.next_end(r_rew, ends), 5)

        cur_r, cur_p = r_rew, p_rew
        for i in range(1, 85):
            act = core.Action("z", "work", None, 2, 10 + i)
            nxt_r = core.with_action(cur_r, "z", act)
            nxt_p = core.with_action(cur_p, "z", act)
            rust_sched.on_action_change(cur_r, nxt_r, "z", act, ends)
            py_sched.on_action_change(cur_p, nxt_p, "z", act, ends)
            cur_r, cur_p = nxt_r, nxt_p
        self.assertLessEqual(
            len(rust_sched._future)
            + len(rust_sched._ready_end)
            + len(rust_sched._ready_pick),
            64,
        )
        self.assertEqual(
            rust_sched.next_end(cur_r, ends), py_sched.next_end(cur_p, ends)
        )

    def test_hook_table_parity_with_python_fallback(self) -> None:
        """HookTable 在 Rust 与纯 Python 下的模块序、重复模块、动态补登与重载完全一致"""
        self._native_mod()
        rust_ht = kernel_hooks.HookTable()
        with mock.patch.object(kernel_hooks, "_rust", None):
            py_ht = kernel_hooks.HookTable()
        self.assertIsNotNone(rust_ht._index)
        self.assertIsNone(py_ht._index)

        def make_fn(mod_name: str, tag: str) -> Callable[[str], str]:
            def fn(val: str) -> str:
                return f"{val}:{tag}"

            fn.__module__ = mod_name
            return fn

        in_a1 = make_fn("mod_a", "in_a1")
        in_a2 = make_fn("mod_a", "in_a2")
        in_b = make_fn("mod_b", "in_b")
        out_a = make_fn("mod_a", "out_a")
        out_b = make_fn("mod_b", "out_b")
        dead = make_fn("mod_dead", "dead")

        for ht in (rust_ht, py_ht):
            ht.add_input("pt", in_a1)
            ht.add_input("pt", in_a2)
            ht.add_input("pt", in_b)
            ht.add_output("pt", out_a)
            ht.add_output("pt", out_b)
            ht.add_input("dead_pt", dead)

        plugins = ("core", "mod_a", "mod_b", "mod_a")
        rust_ht.load(plugins)
        py_ht.load(plugins)
        self.assertEqual(rust_ht.dispatch, py_ht.dispatch)
        self.assertTrue(rust_ht.is_loaded("mod_a"))
        self.assertFalse(rust_ht.is_loaded("mod_dead"))

        late_active = make_fn("mod_b", "late")
        late_dead = make_fn("mod_dead", "late_dead")
        for ht in (rust_ht, py_ht):
            ht.add_output("pt", late_active)
            ht.add_output("dead_pt", late_dead)
        self.assertEqual(rust_ht.dispatch, py_ht.dispatch)

        rust_ht.load(("core",))
        py_ht.load(("core",))
        self.assertEqual(rust_ht.dispatch, {})
        self.assertEqual(rust_ht.dispatch, py_ht.dispatch)

    def test_trigger_tracker_parity_with_python_fallback(self) -> None:
        """TriggerTracker 在 Rust 与纯 Python 下的排序、粗细槽失效、未追踪降级与退订一致"""
        self._native_mod()
        rust_tt = kernel_triggers.TriggerTracker()
        with mock.patch.object(kernel_triggers, "_rust", None):
            py_tt = kernel_triggers.TriggerTracker()
        self.assertIsNotNone(rust_tt._core)
        self.assertIsNone(py_tt._core)

        events = ["ev.num", "ev.custom", "ev.global"]
        specs = {
            "ev.num": kernel_triggers.EventSpec(
                "ev.num", "per-protagonist", order_key=int
            ),
            "ev.custom": kernel_triggers.EventSpec(
                "ev.custom",
                "per-protagonist",
                order_key=lambda w: (-len(w), w),
            ),
            "ev.global": kernel_triggers.EventSpec("ev.global", "global"),
        }
        g0 = core.GameState(
            0,
            Map(
                {
                    "10": _make_char("10", "idle", 10),
                    "2": _make_char("2", "idle", 10),
                }
            ),
        )

        def collect_order(
            tt: kernel_triggers.TriggerTracker,
            g: core.GameState,
            reads_by_check: dict[
                tuple[int, str | None], set[kernel_triggers.Slot]
            ],
        ) -> list[tuple[int, str | None]]:
            seen: list[tuple[int, str | None]] = []

            def fake_eval(
                spec: kernel_triggers.EventSpec,
                who: str | None,
                _game: core.GameState,
            ) -> tuple[object, set[kernel_triggers.Slot]]:
                cid = (events.index(spec.name), who)
                seen.append(cid)
                return None, set(reads_by_check.get(cid, set()))

            res = tt.next_firing(g, events, specs, fake_eval)
            self.assertIsNone(res)
            return seen

        deps_map: dict[tuple[int, str | None], set[kernel_triggers.Slot]] = {
            (0, "2"): {("gs", "rooms", "r1"), ("c", "2", "hp")},
            (0, "10"): {("is", "idx", "k1"), ("ca", "10")},
            (1, "10"): {("clock",)},
            (1, "2"): {("untracked",)},
            (2, None): {("g", "rooms"), ("index_all",)},
        }
        r_order = collect_order(rust_tt, g0, deps_map)
        p_order = collect_order(py_tt, g0, deps_map)
        self.assertEqual(r_order, p_order)
        self.assertEqual(
            r_order,
            [(0, "2"), (0, "10"), (1, "10"), (1, "2"), (2, None)],
        )
        self.assertEqual(rust_tt._deps, py_tt._deps)
        self.assertEqual(rust_tt._subs, py_tt._subs)
        self.assertEqual(rust_tt._sub_slots, py_tt._sub_slots)

        g1 = replace(g0, data=g0.data.set("rooms", Map({"r1": 1})))
        rust_tt.apply_delta(g0, g1, {("gs", "rooms", "r1")}, set(), False)
        py_tt.apply_delta(g0, g1, {("gs", "rooms", "r1")}, set(), False)
        self.assertEqual(
            collect_order(rust_tt, g1, deps_map),
            collect_order(py_tt, g1, deps_map),
        )

        g2 = replace(g1, clock=1)
        rust_tt.on_clock_change(g1, g2)
        py_tt.on_clock_change(g1, g2)
        self.assertEqual(
            collect_order(rust_tt, g2, deps_map),
            collect_order(py_tt, g2, deps_map),
        )

        g3 = replace(g2, characters=g2.characters.delete("2"))
        rust_tt.apply_delta(g2, g3, set(), {"2"}, False)
        py_tt.apply_delta(g2, g3, set(), {"2"}, False)
        self.assertEqual(rust_tt._deps, py_tt._deps)
        self.assertEqual(rust_tt._subs, py_tt._subs)
        self.assertEqual(rust_tt._sub_slots, py_tt._sub_slots)
        self.assertNotIn("rooms", rust_tt._sub_slots)

    def test_event_table_and_plugin_lifecycle_parity(self) -> None:
        """EventTable 与 PluginLifecycle 在 Rust 与纯 Python 下的迁移、重入与回滚完全一致"""
        self._native_mod()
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

        sp_a = kernel_triggers.EventSpec("ev.a", "global")
        sp_b = kernel_triggers.EventSpec("ev.b", "global")
        for et in (rust_et, py_et):
            et.add("ev.a", "m1", sp_a)
            et.add("ev.b", "m2", sp_b)
            et.load(("core", "m1", "m2", "m1"))
        self.assertEqual(rust_et.active, ["ev.a", "ev.b"])
        self.assertEqual(rust_et.active, py_et.active)
        self.assertTrue(rust_et.is_loaded("m1"))
        self.assertFalse(rust_et.is_loaded("m3"))

        for et in (rust_et, py_et):
            et.add("ev.a", "m3", sp_a)
        self.assertEqual(rust_et.active, ["ev.b"])
        self.assertEqual(rust_et.active, py_et.active)
        self.assertEqual(r_hits, p_hits)

        rust_lc = kernel_plugins.PluginLifecycle("core")
        with mock.patch.object(kernel_plugins, "_rust", None):
            py_lc = kernel_plugins.PluginLifecycle("core")
        self.assertIsNotNone(rust_lc._core)
        self.assertIsNone(py_lc._core)

        def run_lc_scenario(
            lc: kernel_plugins.PluginLifecycle,
        ) -> tuple[list[str], tuple[str, ...]]:
            log: list[str] = []

            def reg(mod_name: str, tag: str, fail: bool = False) -> None:
                def cb() -> None:
                    self.assertTrue(lc.in_transition)
                    log.append(tag)
                    if fail:
                        raise RuntimeError(f"fail:{tag}")

                cb.__module__ = mod_name
                if tag.startswith("load"):
                    lc.add_load(cb)
                else:
                    lc.add_unload(cb)

            reg("m1", "load_m1")
            reg("m1", "unload_m1")
            reg("m2", "load_m2", fail=True)
            reg("m3", "load_m3")
            reg("m3", "unload_m3")

            activated: list[tuple[str, ...]] = []
            lc.transition(("core", "m3"), activated.append)
            with self.assertRaisesRegex(RuntimeError, "fail:load_m2"):
                lc.transition(("core", "m3", "m1", "m2"), activated.append)
            self.assertFalse(lc.in_transition)
            return log, lc.loaded()

        self.assertEqual(run_lc_scenario(rust_lc), run_lc_scenario(py_lc))


class RustKernelRuntimeEndToEndTest(KernelTestCase):
    """端到端验证 core.step() 实际驱动 Rust 运行时引擎完成调度、中断、触发、钩子与回滚"""

    def test_core_step_executes_rust_runtime_engines_end_to_end(self) -> None:
        """完整对局步进覆盖 Rust 调度器、钩子拦截、读追踪细槽唤醒与插件载入回滚"""
        native = _native.load_native()
        if native is not None:
            self.assertIsNotNone(core._context.scheduler._core)
            self.assertIsNotNone(core._hooks._index)
            self.assertIsNotNone(core._context.triggers._core)
            self.assertIsNotNone(core._event_table._core)
            self.assertIsNotNone(core._lifecycle._core)

        toy = Toy()
        trace: list[str] = []
        work = toy.action("Work")(lambda _act: ())
        core.action_end(work)(
            toy.own(
                lambda act: (
                    trace.append(f"end:{act.who}:{act.status.value}"),
                    (),
                )[1]
            )
        )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            trace.append(f"pick:{who}:{core.instant()[0]}")
            return core.Intercept(core.new_action(work, who, 10))

        def check_room(g: core.GameState, who: str) -> str | None:
            rooms = g.data.get("rooms")
            if isinstance(rooms, Mapping):
                val = rooms.get(who)
                if val == "alarm" and not g.characters[who].data.get("ack"):
                    return who
            return None

        @core.event(
            toy.name("RoomAlarm"),
            check_room,
            scope="per-protagonist",
            order_key=int,
        )
        @toy.own
        def on_alarm(who: str) -> core.Effects:
            trace.append(f"alarm:{who}")
            return (
                core.StateChange(who, "ack", None, True),
                core.Interrupt(who),
            )

        @toy.output_hook(core.time_elapse)
        def fire_alarm(
            result: tuple[int, core.Effects],
        ) -> tuple[int, core.Effects]:
            end, effects = result
            if end == 3:
                return (
                    end,
                    (
                        *effects,
                        core.StateChange(
                            None,
                            "rooms",
                            core.value(core.state(), None, "rooms"),
                            Map({"2": "alarm", "10": "alarm"}),
                        ),
                    ),
                )
            return result

        chars = Map(
            {
                "0": _make_char("0", core.idle.name, 3),
                "10": _make_char("10", work.name, 20),
                "2": _make_char("2", work.name, 20),
            }
        )
        init = core.GameState(0, chars, Map({"rooms": Map({"2": "ok"})}))
        self.start(init, toy)
        for _ in range(8):
            core.step()

        self.assertEqual(
            trace[:7],
            [
                "alarm:2",
                "alarm:10",
                "end:10:interrupted",
                "end:2:interrupted",
                "pick:0:3",
                "pick:10:3",
                "pick:2:3",
            ],
        )

        bad = Toy()
        bad_log: list[str] = []
        bad.on_load(lambda: (_ for _ in ()).throw(RuntimeError("bad load")))
        toy.on_unload(lambda: bad_log.append("toy_unloaded"))
        with self.assertRaisesRegex(RuntimeError, "bad load"):
            core.load((toy.module, bad.module))
        self.assertEqual(core.loaded_plugins(), (toy.module.__name__,))
        self.assertEqual(bad_log, [])

    def test_trigger_edge_cases_sort_keys_replace_and_candidates(self) -> None:
        """验证候选快照、外部键回调异常传播、同批替换角色、布尔整数同序与元组子类回退"""
        if _native.load_native() is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")

        def eval_go(
            _spec: kernel_triggers.EventSpec,
            who: str | None,
            g: core.GameState,
        ) -> tuple[object, set[kernel_triggers.Slot]]:
            if who is not None and g.characters[who].data.get("go"):
                return who, {("c", who, "go")}
            return None, set()

        def eval_none(
            _spec: kernel_triggers.EventSpec,
            _who: str | None,
            _g: core.GameState,
        ) -> tuple[object, set[kernel_triggers.Slot]]:
            return None, set()

        def eval_who(
            _spec: kernel_triggers.EventSpec,
            who: str | None,
            _g: core.GameState,
        ) -> tuple[object, set[kernel_triggers.Slot]]:
            return who, set()

        tracker = kernel_triggers.TriggerTracker()
        specs = {
            "ev.ext": kernel_triggers.EventSpec(
                "ev.ext",
                "per-protagonist",
                order_key=lambda w: True if w == "a" else 0,
            ),
        }
        g0 = core.GameState(
            0,
            Map(
                {
                    "a": _make_char("a", "idle", 1, data=Map({"go": True})),
                    "b": _make_char("b", "idle", 1, data=Map({"go": True})),
                }
            ),
            Map(),
        )
        first = tracker.next_firing(g0, ["ev.ext"], specs, eval_go)
        self.assertIsNotNone(first)
        assert first is not None
        self.assertEqual(first[0], (0, "b"))
        self.assertEqual(tracker._candidates, {(0, "a")})

        g1 = replace(
            g0,
            characters=g0.characters.set(
                "a", _make_char("a", "idle", 1, data=Map({"go": True}))
            ),
        )
        tracker.apply_delta(g0, g1, set(), {"a"}, False)
        self.assertIn((0, "a"), tracker._candidates)

        boom_tracker = kernel_triggers.TriggerTracker()

        def boom_key(who: str) -> int:
            if who == "bad":
                raise TypeError("boom key")
            return 1

        boom_specs = {
            "ev.boom": kernel_triggers.EventSpec(
                "ev.boom",
                "per-protagonist",
                order_key=boom_key,
            )
        }
        g_ok = core.GameState(
            0, Map({"ok": _make_char("ok", "idle", 1)}), Map()
        )
        self.assertIsNone(
            boom_tracker.next_firing(g_ok, ["ev.boom"], boom_specs, eval_none)
        )
        g_bad = replace(
            g_ok,
            characters=g_ok.characters.set(
                "bad", _make_char("bad", "idle", 1)
            ),
        )
        with self.assertRaisesRegex(TypeError, "boom key"):
            boom_tracker.apply_delta(g_ok, g_bad, set(), {"bad"}, False)

        class ReverseTuple(tuple[int, ...]):
            """用于验证元组子类回退至 Python 排序的自定义比较元组"""

            def __lt__(self, other: object) -> bool:
                if isinstance(other, tuple):
                    return tuple.__gt__(self, other)
                return NotImplemented

        sub_tracker = kernel_triggers.TriggerTracker()
        sub_specs = {
            "ev.sub": kernel_triggers.EventSpec(
                "ev.sub",
                "per-protagonist",
                order_key=lambda w: ReverseTuple((int(w),)),
            )
        }
        g_sub = core.GameState(
            0,
            Map(
                {
                    "1": _make_char("1", "idle", 1),
                    "2": _make_char("2", "idle", 1),
                }
            ),
            Map(),
        )
        hit = sub_tracker.next_firing(g_sub, ["ev.sub"], sub_specs, eval_who)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit[0], (0, "2"))

        deep_key: object = 0
        for _ in range(300):
            deep_key = (deep_key,)
        deep_tracker = kernel_triggers.TriggerTracker()
        deep_specs = {
            "ev.deep": kernel_triggers.EventSpec(
                "ev.deep",
                "per-protagonist",
                order_key=lambda _w: deep_key,
            )
        }
        with self.assertRaises(RecursionError):
            deep_tracker.next_firing(g_ok, ["ev.deep"], deep_specs, eval_none)
