"""
内核插件重载事件过滤与生命周期测试
==================================
验证 EventTable 与 PluginLifecycle 的事件按模块过滤、重排与重复模块去重、
动态补登事件失效边界、on_load 顺序与幂等性、阶段与重入护栏，
以及空闲会话边界退回后保持启动已挂载插件的全流程。
"""

import operator
from collections.abc import Callable
from unittest import mock

from Script.Kernel import core, triggers
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class _SessionExit(BaseException):
    """模拟退出对局时穿过插件层回退到空闲态的 BaseException"""


def _record(
    log: list[str], tag: str, err: Exception | None = None
) -> core.LifecycleCallback:
    def cb() -> None:
        log.append(tag)
        if err is not None:
            raise err

    return cb


class KernelPluginReloadTest(KernelTestCase):
    """内核插件事件过滤、卸载清理与生命周期切换测试"""

    def test_unchanged_events_skip_name_scans_until_reload(self) -> None:
        toy = Toy()
        checks: list[str] = []

        def check(v: core.ReadOnlyWorldView) -> core.JSON:
            checks.append("old")
            return v.get_table(None, "missing")

        toy.input_hook(core.clamp_time_elapse)(
            lambda start, _end: core.Intercept(start + 1)
        )
        ev = toy.event("Watched", check)(lambda _: ())
        self.start(game(0, {"a": 10}), toy)
        core.step()
        self.assertEqual(checks, ["old"])
        with mock.patch.multiple(
            type(core._events),
            __iter__=mock.Mock(side_effect=AssertionError),
            __getitem__=mock.Mock(side_effect=AssertionError),
        ):
            core.step()
        self.assertEqual(core.world().clock, 2)
        self.assertEqual(checks, ["old"])

        core.event(ev.name, lambda _g: checks.append("new"))(
            toy.own(lambda _: ())
        )
        core.step()
        self.assertEqual(checks, ["old", "new"])

    def test_read_only_events_and_mutable_overrides(self) -> None:
        first, second = Toy(), Toy()
        checks: list[str] = []
        a = first.event("A", lambda _: checks.append("a"))(lambda _: ())
        c = first.event("C", lambda _: checks.append("c"))(lambda _: ())
        b = second.event("B", lambda _: checks.append("b"))(lambda _: ())
        self.start(game(0, {"a": 10}), first)
        active = core._events
        self.assertFalse(core._fire_event())
        self.assertRaises(
            TypeError, operator.setitem, active, slice(None), [b.name]
        )
        names = [c.name]
        with mock.patch.object(core, "_events", names):
            self.assertFalse(core._fire_event())
            names[:] = [a.name]
            self.assertFalse(core._fire_event())
            names.clear()
            self.assertFalse(core._fire_event())
            core.load((second.module,))
        self.assertEqual(list(active), [b.name])
        self.assertFalse(core._fire_event())
        self.assertEqual(checks, ["a", "c", "c", "a", "b"])

    def test_event_hook_and_commit_filtering_across_reload_and_remount(
        self,
    ) -> None:
        """未载入插件的事件不求值不触发；卸载后清空事件/钩子/维护钩子与订阅；再挂载可完整恢复"""
        base, optional, unloaded = Toy(), Toy(), Toy()
        evals: list[str] = []
        fired: list[str] = []

        ping = core.export(base.name("Ping"))(base.own(lambda val: val))
        optional.output_hook(ping)(lambda val: f"[{val}]")
        optional.on_world_commit(tables=("src",))(
            lambda w, _f, _r, _c: w.set_table(
                None, "derived", w.get_table(None, "src")
            )
        )

        def opt_global_check(v: core.ReadOnlyWorldView) -> str | None:
            evals.append("opt_global")
            return (
                "ok"
                if v.get_table(None, "go") and not v.get_table(None, "ack_g")
                else None
            )

        @optional.event("OptGlobal", opt_global_check)
        def opt_global(_v: str) -> core.Effects:
            fired.append("opt_global")
            return (core.StateChange(None, "ack_g", None, True),)

        def opt_protag_check(v: core.ReadOnlyWorldView, who: str) -> str | None:
            evals.append(f"opt_p:{who}")
            if v.get_table(who, "flag") and not v.get_table(
                None, f"ack_p:{who}"
            ):
                return who
            return None

        @core.event(
            optional.name("OptProtag"),
            opt_protag_check,
            scope="per-protagonist",
        )
        @optional.own
        def opt_protag(who: str) -> core.Effects:
            fired.append(f"opt_p:{who}")
            return (core.StateChange(None, f"ack_p:{who}", None, True),)

        def dead_global_check(v: core.ReadOnlyWorldView) -> str | None:
            evals.append("dead_global")
            return "dead" if v.get_table(None, "go") else None

        unloaded.event("DeadGlobal", dead_global_check)(
            lambda _v: fired.append("dead_global") or ()
        )

        def dead_protag_check(
            v: core.ReadOnlyWorldView, who: str
        ) -> str | None:
            evals.append(f"dead_p:{who}")
            return who if v.get_table(who, "flag") else None

        @core.event(
            unloaded.name("DeadProtag"),
            dead_protag_check,
            scope="per-protagonist",
        )
        @unloaded.own
        def dead_protag(_who: str) -> core.Effects:
            fired.append("dead_p")
            return ()

        clear_ack = base.action("ClearAck")(
            lambda _act: (core.StateChange(None, "ack_g", True, False),)
        )
        base.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(clear_ack, who, 1))
        )

        init = core.with_value(
            game(0, {"a": 0}, {"a": {"flag": True}}), None, "go", True
        )
        self.start(init, base, optional)
        self.assertEqual(ping("x"), "[x]")
        out = core.preview(init, (core.StateChange(None, "src", None, 1),))
        self.assertEqual(core.value(out, None, "derived"), 1)

        core.step()
        core.step()
        self.assertEqual(fired, ["opt_global", "opt_p:a"])
        self.assertNotIn("dead_global", evals)
        self.assertNotIn("dead_p:a", evals)

        evals.clear()
        fired.clear()
        core.load((base.module,))
        self.assertEqual(ping("x"), "x")
        self.assertEqual(core._events, [])
        out_off = core.preview(init, (core.StateChange(None, "src", None, 2),))
        self.assertIsNone(core.value(out_off, None, "derived"))
        core.step()
        core.step()
        self.assertEqual(evals, [])
        self.assertEqual(fired, [])

        core.load((base.module, optional.module))
        self.assertEqual(ping("x"), "[x]")
        out_on = core.preview(init, (core.StateChange(None, "src", None, 3),))
        self.assertEqual(core.value(out_on, None, "derived"), 3)
        core.reset_state(init)
        core.step()
        core.step()
        self.assertEqual(fired, ["opt_global", "opt_p:a"])

    def test_reorder_and_duplicate_modules_dedup_without_spurious_lifecycle(
        self,
    ) -> None:
        """重排仅更新事件顺序且不触发回调；重复模块不重复事件也不重复触发回调"""
        mod_a, mod_b = Toy(), Toy()
        log: list[str] = []
        mod_a.on_load(_record(log, "load_a"))
        mod_b.on_load(_record(log, "load_b"))
        ev_a = mod_a.event("EvA", lambda _g: None)(lambda _v: ())
        ev_b = mod_b.event("EvB", lambda _g: None)(lambda _v: ())

        core.load((mod_a.module, mod_b.module, mod_a.module))
        self.assertEqual(core._events, [ev_a.name, ev_b.name])
        self.assertEqual(log, ["load_a", "load_b"])

        log.clear()
        core.load((mod_b.module, mod_a.module))
        self.assertEqual(core._events, [ev_b.name, ev_a.name])
        self.assertEqual(log, [])

        core.load(())
        self.assertEqual(core._events, [])

    def test_late_event_registration_and_trigger_invalidation(self) -> None:
        """已载入模块补登事件立即生效并使触发器失效；未载入模块补登不激活也不触发失效"""
        active, inactive = Toy(), Toy()
        fired: list[str] = []
        self.start(
            core.with_value(game(0, {"a": 10}), None, "ready", True), active
        )

        def ready_check(v: core.ReadOnlyWorldView) -> str | None:
            return (
                "live"
                if v.get_table(None, "ready") and not v.get_table(None, "ack")
                else None
            )

        with mock.patch.object(
            triggers.TriggerTracker,
            "invalidate",
            autospec=True,
            side_effect=triggers.TriggerTracker.invalidate,
        ) as inv_spy:
            inactive.event(
                "LateDead",
                lambda v: "dead" if v.get_table(None, "ready") else None,
            )(lambda _v: fired.append("dead") or ())
            self.assertEqual(inv_spy.call_count, 0)
            self.assertEqual(core._events, [])

            @active.event("LateLive", ready_check)
            def late_live(_v: str) -> core.Effects:
                fired.append("live")
                return (core.StateChange(None, "ack", None, True),)

            self.assertEqual(inv_spy.call_count, 1)
            self.assertEqual(core._events, [late_live.name])

            core.event(late_live.name, lambda _g: None)(
                inactive.own(lambda _v: ())
            )
            self.assertEqual(inv_spy.call_count, 2)
            self.assertEqual(core._events, [])

            @core.event(late_live.name, ready_check)
            @active.own
            def moved_back(_v: str) -> core.Effects:
                fired.append("live")
                return (core.StateChange(None, "ack", None, True),)

            self.assertEqual(inv_spy.call_count, 3)

        core.step()
        self.assertEqual(fired, ["live"])

    def test_lifecycle_order_idempotency_and_state_preserved(
        self,
    ) -> None:
        """载入由内到外按序执行 on_load，重复加载幂等，并保留当前状态"""
        inner, outer = Toy(), Toy()
        log: list[str] = []

        point = core.export(inner.name("Point"))(inner.own(lambda x: x + 1))
        outer.output_hook(point)(lambda x: x * 10)
        inner.on_load(_record(log, "in_l1"))
        inner.on_load(_record(log, "in_l2"))
        outer.on_load(_record(log, "out_l"))

        init = core.with_value(game(5, {"a": 10}), None, "keep", 42)
        core.reset_state(init)
        core.load((inner.module, outer.module))
        self.assertEqual(
            core.loaded_plugins(),
            (inner.module.__name__, outer.module.__name__),
        )
        self.assertEqual(log, ["in_l1", "in_l2", "out_l"])
        self.assertEqual(core.world().snapshot_with_index(), init)
        self.assertEqual(point(2), 30)

        log.clear()
        core.load((inner.module, outer.module))
        self.assertEqual(log, [])

        core.load((inner.module,))
        self.assertEqual(point(2), 3)
        self.assertEqual(core.world().snapshot_with_index(), init)

    def test_phase_and_reentrancy_guards(self) -> None:
        """选行动与结算阶段禁止 load；on_load 回调内禁止重入 load/step/reset_state"""
        toy = Toy()
        mode = ["pick_load"]

        @toy.action("Probe")
        def probe(_act: core.Action) -> core.Effects:
            if mode[0] == "settle_load":
                core.load(())
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            if mode[0] == "pick_load":
                core.load(())
            return core.Intercept(core.new_action(probe, who, 1))

        self.start(game(0, {"a": 0}), toy)
        for case, pattern in (
            ("pick_load", r"load\(\) inside a step"),
            ("settle_load", r"load\(\) inside a step"),
        ):
            core.reset_state(game(0, {"a": 0}))
            mode[0] = case
            with self.assertRaisesRegex(RuntimeError, pattern):
                core.step()

        core.load(())
        reenter = Toy()
        calls: dict[str, Callable[[], None]] = {
            "load": lambda: core.load(()),
            "step": core.step,
            "reset": lambda: core.reset_state(game(0, {"a": 1})),
        }
        action = [""]

        @reenter.on_load
        def on_l() -> None:
            if action[0].startswith("l:"):
                calls[action[0][2:]]()

        checks = (
            ("load", r"load\(\) inside a lifecycle callback"),
            ("step", r"step\(\) inside a lifecycle callback"),
            ("reset", r"reset_state\(\) inside a lifecycle callback"),
        )
        for kind, pattern in checks:
            core.load(())
            action[0] = f"l:{kind}"
            with self.assertRaisesRegex(RuntimeError, pattern):
                core.load((reenter.module,))

    def test_idle_session_boundary_unwind_preserves_loaded_plugins(
        self,
    ) -> None:
        """对局以 BaseException 退回空闲态后，启动加载的插件保持挂载且下一局正常生效"""
        base, optional = Toy(), Toy()
        opt_events = [0]
        trigger_exit = [False]

        @optional.event(
            "OptPing",
            lambda v: (
                "hit"
                if v.get_table(None, "ping") and not v.get_table(None, "ack")
                else None
            ),
        )
        def on_opt(_v: str) -> core.Effects:
            opt_events[0] += 1
            return (core.StateChange(None, "ack", None, True),)

        @base.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            if trigger_exit[0]:
                raise _SessionExit("leave game")
            return core.Intercept(core.new_action(core.idle, who, 1))

        session_state = core.with_value(game(0, {"a": 0}), None, "ping", True)
        self.start(session_state, base, optional)
        core.step()
        self.assertEqual(opt_events[0], 1)

        trigger_exit[0] = True
        with self.assertRaises(_SessionExit):
            core.step()

        trigger_exit[0] = False
        core.reset_state(session_state)
        core.step()
        self.assertEqual(opt_events[0], 2)
