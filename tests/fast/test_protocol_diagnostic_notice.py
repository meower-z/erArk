"""
带外诊断通知事件（DiagnosticNotice）协议层单元测试。
覆盖事件不可变性与导出边界、入参校验、ScriptedUiPort 不刷出缓冲与非开放态静默、
ThreadedUiPort 多线程并发安全、主队列满载不阻塞与 OOB 优先、有界上限、重连隔离及关闭退出的行为。
"""

import dataclasses
import threading
import time
from typing import Any, cast

import Script.Protocol as protocol
from Script.Protocol import (
    BackendEvent,
    DiagnosticNotice,
    Exit,
    PanelChunk,
    RenderChunk,
    ScriptedUiPort,
    TextOp,
    ThreadedUiPort,
    default_first_option,
)
from Script.Protocol.threaded import OOB_CAPACITY
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

TOKEN = "diag-token"


class DiagnosticNoticeContractTest(FastTestCase):
    """验证 DiagnosticNotice 类型属性、公开导出与无界面导入及入参边界校验。"""

    def test_frozen_slotted_exported_and_ui_free(self) -> None:
        """验证 DiagnosticNotice 为不可变槽位数据类、列入公开导出且可在无界面环境导入。"""
        notice = DiagnosticNotice(
            "s",
            1,
            "warning",
            "slow tick",
            detail="120ms",
            source="tick",
            count=2,
        )
        self.assertIn("DiagnosticLevel", protocol.__all__)
        self.assertIn("DiagnosticNotice", protocol.__all__)
        self.assertFalse(hasattr(notice, "__dict__"))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cast(Any, notice).summary = "mutated"
        run = run_ui_free(
            "from Script.Protocol import DiagnosticLevel, DiagnosticNotice\n"
            "assert DiagnosticNotice('s', 1, 'info', 'ok').count == 1\n"
        )
        self.assertEqual((run.attempted, run.loaded), ([], []))

    def test_emit_diagnostic_rejects_invalid_arguments(self) -> None:
        """验证非法 level、空白或非字符串 summary 与负数或布尔 count 均抛出 ValueError。"""
        scripted = ScriptedUiPort(default_first_option(), session_id="s")
        threaded = ThreadedUiPort(TOKEN, session_id="s")
        epoch = threaded.attach(TOKEN).controller_epoch
        for port in (scripted, threaded):
            with self.assertRaises(ValueError):
                port.emit_diagnostic(cast(Any, "debug"), "msg")
            with self.assertRaises(ValueError):
                port.emit_diagnostic("info", "")
            with self.assertRaises(ValueError):
                port.emit_diagnostic("info", "   \t\n")
            with self.assertRaises(ValueError):
                port.emit_diagnostic("info", cast(Any, 123))
            with self.assertRaises(ValueError):
                port.emit_diagnostic("error", "boom", count=-1)
            with self.assertRaises(ValueError):
                port.emit_diagnostic("error", "boom", count=True)
        self.assertEqual(scripted.events, [])
        self.assertEqual(threaded.drain_diagnostics(epoch), [])
        self.assertEqual(threaded.drain(epoch), [])


class ScriptedDiagnosticNoticeTest(FastTestCase):
    """验证 ScriptedUiPort 的带外诊断投递、缓冲隔离与关闭后静默行为。"""

    def test_delivers_without_flushing_panel_frame(self) -> None:
        """验证 emit_diagnostic 交付到 diagnostics 与 diagnostic_listener 时不混入主事件流也不刷出面板帧。"""
        port = ScriptedUiPort(default_first_option(), session_id="s")
        port.begin_panel_frame()
        port.emit_panel(TextOp("header\n"))
        port.emit_diagnostic(
            "warning", "cache miss", detail="key=42", source="cache", count=3
        )
        port.emit_panel(TextOp("body\n"))
        self.assertEqual(port.events, [])
        self.assertEqual(
            port.diagnostics,
            [
                DiagnosticNotice(
                    "s", 1, "warning", "cache miss", "key=42", "cache", 3
                )
            ],
        )
        port.flush()
        self.assertEqual(
            port.events,
            [
                PanelChunk(
                    "s", 2, (TextOp("header\n"), TextOp("body\n")), replace=True
                )
            ],
        )

        seen_inband: list[BackendEvent] = []
        seen_diag: list[DiagnosticNotice] = []
        listened = ScriptedUiPort(
            default_first_option(),
            session_id="l",
            listener=seen_inband.append,
            diagnostic_listener=seen_diag.append,
        )
        listened.emit_diagnostic("info", "ready", source="boot")
        self.assertEqual(listened.events, [])
        self.assertEqual(listened.diagnostics, [])
        self.assertEqual(seen_inband, [])
        self.assertEqual(
            seen_diag,
            [DiagnosticNotice("l", 1, "info", "ready", "", "boot", 1)],
        )

    def test_silent_noop_after_finish_and_close(self) -> None:
        """验证 ScriptedUiPort 在 finish 或 close 后调用 emit_diagnostic 静默返回且不抛 SessionCancelled。"""
        finished = ScriptedUiPort(default_first_option(), session_id="f")
        finished.finish("normal")
        before = list(finished.events)
        finished.emit_diagnostic("error", "late notice")
        self.assertEqual(finished.events, before)
        self.assertEqual(finished.diagnostics, [])

        closed = ScriptedUiPort(default_first_option(), session_id="c")
        closed.close("done")
        before_closed = list(closed.events)
        closed.emit_diagnostic("warning", "after close")
        self.assertEqual(closed.events, before_closed)
        self.assertEqual(closed.diagnostics, [])


