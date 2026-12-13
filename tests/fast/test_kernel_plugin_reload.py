"""
内核插件重载事件过滤与生命周期测试
==================================
验证 EventTable 与 PluginLifecycle 的事件按模块过滤、重载清理、重排与重复模块去重、
动态补登事件失效边界、on_load/on_unload 顺序与幂等性、阶段与重入护栏、异常回滚语义，
以及空闲会话边界的卸载与再挂载全流程。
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
            names[:] = [b.name]
            with self.assertRaisesRegex(RuntimeError, "not active"):
                core._fire_event()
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
        mod_a.on_unload(_record(log, "unload_a"))
        mod_b.on_load(_record(log, "load_b"))
        mod_b.on_unload(_record(log, "unload_b"))
        ev_a = mod_a.event("EvA", lambda _g: None)(lambda _v: ())
        ev_b = mod_b.event("EvB", lambda _g: None)(lambda _v: ())

        core.load((mod_a.module, mod_b.module, mod_a.module))
        self.assertEqual(core._events, [ev_a.name, ev_b.name])
        self.assertEqual(log, ["load_a", "load_b"])

        log.clear()
        core.load((mod_b.module, mod_a.module))
        self.assertEqual(core._events, [ev_b.name, ev_a.name])
        self.assertEqual(log, [])

        core.unload()
        self.assertEqual(log, ["unload_a", "unload_b"])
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

    def test_lifecycle_order_idempotency_export_body_and_state_preserved(
        self,
    ) -> None:
        """载入由内到外、卸载由外到内且同模块逆序；重复加载卸载幂等；卸载停用本体并保留状态"""
        inner, outer = Toy(), Toy()
        log: list[str] = []

        point = core.export(inner.name("Point"))(inner.own(lambda x: x + 1))
        outer.output_hook(point)(lambda x: x * 10)
        inner.on_load(_record(log, "in_l1"))
        inner.on_load(_record(log, "in_l2"))
        inner.on_unload(_record(log, "in_u1"))
        inner.on_unload(_record(log, "in_u2"))
        outer.on_load(_record(log, "out_l"))
        outer.on_unload(_record(log, "out_u"))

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

        core.unload()
        self.assertEqual(core.loaded_plugins(), ())
        self.assertEqual(log, ["out_u", "in_u2", "in_u1"])
        with self.assertRaisesRegex(RuntimeError, "not active"):
            point(2)
        self.assertEqual(core.world().snapshot_with_index(), init)

        core.load((inner.module,))
        self.assertEqual(point(2), 3)
        core.unload()

        log.clear()
        core.unload()
        self.assertEqual(log, [])

    def test_phase_and_reentrancy_guards(self) -> None:
        """选行动与结算阶段禁止 load/unload；生命周期回调内禁止重入 load/unload/step/reset_state"""
        toy = Toy()
        mode = ["pick_load"]

        @toy.action("Probe")
        def probe(_act: core.Action) -> core.Effects:
            if mode[0] == "settle_load":
                core.load(())
            elif mode[0] == "settle_unload":
                core.unload()
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            if mode[0] == "pick_load":
                core.load(())
            elif mode[0] == "pick_unload":
                core.unload()
            return core.Intercept(core.new_action(probe, who, 1))

        self.start(game(0, {"a": 0}), toy)
        for case, pattern in (
            ("pick_load", r"load\(\) inside a step"),
            ("pick_unload", r"unload\(\) inside a step"),
            ("settle_load", r"load\(\) inside a step"),
            ("settle_unload", r"unload\(\) inside a step"),
        ):
            core.reset_state(game(0, {"a": 0}))
            mode[0] = case
            with self.assertRaisesRegex(RuntimeError, pattern):
                core.step()

        core.unload()
        reenter = Toy()
        calls: dict[str, Callable[[], None]] = {
            "load": lambda: core.load(()),
            "unload": core.unload,
            "step": core.step,
            "reset": lambda: core.reset_state(game(0, {"a": 1})),
        }
        action = [""]

        @reenter.on_load
        def on_l() -> None:
            if action[0].startswith("l:"):
                calls[action[0][2:]]()

        @reenter.on_unload
        def on_u() -> None:
            if action[0].startswith("u:"):
                calls[action[0][2:]]()

        checks = (
            ("load", r"load\(\) inside a lifecycle callback"),
            ("unload", r"unload\(\) inside a lifecycle callback"),
            ("step", r"step\(\) inside a lifecycle callback"),
            ("reset", r"reset_state\(\) inside a lifecycle callback"),
        )
        for kind, pattern in checks:
            action[0] = f"l:{kind}"
            with self.assertRaisesRegex(RuntimeError, pattern):
                core.load((reenter.module,))
            self.assertEqual(core.loaded_plugins(), ())

        for kind, pattern in checks:
            action[0] = ""
            core.load((reenter.module,))
            action[0] = f"u:{kind}"
            with self.assertRaisesRegex(RuntimeError, pattern):
                core.unload()
            self.assertEqual(core.loaded_plugins(), ())

    def test_unload_and_load_failure_semantics(self) -> None:
        """卸载出错仍跑完其余卸载、保持已停用且不挂载新插件；载入出错回滚已挂入场模块并恢复保留集合"""
        kept, dep1, dep2, arr1, arr2 = Toy(), Toy(), Toy(), Toy(), Toy()
        log: list[str] = []
        kept_ev = kept.event("Kept", lambda _g: None)(lambda _v: ())
        dep1.event("Dep1", lambda _g: None)(lambda _v: ())
        arr1.event("Arr1", lambda _g: None)(lambda _v: ())

        dep1.on_unload(_record(log, "dep1_u", ValueError("dep1 boom")))
        dep2.on_unload(_record(log, "dep2_u", KeyError("dep2 boom")))
        arr1.on_load(_record(log, "arr1_l"))
        arr1.on_unload(_record(log, "arr1_u", RuntimeError("rollback noise")))
        arr2.on_load(_record(log, "arr2_l", ValueError("arr2 load boom")))

        core.load((kept.module, dep1.module))
        log.clear()
        with self.assertRaisesRegex(ValueError, "dep1 boom"):
            core.load((kept.module, arr1.module))
        self.assertEqual(log, ["dep1_u"])
        self.assertEqual(core.loaded_plugins(), (kept.module.__name__,))
        self.assertEqual(core._events, [kept_ev.name])

        core.load((kept.module, dep1.module, dep2.module))
        log.clear()
        with self.assertRaises(ExceptionGroup) as ctx:
            core.load((kept.module, arr1.module))
        self.assertEqual(log, ["dep2_u", "dep1_u"])
        self.assertEqual(
            [type(e) for e in ctx.exception.exceptions], [KeyError, ValueError]
        )
        self.assertEqual(core.loaded_plugins(), (kept.module.__name__,))
        self.assertEqual(core._events, [kept_ev.name])

        log.clear()
        with self.assertRaisesRegex(ValueError, "arr2 load boom"):
            core.load((kept.module, arr1.module, arr2.module))
        self.assertEqual(log, ["arr1_l", "arr2_l", "arr1_u"])
        self.assertEqual(core.loaded_plugins(), (kept.module.__name__,))
        self.assertEqual(core._events, [kept_ev.name])

    def test_idle_session_boundary_unwind_unload_and_remount(self) -> None:
        """对局以 BaseException 退回空闲态后卸载可选插件，新局零残留，再次挂载后完整生效"""
        base, optional = Toy(), Toy()
        unloaded_runs = [0]
        opt_events = [0]
        trigger_exit = [False]

        @optional.on_unload
        def clean() -> None:
            unloaded_runs[0] += 1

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

        core.unload()
        self.assertEqual(unloaded_runs[0], 1)
        self.assertEqual(core.loaded_plugins(), ())

        trigger_exit[0] = False
        core.load((base.module,))
        core.reset_state(session_state)
        core.step()
        self.assertEqual(opt_events[0], 1)
        self.assertEqual(core._events, [])

        core.load((base.module, optional.module))
        core.reset_state(session_state)
        core.step()
        self.assertEqual(opt_events[0], 2)
