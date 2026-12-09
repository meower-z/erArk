"""
回环 TCP 后端 IPC 传输生命周期竞态与资源泄漏回归测试。
覆盖握手快照与连接注册空窗期事件丢弃与死锁、带外诊断跳过排空后永久滞留、
握手引导帧构建异常导致的套接字泄漏，以及 teardown 与 finish 并发重复发送 Exit 帧。
"""

import select
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, cast
from unittest import mock

from Script import Protocol as P
from Script.Protocol import _ipc
from Script.Protocol._core import Phase
from tests.fast.base import FastTestCase
from tests.fast.test_protocol_ipc import TOKEN, _bg, _pair, _send, _wait

_CFG = P.FrontendInitConfig(800, 600, 80, 14, "#000000")


class _HookSocket:
    """代理真实回环套接字，在 sendall 触发同步屏障或故障并透传其余方法。"""

    def __init__(
        self,
        raw: socket.socket,
        on_sendall: Callable[[bytes], None] | None = None,
    ) -> None:
        self._raw = raw
        self._on_sendall = on_sendall

    def fileno(self) -> int:
        return self._raw.fileno()

    def sendall(self, data: bytes, flags: int = 0) -> None:
        if self._on_sendall is not None:
            self._on_sendall(data)
        self._raw.sendall(data, flags)

    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        return self._raw.recv(bufsize, flags)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


class _HookListener:
    """包装真实监听套接字并在 accept 返回时记录或挂钩连接套接字。"""

    def __init__(
        self,
        raw: socket.socket,
        wrap_conn: Callable[[socket.socket], socket.socket],
    ) -> None:
        self._raw = raw
        self._wrap_conn = wrap_conn

    def accept(self) -> tuple[socket.socket, object]:
        conn, addr = self._raw.accept()
        return self._wrap_conn(conn), addr

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


def _hook_listener(
    t: FastTestCase,
    backend: P.IpcBackendPort,
    wrap_conn: Callable[[socket.socket], socket.socket],
) -> None:
    raw = backend._listener
    assert raw is not None
    t.addCleanup(_ipc.shutdown_and_close, raw)
    backend._listener = cast(socket.socket, _HookListener(raw, wrap_conn))


def _worker[T](
    t: FastTestCase, fn: Callable[[], T], *unblock: Callable[[], object]
) -> Future[T]:
    fut = _bg(t, fn)
    for cb in unblock:
        t.addCleanup(cb)
    return fut


def _raw_attach(
    t: FastTestCase, host: str, port: int
) -> tuple[socket.socket, P.AttachmentSnapshot]:
    cli = socket.create_connection((host, port), timeout=2.0)
    t.addCleanup(_ipc.shutdown_and_close, cli)
    _send(cli, P.HelloEnvelope(TOKEN, _CFG))
    env = _ipc.recv_envelope(cli, max_frame_bytes=P.DEFAULT_MAX_FRAME_BYTES)
    assert isinstance(env, P.BootstrapEnvelope) and env.snapshot is not None
    return cli, env.snapshot


def _drain_envelopes(cli: socket.socket) -> list[P.WireEnvelope]:
    cli.settimeout(1.0)
    out: list[P.WireEnvelope] = []
    while True:
        env = _ipc.recv_envelope(cli, max_frame_bytes=P.DEFAULT_MAX_FRAME_BYTES)
        if env is None:
            return out
        out.append(env)