class ThreadedDiagnosticNoticeTest(FastTestCase):
    """验证 ThreadedUiPort 的多线程带外诊断并发、背压隔离、重连与生命周期行为。"""

    def test_concurrent_emit_preserves_panel_atomicity_and_clean_projection(
        self,
    ) -> None:
        """验证后台线程并发发出诊断通知时，面板帧保持原子、序号无重复且重连投影不含诊断事件。"""
        port = ThreadedUiPort(TOKEN, session_id="s", capacity=512)
        epoch = port.attach(TOKEN).controller_epoch
        start = threading.Barrier(4)
        errors: list[BaseException] = []

        def diag_worker(worker_id: int) -> None:
            try:
                start.wait(timeout=2.0)
                for idx in range(15):
                    port.emit_diagnostic(
                        "info",
                        f"w{worker_id}-{idx}",
                        source=f"worker-{worker_id}",
                        count=idx,
                    )
            except BaseException as exc:
                errors.append(exc)

        def game_worker() -> None:
            try:
                start.wait(timeout=2.0)
                for frame in range(12):
                    port.begin_panel_frame()
                    port.emit_panel(TextOp(f"frame-{frame}-a\n"))
                    port.emit_panel(TextOp(f"frame-{frame}-b\n"))
                    port.flush()
            except BaseException as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=game_worker),
            *(
                threading.Thread(target=diag_worker, args=(wid,))
                for wid in range(3)
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3.0)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

        notices = port.drain_diagnostics(epoch, 512)
        drained = port.drain(epoch, 512)
        panels = [ev for ev in drained if isinstance(ev, PanelChunk)]
        self.assertEqual(len(notices), 45)
        self.assertEqual(len(drained), 12)
        self.assertEqual(len(panels), 12)
        for frame, panel in enumerate(panels):
            self.assertTrue(panel.replace)
            self.assertEqual(
                panel.ops,
                (TextOp(f"frame-{frame}-a\n"), TextOp(f"frame-{frame}-b\n")),
            )
        all_seqs = sorted(
            [*(ev.seq for ev in notices), *(ev.seq for ev in drained)]
        )
        self.assertEqual(all_seqs, list(range(1, len(all_seqs) + 1)))
        self.assertEqual(
            [ev.seq for ev in notices], sorted(ev.seq for ev in notices)
        )
        self.assertEqual(
            [ev.seq for ev in panels], sorted(ev.seq for ev in panels)
        )

        snapshot = port.attach(TOKEN)
        self.assertEqual(len(snapshot.projection), 1)
        self.assertIsInstance(snapshot.projection[0], PanelChunk)

    def test_nonblocking_when_main_queue_full_and_bounded_oob(
        self,
    ) -> None:
        """验证主队列满载时 emit_diagnostic 不阻塞、独立于主队列读写且超出容量丢弃最旧未读通知。"""
        port = ThreadedUiPort(TOKEN, session_id="s", capacity=1)
        epoch = port.attach(TOKEN).controller_epoch
        port.emit_op(TextOp("full\n"))
        port.flush()

        t0 = time.monotonic()
        port.emit_diagnostic("error", "urgent-1")
        port.emit_diagnostic("warning", "urgent-2")
        self.assertLess(time.monotonic() - t0, 0.5)

        self.assertEqual(port.drain_diagnostics(epoch, 0), [])
        self.assertEqual(port.drain(epoch, 0), [])
        first_inband = port.receive(epoch, timeout=0.2)
        self.assertIsInstance(first_inband, RenderChunk)

        diag_batch = port.drain_diagnostics(epoch, 10)
        self.assertEqual(
            [d.summary for d in diag_batch], ["urgent-1", "urgent-2"]
        )

        port.emit_op(TextOp("second\n"))
        port.flush()
        for idx in range(OOB_CAPACITY + 10):
            port.emit_diagnostic("info", f"n-{idx}")
        inband = port.drain(epoch, 1)
        self.assertEqual(len(inband), 1)
        self.assertIsInstance(inband[0], RenderChunk)
        bounded = port.drain_diagnostics(epoch, OOB_CAPACITY + 5)
        self.assertEqual(len(bounded), OOB_CAPACITY)
        self.assertEqual(bounded[0].summary, "n-10")
        self.assertEqual(bounded[-1].summary, f"n-{OOB_CAPACITY + 9}")

    def test_reconnect_and_detach_isolate_epochs(self) -> None:
        """验证接入前、断连期间与旧代次的诊断通知不跨代次泄漏，新接入后仅新代次可读。"""
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.emit_diagnostic("info", "before-attach")

        epoch1 = port.attach(TOKEN).controller_epoch
        self.assertEqual(port.drain_diagnostics(epoch1), [])
        port.emit_diagnostic("warning", "epoch1-unread")

        snap2 = port.attach(TOKEN)
        epoch2 = snap2.controller_epoch
        self.assertEqual(port.drain_diagnostics(epoch1), [])
        self.assertEqual(port.drain(epoch1), [])
        self.assertIsNone(port.receive(epoch1, timeout=0.01))
        self.assertEqual(port.drain_diagnostics(epoch2), [])
        self.assertEqual(snap2.projection, ())

        port.emit_diagnostic("error", "epoch2-live")
        self.assertEqual(
            [d.summary for d in port.drain_diagnostics(epoch2)],
            ["epoch2-live"],
        )

        port.detach(epoch2)
        port.emit_diagnostic("warning", "while-detached")
        epoch3 = port.attach(TOKEN).controller_epoch
        self.assertEqual(port.drain_diagnostics(epoch3), [])

    def test_close_and_finish_clear_oob_and_suppress_late_emit(self) -> None:
        """验证 close 清空未读带外通知且与 finish 一样使后续后台线程 emit_diagnostic 静默返回。"""
        port = ThreadedUiPort(TOKEN, session_id="c")
        epoch = port.attach(TOKEN).controller_epoch
        port.emit_diagnostic("warning", "dropped-on-close")
        port.close("bye")
        self.assertEqual(port.drain_diagnostics(epoch), [])
        drained = port.drain(epoch)
        self.assertEqual(len(drained), 1)
        self.assertIsInstance(drained[0], Exit)

        errors: list[BaseException] = []

        def late_emit(target: ThreadedUiPort) -> None:
            try:
                target.emit_diagnostic("error", "late-after-end")
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=late_emit, args=(port,))
        thread.start()
        thread.join(timeout=2.0)
        self.assertEqual(errors, [])
        self.assertEqual(port.drain_diagnostics(epoch), [])

        finished = ThreadedUiPort(TOKEN, session_id="f")
        f_epoch = finished.attach(TOKEN).controller_epoch
        finished.finish("normal")
        thread2 = threading.Thread(target=late_emit, args=(finished,))
        thread2.start()
        thread2.join(timeout=2.0)
        self.assertEqual(errors, [])
        self.assertEqual(finished.drain_diagnostics(f_epoch), [])

        parked = ThreadedUiPort(TOKEN, session_id="p", capacity=1)
        p_epoch = parked.attach(TOKEN).controller_epoch
        parked.emit_op(TextOp("fill"))
        parked.flush()
        finisher = threading.Thread(target=parked.finish, args=("normal",))
        finisher.start()
        deadline = time.monotonic() + 2.0
        while parked.pending_exit(p_epoch) is None:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)
        parked.emit_diagnostic("error", "during-parked-finish")
        self.assertEqual(parked.drain_diagnostics(p_epoch), [])
        parked.drain(p_epoch, 10)
        finisher.join(timeout=2.0)
        self.assertFalse(finisher.is_alive())
        self.assertEqual(parked.drain_diagnostics(p_epoch), [])
