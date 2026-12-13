# -*- coding: UTF-8 -*-
"""
内核惰性 World 桥接回归测试
==========================
针对 commit_reset(..., lazy=True) 后步内首次惰性访问 core.world() / core.read_only_world()
的核心不变量探针，以及 DroppedChanges 检测与 apply_effects 输出钩子尾随直接写入回流。
"""

from __future__ import annotations

from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class KernelWorldRuntimeLegacyBridgeTest(KernelTestCase):
    """验证惰性 World 守卫、直接写入同步、效果丢弃检测与异常回滚探针"""

    def _force_lazy(self) -> None:
        """强制将 WorldRuntime 重置为惰性未构态"""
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

    def test_probe2_lazy_clamp_guard_and_clock_advance_stale_view(
        self,
    ) -> None:
        """探针 2：惰性态 clamp_time_elapse 禁写时钟，且时钟推进后旧视图在 time_elapse 失效"""
        toy = Toy()
        clamp_views: list[core.ReadOnlyWorldView] = []
        ro_blocked: list[str] = []
        elapse_seen: list[tuple[bool, int, int, int, core.ActionStatus]] = []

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

    def test_probe3_lazy_notice_and_empty_direct_write_before_still_true(
        self,
    ) -> None:
        """探针 3：惰性态 Notice 内或空效果事件内直接写 core.world() 在 EventStillTrue 前回流"""
        toy = Toy()
        notice_flag = toy.name("notice_flag")
        empty_flag = toy.name("empty_flag")

        clear_port = core.hook_only(toy.name("LazyClearNotice"))(
            toy.own(lambda _k: None)
        )

        @toy.input_hook(clear_port)
        def _clear_in_notice(key: str) -> tuple[str]:
            core.world().set_table(None, key, False)
            return (key,)

        core.event(
            toy.name("LazyNoticeEv"),
            lambda v: "hit" if v.get_table(None, notice_flag) else None,
        )(toy.own(lambda _d: (core.Notice(clear_port, (notice_flag,)),)))

        @core.event(
            toy.name("LazyEmptyEv"),
            lambda v: "hit" if v.get_table(None, empty_flag) else None,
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

    def test_probe4_lazy_direct_write_plus_returned_effects_persist(
        self,
    ) -> None:
        """探针 4：惰性态直接写 core.world() 并返回 StateChange 时两者均持久化且对 Notice 可见"""
        toy = Toy()
        direct_k, effect_k = toy.name("direct_k"), toy.name("effect_k")
        end_direct_k, end_effect_k = (
            toy.name("end_direct_k"),
            toy.name("end_effect_k"),
        )
        notice_seen: list[tuple[object, object]] = []
        check_port = core.hook_only(toy.name("CheckWorldNotice"))(
            toy.own(lambda _who: None)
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

    def test_probe5_lazy_exception_rollback_visible_in_step_failed(
        self,
    ) -> None:
        """探针 6b：惰性态步内异常回滚必须在 StepFailed 运行前完成且使既有视图抛 StaleViewError"""
        toy = Toy()
        val_k = toy.name("val_k")
        trig_k = toy.name("trig_k")
        captured_views: list[core.ReadOnlyWorldView] = []
        seen_in_failed: list[tuple[object, bool, bool]] = []
        mode = ["raise"]

        @core.event(
            toy.name("BoomEv"),
            lambda v: "go" if v.get_table(None, trig_k) else None,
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

    def test_start_action_tracks_dropped_changes_and_syncs_world_commit(
        self,
    ) -> None:
        """#1583：_world 活跃时 kernel.StartAction 保留效果丢弃检测与行动/提交监听同步"""
        toy = Toy()
        swallow = [True]
        world_commits: list[int] = []
        loc_key = toy.name("location")
        move_now = toy.action("MoveNow")(
            lambda act: (
                core.StateChange(act.who, loc_key, "room_a", "room_b"),
            )
        )
        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(move_now, who, 3))
        )
        toy.output_hook(core.start_action)(
            lambda effs: () if swallow[0] else effs
        )
        core.on_world_commit(tables=(loc_key,))(
            toy.own(lambda _w, feed, _r, _c: world_commits.append(len(feed)))
        )

        s0 = game(0, {"a": 0}, {"a": {loc_key: "room_a"}})
        core.load((toy.module,))
        core.reset_state(s0)
        _ = core.world()
        self.assertTrue(core._world_rt.has_world())
        with self.assertRaises(core.DroppedChanges):
            core.step()
        self.assertEqual(core.state(), s0)

        swallow[0] = False
        core.step()
        self.assertEqual(
            (
                core.value(core.state(), "a", loc_key),
                core.world().action("a").action_id,
                bool(world_commits),
            ),
            ("room_b", move_now.name, True),
        )

    def test_trailing_direct_writes_from_apply_effects_output_hook(
        self,
    ) -> None:
        """I07：apply_effects 输出钩子尾随直接写入在步内回流（in_settlement/sub/异常回滚）"""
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

        @core.on_world_commit(tables=(k,))
        @toy.own
        def _maintain(
            _w: core.World,
            _feed: tuple[tuple[int, int, int], ...],
            _roster: frozenset[str],
            _cause: core.CommitCause,
        ) -> None:
            seen_settle.append(core.in_settlement())
            if mode[0] == "fail":
                raise RuntimeError("trail_maintainer_boom")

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
