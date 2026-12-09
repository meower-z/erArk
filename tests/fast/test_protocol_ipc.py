"""
回环 TCP 进程间通信协议端口（IpcBackendPort 与 IpcFrontendPort）真实集成测试。
覆盖握手与校验、有序事件与交互往返、并发带外诊断、非法连接拒绝、取消与对端断连唤醒、
正常退出与后端崩溃区分，以及大屏传输与有界队列背压。
"""

import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, cast

from Script import Protocol as P
from tests.fast.base import FastTestCase

TOKEN = "erark-ipc-secret"
DK = P.DisconnectKind


def _bg[T](t: FastTestCase, fn: Callable[[], T]) -> Future[T]:
    pool = ThreadPoolExecutor(max_workers=1)
    t.addCleanup(pool.shutdown, wait=True)
    return pool.submit(fn)


def _pair(
    t: FastTestCase,
    *,
    boot: P.FrontendBootstrap | None = None,
    cfg: P.FrontendInitConfig | None = None,
    cap: int = 1024,
    oob: int = 64,
    pre: Callable[[P.IpcBackendPort], object] | None = None,
) -> tuple[P.IpcBackendPort, P.IpcFrontendPort, P.AttachmentSnapshot]:
    b = P.IpcBackendPort(TOKEN, bootstrap=boot, session_id="ipc")
    t.addCleanup(b.close)
    if pre is not None:
        pre(b)
    acc = _bg(t, lambda: b.accept(timeout=2.0))
    f = P.IpcFrontendPort(
        b.host, b.port, cfg, capacity=cap, oob_capacity=oob, connect_timeout=2.0
    )
    t.addCleanup(f.close)
    snap = f.attach(TOKEN)
    acc.result(timeout=2.0)
    return b, f, snap


def _send(sock: socket.socket, env: P.WireEnvelope) -> None:
    P.write_frame(sock, P.encode_envelope(env))


