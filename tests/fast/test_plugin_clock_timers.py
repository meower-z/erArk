"""
通用时钟定时器插件（plugins.clock_timers）纯函数、双后端与内核端到端集成测试
==========================================================================
覆盖清单自动发现与仅依赖内核约束、纯函数辅助与 Rust/Python 双后端等价性、
一次性定时器精准止钟与过期不死锁、多小时周期夹紧及中途修改/取消、多定时器并发
取严格大于 now 的最小值、原生消费事件零壳事件与马尔可夫步界可恢复性。
"""

from __future__ import annotations

import ast
from contextlib import nullcontext
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from Script.Modules.plugins import (
    PythonComponent,
    RustComponent,
    discover_plugins,
)
from plugins import clock_timers
from plugins.clock_timers import (
    KEY,
    OneShotTimer,
    PeriodicTimer,
    all_timers,
    cancel,
    clamp_end,
    get_timer,
    next_stop_after,
    set_oneshot,
    set_periodic,
)
from plugins.clock_timers import _timers as timers_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _encode_state_with_timers(
    clock: int, ends: dict[str, int], raw_table: dict[str, Any]
) -> core.GameState:
    """构造含指定初始定时器表的测试 GameState。"""
    base = game(clock, ends)
    return core.with_value(base, None, KEY, raw_table)


