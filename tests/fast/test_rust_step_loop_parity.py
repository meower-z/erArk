"""
Rust 托管内核步进引擎与纯 Python 内核步进循环的逐步差分等价性测试
==============================================================
验证 Script.Kernel.core 在启用 Rust KernelEngine 与回退纯 Python 实现时，
四阶段 step 循环、CommitDelta.cause、current_action、两段式 clamp_time_elapse+time_elapse、
core.seal 封口、异常回滚与 StepFailed、EventCycle/EventStillTrue/DroppedChanges、
以及 Native/Host 混合回调的逐步结果完全一致。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from plugins.expr import ChangeRule, FormulaExpr, compile_time_elapse_hook
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _snapshot_signature(
    state: core.GameState,
) -> tuple[
    int,
    tuple[tuple[str, core.Action, dict[str, Any]], ...],
    dict[str, Any],
    dict[str, Any],
]:
    """把不可变 GameState（含 index）规范化为可严格判等的确定性结构签名。"""
    chars = tuple(
        (who, ch.action, dict(ch.data.items()))
        for who, ch in sorted(state.characters.items())
    )
    return (
        state.clock,
        chars,
        dict(state.data.items()),
        dict(state.index.items()),
    )


class RustStepLoopParityTest(KernelTestCase):
    """对比 Rust KernelEngine 与纯 Python 内核在多步场景下的逐步差分等价性。"""

    def _require_rust_engine(self) -> Any:
        """获取已激活的 Rust KernelEngine，未编译原生扩展时跳过测试。"""
        mod = _native.load_native()
        if mod is None or core._engine is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return core._engine

    def _run_dual(self, scenario: Callable[[bool], Any]) -> tuple[Any, Any]:
        """分别在 Rust 引擎与纯 Python 回退下运行同一场景并返回双侧结果。"""
        self._require_rust_engine()
        rust_out = scenario(True)
        with mock.patch.object(core, "_engine", None):
            py_out = scenario(False)
        return rust_out, py_out

    def test_multi_step_four_phases_causes_current_action_and_notices_parity(
        self,
    ) -> None:
        """多步四阶段循环、五类 CommitDelta.cause、current_action、Notice 与两段式时间流逝逐步等价。"""
        toy = Toy()
        counter_key = toy.name("counter")
        log: list[tuple[Any, ...]] = []
        causes: list[tuple[core.CommitCause, Any]] = []
        seen_actions: list[tuple[str, str | None, str | None]] = []

        @toy.own
        def on_notice(tag: str, who: str) -> None:
            cur = core.current_action()
            log.append(("notice", tag, who, core.state().clock))
            seen_actions.append(
                (
                    f"notice:{tag}",
                    None if cur is None else cur.action_id,
                    None if cur is None else cur.status.value,
                )
            )

        notice_port = core.hook_only(toy.name("Notified"))(on_notice)

        @toy.rule("counter")
        def apply_counter(
            state: core.GameState, change: core.Change
        ) -> core.GameState:
            old = core.value(state, change.who, change.key)
            base = old if isinstance(old, int) else 0
            delta = change.operand if isinstance(change.operand, int) else 0
            return core.with_value(state, change.who, change.key, base + delta)

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            cur = core.current_action()
            seen_actions.append(
                (
                    "start",
                    None if cur is None else cur.action_id,
                    None if cur is None else cur.status.value,
                )
            )
            log.append(("start", act.who, act.start, act.duration))
            return (
                core.Change(act.who, counter_key, "add", 1),
                core.Notice(notice_port, ("start", act.who)),
            )

        @core.action_end(work)
        @toy.own
        def work_end(act: core.Action) -> core.Effects:
            cur = core.current_action()
            seen_actions.append(
                (
                    "end",
                    None if cur is None else cur.action_id,
                    None if cur is None else cur.status.value,
                )
            )
            log.append(("end", act.who, act.status.value, act.end_time))
            return (
                core.Change(act.who, counter_key, "add", 10),
                core.Notice(notice_port, ("end", act.who)),
            )

        @toy.event(
            "Alarm",
            lambda g: "a" if core.value(g, "a", "alarm") is True else None,
            priority=10,
        )
        def on_alarm(who: str) -> core.Effects:
            cur = core.current_action()
            seen_actions.append(
                ("event", None if cur is None else cur.action_id, None)
            )
            log.append(("event", who, core.state().clock))
            return (
                core.StateChange(who, "alarm", True, False),
                core.Change(who, counter_key, "add", 100),
                core.AddCharacter("c", {"joined": True}),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            dur = 6 if who == "a" else 4
            return core.Intercept(core.new_action(work, who, dur))

        @toy.input_hook(core.clamp_time_elapse)
        def clamp(start: int, end: int) -> tuple[int, int]:
            log.append(("clamp", start, end))
            if start < 2 < end:
                return (start, 2)
            return (start, end)

        @toy.output_hook(core.time_elapse)
        def elapse(effects: core.Effects) -> core.Effects:
            cur = core.current_action()
            seen_actions.append(
                ("elapse", None if cur is None else cur.action_id, None)
            )
            st = core.state()
            log.append(("elapse", st.clock))
            return (
                *effects,
                core.Change("a", counter_key, "add", 1000),
            )

        @toy.on_commit(char_keys=(counter_key,), roster=True)
        def record_commit(
            before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            causes.append((delta.cause, sorted(delta.roster_touched)))
            return core.with_index(after, "last_cause", delta.cause)

        def run_scenario(use_rust: bool) -> dict[str, Any]:
            log.clear()
            causes.clear()
            seen_actions.clear()
            snapshots: list[tuple[tuple[int, int], Any]] = []

            init = game(0, {"a": 0, "b": 0}, {"a": {"alarm": True}})
            core.load((toy.module,))
            core.reset_state(init)

            previewed = core.preview(
                init, (core.Change("a", counter_key, "add", 5),)
            )
            self.assertEqual(core.value(previewed, "a", counter_key), 5)
            self.assertIsNone(core.value(core.state(), "a", counter_key))

            if use_rust and core._engine is not None:
                core._engine.reset_stats()

            for _ in range(9):
                core.step()
                self.assertIsNone(core.current_action())
                snapshots.append(
                    (core.instant(), _snapshot_signature(core.state()))
                )

            if use_rust and core._engine is not None:
                stats = core._engine.stats()
                self.assertEqual(stats["steps"], 9)
                self.assertGreater(stats["sends"], 0)
                self.assertGreater(stats["apply_rounds"], 0)

            return {
                "log": list(log),
                "causes": list(causes),
                "seen_actions": list(seen_actions),
                "snapshots": snapshots,
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        cause_tags = {c for c, _ in rust_out["causes"]}
        self.assertEqual(
            cause_tags,
            {"direct", "event", "action_start", "time_elapse", "action_end"},
        )

    def test_seal_rollback_step_failed_event_cycle_and_pick_abort_parity(
        self,
    ) -> None:
        """封口校验、异常回滚与 StepFailed、EventCycle、DroppedChanges 与 pick 中 reset_state 行为双后端一致。"""

        def run_scenario(_use_rust: bool) -> dict[str, Any]:
            owner, rogue = Toy(), Toy()
            gate_fn = owner.own(lambda s: f"body:{s}")
            gate = core.export(owner.name("Gate"))(gate_fn)
            core.seal(gate, owner.module.__name__)
            self.addCleanup(core.unseal, gate, owner.module.__name__)

            @rogue.input_hook(gate)
            def bad_hook(s: str) -> tuple[str]:
                return (s,)

            seal_blocked = False
            try:
                core.load((owner.module, rogue.module))
            except core.HookSealed:
                seal_blocked = True

            toy = Toy()
            failed_calls = [0]
            should_fail = [True]

            @toy.output_hook(core.step_failed)
            def on_fail(res: None) -> None:
                failed_calls[0] += 1
                return res

            @toy.action("Boom")
            def boom(_act: core.Action) -> core.Effects:
                if should_fail[0]:
                    raise ValueError("explode")
                return (core.StateChange("a", "ok", None, True),)

            @toy.input_hook(core.pick_next_action)
            def pick(who: str) -> core.Intercept[core.Action]:
                if core.value(core.state(), None, "swap_in_pick") is True:
                    core.reset_state(game(99, {"a": 110}))
                return core.Intercept(core.new_action(boom, who, 3))

            core.load((toy.module,))
            init = game(0, {"a": 0})
            core.reset_state(init)
            before = core.state()
            with self.assertRaisesRegex(ValueError, "explode"):
                core.step()
            rolled_back = core.state() == before

            should_fail[0] = False
            core.reset_state(core.with_value(init, None, "swap_in_pick", True))
            core.step()
            after_pick_abort_clock = core.state().clock

            drop_toy = Toy()

            @drop_toy.action("Drop")
            def drop_act(_act: core.Action) -> core.Effects:
                return (core.StateChange("a", "x", None, 1),)

            @drop_toy.output_hook(core.start_action)
            def swallow(_effs: core.Effects) -> core.Effects:
                return ()

            @drop_toy.input_hook(core.pick_next_action)
            def pick_drop(who: str) -> core.Intercept[core.Action]:
                return core.Intercept(core.new_action(drop_act, who, 1))

            core.load((drop_toy.module,))
            core.reset_state(game(0, {"a": 0}))
            dropped_caught = False
            try:
                core.step()
            except core.DroppedChanges:
                dropped_caught = True

            cyc_toy = Toy()

            @cyc_toy.event(
                "Spin",
                lambda g: core.value(g, None, "spin") or 0,
            )
            def spin(n: int) -> core.Effects:
                old = None if n == 0 else n
                return (core.StateChange(None, "spin", old, n + 1),)

            core.load((cyc_toy.module,))
            core.reset_state(game(0, {"a": 10}))
            cycle_caught = False
            with mock.patch.object(core, "CYCLE_LIMIT", 3):
                for _ in range(3):
                    core.step()
                try:
                    core.step()
                except core.EventCycle:
                    cycle_caught = True

            return {
                "seal_blocked": seal_blocked,
                "failed_calls": failed_calls[0],
                "rolled_back": rolled_back,
                "after_pick_abort_clock": after_pick_abort_clock,
                "dropped_caught": dropped_caught,
                "cycle_caught": cycle_caught,
                "spin_after_rollback": core.value(core.state(), None, "spin"),
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        self.assertEqual(
            rust_out,
            {
                "seal_blocked": True,
                "failed_calls": 1,
                "rolled_back": True,
                "after_pick_abort_clock": 99,
                "dropped_caught": True,
                "cycle_caught": True,
                "spin_after_rollback": 3,
            },
        )

    def test_supported_native_ids_advertised(self) -> None:
        """原生 KernelEngine 显式声明已接入的 Native 主体标识集合。"""
        engine = self._require_rust_engine()
        ids = engine.supported_native_ids()
        for expected in (
            "kernel.StartAction",
            "kernel.EndAction",
            "kernel.TimeElapse",
            "kernel.ClampTimeElapse",
            "kernel.Idle",
        ):
            self.assertIn(expected, ids["bodies"])

    def test_current_action_cleared_on_reset_and_direct_loop_calls_parity(
        self,
    ) -> None:
        """issue #1430：reset_state 与非结算期直接 _loop_calls 在 Rust 与 Python 下均不泄漏 current_action。"""
        toy = Toy()
        seen_in_start: list[str | None] = []
        seen_in_end: list[str | None] = []
        seen_in_reset: list[str | None] = []
        fail_reset = [False]

        @toy.action("DirectAct")
        def direct_act(_act: core.Action) -> core.Effects:
            cur = core.current_action()
            seen_in_start.append(None if cur is None else cur.action_id)
            return ()

        @core.action_end(direct_act)
        @toy.own
        def direct_act_end(_act: core.Action) -> core.Effects:
            cur = core.current_action()
            seen_in_end.append(None if cur is None else cur.action_id)
            return ()

        @toy.output_hook(core.reset)
        def spy_reset(st: core.GameState) -> core.GameState:
            cur = core.current_action()
            seen_in_reset.append(None if cur is None else cur.action_id)
            if fail_reset[0]:
                raise RuntimeError("reset_hook_failed")
            return st

        def run_scenario(_use_rust: bool) -> dict[str, Any]:
            seen_in_start.clear()
            seen_in_end.clear()
            seen_in_reset.clear()
            fail_reset[0] = False

            core.load((toy.module,))
            init = game(0, {"a": 0})
            core.reset_state(init)

            act = core.new_action(direct_act, "a", 3)
            core._loop_calls(core.start_action, act)
            after_direct_start = core.current_action()

            finished = core.Action(
                "a",
                direct_act.name,
                None,
                0,
                3,
                status=core.ActionStatus.FINISHED,
            )
            core._loop_calls(core.end_action, finished)
            after_direct_end = core.current_action()

            core._context.current_action = act
            fail_reset[0] = True
            reset_failed = False
            try:
                core.reset_state(init)
            except RuntimeError:
                reset_failed = True
            after_failed_reset = core.current_action()

            fail_reset[0] = False
            core.reset_state(init)
            after_ok_reset = core.current_action()

            return {
                "seen_in_start": list(seen_in_start),
                "seen_in_end": list(seen_in_end),
                "seen_in_reset": list(seen_in_reset),
                "after_direct_start": after_direct_start,
                "after_direct_end": after_direct_end,
                "reset_failed": reset_failed,
                "after_failed_reset_id": (
                    None
                    if after_failed_reset is None
                    else after_failed_reset.action_id
                ),
                "after_ok_reset": after_ok_reset,
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        self.assertEqual(rust_out["seen_in_start"], [direct_act.name])
        self.assertEqual(rust_out["seen_in_end"], [direct_act.name])
        self.assertIsNone(rust_out["after_direct_start"])
        self.assertIsNone(rust_out["after_direct_end"])
        self.assertTrue(rust_out["reset_failed"])
        self.assertEqual(rust_out["after_failed_reset_id"], direct_act.name)
        self.assertIsNone(rust_out["after_ok_reset"])
        self.assertEqual(rust_out["seen_in_reset"], [None, None, None])

    def test_step_failed_propagation_iterable_input_hook_and_elapse_boundary_parity(
        self,
    ) -> None:
        """StepFailed 抛错传播与 phase/boundary 恢复、非 tuple 可迭代输入钩子、及 time_elapse 边界时钟双后端一致。"""

        def run_scenario(_use_rust: bool) -> dict[str, Any]:
            toy = Toy()

            @toy.own
            def echo(x: str, y: int) -> str:
                return f"{x}:{y}"

            point = core.export(toy.name("Echo"))(echo)

            @toy.input_hook(point)
            def list_hook(x: str, y: int) -> Any:
                return [f"{x}!", y + 1]

            seen_elapse_clock: list[int] = []
            seen_fail_clock: list[int] = []

            @toy.output_hook(core.time_elapse)
            def bad_elapse(_effs: core.Effects) -> core.Effects:
                seen_elapse_clock.append(core.state().clock)
                raise ValueError("elapse_error")

            @toy.output_hook(core.step_failed)
            def bad_step_failed(_res: None) -> None:
                seen_fail_clock.append(core.state().clock)
                raise KeyError("step_failed_error")

            core.load((toy.module,))
            init = game(0, {"a": 10})
            core.reset_state(init)

            echo_res = point("hi", 4)
            caught: str | None = None
            try:
                core.step()
            except KeyError as exc:
                caught = exc.args[0]

            return {
                "echo_res": echo_res,
                "seen_elapse_clock": seen_elapse_clock,
                "seen_fail_clock": seen_fail_clock,
                "caught": caught,
                "phase_after": core._context.phase,
                "clock_after": core.state().clock,
                "boundary_matches_state": (
                    core._context.boundary is core._context.state
                ),
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        self.assertEqual(
            rust_out,
            {
                "echo_res": "hi!:5",
                "seen_elapse_clock": [10],
                "seen_fail_clock": [0],
                "caught": "step_failed_error",
                "phase_after": "idle",
                "clock_after": 0,
                "boundary_matches_state": True,
            },
        )

    def test_current_time_window_lifecycle_and_error_recovery_parity(
        self,
    ) -> None:
        """current_time_window 在时间流逝全链路、行动起止、直接调用、reset 与异常恢复中双后端完全一致。"""

        def run_scenario(_use_rust: bool) -> dict[str, Any]:
            toy = Toy()
            meter_key = toy.name("meter")
            trace: list[tuple[str, tuple[int, int] | None]] = []
            fail_stage: list[str | None] = [None]
            fail_reset = [False]

            def snap(where: str) -> None:
                trace.append((where, core.current_time_window()))

            @toy.own
            def on_notice(tag: str) -> None:
                snap(f"notice:{tag}")
                if fail_stage[0] == "notice":
                    raise ValueError("notice_fail")

            notice_port = core.hook_only(toy.name("WinNotice"))(on_notice)

            @toy.rule("meter")
            def apply_meter(
                state: core.GameState, change: core.Change
            ) -> core.GameState:
                snap("rule")
                if fail_stage[0] == "rule":
                    raise ValueError("rule_fail")
                old = core.value(state, change.who, change.key)
                base = old if isinstance(old, int) else 0
                delta = change.operand if isinstance(change.operand, int) else 0
                return core.with_value(
                    state, change.who, change.key, base + delta
                )

            @toy.action("Shift")
            def shift(act: core.Action) -> core.Effects:
                snap("start")
                return (core.Change(act.who, meter_key, "add", 1),)

            @core.action_end(shift)
            @toy.own
            def shift_end(act: core.Action) -> core.Effects:
                snap("end")
                return (core.Change(act.who, meter_key, "add", 1),)

            @toy.input_hook(core.pick_next_action)
            def pick(who: str) -> core.Intercept[core.Action]:
                snap("pick")
                return core.Intercept(core.new_action(shift, who, 6))

            @toy.input_hook(core.clamp_time_elapse)
            def clamp(start: int, end: int) -> tuple[int, int]:
                snap("clamp")
                return (start, min(end, start + 4))

            @toy.output_hook(core.time_elapse)
            def elapse_out(effects: core.Effects) -> core.Effects:
                snap("elapse_out")
                if fail_stage[0] == "elapse":
                    raise ValueError("elapse_fail")
                return (
                    *effects,
                    core.Change("a", meter_key, "add", 10),
                    core.Notice(notice_port, ("tick",)),
                )

            @toy.on_commit(char_keys=(meter_key,))
            def on_commit(
                _b: core.GameState,
                after: core.GameState,
                delta: core.CommitDelta,
            ) -> core.GameState:
                snap(f"commit:{delta.cause}")
                return after

            @toy.input_hook(core.step_failed)
            def on_fail() -> tuple[()]:
                snap("step_failed")
                return ()

            @toy.output_hook(core.reset)
            def on_reset(st: core.GameState) -> core.GameState:
                snap("reset")
                if fail_reset[0]:
                    raise RuntimeError("reset_fail")
                return st

            core.load((toy.module,))
            init = game(10, {"a": 10})
            core.reset_state(init)
            before_step = core.current_time_window()

            core.step()
            after_start = core.current_time_window()

            core.step()
            after_elapse = core.current_time_window()

            caught: list[tuple[str, tuple[int, int] | None]] = []
            for stage in ("elapse", "rule", "notice"):
                fail_stage[0] = stage
                try:
                    core.step()
                except ValueError as exc:
                    caught.append((str(exc), core.current_time_window()))

            fail_stage[0] = None
            core.step()
            core.step()
            after_end = core.current_time_window()

            core._loop_calls(core.time_elapse, 30, 35)
            after_direct = core.current_time_window()

            core._context.current_time_window = (3, 7)
            fail_reset[0] = True
            try:
                core.reset_state(init)
            except RuntimeError:
                pass
            after_failed_reset = core.current_time_window()

            fail_reset[0] = False
            core.reset_state(init)
            after_ok_reset = core.current_time_window()

            return {
                "before_step": before_step,
                "after_start": after_start,
                "after_elapse": after_elapse,
                "caught": caught,
                "after_end": after_end,
                "after_direct": after_direct,
                "after_failed_reset": after_failed_reset,
                "after_ok_reset": after_ok_reset,
                "trace": trace,
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        self.assertIsNone(rust_out["before_step"])
        self.assertIsNone(rust_out["after_start"])
        self.assertIsNone(rust_out["after_elapse"])
        self.assertEqual(
            rust_out["caught"],
            [
                ("elapse_fail", None),
                ("rule_fail", None),
                ("notice_fail", None),
            ],
        )
        self.assertIsNone(rust_out["after_end"])
        self.assertIsNone(rust_out["after_direct"])
        self.assertEqual(rust_out["after_failed_reset"], (3, 7))
        self.assertIsNone(rust_out["after_ok_reset"])
        self.assertEqual(
            rust_out["trace"][:10],
            [
                ("reset", None),
                ("pick", None),
                ("start", None),
                ("rule", None),
                ("commit:action_start", None),
                ("clamp", None),
                ("elapse_out", (10, 14)),
                ("rule", (10, 14)),
                ("commit:time_elapse", (10, 14)),
                ("notice:tick", (10, 14)),
            ],
        )

    def test_native_effect_batch_materialization_notice_and_dropped_changes_parity(
        self,
    ) -> None:
        """NativeEffectBatch 被宿主输出钩子观察物化、追加 Notice 与丢弃触发 DroppedChanges 均双后端等价。"""
        self._require_rust_engine()
        toy = Toy()
        energy_key = toy.name("energy")
        seen_types: list[tuple[bool, int]] = []
        notices: list[int] = []
        swallow = [False]

        @toy.own
        def on_notice(clock: int) -> None:
            notices.append(clock)

        notice_port = core.hook_only(toy.name("BatchNotice"))(on_notice)

        compiled = compile_time_elapse_hook(
            (
                ChangeRule(
                    key=energy_key,
                    formula=FormulaExpr.attr("delta"),
                    mode="add",
                ),
            ),
            name=toy.name("energy_tick"),
        )
        self.addCleanup(compiled.unregister)
        core.output_hook(core.time_elapse, native_id=compiled.native_id)(
            toy.own(compiled)
        )

        @toy.output_hook(core.time_elapse)
        def inspect_and_wrap(effects: core.Effects) -> core.Effects:
            seen_types.append((isinstance(effects, tuple), len(effects)))
            if swallow[0]:
                return ()
            return (
                *effects,
                core.Notice(notice_port, (core.state().clock,)),
            )

        @toy.action("Wait")
        def wait(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(wait, who, 3))

        def run_scenario(_use_rust: bool) -> dict[str, Any]:
            seen_types.clear()
            notices.clear()
            swallow[0] = False
            core.load((toy.module,))
            core.reset_state(game(0, {"a": 0}, {"a": {energy_key: 5}}))

            core.step()
            core.step()
            after_ok = _snapshot_signature(core.state())

            swallow[0] = True
            dropped = False
            try:
                core.step()
                core.step()
            except core.DroppedChanges:
                dropped = True

            return {
                "seen_types": list(seen_types),
                "notices": list(notices),
                "after_ok": after_ok,
                "dropped": dropped,
                "final_energy": core.value(core.state(), "a", energy_key),
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        self.assertTrue(rust_out["dropped"])
        self.assertEqual(rust_out["notices"], [3])
        self.assertEqual(rust_out["final_energy"], 8)
        self.assertTrue(all(is_tup for is_tup, _ in rust_out["seen_types"]))

    def test_review_regressions_commit_delta_remove_add_remove_and_events_patch(
        self,
    ) -> None:
        """回归验证：CommitDelta 包含全部改动键、同回合删增删角色与 patch _events 均双后端一致。"""
        self._require_rust_engine()
        toy = Toy()
        seen_deltas: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        fired: list[int] = []

        @toy.on_commit(roster=True)
        def watch_roster(
            _before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            seen_deltas.append(
                (
                    tuple(sorted(delta.char_keys.keys())),
                    tuple(sorted(delta.roster_touched)),
                )
            )
            return after

        @toy.event(
            "AlwaysPing",
            lambda g: 1 if core.value(g, None, "ping") is True else None,
        )
        def on_ping(_v: int) -> core.Effects:
            fired.append(1)
            return (core.StateChange(None, "ping", True, False),)

        def run_scenario(_use_rust: bool) -> dict[str, Any]:
            seen_deltas.clear()
            fired.clear()
            core.load((toy.module,))
            init = game(
                0,
                {"a": 0, "b": 0},
                {
                    "a": {"note": 1},
                    "b": {},
                },
            )
            init = core.with_value(init, None, "ping", True)
            core.reset_state(init)

            core._loop_calls(
                core.apply_effects,
                (
                    core.StateChange("a", "note", 1, 2),
                    core.AddCharacter("c", {}),
                ),
            )

            after_rar = core.preview(
                core.state(),
                (
                    core.RemoveCharacter("b"),
                    core.AddCharacter("b", {"reborn": True}),
                    core.RemoveCharacter("b"),
                ),
            )
            b_exists = "b" in after_rar.characters

            with mock.patch.object(core, "_events", []):
                core.step()
            fired_when_patched = list(fired)

            core.step()
            fired_after = list(fired)

            return {
                "seen_deltas": list(seen_deltas),
                "b_exists": b_exists,
                "fired_when_patched": fired_when_patched,
                "fired_after": fired_after,
            }

        rust_out, py_out = self._run_dual(run_scenario)
        self.assertEqual(rust_out, py_out)
        self.assertEqual(rust_out["seen_deltas"][0], (("note",), ("c",)))
        self.assertFalse(rust_out["b_exists"])
        self.assertEqual(rust_out["fired_when_patched"], [])
        self.assertEqual(rust_out["fired_after"], [1])
