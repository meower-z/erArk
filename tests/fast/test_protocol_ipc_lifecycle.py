"""
回环 TCP 进程间通信协议端口（IpcBackendPort 与 IpcFrontendPort）生命周期与故障隔离测试。
覆盖非法令牌与畸形握手拒绝、超时与错误引导帧、取消与对端断连唤醒，以及正常退出与后端崩溃区分。
"""

import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

from Script import Protocol as P
from tests.fast.base import FastTestCase
from tests.fast.test_protocol_ipc import (
    DK,
    TOKEN,
    _bg,
    _pair,
    _send,
    _wait,
)


def _raw_srv(
    t: FastTestCase, handler: Callable[[socket.socket], None]
) -> tuple[int, Future[None]]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    t.addCleanup(srv.close)
    srv.bind((P.LOOPBACK_HOST, 0))
    srv.listen(4)
    return int(srv.getsockname()[1]), _bg(t, lambda: handler(srv))


def _bad_boot_srv(srv: socket.socket) -> None:
    bad_boot = P.encode_envelope(
        P.BootstrapEnvelope(P.FrontendBootstrap(), None)
    )
    for payload in (b"{broken", bad_boot):
        conn, _ = srv.accept()
        with conn:
            P.read_frame(conn)
            P.write_frame(conn, payload)


def _crash_srv(
    srv: socket.socket, gate: threading.Event, corrupt: bool
) -> None:
    conn, _ = srv.accept()
    with conn:
        P.read_frame(conn)
        snap = P.AttachmentSnapshot("c", 1, 0, (), None, False)
        _send(conn, P.BootstrapEnvelope(P.FrontendBootstrap(), snap))
        _send(conn, P.EventEnvelope(P.RenderChunk("c", 1, (P.TextOp("ok"),))))
        gate.wait(timeout=2.0)
        if corrupt:
            P.write_frame(conn, b"{bad")