class ClockTimersPluginTest(KernelTestCase):
    """验证 plugins.clock_timers 的纯函数契约、双后端一致性与内核端到端止钟行为。"""

    def test_manifest_auto_discovery_and_kernel_only_dependency(self) -> None:
        """验证 plugin.toml 自动发现 clock_timers 且源码硬依赖仅限内核。"""
        discovered = {m.id: m for m in discover_plugins()}
        self.assertIn("clock_timers", discovered)
        manifest = discovered["clock_timers"]
        self.assertEqual(manifest.dependencies, ())
        self.assertEqual(manifest.rust, RustComponent(crate="clock_timers"))
        self.assertEqual(
            manifest.python,
            PythonComponent(package="plugins.clock_timers", optional=None),
        )
        self.assertIsNone(manifest.optional)

        plugin_dir = Path(timers_mod.__file__).resolve().parent
        py_files = sorted(plugin_dir.rglob("*.py"))
        self.assertTrue(py_files)
        allowed_roots = {"__future__", "collections", "dataclasses", "typing"}
        for path in py_files:
            tree = ast.parse(
                path.read_text(encoding="utf-8"), filename=str(path)
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], allowed_roots)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mod = node.module
                    is_allowed = (
                        mod.split(".")[0] in allowed_roots
                        or mod == "Script.Kernel"
                        or mod.startswith("Script.Kernel.")
                        or mod == "plugins.clock_timers"
                        or mod.startswith("plugins.clock_timers.")
                    )
                    self.assertTrue(
                        is_allowed,
                        f"forbidden dependency {mod!r} in {path}",
                    )

    def test_pure_helpers_preview_idempotency_and_parity(self) -> None:
        """验证纯函数读写、同步多条效果组合、幂等空操作与 Rust/Python 双后端等价。"""
        s0 = game(10, {"a": 100})
        self.assertIsNone(get_timer(s0, "alarm"))
        self.assertEqual(all_timers(s0), {})
        self.assertIsNone(next_stop_after(s0, 10))
        self.assertIs(core.preview(s0, cancel(s0, "alarm")), s0)

        effs = (
            set_oneshot(s0, "past", 5)
            + set_oneshot(s0, "exact", 10)
            + set_oneshot(s0, "alarm", 23)
            + set_periodic(s0, "beat", 15, anchor=0)
            + set_periodic(s0, "daily", 1440, anchor=360)
        )
        s1 = core.preview(s0, effs)
        self.assertEqual(get_timer(s0, "alarm"), None)
        self.assertEqual(get_timer(s1, "alarm"), OneShotTimer(23))
        self.assertEqual(get_timer(s1, "beat"), PeriodicTimer(15, 0))
        self.assertEqual(
            all_timers(s1),
            {
                "past": OneShotTimer(5),
                "exact": OneShotTimer(10),
                "alarm": OneShotTimer(23),
                "beat": PeriodicTimer(15, 0),
                "daily": PeriodicTimer(1440, 360),
            },
        )
        self.assertIs(core.preview(s1, set_oneshot(s1, "alarm", 23)), s1)
        self.assertIs(
            core.preview(s1, set_periodic(s1, "beat", 15, anchor=0)), s1
        )

        composed_cancel = core.preview(
            s0, set_oneshot(s0, "tmp", 30) + cancel(s0, "tmp")
        )
        self.assertIsNone(get_timer(composed_cancel, "tmp"))
        composed_rearm = core.preview(
            s1, cancel(s1, "alarm") + set_oneshot(s1, "alarm", 23)
        )
        self.assertEqual(get_timer(composed_rearm, "alarm"), OneShotTimer(23))
        composed_revert = core.preview(
            s1,
            set_periodic(s1, "beat", 30, anchor=0)
            + set_periodic(s1, "beat", 15, anchor=0),
        )
        self.assertEqual(
            get_timer(composed_revert, "beat"), PeriodicTimer(15, 0)
        )

        for now, end, expected_next, expected_clamp in (
            (10, 100, 15, 15),
            (15, 100, 23, 23),
            (23, 100, 30, 30),
            (23, 25, 30, 25),
            (23, 23, 30, 23),
            (23, 10, 30, 10),
            (-16, 0, -15, -15),
            (-6, 5, 0, 0),
        ):
            active_next = next_stop_after(s1, now)
            active_clamp = clamp_end(s1, now, end)
            with mock.patch.object(timers_mod, "_rust", None):
                fallback_next = next_stop_after(s1, now)
                fallback_clamp = clamp_end(s1, now, end)
            self.assertEqual(active_next, expected_next)
            self.assertEqual(fallback_next, expected_next)
            self.assertEqual(active_clamp, expected_clamp)
            self.assertEqual(fallback_clamp, expected_clamp)

        self.assertEqual(next_stop_after(s1), 15)

        s2 = core.preview(s1, cancel(s1, "beat") + cancel(s1, "alarm"))
        self.assertIsNone(get_timer(s2, "beat"))
        self.assertEqual(next_stop_after(s2, 10), 360)

        huge = 1 << 80
        s_big = core.preview(s0, set_periodic(s0, "big", 10, anchor=huge))
        active_big = next_stop_after(s_big, huge + 3)
        with mock.patch.object(timers_mod, "_rust", None):
            fallback_big = next_stop_after(s_big, huge + 3)
        self.assertEqual(active_big, huge + 10)
        self.assertEqual(fallback_big, huge + 10)

        proxy_data: Any = MappingProxyType(
            {KEY: MappingProxyType({"x": {"kind": "oneshot", "at": 12}})}
        )
        proxy_state = core.GameState(0, s0.characters, proxy_data)
        self.assertEqual(next_stop_after(proxy_state, 0), 12)
        self.assertEqual(clamp_end(proxy_state, 0, 20), 12)

    def test_validation_errors_match_across_backends(self) -> None:
        """验证非法标识、非正周期、布尔伪整数与坏规则操作数在双后端均报错。"""
        s0 = game(0, {"a": 10})
        self.assertRaises(ValueError, PeriodicTimer, 0)
        self.assertRaises(ValueError, PeriodicTimer, -5)
        self.assertRaises(TypeError, OneShotTimer, True)
        self.assertRaises(TypeError, PeriodicTimer, True)
        self.assertRaises(ValueError, set_oneshot, s0, "", 10)
        self.assertRaises(TypeError, next_stop_after, s0, True)
        bad_who = (core.Change("a", KEY, "cancel", {"id": "x"}),)
        bad_op = (core.Change(None, KEY, "bogus", {"id": "x"}),)
        self.assertRaises(ValueError, core.preview, s0, bad_who)
        self.assertRaises(ValueError, core.preview, s0, bad_op)

        bad_entries: tuple[tuple[dict[str, Any], type[Exception]], ...] = (
            ({"kind": "mystery"}, ValueError),
            ({"kind": "oneshot"}, ValueError),
            ({"kind": "oneshot", "at": True}, TypeError),
            ({"kind": "periodic"}, ValueError),
            ({"kind": "periodic", "interval": 0}, ValueError),
            ({"kind": "periodic", "interval": 5, "anchor": False}, TypeError),
        )
        for bad_entry, exc_type in bad_entries:
            corrupt = _encode_state_with_timers(
                0, {"a": 10}, {"bad": bad_entry}
            )
            for use_rust in (True, False):
                ctx = (
                    nullcontext()
                    if use_rust
                    else mock.patch.object(timers_mod, "_rust", None)
                )
                with self.subTest(bad=bad_entry, use_rust=use_rust), ctx:
                    with self.assertRaises(exc_type):
                        next_stop_after(corrupt, 0)

    def test_oneshot_stops_at_target_and_stale_never_deadlocks(self) -> None:
        """验证一次性定时器精准停在目标分钟，且未清理的过期一次性定时器绝不死锁。"""
        init = _encode_state_with_timers(
            0,
            {"a": 100},
            {
                "ancient": {"kind": "oneshot", "at": -5},
                "now_stale": {"kind": "oneshot", "at": 0},
                "target": {"kind": "oneshot", "at": 37},
            },
        )
        core.load((clock_timers,))
        core.reset_state(init)

        core.step()
        self.assertEqual(core.state().clock, 37)
        self.assertEqual(get_timer(core.state(), "target"), OneShotTimer(37))

        core.step()
        self.assertEqual(core.state().clock, 100)

    def test_periodic_multi_hour_clamping_midflight_modify_and_cancel(
        self,
    ) -> None:
        """验证 5 分钟与 1440 分钟周期定时器夹紧长时推进，且中途改间隔与取消即时生效。"""
        consumer = Toy()
        seen_key = consumer.name("seen_beats")
        beat_stops: list[int] = []

        def beat_trigger(state: core.GameState) -> int | None:
            raw_seen = core.value(state, None, seen_key)
            last_seen = raw_seen if isinstance(raw_seen, int) else -1
            if state.clock > last_seen and state.clock > 0:
                if state.clock in (5, 10, 15, 75, 135, 1440):
                    return state.clock
            return None

        @consumer.event("beat", beat_trigger)
        def on_beat(clock_now: int) -> core.Effects:
            state = core.state()
            beat_stops.append(clock_now)
            prev = core.value(state, None, seen_key)
            effects: core.Effects = (
                core.StateChange(None, seen_key, prev, clock_now),
            )
            if clock_now == 15:
                effects = effects + set_periodic(
                    state, "fast", interval=60, anchor=15
                )
            elif clock_now == 135:
                effects = effects + cancel(state, "fast")
            return effects

        init = _encode_state_with_timers(
            0,
            {"a": 2000},
            {
                "fast": {"kind": "periodic", "interval": 5, "anchor": 0},
                "midnight": {"kind": "periodic", "interval": 1440, "anchor": 0},
            },
        )
        core.load((clock_timers, consumer.module))
        core.reset_state(init)

        clocks: list[int] = []
        for _ in range(30):
            before = core.state().clock
            core.step()
            after = core.state().clock
            if after != before:
                clocks.append(after)
            if after == 2000:
                break

        self.assertEqual(clocks, [5, 10, 15, 75, 135, 1440, 2000])
        self.assertEqual(beat_stops, [5, 10, 15, 75, 135, 1440])
        self.assertIsNone(get_timer(core.state(), "fast"))

    def test_concurrent_oneshot_and_periodic_stop_at_exact_min(self) -> None:
        """验证多条并发一次性与周期定时器在每次推进时精确停在严格大于 now 的最小值。"""
        init = _encode_state_with_timers(
            0,
            {"a": 60},
            {
                "one_a": {"kind": "oneshot", "at": 12},
                "one_b": {"kind": "oneshot", "at": 30},
                "one_c": {"kind": "oneshot", "at": 50},
                "p15": {"kind": "periodic", "interval": 15, "anchor": 0},
                "p20": {"kind": "periodic", "interval": 20, "anchor": 5},
            },
        )
        core.load((clock_timers,))
        core.reset_state(init)

        visited: list[int] = []
        while core.state().clock < 60:
            core.step()
            visited.append(core.state().clock)

        self.assertEqual(visited, [5, 12, 15, 25, 30, 45, 50, 60])

    def test_consumer_native_event_zero_shell_events_and_markov_resume(
        self,
    ) -> None:
        """验证 clock_timers 零壳事件、消费方 >= target 触发、马尔可夫重载续跑与滞后补结算。"""
        core.load((clock_timers,))
        self.assertEqual(core._events, [])

        consumer = Toy()
        due_key = consumer.name("due_at")
        fired_at: list[int] = []

        def deadline_trigger(state: core.GameState) -> int | None:
            due = core.value(state, None, due_key)
            if type(due) is int and state.clock >= due:
                return due
            return None

        @consumer.event("deadline", deadline_trigger)
        def on_deadline(due: int) -> core.Effects:
            state = core.state()
            fired_at.append(state.clock)
            return (core.StateChange(None, due_key, due, None),) + cancel(
                state, "expedition"
            )

        base = game(0, {"a": 80})
        init = core.with_value(base, None, due_key, 25)
        init = core.preview(init, set_oneshot(init, "expedition", 25))

        core.load((clock_timers, consumer.module))
        core.reset_state(init)

        core.step()
        boundary_snapshot = core.state()
        self.assertEqual(boundary_snapshot.clock, 25)
        self.assertEqual(fired_at, [])

        core.reset_state(boundary_snapshot)
        core.step()
        self.assertEqual(fired_at, [25])
        self.assertIsNone(core.value(core.state(), None, due_key))
        self.assertIsNone(get_timer(core.state(), "expedition"))

        core.step()
        self.assertEqual(core.state().clock, 80)

        missed = core.with_value(game(40, {"a": 80}), None, due_key, 25)
        missed = core.preview(missed, set_oneshot(missed, "expedition", 25))
        core.reset_state(missed)
        core.step()
        self.assertEqual(fired_at, [25, 40])
        self.assertIsNone(get_timer(core.state(), "expedition"))

    def test_rust_native_bridge_overflow_and_bounds(self) -> None:
        """验证原生 _erark_rust 定时器桥接函数的 PersistentMap 直读、溢出与非法输入保护。"""
        native = _native.load_native()
        if native is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        pm = native.PersistentMap(
            {
                "one": native.PersistentMap({"kind": "oneshot", "at": 30}),
                "per": native.PersistentMap(
                    {"kind": "periodic", "interval": 10, "anchor": 0}
                ),
            }
        )
        self.assertEqual(native.clock_timers_next_stop(pm, 10), 20)
        self.assertEqual(native.clock_timers_clamp(pm, 10, 50), 20)
        self.assertEqual(native.clock_timers_clamp(pm, 10, 15), 15)
        self.assertIsNone(native.clock_timers_next_stop(None, 10))
        self.assertEqual(native.clock_timers_clamp(None, 10, 50), 50)

        with self.assertRaises(OverflowError):
            native.clock_timers_next_stop(pm, (1 << 63) - 1)
        with self.assertRaises(TypeError):
            native.clock_timers_next_stop(pm, True)
        with self.assertRaises(ValueError):
            native.clock_timers_next_stop(
                {"bad": {"kind": "periodic", "interval": 0}}, 0
            )
