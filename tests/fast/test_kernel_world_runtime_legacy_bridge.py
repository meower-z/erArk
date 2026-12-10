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

    def test_probe1_lazy_pick_next_action_read_only_violation(self) -> None:
        """探针 1：惰性态进入 pick_next_action 首次写 core.world() 必抛 ReadOnlyViolationError"""

        def _scenario() -> None:
            toy = Toy()
            caught: list[str] = []
            propagate = [False]

            @toy.action("PickOk")
            def pick_ok(_act: core.Action) -> core.Effects:
                return ()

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

            self.start(game(0, {"a": 0}), toy)
            self._force_lazy()
            core.step()
            self.assertEqual(caught, ["blocked"])
            self.assertNotIn("illegal_pick", core.state().characters["a"].data)
            self.assertEqual(core._world_rt._read_only_depth, 0)
            self.assertEqual(core.world().read_only_depth, 0)

            propagate[0] = True
            self.start(game(0, {"a": 0}), toy)
            self._force_lazy()
            before = core.state()
            with self.assertRaises(core.ReadOnlyViolationError):
                core.step()
            self.assertEqual(core.state(), before)
            self.assertEqual(core._world_rt._read_only_depth, 0)
            self.assertEqual(core.world().read_only_depth, 0)

        self._run_both_modes(_scenario)

    def test_probe2_lazy_clamp_guard_and_clock_advance_stale_view(
        self,
    ) -> None:
        """探针 2：惰性态 clamp_time_elapse 禁写时钟，且时钟推进后旧视图在 time_elapse 失效"""

        def _scenario() -> None:
            toy = Toy()
            clamp_views: list[core.ReadOnlyWorldView] = []
            ro_blocked: list[str] = []
            stale_in_elapse: list[bool] = []
            elapse_clocks: list[tuple[int, int, int]] = []
            expired_status: list[core.ActionStatus] = []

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
                try:
                    _ = clamp_views[0].clock
                    stale_in_elapse.append(False)
                except core.StaleViewError:
                    stale_in_elapse.append(True)
                elapse_clocks.append(
                    (core.world().clock, core.clock(), core.state().clock)
                )
                expired_status.append(core.world().action("a").status)
                return (start, end)

            self.start(game(0, {"a": 5}), toy)
            self._force_lazy()
            core.step()
            self.assertEqual(ro_blocked, ["clamp_clock"])
            self.assertEqual(stale_in_elapse, [True])
            self.assertEqual(elapse_clocks, [(5, 5, 5)])
            self.assertEqual(expired_status, [core.ActionStatus.FINISHED])
            self.assertEqual(core.state().clock, 5)
            self.assertEqual(core.world().clock, 5)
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

            @core.hook_only(toy.name("LazyClearNotice"))
            def clear_port(_k: str) -> None:
                return None

            @toy.input_hook(clear_port)
            def _clear_in_notice(key: str) -> tuple[str]:
                core.world().set_table(None, key, False)
                return (key,)

            @core.event(
                toy.name("LazyNoticeEv"),
                lambda g: "hit" if g.data.get(notice_flag) else None,
            )
            @toy.own
            def _on_notice_ev(_d: str) -> core.Effects:
                return (core.Notice(clear_port, (notice_flag,)),)

            @core.event(
                toy.name("LazyEmptyEv"),
                lambda g: "hit" if g.data.get(empty_flag) else None,
            )
            @toy.own
            def _on_empty_ev(_d: str) -> core.Effects:
                core.world().set_table(None, empty_flag, False)
                return ()

            s0 = core.with_value(game(0, {"a": 5}), None, notice_flag, True)
            self.start(s0, toy)
            self._force_lazy()
            core.step()
            self.assertFalse(core.state().data[notice_flag])
            self.assertFalse(core.world().get_table(None, notice_flag))

            s1 = core.with_value(game(0, {"a": 5}), None, empty_flag, True)
            self.start(s1, toy)
            self._force_lazy()
            core.step()
            self.assertFalse(core.state().data[empty_flag])
            self.assertFalse(core.world().get_table(None, empty_flag))

        self._run_both_modes(_scenario)

    def test_probe4_lazy_direct_write_plus_returned_effects_persist(
        self,
    ) -> None:
        """探针 4：惰性态直接写 core.world() 并返回 StateChange 时两者均持久化且对 Notice 可见"""

        def _scenario() -> None:
            toy = Toy()
            direct_k = toy.name("direct_k")
            effect_k = toy.name("effect_k")
            end_direct_k = toy.name("end_direct_k")
            end_effect_k = toy.name("end_effect_k")
            notice_seen: list[tuple[object, object]] = []

            @core.hook_only(toy.name("CheckWorldNotice"))
            def check_port(_who: str) -> None:
                return None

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
            self.start(game(0, {"a": 0}), toy)
            self._force_lazy()
            core.step()
            self.assertEqual(notice_seen, [(111, 222)])
            self.assertEqual(core.state().characters["a"].data[direct_k], 111)
            self.assertEqual(core.state().characters["a"].data[effect_k], 222)
            self.assertEqual(core.world().get_table("a", direct_k), 111)
            self.assertEqual(core.world().get_table("a", effect_k), 222)

            self._force_lazy()
            core.step()
            self.assertEqual(
                core.state().characters["a"].data[end_direct_k], 333
            )
            self.assertEqual(
                core.state().characters["a"].data[end_effect_k], 444
            )
            self.assertEqual(core.world().get_table("a", end_direct_k), 333)
            self.assertEqual(core.world().get_table("a", end_effect_k), 444)
            self.assertTrue(core.world().action("a").end_settled)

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
                stale = False
                try:
                    _ = captured_views[0].clock
                except core.StaleViewError:
                    stale = True
                w = core.world()
                seen_in_failed.append(
                    (
                        w.get_table("a", val_k),
                        stale,
                        w.to_game_state() == core.state(),
                    )
                )
                return ()

            s0 = core.with_value(
                game(0, {"a": 5}, {"a": {val_k: 1}}), None, trig_k, True
            )
            self.start(s0, toy)
            self._force_lazy()
            with self.assertRaisesRegex(RuntimeError, "probe6b_boom"):
                core.step()
            self.assertEqual(seen_in_failed, [(1, True, True)])
            self.assertEqual(core.state().characters["a"].data[val_k], 1)
            self.assertEqual(core.world().get_table("a", val_k), 1)

            captured_views.clear()
            seen_in_failed.clear()
            mode[0] = "still_true"
            self.start(s0, toy)
            self._force_lazy()
            with self.assertRaises(core.EventStillTrue):
                core.step()
            self.assertEqual(seen_in_failed, [(1, True, True)])
            self.assertEqual(core.state().characters["a"].data[val_k], 1)
            self.assertEqual(core.world().get_table("a", val_k), 1)

        self._run_both_modes(_scenario)

    def test_legacy_fast_path_stays_lazy_and_preserves_zero_host_hits(
        self,
    ) -> None:
        """验证未触达 core.world() 时快速路径保持惰性且不扰动 engine.stats() 的 host 计数"""
        toy = Toy()
        self.start(game(0, {"a": 5}), toy)
        self._force_lazy()
        before_stats = (
            dict(core._engine.stats()) if core._engine is not None else None
        )
        core.step()
        self.assertEqual(core.state().clock, 5)
        if core._engine is not None and before_stats is not None:
            self.assertFalse(core._world_rt.has_world())
            after_stats = core._engine.stats()
            self.assertEqual(
                after_stats["steps"] - before_stats["steps"],
                1,
            )
            self.assertEqual(
                after_stats["host_input_hits"]
                - before_stats["host_input_hits"],
                0,
            )
            self.assertEqual(
                after_stats["host_output_hits"]
                - before_stats["host_output_hits"],
                0,
            )
            self.assertEqual(
                after_stats["host_maintainer_hits"]
                - before_stats["host_maintainer_hits"],
                0,
            )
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

        @toy.input_hook(core.pick_next_action)
        def _pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(inspect_act, who, 2))

        self.start(game(0, {"a": 0}, {"a": {k: 42}}), toy)
        self._force_lazy()
        before_stats = (
            dict(core._engine.stats()) if core._engine is not None else None
        )
        core.step()
        self.assertEqual(read_vals, [42])
        self.assertEqual(len(views), 1)
        with self.assertRaises(core.StaleViewError):
            _ = views[0].clock
        self.assertFalse(
            core._world_rt.needs_world_step(core._event_table, core._events)
        )
        if core._engine is not None and before_stats is not None:
            self.assertFalse(core._world_rt.has_world())
            self.assertEqual(
                core._engine.stats()["steps"] - before_stats["steps"], 1
            )

        do_read[0] = False
        mid_stats = (
            dict(core._engine.stats()) if core._engine is not None else None
        )
        core.step()
        if core._engine is not None and mid_stats is not None:
            self.assertFalse(core._world_rt.has_world())
            self.assertEqual(
                core._engine.stats()["steps"] - mid_stats["steps"], 1
            )

    def test_start_action_uses_native_resolve_and_tracks_batch_drops(
        self,
    ) -> None:
        """#1583：_world 活跃时 kernel.StartAction 仍走原生 resolve/send，保留 NativeEffectBatch 丢弃检测与行动同步"""
        toy = Toy()
        swallow = [True]
        world_commits: list[int] = []

        @toy.action("MoveNow")
        def move_now(act: core.Action) -> core.Effects:
            return character_location.relocate(core.state(), act.who, "room_b")

        @toy.input_hook(core.pick_next_action)
        def _pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(move_now, who, 3))

        @toy.output_hook(core.start_action)
        def _on_start_out(effs: core.Effects) -> core.Effects:
            if swallow[0]:
                return ()
            return effs

        @core.on_world_commit(tables=(character_location.LOCATION_KEY,))
        @toy.own
        def _watch(
            _w: core.World,
            feed: tuple[tuple[int, int, int], ...],
            _roster: frozenset[str],
            _cause: core.CommitCause,
        ) -> None:
            world_commits.append(len(feed))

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
        before_hits = (
            core._engine.stats()["native_body_hits"]
            if core._engine is not None
            else 0
        )
        core.step()
        self.assertEqual(
            core.value(core.state(), "a", character_location.LOCATION_KEY),
            "room_b",
        )
        self.assertEqual(core.world().action("a").action_id, move_now.name)
        self.assertTrue(world_commits)
        if core._engine is not None:
            self.assertGreater(
                core._engine.stats()["native_body_hits"], before_hits
            )
