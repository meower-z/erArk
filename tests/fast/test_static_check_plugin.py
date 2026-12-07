# -*- coding: UTF-8 -*-
"""
静态检查可选插件、异步工作线程与带外诊断通知快速测试
====================================================
覆盖内置清单登记、未启用零导入、启用后无界面运行、重复进出对局零线程泄漏、
端到端异步日志写盘与 DiagnosticNotice 投递、检查级与同快照去重、停机丢弃过期结果及异常全隔离。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
from types import ModuleType
from typing import Any, cast
from unittest import mock

from Script.Core import input_cache, io_init
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules import plugins
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import actions, ui_hooks
from Script.Modules.plugins import PluginSelection, PluginSession, PluginStore
from Script.Modules.tk_ui import callbacks
from Script.Protocol import ScriptedUiPort, default_first_option
from Script.Test.Static_Check import check_log, plugin as sc_plugin
from Script.Test.Static_Check.check_registry import (
    CheckFailure,
    CheckReport,
    Severity,
)
from Script.Test.Static_Check.worker import (
    NOTICE_SOURCE,
    CheckTask,
    StaticCheckWorker,
    WorkerState,
)
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import BLOCKED, run_ui_free
from tests.world import start_time

BASE_CLOCK = game_time.minutes(start_time())

UNSELECTED_SCRIPT = """
import sys, tempfile
from pathlib import Path
from types import ModuleType
from Script.Modules import plugins

spec = plugins.REGISTRY.get(plugins.STATIC_CHECK_PLUGIN_ID)
assert spec is plugins.STATIC_CHECK_SPEC and not spec.default_enabled
assert spec.slot == "outermost"
assert spec.modules == ("Script.Test.Static_Check.plugin",)
base = (ModuleType("fake.base.unselected"),)
with tempfile.TemporaryDirectory() as tmp:
    sess = plugins.PluginSession(
        registry=plugins.REGISTRY,
        store=plugins.PluginStore(Path(tmp) / "plugins.json"),
    )
    assert sess.assemble(base, plugins.PluginSelection()) == (base, ())
    assert sess.enter_session(base, plugins.PluginSelection()) == ()
    sess.leave_session(base)
payload["test_mods"] = [n for n in sys.modules if n.startswith("Script.Test")]
"""

ENABLED_UI_FREE_SCRIPT = """
import tempfile, threading
from pathlib import Path
from immutables import Map
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules import backend_load_order, plugins
from Script.Modules.domains import needs

with tempfile.TemporaryDirectory() as tmp:
    sess = plugins.PluginSession(
        registry=plugins.REGISTRY,
        store=plugins.PluginStore(Path(tmp) / "plugins.json"),
    )
    sel = plugins.PluginSelection(enabled={plugins.STATIC_CHECK_PLUGIN_ID: True})
    active = sess.enter_session(backend_load_order.BACKEND_LOAD_ORDER, sel)
    assert active == (plugins.STATIC_CHECK_PLUGIN_ID,)
    from Script.Test.Static_Check import plugin as sc

    worker = sc.active_worker()
    assert worker is not None and worker.is_alive()
    clock = game_time.minutes(game_time.CALENDAR_ANCHOR)
    done = core.Action(
        "0", core.idle.name, None, clock, 0,
        status=core.ActionStatus.FINISHED, end_settled=True,
    )
    player = core.Character(
        done,
        core.frozen_data({needs.KEY: {**needs.DEFAULT, "sanity": 100, "hit": 100}}),
    )
    core.reset_state(core.GameState(clock, Map({"0": player}), core.EMPTY_DATA))
    core.step()
    assert core.state().characters["0"].action.status is core.ActionStatus.IN_PROGRESS
    assert sc.flush_worker(5.0)
    sess.leave_session(backend_load_order.BACKEND_LOAD_ORDER)
    assert sc.active_worker() is None