class IpcBackendLifecycleRacesTest(FastTestCase):
    """验证 IpcBackendPort 握手、带外诊断排空、套接字清理与退出帧去重的并发不变式。"""

    def test_events_and_request_during_handshake_window_not_dropped(
        self,
    ) -> None:
        """验证 bootstrap 快照生成后、写出完成前发布的事件与 UiRequest 不被静默丢弃或死锁。"""
        b = P.IpcBackendPort(TOKEN, session_id="hs-win")
        self.addCleanup(b.close)
        in_boot, release_boot = threading.Event(), threading.Event()
        boot_seen = False

        def on_sendall(_data: bytes) -> None:
            nonlocal boot_seen
            if not boot_seen:
                boot_seen = True
                in_boot.set()
                release_boot.wait(timeout=2.0)

        _hook_listener(
            self, b, lambda c: cast(socket.socket, _HookSocket(c, on_sendall))
        )
        acc = _worker(
            self, lambda: b.accept(timeout=2.0), b.close, release_boot.set
        )
        f = P.IpcFrontendPort(b.host, b.port, connect_timeout=2.0)
        self.addCleanup(f.close)
        att = _worker(
            self, lambda: f.attach(TOKEN), f.close, b.close, release_boot.set
        )
        self.assertTrue(in_boot.wait(timeout=1.0))

        def game_step() -> P.SubmitChoice:
            b.emit_op(P.TextOp("during-handshake"))
            b.flush()
            return b.choose(("yes", "no"))

        worker = _worker(self, game_step, b.close, release_boot.set)
        _wait(lambda: b._seq >= 1, timeout=1.0)
        release_boot.set()

        snap = att.result(timeout=2.0)
        acc.result(timeout=2.0)
        ep = snap.controller_epoch
        self.assertEqual(snap.watermark_seq, 0)

        ev1 = f.receive(ep, timeout=0.5)
        self.assertIsInstance(ev1, P.RenderChunk)
        assert isinstance(ev1, P.RenderChunk)
        self.assertEqual(ev1.ops, (P.TextOp("during-handshake"),))

        ev2 = f.receive(ep, timeout=0.5)
        self.assertIsInstance(ev2, P.Choose)
        assert isinstance(ev2, P.Choose)
        self.assertEqual(ev2.controller_epoch, ep)
        self.assertTrue(f.submit(P.SubmitChoice(ep, ev2.request_id, "yes")))
        self.assertEqual(
            worker.result(timeout=1.0),
            P.SubmitChoice(ep, ev2.request_id, "yes"),
        )

    def test_failed_bootstrap_send_keeps_server_alive_for_next_client(
        self,
    ) -> None:
        """验证首连接写 bootstrap 失败且并发有事件发布时，拒绝坏连接且后续合法前端收到完整快照。"""
        b = P.IpcBackendPort(TOKEN, session_id="hs-fail")
        self.addCleanup(b.close)
        in_boot, release_boot = threading.Event(), threading.Event()
        attempt = 0

        def wrap(conn: socket.socket) -> socket.socket:
            nonlocal attempt
            attempt += 1
            if attempt == 1:

                def fail_send(_data: bytes) -> None:
                    in_boot.set()
                    release_boot.wait(timeout=2.0)
                    raise BrokenPipeError("simulated handshake drop")

                return cast(socket.socket, _HookSocket(conn, fail_send))
            return conn

        _hook_listener(self, b, wrap)
        acc = _worker(
            self, lambda: b.accept(timeout=2.0), b.close, release_boot.set
        )
        bad_f = P.IpcFrontendPort(b.host, b.port, connect_timeout=2.0)
        self.addCleanup(bad_f.close)
        bad_att = _worker(
            self,
            lambda: bad_f.attach(TOKEN),
            bad_f.close,
            b.close,
            release_boot.set,
        )
        self.assertTrue(in_boot.wait(timeout=1.0))

        def game_step() -> P.SubmitChoice:
            b.emit_op(P.TextOp("survives-reject"))
            b.flush()
            return b.choose(("ok",))

        worker = _worker(self, game_step, b.close, release_boot.set)
        _wait(lambda: b._seq >= 1, timeout=1.0)
        release_boot.set()

        with self.assertRaises(PermissionError):
            bad_att.result(timeout=2.0)
        _wait(lambda: b.rejected_handshakes == 1, timeout=1.0)

        good_f = P.IpcFrontendPort(b.host, b.port, connect_timeout=2.0)
        self.addCleanup(good_f.close)
        snap = good_f.attach(TOKEN)
        acc.result(timeout=2.0)
        ep = snap.controller_epoch
        assert isinstance(snap.pending_request, P.Choose)
        self.assertEqual(snap.pending_request.controller_epoch, ep)
        want = P.SubmitChoice(ep, snap.pending_request.request_id, "ok")
        self.assertTrue(good_f.submit(want))
        self.assertEqual(worker.result(timeout=1.0), want)

    def test_oob_diagnostics_not_stranded_after_skipped_drain(self) -> None:
        """验证写锁竞争或短暂不可写跳过排空后，已入队带外诊断在主线程等待期间仍能送达前端。"""
        b, f, s = _pair(self, oob=16)
        ep = s.controller_epoch
        waiter = _worker(self, lambda: b.pause(skippable=False), b.close)
        req = f.receive(ep, timeout=2.0)
        assert isinstance(req, P.Pause)

        with b._write_lock:
            t0 = time.monotonic()
            b.emit_diagnostic("warning", "contended-oob", source="race")
            self.assertLess(time.monotonic() - t0, 0.15)

        got: list[P.DiagnosticNotice] = []
        _wait(
            lambda: got.extend(f.drain_diagnostics(ep, 16)) is None
            and any(d.summary == "contended-oob" for d in got),
            timeout=0.5,
        )

        real_select = select.select
        skipped = False

        def flaky_select(*args: Any, **kwargs: Any) -> Any:
            nonlocal skipped
            if not skipped:
                skipped = True
                return ([], [], [])
            return real_select(*args, **kwargs)

        with mock.patch.object(select, "select", side_effect=flaky_select):
            t1 = time.monotonic()
            b.emit_diagnostic("warning", "backpressure-oob", source="bp")
            self.assertLess(time.monotonic() - t1, 0.15)
            _wait(
                lambda: got.extend(f.drain_diagnostics(ep, 16)) is None
                and any(d.summary == "backpressure-oob" for d in got),
                timeout=0.5,
            )

        self.assertTrue(f.submit(P.Continue(ep, req.request_id)))
        self.assertEqual(
            waiter.result(timeout=1.0), P.Continue(ep, req.request_id)
        )

    def test_handshake_bootstrap_error_closes_accepted_socket(self) -> None:
        """验证 _build_bootstrap_frame 抛 FrameTooLargeError 或 SessionCancelled 时不泄漏连接套接字。"""
        b1 = P.IpcBackendPort(TOKEN, max_frame_bytes=256, session_id="leak-big")
        self.addCleanup(b1.close)
        b1.emit_op(P.TextOp("x" * 400))
        b1.flush()
        accepted1: list[socket.socket] = []
        _hook_listener(self, b1, lambda c: (accepted1.append(c), c)[1])
        acc1 = _worker(self, lambda: b1.accept(timeout=2.0), b1.close)
        cli1 = socket.create_connection(b1.address, timeout=2.0)
        self.addCleanup(_ipc.shutdown_and_close, cli1)
        _send(cli1, P.HelloEnvelope(TOKEN, _CFG))

        with self.assertRaises(P.FrameTooLargeError):
            acc1.result(timeout=2.0)
        self.assertEqual(len(accepted1), 1)
        self.assertEqual(accepted1[0].fileno(), -1)
        cli1.settimeout(0.3)
        self.assertEqual(cli1.recv(16), b"")

        b2 = P.IpcBackendPort(TOKEN, session_id="leak-fin")
        self.addCleanup(b2.close)
        accepted2: list[socket.socket] = []
        got_conn = threading.Event()
        _hook_listener(
            self, b2, lambda c: (accepted2.append(c), got_conn.set(), c)[2]
        )
        acc2 = _worker(self, lambda: b2.accept(timeout=2.0), b2.close)
        cli2 = socket.create_connection(b2.address, timeout=2.0)
        self.addCleanup(_ipc.shutdown_and_close, cli2)
        self.assertTrue(got_conn.wait(timeout=1.0))
        b2.finish("normal")
        _send(cli2, P.HelloEnvelope(TOKEN, _CFG))

        with self.assertRaises(P.SessionCancelled):
            acc2.result(timeout=2.0)
        self.assertEqual(len(accepted2), 1)
        self.assertEqual(accepted2[0].fileno(), -1)
        cli2.settimeout(0.3)
        self.assertEqual(cli2.recv(16), b"")

    def _run_teardown_exit_race(self, trigger: str) -> None:
        b = P.IpcBackendPort(TOKEN, session_id=f"dup-{trigger}")
        self.addCleanup(b.close)
        in_exit, release_exit = threading.Event(), threading.Event()
        send_count = 0

        def on_sendall(_data: bytes) -> None:
            nonlocal send_count
            send_count += 1
            if send_count == 2:
                in_exit.set()
                release_exit.wait(timeout=2.0)

        _hook_listener(
            self, b, lambda c: cast(socket.socket, _HookSocket(c, on_sendall))
        )
        acc = _worker(
            self, lambda: b.accept(timeout=2.0), b.close, release_exit.set
        )
        cli, snap = _raw_attach(self, b.host, b.port)
        acc.result(timeout=2.0)

        fin = _worker(
            self,
            lambda: b.finish("normal", "slot_1"),
            b.close,
            release_exit.set,
        )
        self.assertTrue(in_exit.wait(timeout=1.0))

        closer: Future[None] | None = None
        if trigger == "close":
            closer = _worker(
                self, lambda: b.close("concurrent-close"), release_exit.set
            )
        else:
            _send(
                cli,
                P.ResponseEnvelope(
                    P.Cancel(snap.controller_epoch, "concurrent-cancel")
                ),
            )
        _wait(lambda: b._phase is Phase.CLOSED and b._sock is None, timeout=1.0)
        release_exit.set()

        fin.result(timeout=2.0)
        if closer is not None:
            closer.result(timeout=2.0)

        exits = [
            e.payload
            for e in _drain_envelopes(cli)
            if isinstance(e, P.EventEnvelope) and isinstance(e.payload, P.Exit)
        ]
        self.assertEqual(len(exits), 1)
        self.assertEqual(
            (exits[0].reason, exits[0].save_slot), ("normal", "slot_1")
        )

    def test_concurrent_teardown_and_finish_send_single_exit_frame(
        self,
    ) -> None:
        """验证 finish 写 Exit 期间并发 close 或 Cancel 在链路上仅写出一条 Exit 帧。"""
        for trigger in ("close", "cancel"):
            with self.subTest(trigger=trigger):
                self._run_teardown_exit_race(trigger)