class IpcProtocolLifecycleTest(FastTestCase):
    """验证回环 IPC 端口在拒绝握手、取消中断、对端 EOF 及后端异常崩溃下的清理与状态区分。"""

    def test_handshake_rejection_and_timeout_keep_server_alive(self) -> None:
        """验证非法令牌、畸形握手帧被拒绝后服务端继续存活，以及超时与错误服务端帧处理。"""
        b = P.IpcBackendPort(TOKEN, handshake_timeout=0.5)
        self.addCleanup(b.close)
        with self.assertRaises(TimeoutError):
            b.accept(timeout=0.05)

        acc = _bg(self, lambda: b.accept(timeout=3.0))
        for tok in ("wrong", ""):
            with P.IpcFrontendPort(b.host, b.port) as bad_c:
                with self.assertRaises(PermissionError):
                    bad_c.connect(tok)

        cfg = P.FrontendInitConfig(800, 600, 80, 14, "#000")
        raws: tuple[Callable[[socket.socket], None], ...] = (
            lambda s: s.sendall(b"\x00\x00\x00\x08abc"),
            lambda s: P.write_frame(s, b"{not-json"),
            lambda s: _send(s, P.EventEnvelope(P.Clear("s", 1, "input"))),
            lambda s: _send(s, P.HelloEnvelope(TOKEN, cfg, 99)),
            lambda s: P.write_frame(
                s,
                (
                    '{"envelope":"hello","protocol_version":1,'
                    '"token":"\\ud800","config":{"type":"FrontendInitConfig",'
                    '"window_width":800,"window_height":600,"text_width":80,'
                    '"font_size":14,"background":"#000","capabilities":[]}}'
                ).encode("ascii"),
            ),
        )
        for fn in raws:
            with socket.create_connection(b.address, timeout=1.0) as sk:
                fn(sk)
                sk.shutdown(socket.SHUT_WR)
                self.assertEqual(sk.recv(16), b"")

        _wait(lambda: b.rejected_handshakes == 7)
        with P.IpcFrontendPort(b.host, b.port) as good:
            self.assertEqual(good.attach(TOKEN).controller_epoch, 1)
            self.assertIsNotNone(acc.result(timeout=2.0))

        port, done = _raw_srv(self, _bad_boot_srv)
        for _ in range(2):
            with P.IpcFrontendPort(P.LOOPBACK_HOST, port) as bf:
                with self.assertRaises(P.IpcHandshakeError):
                    bf.connect(TOKEN)
        done.result(timeout=2.0)

    def test_cancellation_and_peer_eof_wakeups(self) -> None:
        """验证前端 Cancel、后端 close 及前端意外 EOF 均立即唤醒等待中的后端与前端。"""
        cases: tuple[
            tuple[
                Callable[[P.IpcBackendPort], object],
                type[P.BackendEvent],
                Callable[[P.IpcBackendPort, P.IpcFrontendPort, int], object],
                str,
                bool,
            ],
            ...,
        ] = (
            (
                lambda b: b.choose(("1",)),
                P.Choose,
                lambda _b, f, e: f.submit(P.Cancel(e, "user")),
                "user",
                True,
            ),
            (
                lambda b: b.input_text(8),
                P.InputText,
                lambda b, _f, _e: b.close("srv"),
                "srv",
                True,
            ),
            (
                lambda b: b.pause(skippable=False),
                P.Pause,
                lambda _b, f, _e: f.close(),
                "peer disconnected",
                False,
            ),
        )
        for ask, req_cls, trigger, reason, expect_exit in cases:
            with self.subTest(reason=reason):
                b, f, s = _pair(self)
                ep = s.controller_epoch
                w = _bg(self, lambda bk=b, fn=ask: fn(bk))
                self.assertIsInstance(f.receive(ep, timeout=2.0), req_cls)
                trigger(b, f, ep)
                with self.assertRaises(P.SessionCancelled) as ctx:
                    w.result(timeout=2.0)
                self.assertEqual(str(ctx.exception), reason)
                if expect_exit:
                    ex = f.receive(ep, timeout=2.0)
                    assert isinstance(ex, P.Exit)
                    self.assertEqual(
                        (ex.reason, f.disconnect_kind),
                        ("cancelled", DK.CLEAN_EXIT),
                    )
                    self.assertFalse(f.peer_disconnected_unexpectedly)

        b4 = P.IpcBackendPort(TOKEN)
        self.addCleanup(b4.close)
        w4 = _bg(self, lambda: b4.accept(timeout=2.0))
        time.sleep(0.02)
        b4.close("abort")
        with self.assertRaises(P.SessionCancelled):
            w4.result(timeout=2.0)

    def test_normal_exit_vs_unexpected_backend_crash(self) -> None:
        """验证正常 finish+close 与后端无 Exit 崩溃及协议错误在前端状态上的严格区分。"""
        b, f, s = _pair(self)
        ep = s.controller_epoch
        b.emit_op(P.TextOp("final"))
        b.finish("normal", save_slot="slot_7")
        b.close()

        self.assertIsInstance(f.receive(ep, timeout=2.0), P.RenderChunk)
        ex = f.receive(ep, timeout=2.0)
        want_ex = P.Exit("ipc", 2, "normal", "slot_7")
        self.assertEqual((ex, f.pending_exit(ep), f.exit_event), (want_ex,) * 3)
        self.assertEqual(
            (f.controls(ep), f.disconnect_kind), (True, DK.CLEAN_EXIT)
        )
        self.assertFalse(f.peer_disconnected_unexpectedly)
        t0 = time.monotonic()
        self.assertIsNone(f.receive(ep, timeout=1.0))
        self.assertLess(time.monotonic() - t0, 0.3)
        f.detach(ep)
        self.assertEqual((f.controls(ep), f.pending_exit(ep)), (False, None))

        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt):
                gate = threading.Event()
                port, done = _raw_srv(
                    self, lambda srv, g=gate, c=corrupt: _crash_srv(srv, g, c)
                )
                with P.IpcFrontendPort(P.LOOPBACK_HOST, port) as fc:
                    e = fc.attach(TOKEN).controller_epoch
                    self.assertIsInstance(
                        fc.receive(e, timeout=2.0), P.RenderChunk
                    )
                    rx = _bg(self, lambda fe=fc, ep_=e: fe.receive(ep_, 2.0))
                    gate.set()
                    self.assertIsNone(rx.result(timeout=2.0))
                    done.result(timeout=2.0)
                    self.assertFalse(fc.controls(e))
                    self.assertIsNone(fc.pending_exit(e))
                    self.assertTrue(fc.peer_disconnected_unexpectedly)
                    self.assertNotEqual(fc.disconnect_error, "")
                    want = (
                        (DK.PROTOCOL_ERROR,)
                        if corrupt
                        else (DK.PEER_EOF, DK.TRANSPORT_ERROR)
                    )
                    self.assertIn(fc.disconnect_kind, want)

    def test_oversized_submit_and_stalled_handshake_interrupt(self) -> None:
        """验证超限应答不破坏健康连接与挂起状态，以及慢速滴流握手受总时限约束且可被 close 中断。"""
        b = P.IpcBackendPort(TOKEN, max_frame_bytes=4096)
        self.addCleanup(b.close)
        acc = _bg(self, lambda: b.accept(timeout=2.0))
        f = P.IpcFrontendPort(b.host, b.port, max_frame_bytes=600)
        self.addCleanup(f.close)
        ep = f.attach(TOKEN).controller_epoch
        acc.result(timeout=2.0)

        w = _bg(self, lambda: b.input_text(800))
        req = f.receive(ep, timeout=2.0)
        assert isinstance(req, P.InputText)
        self.assertFalse(f.submit(P.SubmitText(ep, req.request_id, "x" * 700)))
        self.assertTrue(f.controls(ep))
        self.assertFalse(f.peer_disconnected_unexpectedly)
        self.assertTrue(f.submit(P.SubmitText(ep, req.request_id, "ok")))
        self.assertEqual(w.result(timeout=2.0), P.SubmitText(ep, 1, "ok"))

        b2 = P.IpcBackendPort(TOKEN, handshake_timeout=0.12)
        self.addCleanup(b2.close)
        acc2 = _bg(self, lambda: b2.accept(timeout=2.0))
        with socket.create_connection(b2.address, timeout=1.0) as trickle:
            trickle.sendall(b"\x00\x00\x01\x00")
            for _ in range(5):
                try:
                    trickle.sendall(b"a")
                except OSError:
                    break
                time.sleep(0.03)
        _wait(lambda: b2.rejected_handshakes == 1)
        with socket.create_connection(b2.address, timeout=1.0) as stall:
            stall.sendall(b"\x00\x00\x00\x20")
            time.sleep(0.02)
            b2.close("abort")
            with self.assertRaises(P.SessionCancelled):
                acc2.result(timeout=2.0)

    def test_oob_nonblocking_and_cancel_wakes_backpressured_deliver(
        self,
    ) -> None:
        """验证写锁阻塞背压时 emit_diagnostic 立即返回不阻塞，且 Cancel 能中断阻塞写并唤醒后端。"""
        b, f, s = _pair(self, cap=1)
        ep = s.controller_epoch
        big = P.TextOp("z" * 16384)
        stalled = threading.Event()

        def flood() -> None:
            for _ in range(256):
                b.emit_panel(big)
                stalled.set()
                b.flush()

        w = _bg(self, flood)
        self.assertTrue(stalled.wait(timeout=1.0))
        _wait(lambda: b._write_lock.locked())
        t0 = time.monotonic()
        b.emit_diagnostic("warning", "under-backpressure")
        self.assertLess(time.monotonic() - t0, 0.15)
        self.assertTrue(f.submit(P.Cancel(ep, "cancel-backpressure")))
        with self.assertRaises(P.SessionCancelled) as ctx:
            w.result(timeout=2.0)
        self.assertEqual(str(ctx.exception), "cancel-backpressure")