payload["leaked"] = [
    t.name for t in threading.enumerate() if t.name == "static-check-worker"
]
"""


def _ready_game(clock: int = 0) -> core.GameState:
    rec = identity._record(identity.Identity(0, name="博士"))
    data = core.frozen_data({identity.KEY: {"0": rec}})
    return core.GameState(BASE_CLOCK + clock, core.EMPTY_CHARACTERS, data)


def _task(clock: int, *, reset: bool = False) -> CheckTask:
    return CheckTask(
        game=_ready_game(clock), recent_inputs=(), reset_engine=reset
    )


def _report(failures: tuple[CheckFailure, ...]) -> CheckReport:
    return CheckReport(
        failures=failures,
        errors=tuple(f for f in failures if f.is_error),
        warnings=tuple(f for f in failures if f.is_warning),
        checked_ids=tuple(f.check_id for f in failures),
        skipped_ids=(),
        incremental=False,
    )


class _FakeEngine:
    """可编程的增量契约引擎桩，记录 reset/evaluate 调用并委托 handler 返回报告。"""

    def __init__(self, handler: Any) -> None:
        """初始化引擎桩。"""
        self._handler, self.reset_count = handler, 0
        self.evaluated: list[core.GameState] = []

    def reset(self) -> None:
        """记录引擎重置次数。"""
        self.reset_count += 1

    def evaluate(self, game: core.GameState) -> CheckReport:
        """记录快照并返回 handler 生成的 CheckReport。"""
        self.evaluated.append(game)
        return cast(CheckReport, self._handler(game))


class StaticCheckPluginSubprocessTest(FastTestCase):
    """验证内置登记清单、未启用零导入与启用后无界面子进程完整会话执行。"""

    def test_builtin_registration_and_unselected_zero_import(self) -> None:
        """内置清单默认关闭且排在 outermost；未启用时绝不导入或尝试导入 Script.Test。"""
        spec = plugins.REGISTRY.get(plugins.STATIC_CHECK_PLUGIN_ID)
        self.assertIs(spec, plugins.STATIC_CHECK_SPEC)
        assert spec is not None
        self.assertEqual(
            (spec.plugin_id, spec.default_enabled, spec.slot, spec.modules),
            (
                "static_check",
                False,
                "outermost",
                (plugins.STATIC_CHECK_MODULE,),
            ),
        )
        child = run_ui_free(
            UNSELECTED_SCRIPT, blocked=frozenset({"Script.Test"})
        )
        self.assertEqual(cast(dict[str, Any], child.payload)["test_mods"], [])
        self.assertEqual((child.loaded, child.attempted), ([], []))

    def test_enabled_ui_free_backend_order(self) -> None:
        """启用 static_check 在无界面子进程组装进 BACKEND_LOAD_ORDER 并完成进出对局零泄漏。"""
        child = run_ui_free(
            ENABLED_UI_FREE_SCRIPT, blocked=BLOCKED - {"Script.Settle"}
        )
        self.assertEqual((child.loaded, child.attempted), ([], []))
        self.assertEqual(cast(dict[str, Any], child.payload)["leaked"], [])


class StaticCheckWorkerAndPluginTest(FastTestCase):
    """验证可选插件生命周期、异步日志写盘、OOB 诊断通知、去重、停机丢弃与异常隔离。"""

    def setUp(self) -> None:
        """重定向日志路径到临时目录、挂接脚本化 UiPort 并确保测试结束后停机。"""
        super().setUp()
        self.tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log_path = str(self.tmpdir / "static_check_error.log")
        for attr, val in (
            ("LOG_PATH", log_path),
            ("OLD_LOG_PATH", log_path + ".old"),
            ("SEEN_STATE_PATH", str(self.tmpdir / "static_check_seen.json")),
            ("_seen_check_ids", None),
            ("_log_cap_notice_written", False),
        ):
            self.enterContext(mock.patch.object(check_log, attr, val))
        self.port = ScriptedUiPort(default_first_option(), session_id="sc-test")
        self.addCleanup(io_init.configure, io_init._port)
        io_init.configure(self.port)
        self.addCleanup(sc_plugin.on_plugin_unload)
        if callbacks.publish_diagnostic not in ui_hooks._diagnostics:
            patched = [*ui_hooks._diagnostics, callbacks.publish_diagnostic]
            self.enterContext(
                mock.patch.object(ui_hooks, "_diagnostics", patched)
            )

    def test_repeated_toggle_cycles_leak_no_threads(self) -> None:
        """连续 5 轮开关与 enter_session/leave_session 循环后无任何残留工作线程。"""
        store = PluginStore(self.tmpdir / "plugins.json")
        session = PluginSession(registry=plugins.REGISTRY, store=store)
        base = (ModuleType("test.static_check.base_cycle"),)
        on = PluginSelection(enabled={plugins.STATIC_CHECK_PLUGIN_ID: True})
        off = PluginSelection(enabled={plugins.STATIC_CHECK_PLUGIN_ID: False})
        for idx in range(5):
            if idx % 2 == 0:
                got = session.enter_session(base, on)
                self.assertEqual(got, (plugins.STATIC_CHECK_PLUGIN_ID,))
                w = sc_plugin.active_worker()
                self.assertTrue(w is not None and w.is_alive())
            else:
                self.assertEqual(session.enter_session(base, off), ())
                self.assertIsNone(sc_plugin.active_worker())
            session.leave_session(base)
            self.assertIsNone(sc_plugin.active_worker())
        names = [t.name for t in threading.enumerate()]
        self.assertNotIn("static-check-worker", names)

    def test_e2e_error_warning_dedup_and_same_snapshot(self) -> None:
        """端到端验证 error/warning 写盘与 OOB 通知、检查级去重及 reset/pick 同快照去重。"""
        errs = tuple(
            CheckFailure(f"ERR-0{i}", f"错误{i}", f"d{i}", [0], Severity.ERROR)
            for i in range(1, 5)
        )
        warns = (
            CheckFailure("WARN-01", "警告一", "w1", [0], Severity.WARNING),
        )
        current: list[tuple[CheckFailure, ...]] = [errs]
        engine = _FakeEngine(lambda _g: _report(current[0]))
        worker = StaticCheckWorker(engine_factory=lambda: cast(Any, engine))
        self.addCleanup(worker.stop, 5.0)
        worker.start()

        game_a = _ready_game(10)
        with (
            mock.patch.object(sc_plugin, "_worker", worker),
            mock.patch.object(core, "state", return_value=game_a),
            mock.patch.object(input_cache, "input_cache", ["cmd_a", "cmd_b"]),
        ):
            self.assertIs(sc_plugin.after_reset(game_a), game_a)
            self.assertEqual(sc_plugin.before_pick(actions.PLAYER), ("0",))
            self.assertEqual(sc_plugin.before_pick("1"), ("1",))

        self.assertTrue(worker.flush(5.0))
        self.assertEqual((engine.reset_count, len(engine.evaluated)), (1, 1))
        log_text = Path(check_log.LOG_PATH).read_text(encoding="utf-8")
        self.assertTrue("ERR-01" in log_text and "ERR-04" in log_text)
        self.assertIn("cmd_b", log_text)
        seen = json.loads(
            Path(check_log.SEEN_STATE_PATH).read_text(encoding="utf-8")
        )["seen"]
        self.assertEqual(seen, ["ERR-01", "ERR-02", "ERR-03", "ERR-04"])
        self.assertEqual(len(self.port.diagnostics), 1)
        n1 = self.port.diagnostics[0]
        self.assertEqual(
            (n1.level, n1.source, n1.count), ("error", NOTICE_SOURCE, 4)
        )
        self.assertIn("ERR-01, ERR-02, ERR-03 等4项", n1.summary)
        self.assertIn("首项: 错误1", n1.detail)
        worker.submit(_task(20))
        self.assertTrue(worker.flush(5.0))
        self.assertEqual(len(self.port.diagnostics), 1)
        current[0] = warns
        worker.submit(_task(30))
        self.assertTrue(worker.flush(5.0))
        self.assertEqual(len(self.port.diagnostics), 2)
        n2 = self.port.diagnostics[1]
        self.assertEqual((n2.level, n2.count), ("warning", 1))
        self.assertIn("检测到游戏状态诊断警告（WARN-01）", n2.summary)
        self.assertIn("首项: 警告一", n2.detail)

    def test_stop_discards_stale_and_overflow_keeps_reset(self) -> None:
        """停机期间完成的过期评估静默丢弃；队列满淘汰旧任务时保留 reset_engine 标记。"""
        entered, release = threading.Event(), threading.Event()
        recorded: list[object] = []

        def slow_eval(_g: core.GameState) -> CheckReport:
            entered.set()
            release.wait(5.0)
            return _report(
                (CheckFailure("STALE-01", "过期", "x", [0], Severity.ERROR),)
            )

        worker = StaticCheckWorker(
            engine_factory=lambda: cast(Any, _FakeEngine(slow_eval)),
            log_recorder=lambda fs, **_kw: (recorded.extend(fs), tuple(fs))[1],
        )
        worker.start()
        worker.submit(_task(1))
        self.assertTrue(entered.wait(2.0))
        self.assertFalse(worker.stop(0.0))
        self.assertEqual(worker.state, WorkerState.STOPPING)
        release.set()
        self.assertTrue(worker.stop(5.0))
        self.assertEqual(worker.state, WorkerState.STOPPED)
        self.assertEqual((recorded, self.port.diagnostics), ([], []))

        gate, started = threading.Event(), threading.Event()

        def gated_eval(g: core.GameState) -> CheckReport:
            if g.clock == BASE_CLOCK + 1:
                started.set()
                gate.wait(5.0)
            return _report(())

        overflow = _FakeEngine(gated_eval)
        bounded = StaticCheckWorker(
            engine_factory=lambda: cast(Any, overflow), max_pending=2
        )
        self.addCleanup(bounded.stop, 5.0)
        bounded.start()
        bounded.submit(_task(1))
        self.assertTrue(started.wait(2.0))
        for t in (_task(2, reset=True), _task(3), _task(4)):
            bounded.submit(t)
        gate.set()
        self.assertTrue(bounded.flush(5.0))
        self.assertEqual(overflow.reset_count, 1)
        self.assertEqual(
            [g.clock - BASE_CLOCK for g in overflow.evaluated], [1, 3, 4]
        )

    def test_fault_isolation_and_unready_state_reset(self) -> None:
        """评估/写盘/通知/钩子/生命周期异常全隔离且不杀线程；未就绪快照仅重置引擎。"""
        errors: list[Exception] = []
        emitted: list[str] = []
        mode = ["eval_boom"]

        def flaky_eval(_g: core.GameState) -> CheckReport:
            if mode[0] == "eval_boom":
                raise RuntimeError("eval boom")
            return _report(
                (CheckFailure("ISO-01", "隔离", "m", [0], Severity.ERROR),)
            )

        def flaky_rec(
            failures: list[CheckFailure], **_kw: object
        ) -> tuple[CheckFailure, ...]:
            if mode[0] == "log_boom":
                raise OSError("disk full")
            return tuple(failures)

        def flaky_emit(level: Any, summary: str, **kw: Any) -> None:
            if mode[0] == "emit_boom":
                raise RuntimeError("emit boom")
            emitted.append(
                f"{level}:{kw.get('source')}:{kw.get('count')}:{summary}"
            )

        engine = _FakeEngine(flaky_eval)
        worker = StaticCheckWorker(
            engine_factory=lambda: cast(Any, engine),
            log_recorder=flaky_rec,
            self_error_logger=errors.append,
            notice_emitter=flaky_emit,
        )
        self.addCleanup(worker.stop, 5.0)
        worker.start()

        unready = core.GameState(0, core.EMPTY_CHARACTERS, core.EMPTY_DATA)
        worker.submit(CheckTask(game=unready, recent_inputs=()))
        self.assertTrue(worker.flush(5.0))
        self.assertEqual((engine.reset_count, engine.evaluated), (1, []))
        for idx, phase in enumerate(
            ("eval_boom", "log_boom", "emit_boom", "ok")
        ):
            mode[0] = phase
            worker.submit(_task(idx + 1))
            self.assertTrue(worker.flush(5.0))
            self.assertTrue(worker.is_alive())
        self.assertEqual((len(errors), len(emitted)), (3, 1))
        self.assertIn("ISO-01", emitted[0])

        hook_errors: list[Exception] = []
        self.enterContext(
            mock.patch.object(
                check_log,
                "write_self_error_log",
                side_effect=hook_errors.append,
            )
        )
        with mock.patch.object(
            sc_plugin, "StaticCheckWorker", side_effect=RuntimeError("load")
        ):
            sc_plugin.on_plugin_load()
        broken = mock.Mock()
        broken.stop.side_effect = RuntimeError("unload")
        broken.submit.side_effect = RuntimeError("submit")
        game = _ready_game(99)
        with (
            mock.patch.object(sc_plugin, "_worker", broken),
            mock.patch.object(core, "state", return_value=game),
        ):
            self.assertIs(sc_plugin.after_reset(game), game)
            self.assertEqual(sc_plugin.before_pick(actions.PLAYER), ("0",))
            sc_plugin.on_plugin_unload()
        self.assertEqual(len(hook_errors), 4)
        self.assertFalse(os.path.exists(check_log.LOG_PATH))
