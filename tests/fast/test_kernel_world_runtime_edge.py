# -*- coding: UTF-8 -*-
"""
内核实时 World 运行时边界与默认路径回归测试
==========================================
验证默认 Rust 引擎路径上的 WorldRuntime 行为、@on_commit 维护器联动、
同代际名册/speculate/超 64 代际淘汰、惰性触发器只读锁、clock 一致性、
Notice 直接写入回流以及 ERARK_DISABLE_RUST 开关。
"""

import os
from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class KernelWorldRuntimeEdgeTest(KernelTestCase):
    """覆盖默认引擎路径、提交维护器、脏名册边界、惰性只读锁、时钟、Notice 与原生开关"""

    def test_default_engine_world_commit_and_world_trigger(self) -> None:
        """验证默认运行路径（不屏蔽 _engine）下 on_world_commit 与 world_trigger 完整生效"""
        toy = Toy()
        hp_k, noise_k = toy.name("hp"), toy.name("noise")
        commit_hits: list[tuple[frozenset[str], core.CommitCause]] = []
        roster_hits: list[frozenset[str]] = []
        evals: list[str] = []
        fired: list[str] = []

        @core.on_world_commit(tables=(hp_k,))
        @toy.own
        def _on_hp(
            _w: core.World,
            _feed: tuple[tuple[int, int, int], ...],
            roster: frozenset[str],
            cause: core.CommitCause,
        ) -> None:
            commit_hits.append((roster, cause))

        @core.on_world_commit(roster=True)
        @toy.own
        def _on_roster(
            _w: core.World,
            _feed: tuple[tuple[int, int, int], ...],
            roster: frozenset[str],
            _cause: core.CommitCause,
        ) -> None:
            roster_hits.append(roster)

        def _wt(view: core.ReadOnlyWorldView, who: str) -> str | None:
            evals.append(who)
            val = view.get_table(who, hp_k)
            return who if isinstance(val, int) and val < 5 else None

        @core.event(
            toy.name("DefLowHp"),
            lambda _g, _w: None,
            scope="per-protagonist",
            world_trigger=_wt,
            read_tables=(hp_k,),
        )
        @toy.own
        def _heal(who: str) -> core.Effects:
            fired.append(who)
            cur = core.value(core.state(), who, hp_k)
            return (core.StateChange(who, hp_k, cur, 10),)

        step_no = [0]

        @toy.action("Tick")
        def tick(act: core.Action) -> core.Effects:
            step_no[0] += 1
            if step_no[0] == 1:
                return (core.StateChange(act.who, noise_k, None, 1),)
            return (core.AddCharacter("b"),)

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(tick, who, 0))
        )
        self.start(game(0, {"a": 0}, {"a": {hp_k: 2}}), toy)
        core.step()
        self.assertEqual(fired, ["a"])
        self.assertEqual(commit_hits, [(frozenset(), "event")])
        evals.clear()
        core.step()
        self.assertEqual(evals, [])
        core.step()
        self.assertEqual(roster_hits, [frozenset({"b"})])

    def test_default_engine_guardrails_and_direct_write_rollback(self) -> None:
        """验证默认运行路径下 pick/clamp 只读锁、视图失效与直接写入提交/回滚"""
        toy = Toy()
        ro_hits: list[str] = []
        views: list[core.ReadOnlyWorldView] = []
        should_fail = [True]

        @toy.action("DirectAct")
        def direct_act(act: core.Action) -> core.Effects:
            w = core.world()
            views.append(core.read_only_world())
            w.set_table(act.who, "dk", 88)
            if not w.has_character("temp_c"):
                w.add_character("temp_c")
            if should_fail[0]:
                raise RuntimeError("boom_default")
            return ()

        @toy.input_hook(core.pick_next_action)
        def _pick(who: str) -> core.Intercept[core.Action]:
            views.append(core.read_only_world())
            try:
                core.world().set_table(who, "bad", 1)
            except core.ReadOnlyViolationError:
                ro_hits.append("pick")
            return core.Intercept(core.new_action(direct_act, who, 2))

        @toy.input_hook(core.clamp_time_elapse)
        def _clamp(start: int, end: int) -> tuple[int, int]:
            views.append(core.read_only_world())
            try:
                core.world().set_clock(start + 1)
            except core.ReadOnlyViolationError:
                ro_hits.append("clamp")
            return (start, end)

        self.start(game(0, {"a": 0}, {"a": {"dk": 1}}), toy)
        _ = core.read_only_world()
        before = core.state()
        with self.assertRaisesRegex(RuntimeError, "boom_default"):
            core.step()
        self.assertIn("pick", ro_hits)
        self.assertEqual(core.state(), before)
        self.assertEqual(core.world().to_game_state(), before)
        self.assertFalse(core.world().has_character("temp_c"))
        for v in views:
            with self.assertRaises(core.StaleViewError):
                _ = v.clock
        views.clear()

        should_fail[0] = False
        core.step()
        self.assertEqual(core.state().characters["a"].data["dk"], 88)
        self.assertTrue(core.world().has_character("temp_c"))
        for v in views:
            with self.assertRaises(core.StaleViewError):
                _ = v.clock
        views.clear()

        core.step()
        self.assertEqual(core.state().characters["temp_c"].data["dk"], 88)
        core.step()
        self.assertIn("clamp", ro_hits)
        for v in views:
            with self.assertRaises(core.StaleViewError):
                _ = v.clock

        core.world().set_table("a", "idle_direct", 7)
        self.assertEqual(
            core.read_state().characters["a"].data["idle_direct"], 7
        )

        lazy_toy = Toy()
        lazy_views: list[core.ReadOnlyWorldView] = []
        lazy_fail = [True]

        @lazy_toy.action("LazyMut")
        def lazy_mut(act: core.Action) -> core.Effects:
            w = core.world()
            lazy_views.append(core.read_only_world())
            w.set_table(act.who, "lk", 9)
            if lazy_fail[0]:
                raise RuntimeError("lazy_boom")
            return ()

        lazy_toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(lazy_mut, who, 1))
        )
        self.start(game(0, {"a": 0}, {"a": {"lk": 1}}), lazy_toy)
        s0 = core.state()
        with self.assertRaisesRegex(RuntimeError, "lazy_boom"):
            core.step()
        self.assertEqual(core.state(), s0)
        self.assertEqual(core.world().get_table("a", "lk"), 1)
        with self.assertRaises(core.StaleViewError):
            _ = lazy_views[0].clock
        lazy_fail[0] = False
        core._world_rt.commit_reset(core.state(), None, lazy=True)
        lazy_views.clear()
        core.step()
        self.assertEqual(core.state().characters["a"].data["lk"], 9)
        with self.assertRaises(core.StaleViewError):
            _ = lazy_views[0].clock

    def test_direct_world_writes_run_on_commit_maintainers_and_index(
        self,
    ) -> None:
        """验证直接 core.world() 写入与 on_world_commit 写入触发 @on_commit 并更新 index"""
        toy = Toy()
        val_k, mirror_k, wc_k = (
            toy.name("val"),
            toy.name("mirror"),
            toy.name("wc_trigger"),
        )
        deltas: list[core.CommitDelta] = []

        @core.on_commit(char_keys=(val_k, wc_k), roster=True)
        @toy.own
        def _maintain(
            _before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            deltas.append(delta)
            cur = core.with_index(after, "roster_count", len(after.characters))
            if val_k in delta.char_keys:
                for who in delta.char_keys[val_k]:
                    raw = core.value(cur, who, val_k)
                    if isinstance(raw, int):
                        cur = core.with_index(cur, f"idx_{who}", raw * 10)
                        cur = core.with_value(cur, who, mirror_k, raw + 1)
            if wc_k in delta.char_keys:
                cur = core.with_index(cur, "wc_seen", True)
            return cur

        @core.on_world_commit(tables=(val_k,))
        @toy.own
        def _on_wc(
            w: core.World,
            _feed: tuple[tuple[int, int, int], ...],
            _roster: frozenset[str],
            _cause: core.CommitCause,
        ) -> None:
            w.set_table("a", wc_k, 1)

        self.start(game(0, {"a": 5}), toy)
        core.world().set_table("a", val_k, 4)
        st = core.state()
        self.assertEqual(core.index_value(st, "idx_a"), 40)
        self.assertEqual(core.index_value(st, "wc_seen"), True)
        self.assertEqual(st.characters["a"].data[mirror_k], 5)
        self.assertEqual(core.world().get_table("a", mirror_k), 5)

        core.world().add_character("b")
        st2 = core.state()
        self.assertEqual(core.index_value(st2, "roster_count"), 2)
        self.assertIn("b", deltas[-1].roster_touched)
        self.assertEqual(core.world().to_game_state(), st2)

    def test_roster_same_epoch_speculate_and_history_eviction(self) -> None:
        """验证同代际不重报 roster、speculate 回滚不泄漏名册以及超 64 代际淘汰设 needs_rebuild"""
        toy = Toy()
        roster_events: list[frozenset[str]] = []

        @core.on_world_commit(roster=True)
        @toy.own
        def _on_r(
            _w: core.World,
            _feed: tuple[tuple[int, int, int], ...],
            roster: frozenset[str],
            _cause: core.CommitCause,
        ) -> None:
            roster_events.append(roster)

        self.start(game(0, {"a": 5}), toy)
        w = core.world()
        ep0 = w.epoch
        w.add_character("b")
        _ = core.state()
        self.assertEqual(w.epoch, ep0)
        self.assertEqual(roster_events, [frozenset({"b"})])

        w.set_table("a", "unrelated", 123)
        _ = core.state()
        self.assertEqual(w.epoch, ep0)
        self.assertEqual(roster_events, [frozenset({"b"})])

        roster_events.clear()
        with w.speculate():
            w.add_character("ghost")
        self.assertFalse(any("ghost" in hr for _, _, _, hr in w._dirty_history))
        w.set_table("a", "unrelated", 456)
        _ = core.state()
        self.assertEqual(roster_events, [])

        w.add_character("real_c")
        with w.speculate():
            w.add_character("ghost2")
        _ = core.state()
        self.assertEqual(roster_events, [frozenset({"real_c"})])

        sched_rebuilds: list[bool] = []
        trig_rebuilds: list[bool] = []
        sched_cls = type(core._context.scheduler)
        trig_cls = type(core._context.triggers)
        orig_sched = sched_cls.apply_delta
        orig_trig = trig_cls.apply_delta

        def spy_sched(inst: Any, *args: Any, **kwargs: Any) -> Any:
            sched_rebuilds.append(bool(args[3]))
            return orig_sched(inst, *args, **kwargs)

        def spy_trig(inst: Any, *args: Any, **kwargs: Any) -> Any:
            trig_rebuilds.append(bool(args[4]))
            return orig_trig(inst, *args, **kwargs)

        for i in range(70):
            w.set_table("a", "evict_k", i)
            w.bump_epoch()
        self.assertGreater(w._dirty_base_epoch, core._world_rt._synced_epoch)
        with (
            mock.patch.object(sched_cls, "apply_delta", spy_sched),
            mock.patch.object(trig_cls, "apply_delta", spy_trig),
        ):
            st_evict = core.state()
        self.assertEqual(sched_rebuilds, [True])
        self.assertEqual(trig_rebuilds, [True])
        self.assertEqual(st_evict.characters["a"].data["evict_k"], 69)

    def test_lazy_world_inside_legacy_trigger_is_read_only(self) -> None:
        """验证惰性重置后在传统触发器内首次访问 core.world() 写入必抛 ReadOnlyViolationError"""
        toy = Toy()
        caught: list[str] = []

        def _legacy_trigger(_g: core.GameState) -> None:
            try:
                core.world().set_table("a", "illegal", 1)
            except core.ReadOnlyViolationError:
                caught.append("blocked")
            return None

        core.event(toy.name("LazyRoLegacy"), _legacy_trigger)(
            toy.own(lambda _d: ())
        )
        self.start(game(0, {"a": 5}), toy)
        core._world_rt.commit_reset(core.state(), None, lazy=True)
        self.assertFalse(core._world_rt.has_world())
        core.step()
        self.assertEqual(caught, ["blocked"])
        self.assertEqual(core._world_rt._read_only_depth, 0)
        self.assertEqual(core.world().read_only_depth, 0)
        core.world().set_table("a", "legal_after", 2)
        self.assertEqual(core.state().characters["a"].data["legal_after"], 2)

    def test_clock_state_and_instant_consistency_idle_and_settle(self) -> None:
        """验证 idle、结算期及触发器读追踪中 clock()、state().clock 与 instant()[0] 始终一致"""
        toy = Toy()
        inside_settle: list[tuple[int, int, int]] = []
        trig_evals = [0]

        def _clk_trigger(_g: core.GameState) -> None:
            trig_evals[0] += 1
            _ = core.clock()
            return None

        core.event(toy.name("ClkTrack"), _clk_trigger)(toy.own(lambda _d: ()))

        @toy.action("BumpClock")
        def bump_clock(_act: core.Action) -> core.Effects:
            core.world().set_clock(99)
            inside_settle.append(
                (core.clock(), core.state().clock, core.instant()[0])
            )
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(bump_clock, who, 1))
        )
        self.start(game(0, {"a": 0}), toy)
        core.world().set_clock(42)
        self.assertEqual(core.clock(), 42)
        self.assertEqual(core.state().clock, 42)
        self.assertEqual(core.instant()[0], 42)

        core.world().set_clock(50)
        self.assertEqual(core.instant()[0], 50)
        self.assertEqual((core.clock(), core.state().clock), (50, 50))

        core.step()
        self.assertEqual(inside_settle, [(50, 50, 50)])
        self.assertEqual(
            (core.clock(), core.state().clock, core.instant()[0]), (99, 99, 99)
        )
        self.assertGreaterEqual(trig_evals[0], 1)

    def test_notice_direct_world_write_flushed_before_event_still_true(
        self,
    ) -> None:
        """验证 Notice 处理器内直接写 core.world() 在 apply_effects 返回前即回流供复查"""
        toy = Toy()
        flag_a, flag_b = toy.name("flag_a"), toy.name("flag_b")

        @core.hook_only(toy.name("ClearNotice"))
        def port(_k: str) -> None:
            return None

        @toy.input_hook(port)
        def _clear_flag(key: str) -> tuple[str]:
            core.world().set_table(None, key, False)
            return (key,)

        @core.event(
            toy.name("NoticeLegacy"),
            lambda g: "hit" if g.data.get(flag_a) else None,
        )
        @toy.own
        def _on_legacy(_d: str) -> core.Effects:
            return (core.Notice(port, (flag_a,)),)

        @core.event(
            toy.name("NoticeWorld"),
            lambda _g: None,
            world_trigger=lambda v: (
                "hit" if v.get_table(None, flag_b) else None
            ),
            read_tables=(flag_b,),
        )
        @toy.own
        def _on_world(_d: str) -> core.Effects:
            return (core.Notice(port, (flag_b,)),)

        s0 = core.with_value(
            core.with_value(game(0, {"a": 5}), None, flag_a, True),
            None,
            flag_b,
            True,
        )
        self.start(s0, toy)
        core.step()
        core.step()
        self.assertFalse(core.state().data[flag_a])
        self.assertFalse(core.state().data[flag_b])
        self.assertFalse(core.world().get_table(None, flag_a))
        self.assertFalse(core.world().get_table(None, flag_b))

    def test_erark_disable_rust_disables_load_native(self) -> None:
        """验证设置 ERARK_DISABLE_RUST=1 且未强制要求 Rust 时 load_native() 返回 None"""
        old_disable = os.environ.get(_native.DISABLE_RUST_ENV)
        old_require = os.environ.get(_native.REQUIRE_RUST_ENV)
        try:
            os.environ[_native.DISABLE_RUST_ENV] = "1"
            os.environ.pop(_native.REQUIRE_RUST_ENV, None)
            self.assertIsNone(_native.load_native())
        finally:
            if old_disable is None:
                os.environ.pop(_native.DISABLE_RUST_ENV, None)
            else:
                os.environ[_native.DISABLE_RUST_ENV] = old_disable
            if old_require is None:
                os.environ.pop(_native.REQUIRE_RUST_ENV, None)
            else:
                os.environ[_native.REQUIRE_RUST_ENV] = old_require

    def test_engine_fast_path_gate_and_idle_flush(self) -> None:
        """验证 _engine 非空时仅在有持久 World 特性时走 Python 路径，且 idle 写入始终回流"""
        legacy_calls = [0]

        class _StubEngine:
            def step(self) -> None:
                legacy_calls[0] += 1

        toy = Toy()
        self.start(game(0, {"a": 5}), toy)
        core._world_rt.commit_reset(core.state(), None, lazy=True)
        stub = _StubEngine()
        with mock.patch.object(core, "_engine", stub):
            core.step()
            self.assertEqual(legacy_calls, [1])
            core.world().set_table("a", "stub_k", 11)
            self.assertEqual(core.state().characters["a"].data["stub_k"], 11)
            core.world().set_clock(7)
            self.assertEqual(core.clock(), 7)
            self.assertFalse(
                core._world_rt.needs_world_step(core._event_table, core._events)
            )
            core.step()
            self.assertEqual(legacy_calls, [2])
            self.assertFalse(core._world_rt.has_world())