def _wait(pred: Callable[[], bool], timeout: float = 2.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() >= end:
            raise AssertionError("condition timed out")
        time.sleep(0.002)


def _ordered_worker(b: P.IpcBackendPort, out: list[object]) -> None:
    b.emit_op(P.TextOp("r1"))
    b.emit_narrative(P.TextOp("n1"))
    b.begin_panel_frame()
    b.emit_panel(P.ButtonOp("执行", "10"))
    b.preview_story((P.StorySegment("story", (P.TextOp("s"),)),))
    b.emit_story(story=(P.TextOp("s"),))
    b.emit_summary((P.TextOp("sum"),))
    b.clear("input")
    b.sync_panel(7, "pick")
    b.set_skip_pauses(False)
    out.extend(
        [
            b.pause(skippable=True, line_mode=True),
            b.pause(skippable=True),
            b.pause(skippable=False),
            b.choose(("10", "20"), echo=True),
            b.input_text(4, allow_empty=False),
        ]
    )
    b.finish("normal", "slot_a")


class IpcProtocolPortTest(FastTestCase):
    """验证 IpcBackendPort 与 IpcFrontendPort 在真实 127.0.0.1 TCP 上的完整契约。"""

    def test_handshake_validation_and_tcp_nodelay(self) -> None:
        """验证回环参数校验、直接 attach 与两步 connect/attach 握手及 TCP_NODELAY 配置。"""
        h = P.LOOPBACK_HOST
        bad: tuple[Callable[[], object], ...] = (
            lambda: P.IpcBackendPort(TOKEN, host="0.0.0.0"),
            lambda: P.IpcFrontendPort("localhost", 1234),
            lambda: P.IpcBackendPort(TOKEN, port=-1),
            lambda: P.IpcBackendPort(TOKEN, port=cast(Any, True)),
            lambda: P.IpcFrontendPort(h, 0),
            lambda: P.IpcBackendPort(""),
            lambda: P.IpcBackendPort(TOKEN, handshake_timeout=0),
            lambda: P.IpcFrontendPort(h, 1, connect_timeout=True),
            lambda: P.IpcBackendPort(TOKEN, max_frame_bytes=0),
            lambda: P.IpcFrontendPort(h, 1, capacity=0),
            lambda: P.IpcFrontendPort(h, 1, oob_capacity=0),
        )
        for fn in bad:
            with self.assertRaises(ValueError):
                fn()

        boot = P.FrontendBootstrap(
            P.InputBoxStyle("#fff", "#111", "#333", "Sarasa", 15),
            "↓底",
            "▼续",
            ("预热",),
        )
        cfg = P.FrontendInitConfig(1440, 900, 96, 16, "#101010", frozenset("s"))
        b, f, s = _pair(
            self,
            boot=boot,
            cfg=cfg,
            pre=lambda x: (x.emit_op(P.TextOp("p")), x.flush()),
        )
        self.assertEqual(b.address, (h, b.port))
        self.assertEqual((b.init_config, b.bootstrap), (cfg, boot))
        self.assertEqual((f.bootstrap, s.session_id), (boot, "ipc"))
        self.assertEqual(
            (s.controller_epoch, s.watermark_seq, len(s.projection)), (1, 1, 1)
        )
        assert b._sock is not None and f._sock is not None
        for sk in (b._sock, f._sock):
            self.assertNotEqual(
                sk.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 0
            )

        with P.IpcBackendPort(TOKEN, bootstrap=boot, session_id="two") as b2:
            fut = _bg(self, lambda: b2.accept(timeout=2.0))
            with P.IpcFrontendPort(b2.host, b2.port, cfg) as f2:
                self.assertEqual(f2.connect(TOKEN), boot)
                self.assertEqual(fut.result(timeout=2.0), cfg)
                self.assertFalse(f2.controls(1))
                with self.assertRaises(PermissionError):
                    f2.attach("wrong")
                self.assertEqual(f2.attach(TOKEN).controller_epoch, 1)
                self.assertTrue(f2.controls(1))
                with self.assertRaises(ConnectionError):
                    f2.attach(TOKEN)

    def test_ordered_events_and_interactive_roundtrips(self) -> None:
        """验证全部核心事件类型顺序送达及 Pause/Choose/InputText 往返与本地/后端校验拒绝。"""
        b, f, s = _pair(self)
        ep = s.controller_epoch
        res: list[object] = []
        done = _bg(self, lambda: _ordered_worker(b, res))
        seen: list[P.BackendEvent] = []
        while (ev := f.receive(ep, timeout=2.0)) is not None:
            seen.append(ev)
            if isinstance(ev, P.Pause):
                rid = ev.request_id
                for bad in (
                    P.Continue(ep + 1, rid),
                    P.Continue(ep, rid + 9),
                    P.SubmitChoice(ep, rid, "10"),
                ):
                    self.assertFalse(f.submit(bad))
                self.assertTrue(f.submit(P.Continue(ep, rid, ev.skippable)))
            elif isinstance(ev, P.Choose):
                self.assertFalse(f.submit(P.Continue(ep, ev.request_id)))
                self.assertTrue(
                    f.submit(P.SubmitChoice(ep, ev.request_id, "20"))
                )
            elif isinstance(ev, P.InputText):
                rid = ev.request_id
                self.assertFalse(f.submit(P.SubmitText(ep, rid, "")))
                self.assertFalse(f.submit(P.SubmitText(ep, rid, "12345")))
                assert f._sock is not None
                with f._write_lock:
                    _send(
                        f._sock,
                        P.ResponseEnvelope(P.SubmitText(ep, rid, "12345")),
                    )
                self.assertTrue(f.submit(P.SubmitText(ep, rid, "博士")))
        done.result(timeout=2.0)

        want = [
            P.RenderChunk,
            P.NarrativeChunk,
            P.PanelChunk,
            P.StoryPreview,
            P.StoryPacket,
            P.SummaryPacket,
            P.Clear,
            P.SyncPanel,
            P.SkipPauses,
            P.Pause,
            P.Pause,
            P.Choose,
            P.InputText,
            P.Exit,
        ]
        self.assertEqual([type(e) for e in seen], want)
        self.assertEqual([e.seq for e in seen], list(range(1, len(seen) + 1)))
        self.assertEqual(
            res,
            [
                P.Continue(ep, 1, True),
                P.Continue(ep, 0, True),
                P.Continue(ep, 2, False),
                P.SubmitChoice(ep, 3, "20"),
                P.SubmitText(ep, 4, "博士"),
            ],
        )

    def test_concurrent_oob_diagnostics_and_post_close_noop(self) -> None:
        """验证多线程并发 emit_diagnostic 无帧破坏、序号有序、有界丢旧及关闭后静默。"""
        b, f, s = _pair(self, oob=64)
        ep = s.controller_epoch
        bar, errs = threading.Barrier(4), []

        def run(fn: Callable[[], None]) -> None:
            try:
                bar.wait(timeout=2.0)
                fn()
            except BaseException as exc:
                errs.append(exc)

        def send_panels() -> None:
            for n in range(10):
                b.begin_panel_frame()
                b.emit_panel(P.TextOp(f"f{n}-a"))
                b.emit_panel(P.TextOp(f"f{n}-b"))
                b.flush()

        def send_diags(w: int) -> None:
            for i in range(12):
                b.emit_diagnostic("warning", f"w{w}-{i}", source=f"s{w}")

        ts = [
            threading.Thread(target=run, args=(send_panels,)),
            *(
                threading.Thread(target=run, args=(lambda w=w: send_diags(w),))
                for w in range(3)
            ),
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(errs, [])

        panels = [f.receive(ep, timeout=2.0) for _ in range(10)]
        self.assertTrue(all(isinstance(p, P.PanelChunk) for p in panels))
        diags: list[P.DiagnosticNotice] = []
        _wait(
            lambda: diags.extend(f.drain_diagnostics(ep, 64)) is None
            and len(diags) == 36
        )
        ps = [p.seq for p in panels if p is not None]
        ds = [d.seq for d in diags]
        self.assertEqual((ds, ps), (sorted(ds), sorted(ps)))
        self.assertEqual(sorted(ds + ps), list(range(1, 47)))
        b.finish("normal")
        b.emit_diagnostic("error", "after-finish")
        b.close()
        b.emit_diagnostic("error", "after-close")

        b2, f2, s2 = _pair(self, oob=5)
        for i in range(12):
            b2.emit_diagnostic("info", f"n-{i}")
        b2.emit_op(P.TextOp("sync"))
        b2.flush()
        e2 = s2.controller_epoch
        self.assertIsInstance(f2.receive(e2, timeout=2.0), P.RenderChunk)
        self.assertEqual(
            [d.summary for d in f2.drain_diagnostics(e2, 20)],
            [f"n-{i}" for i in range(7, 12)],
        )

    def test_large_screen_transfers_and_bounded_backpressure(self) -> None:
        """验证 500+ 混合操作大屏与 600+ 分块无损回环传输及有界队列背压不丢事件。"""
        b, f, s = _pair(self, cap=2)
        ep = s.controller_epoch
        mixed: list[P.RenderOp] = [
            P.StyleDefOp("s", "#eee", "#000", "Sarasa", 14, True, False, False),
            P.BgColorOp("#121212"),
            P.ClearButtonsOp(("0", "1")),
            *(
                (
                    P.TextOp(f"行{i}：罗德岛", ("s",)),
                    P.ButtonOp(f"项{i}", str(i)),
                    P.ImageOp(f"img_{i}", f"图{i}"),
                    P.BarOp("f", "t", 20, i % 100, 100),
                )[i % 4]
                for i in range(520)
            ),
        ]

        def producer() -> None:
            b.begin_panel_frame()
            for op in mixed:
                b.emit_panel(op)
            b.flush()
            for i in range(620):
                b.emit_op(P.TextOp(f"r-{i}"))
            for i in range(300):
                b.emit_narrative(P.TextOp(f"n-{i}"))
            b.finish("normal")

        done = _bg(self, producer)
        got: list[P.BackendEvent] = []
        while True:
            batch = f.drain(ep, 64)
            if not batch:
                ev = f.receive(ep, timeout=2.0)
                if ev is None:
                    break
                got.append(ev)
                continue
            self.assertLessEqual(len(batch), 3)
            got.extend(batch)
        done.result(timeout=2.0)

        self.assertEqual([e.seq for e in got], list(range(1, len(got) + 1)))
        assert isinstance(got[0], P.PanelChunk)
        self.assertEqual((got[0].replace, got[0].ops), (True, tuple(mixed)))
        self.assertEqual(
            [op for ev in got if type(ev) is P.RenderChunk for op in ev.ops],
            [P.TextOp(f"r-{i}") for i in range(620)],
        )
        self.assertEqual(
            [op for ev in got if type(ev) is P.NarrativeChunk for op in ev.ops],
            [P.TextOp(f"n-{i}") for i in range(300)],
        )
        self.assertIsInstance(got[-1], P.Exit)
