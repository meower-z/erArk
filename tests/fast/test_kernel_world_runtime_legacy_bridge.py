# -*- coding: UTF-8 -*-
"""
内核 Rust 快速路径惰性 World 桥接回归测试
========================================
针对 reset_state(..., lazy=True) 后进入 Rust KernelEngine.step() 且在步内首次
惰性访问 core.world() / core.read_only_world() 的 5 项核心不变量（Gate 3 探针），
同时覆盖纯 Python（_engine=None）与实时 Rust 引擎双路径及统计计数器零扰动验证。
"""

from __future__ import annotations

from collections.abc import Callable
from unittest import mock

from Script.Kernel import core
from plugins import character_location
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class KernelWorldRuntimeLegacyBridgeTest(KernelTestCase):
    """验证 Rust 快速路径中 WorldRuntime 守卫、同步与异常回滚的 5 项探针"""

    def _run_both_modes(self, case_fn: Callable[[], None]) -> None:
        """先在当前默认引擎路径（含实时 Rust _engine）运行，再在纯 Python 路径复跑"""
        case_fn()
        with mock.patch.object(core, "_engine", None):
            case_fn()

    def _force_lazy(self) -> None:
        """强制将 WorldRuntime 重置为惰性未构态，确保下一步走 try_legacy_step"""
        core._world_rt.commit_reset(core.state(), None, lazy=True)
        self.assertFalse(core._world_rt.has_world())

    def _start_lazy(self, state: core.GameState, toy: Toy) -> None:
        self.start(state, toy)
        self._force_lazy()

    def _is_stale(self, view: core.ReadOnlyWorldView) -> bool:
        try:
            _ = view.clock
            return False
        except core.StaleViewError:
            return True

    def test_probe1_lazy_pick_next_action_read_only_violation(self) -> None:
        """探针 1：惰性态进入 pick_next_action 首次写 core.world() 必抛 ReadOnlyViolationError"""

        def _scenario() -> None:
            toy = Toy()
            caught: list[str] = []
            propagate = [False]

            pick_ok = toy.action("PickOk")(lambda _act: ())

            @toy.input_hook(core.pick_next_action)
            def _pick(who: str) -> core.Intercept[core.Action]:
                if propagate[0]:
                    core.world().set_table(who, "illegal_pick", 1)
                else:
                    try:
                        core.world().set_table(who, "illegal_pick", 1)
                    except core.ReadOnlyViolationError:
                        caught.append("blocked")
                return core.Intercept(core.new_action(pick_ok, who, 2))

            self._start_lazy(game(0, {"a": 0}), toy)
            core.step()
            self.assertEqual(caught, ["blocked"])
            self.assertNotIn("illegal_pick", core.state().characters["a"].data)
            self.assertEqual(
                (core._world_rt._read_only_depth, core.world().read_only_depth),
                (0, 0),
            )

            propagate[0] = True
            self._start_lazy(game(0, {"a": 0}), toy)
            before = core.state()
            with self.assertRaises(core.ReadOnlyViolationError):
                core.step()
            self.assertEqual(core.state(), before)
            self.assertEqual(
                (core._world_rt._read_only_depth, core.world().read_only_depth),
                (0, 0),
            )

        self._run_both_modes(_scenario)

    def test_probe2_lazy_clamp_guard_and_clock_advance_stale_view(
        self,
    ) -> None:
        """探针 2：惰性态 clamp_time_elapse 禁写时钟，且时钟推进后旧视图在 time_elapse 失效"""

        def _scenario() -> None:
            toy = Toy()
            clamp_views: list[core.ReadOnlyWorldView] = []
            ro_blocked: list[str] = []
            elapse_seen: list[tuple[bool, int, int, int, core.ActionStatus]] = (
                []
            )

            @toy.input_hook(core.clamp_time_elapse)
            def _clamp(start: int, end: int) -> tuple[int, int]:
                clamp_views.append(core.read_only_world())
                try:
                    core.world().set_clock(start + 1)
                except core.ReadOnlyViolationError:
                    ro_blocked.append("clamp_clock")
                return (start, end)

            @toy.input_hook(core.time_elapse)
            def _elapse(start: int, end: int) -> tuple[int, int]:
                self.assertEqual(len(clamp_views), 1)
                elapse_seen.append(
                    (
                        self._is_stale(clamp_views[0]),
                        core.world().clock,
                        core.clock(),
                        core.state().clock,
                        core.world().action("a").status,
                    )
                )
                return (start, end)

            self._start_lazy(game(0, {"a": 5}), toy)
            core.step()
            self.assertEqual(ro_blocked, ["clamp_clock"])
            self.assertEqual(
                elapse_seen, [(True, 5, 5, 5, core.ActionStatus.FINISHED)]
            )
            self.assertEqual((core.state().clock, core.world().clock), (5, 5))
            self.assertEqual(core._world_rt._read_only_depth, 0)

        self._run_both_modes(_scenario)

    def test_probe3_lazy_notice_and_empty_direct_write_before_still_true(
        self,
    ) -> None:
        """探针 3：惰性态 Notice 内或空效果事件内直接写 core.world() 在 EventStillTrue 前回流"""

        def _scenario() -> None:
            toy = Toy()
            notice_flag = toy.name("notice_flag")
            empty_flag = toy.name("empty_flag")

            clear_port = core.hook_only(toy.name("LazyClearNotice"))(
                lambda _k: None
            )

            @toy.input_hook(clear_port)
            def _clear_in_notice(key: str) -> tuple[str]:
                core.world().set_table(None, key, False)
                return (key,)

            core.event(
                toy.name("LazyNoticeEv"),
                lambda g: "hit" if g.data.get(notice_flag) else None,
            )(toy.own(lambda _d: (core.Notice(clear_port, (notice_flag,)),)))

            @core.event(
                toy.name("LazyEmptyEv"),
                lambda g: "hit" if g.data.get(empty_flag) else None,
            )
            @toy.own
            def _on_empty_ev(_d: str) -> core.Effects:
                core.world().set_table(None, empty_flag, False)
                return ()

            for key in (notice_flag, empty_flag):
                self._start_lazy(
                    core.with_value(game(0, {"a": 5}), None, key, True), toy
                )
                core.step()
                self.assertFalse(core.state().data[key])
                self.assertFalse(core.world().get_table(None, key))

        self._run_both_modes(_scenario)

    def test_probe4_lazy_direct_write_plus_returned_effects_persist(
        self,
    ) -> None:
        """探针 4：惰性态直接写 core.world() 并返回 StateChange 时两者均持久化且对 Notice 可见"""

        def _scenario() -> None:
            toy = Toy()
            direct_k, effect_k = toy.name("direct_k"), toy.name("effect_k")
            end_direct_k, end_effect_k = (
                toy.name("end_direct_k"),
                toy.name("end_effect_k"),
            )
            notice_seen: list[tuple[object, object]] = []
            check_port = core.hook_only(toy.name("CheckWorldNotice"))(
                lambda _who: None
            )

            @toy.input_hook(check_port)
            def _on_check(who: str) -> tuple[str]:
                notice_seen.append(
                    (
                        core.world().get_table(who, direct_k),
                        core.world().get_table(who, effect_k),
                    )
                )
                return (who,)

            @toy.action("MixAct")
            def mix_act(act: core.Action) -> core.Effects:
                core.world().set_table(act.who, direct_k, 111)
                return (
                    core.StateChange(act.who, effect_k, None, 222),
                    core.Notice(check_port, (act.who,)),
                )

            @core.action_end(mix_act)
            @toy.own
            def mix_act_end(act: core.Action) -> core.Effects:
                core.world().set_table(act.who, end_direct_k, 333)
                return (core.StateChange(act.who, end_effect_k, None, 444),)

            toy.input_hook(core.pick_next_action)(
                lambda who: core.Intercept(core.new_action(mix_act, who, 0))
            )
            self._start_lazy(game(0, {"a": 0}), toy)
            core.step()
            self.assertEqual(notice_seen, [(111, 222)])
            ad, w = core.state().characters["a"].data, core.world()
            self.assertEqual((ad[direct_k], ad[effect_k]), (111, 222))
            self.assertEqual(
                (w.get_table("a", direct_k), w.get_table("a", effect_k)),
                (111, 222),
            )

            self._force_lazy()
            core.step()
            ad2, w2 = core.state().characters["a"].data, core.world()
            self.assertEqual((ad2[end_direct_k], ad2[end_effect_k]), (333, 444))
            self.assertEqual(
                (
                    w2.get_table("a", end_direct_k),
                    w2.get_table("a", end_effect_k),
                ),
                (333, 444),
            )
            self.assertTrue(w2.action("a").end_settled)

        self._run_both_modes(_scenario)

    def test_probe5_lazy_exception_rollback_visible_in_step_failed(
        self,
    ) -> None:
        """探针 6b：惰性态步内异常回滚必须在 StepFailed 运行前完成且使既有视图抛 StaleViewError"""

        def _scenario() -> None:
            toy = Toy()
            val_k = toy.name("val_k")
            trig_k = toy.name("trig_k")
            captured_views: list[core.ReadOnlyWorldView] = []
            seen_in_failed: list[tuple[object, bool, bool]] = []
            mode = ["raise"]

            @core.event(
                toy.name("BoomEv"),
                lambda g: "go" if g.data.get(trig_k) else None,
            )
            @toy.own
            def _on_boom(_d: str) -> core.Effects:
                captured_views.append(core.read_only_world())
                core.world().set_table("a", val_k, 999)
                if mode[0] == "raise":
                    raise RuntimeError("probe6b_boom")
                return ()

            @toy.input_hook(core.step_failed)
            def _on_step_failed() -> tuple[()]:
                self.assertEqual(len(captured_views), 1)
                w = core.world()
                seen_in_failed.append(
                    (
                        w.get_table("a", val_k),
                        self._is_stale(captured_views[0]),
                        w.to_game_state() == core.state(),
                    )
                )
                return ()

            s0 = core.with_value(
                game(0, {"a": 5}, {"a": {val_k: 1}}), None, trig_k, True
            )
            for run_mode, exc_cls in (
                ("raise", RuntimeError),
                ("still_true", core.EventStillTrue),
            ):
                captured_views.clear()
                seen_in_failed.clear()
                mode[0] = run_mode
                self._start_lazy(s0, toy)
                with self.assertRaises(exc_cls):
                    core.step()
                self.assertEqual(seen_in_failed, [(1, True, True)])
                self.assertEqual(core.state().characters["a"].data[val_k], 1)
                self.assertEqual(core.world().get_table("a", val_k), 1)

        self._run_both_modes(_scenario)

    def test_legacy_fast_path_stays_lazy_and_preserves_zero_host_hits(
        self,
    ) -> None:
        """验证未触达 core.world() 时快速路径保持惰性且不扰动 engine.stats() 的 host 计数"""
        self._start_lazy(game(0, {"a": 5}), Toy())
        eng = core._engine
        before_stats = dict(eng.stats()) if eng is not None else None
        core.step()
        self.assertEqual(core.state().clock, 5)
        if eng is not None and before_stats is not None:
            self.assertFalse(core._world_rt.has_world())
            after = eng.stats()
            self.assertEqual(after["steps"] - before_stats["steps"], 1)
            for k in (
                "host_input_hits",
                "host_output_hits",
                "host_maintainer_hits",
            ):
                self.assertEqual(after[k] - before_stats[k], 0)
        else:
            self.assertTrue(core._world_rt.has_world())

    def test_one_off_world_reads_do_not_trap_rust_fast_path(self) -> None:
        """#1582：步内一次性 read_only_world()/只读 world() 视图会过期且后续步仍走 Rust 快速路径"""
        toy = Toy()
        k = toy.name("k")
        views: list[core.ReadOnlyWorldView] = []
        read_vals: list[object] = []
        do_read = [True]

        @toy.action("Inspect")
        def inspect_act(act: core.Action) -> core.Effects:
            if do_read[0]:
                views.append(core.read_only_world())
                read_vals.append(core.world().get_table(act.who, k))
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(inspect_act, who, 2))
        )
        self._start_lazy(game(0, {"a": 0}, {"a": {k: 42}}), toy)
        eng = core._engine
        s_before = eng.stats()["steps"] if eng is not None else 0
        core.step()
        self.assertEqual((read_vals, len(views)), ([42], 1))
        with self.assertRaises(core.StaleViewError):
            _ = views[0].clock
        self.assertFalse(
            core._world_rt.needs_world_step(core._event_table, core._events)
        )
        if eng is not None:
            self.assertFalse(core._world_rt.has_world())
            self.assertEqual(eng.stats()["steps"] - s_before, 1)

        do_read[0] = False
        s_mid = eng.stats()["steps"] if eng is not None else 0
        core.step()
        if eng is not None:
            self.assertFalse(core._world_rt.has_world())
            self.assertEqual(eng.stats()["steps"] - s_mid, 1)

    def test_start_action_uses_native_resolve_and_tracks_batch_drops(
        self,
    ) -> None:
        """#1583：_world 活跃时 kernel.StartAction 仍走原生 resolve/send，保留 NativeEffectBatch 丢弃检测与行动同步"""
        toy = Toy()
        swallow = [True]
        world_commits: list[int] = []
        move_now = toy.action("MoveNow")(
            lambda act: character_location.relocate(
                core.state(), act.who, "room_b"
            )
        )
        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(move_now, who, 3))
        )
        toy.output_hook(core.start_action)(
            lambda effs: () if swallow[0] else effs
        )
        core.on_world_commit(tables=(character_location.LOCATION_KEY,))(
            toy.own(lambda _w, feed, _r, _c: world_commits.append(len(feed)))
        )

        s0 = game(
            0, {"a": 0}, {"a": {character_location.LOCATION_KEY: "room_a"}}
        )
        core.load((character_location, toy.module))
        core.reset_state(s0)
        _ = core.world()
        self.assertTrue(core._world_rt.has_world())
        with self.assertRaises(core.DroppedChanges):
            core.step()
        self.assertEqual(core.state(), s0)

        swallow[0] = False
        eng = core._engine
        before_hits = eng.stats()["native_body_hits"] if eng is not None else 0
        core.step()
        self.assertEqual(
            (
                core.value(core.state(), "a", character_location.LOCATION_KEY),
                core.world().action("a").action_id,
                bool(world_commits),
            ),
            ("room_b", move_now.name, True),
        )
        if eng is not None:
            self.assertGreater(eng.stats()["native_body_hits"], before_hits)

    def test_trailing_direct_writes_from_apply_effects_output_hook(
        self,
    ) -> None:
        """I07：apply_effects 输出钩子尾随直接写入在步内回流（in_settlement/sub/异常回滚）"""

        def _scenario() -> None:
            toy = Toy()
            k = toy.name("trail_k")
            mode = ["normal"]
            seen_settle: list[bool] = []
            failed_hits: list[bool] = []
            trail_act = toy.action("TrailAct")(lambda _act: ())
            toy.input_hook(core.pick_next_action)(
                lambda who: core.Intercept(core.new_action(trail_act, who, 2))
            )

            @toy.output_hook(core.apply_effects)
            def _after_apply(res: bool) -> bool:
                w = core.world()
                w.set_table("a", k, 77)
                if mode[0] == "clock":
                    w.set_clock(10)
                return res

            @core.on_commit(char_keys=(k,))
            @toy.own
            def _maintain(
                _b: core.GameState, after: core.GameState, _d: core.CommitDelta
            ) -> core.GameState:
                seen_settle.append(core.in_settlement())
                if mode[0] == "fail":
                    raise RuntimeError("trail_maintainer_boom")
                return after

            @toy.input_hook(core.step_failed)
            def _on_fail() -> tuple[()]:
                failed_hits.append(core.world().get_table("a", k) == 1)
                return ()

            s0 = game(0, {"a": 0}, {"a": {k: 1}})
            self._start_lazy(s0, toy)
            core.step()
            self.assertEqual(seen_settle, [True])
            self.assertEqual(
                (core.state().characters["a"].data[k], core.instant()),
                (77, (0, 1)),
            )

            mode[0] = "clock"
            self._start_lazy(s0, toy)
            core._context.sub = 3
            core.step()
            self.assertEqual(core.instant(), (10, 0))

            mode[0] = "fail"
            self._start_lazy(s0, toy)
            with self.assertRaisesRegex(RuntimeError, "trail_maintainer_boom"):
                core.step()
            self.assertEqual(
                (failed_hits, core.state(), core.world().get_table("a", k)),
                ([True], s0, 1),
            )

        self._run_both_modes(_scenario)
