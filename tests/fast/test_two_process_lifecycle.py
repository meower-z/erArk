"""
双进程回环 IPC 生命周期单元测试：使用轻量 `-c` 假后端子进程快速验证
启动信封、就绪通告与伪造拒绝、正常退出、关窗取消、卡死分级终止、早退报错、
会话中途崩溃、Linux PR_SET_PDEATHSIG 防孤儿以及 Windows 标志与 Job Object 布局。
"""

import ctypes
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from Script import Protocol as P
from Script.Protocol import _os_process as OP
from Script.Protocol import ipc_process as IP
from tests.fast.base import FastTestCase
from tests.world import ROOT

_CFG = P.FrontendInitConfig(1024, 600, 80, 14, "#000000")

_HDR = (
    "from Script.Protocol import ("
    "IpcBackendPort, LOOPBACK_HOST, SessionCancelled, TextOp, write_frame)\n"
    "from Script.Protocol.ipc_process import ("
    "announce_ready, install_parent_death_signal, read_startup_envelope)\n"
)

_FAKE_CLEAN = _HDR + """
env = read_startup_envelope()
assert install_parent_death_signal(env.parent_pid)
with IpcBackendPort(env.auth_token, host=LOOPBACK_HOST, port=0) as port:
    announce_ready(env, port.host, port.port)
    port.accept(timeout=5.0)
    port.emit_op(TextOp("hello"))
    assert port.choose(("1", "2")).raw_value == "1"
    port.finish("normal")
"""

_FAKE_CANCEL = _HDR + """
env = read_startup_envelope()
assert install_parent_death_signal(env.parent_pid)
try:
    with IpcBackendPort(env.auth_token, host=LOOPBACK_HOST, port=0) as port:
        announce_ready(env, port.host, port.port)
        port.accept(timeout=5.0)
        port.choose(("1",))
except SessionCancelled:
    pass
"""

_FAKE_STUCK = _HDR + """
import signal, time
if hasattr(signal, "SIGTERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
env = read_startup_envelope()
with IpcBackendPort(env.auth_token, host=LOOPBACK_HOST, port=0) as port:
    announce_ready(env, port.host, port.port)
    for _ in range(200):
        time.sleep(0.05)
"""

_FAKE_CRASH_MID = _HDR + """
import os
env = read_startup_envelope()
with IpcBackendPort(env.auth_token, host=LOOPBACK_HOST, port=0) as port:
    announce_ready(env, port.host, port.port)
    port.accept(timeout=5.0)
    port.emit_op(TextOp("before-crash"))
    port.pause(skippable=False)
    os._exit(2)
"""

_FAKE_SPOOF = _HDR + """
import json, socket
env = read_startup_envelope()
with IpcBackendPort(env.auth_token, host=LOOPBACK_HOST, port=0) as port:
    bad = (
        json.dumps({"nonce": "wrong", "host": LOOPBACK_HOST, "port": port.port}).encode(),
        b"{bad-json",
    )
    for payload in bad:
        with socket.create_connection((env.ready_host, env.ready_port), timeout=2.0) as s:
            write_frame(s, payload)
    announce_ready(env, port.host, port.port)
    port.accept(timeout=5.0)
    port.finish("normal")
"""

_FAKE_SECRETS = _HDR + """
import os, sys
env = read_startup_envelope()
leaked = any(
    s in item
    for s in (env.auth_token, env.ready_nonce)
    for item in (*sys.argv, *os.environ.keys(), *os.environ.values())
)
if leaked:
    sys.exit(99)
with IpcBackendPort(env.auth_token, host=LOOPBACK_HOST, port=0) as port:
    announce_ready(env, port.host, port.port)
    port.accept(timeout=5.0)
    port.emit_op(TextOp("secrets-clean"))
    port.finish("normal")
"""

_P2_ORPHAN = """
import os, signal, sys, time
from Script.Protocol.ipc_process import install_parent_death_signal
parent_pid = int(sys.stdin.readline().strip())
if not install_parent_death_signal(parent_pid, signal.SIGTERM):
    sys.exit(1)
sys.stdout.write(f"{os.getpid()}\\n")
sys.stdout.flush()
for _ in range(200):
    time.sleep(0.05)
"""

_P1_ORPHAN = """
import os, subprocess, sys, time
child_code = sys.stdin.read()
child = subprocess.Popen(
    [sys.executable, "-c", child_code],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
    text=True,
)
assert child.stdin is not None and child.stdout is not None
child.stdin.write(f"{os.getpid()}\\n")
child.stdin.close()
line = child.stdout.readline().strip()
sys.stdout.write(f"{line}\\n")
sys.stdout.flush()
for _ in range(200):
    time.sleep(0.05)
"""


def _pid_alive(pid: int) -> bool:
    if sys.platform.startswith("linux"):
        stat = Path(f"/proc/{pid}/stat")
        try:
            text = stat.read_text(encoding="ascii", errors="ignore")
        except OSError:
            return False
        pos = text.rfind(")")
        if pos != -1 and text[pos + 2 : pos + 3] == "Z":
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _cmd(script: str) -> list[str]:
    return [sys.executable, "-c", script]


class TwoProcessLifecycleTest(FastTestCase):
    """验证双进程回环 IPC 的启动、通信、退出分类、故障处理与跨平台防孤儿保证。"""

    def test_clean_startup_exchange_and_normal_exit(self) -> None:
        """验证正常启动、事件与响应交互、clean Exit 退出分类及无残留子进程。"""
        with IP.BackendProcess() as backend:
            self.assertIs(backend.phase, IP.ProcessPhase.IDLE)
            ann = backend.start(
                _cmd(_FAKE_CLEAN), cwd=ROOT, startup_timeout=5.0
            )
            self.assertIs(backend.phase, IP.ProcessPhase.READY)
            self.assertEqual(backend.ready_address, (ann.host, ann.port))
            pid = backend.pid
            assert pid is not None
            port, _boot = backend.connect_frontend(_CFG, connect_timeout=5.0)
            with port:
                ep = port.attach(backend.auth_token).controller_epoch
                ev1 = port.receive(ep, timeout=2.0)
                self.assertIsInstance(ev1, P.RenderChunk)
                req = port.receive(ep, timeout=2.0)
                self.assertIsInstance(req, P.Choose)
                assert isinstance(req, P.Choose)
                self.assertTrue(
                    port.submit(P.SubmitChoice(ep, req.request_id, "1"))
                )
                ex = port.receive(ep, timeout=2.0)
                self.assertIsInstance(ex, P.Exit)
                assert isinstance(ex, P.Exit)
                self.assertEqual(ex.reason, "normal")
            rc = backend.shutdown(grace_seconds=2.0)
            self.assertEqual(rc, 0)
            self.assertIs(backend.phase, IP.ProcessPhase.STOPPED)
            self.assertEqual(
                IP.classify_session_outcome(port, rc),
                IP.SessionOutcome("clean_exit", 0, 0, ""),
            )
            self.assertFalse(_pid_alive(pid))

    def test_user_window_close_cancel_and_detach(self) -> None:
        """验证用户关窗提交 Cancel 并 detach 后后端干净退出且分类为 window_closed。"""
        with IP.BackendProcess() as backend:
            backend.start(_cmd(_FAKE_CANCEL), cwd=ROOT, startup_timeout=5.0)
            pid = backend.pid
            assert pid is not None
            port, _boot = backend.connect_frontend(_CFG, connect_timeout=5.0)
            with port:
                ep = port.attach(backend.auth_token).controller_epoch
                self.assertIsInstance(port.receive(ep, timeout=2.0), P.Choose)
                port.submit(P.Cancel(ep, "window closed"))
                port.detach(ep)
            rc = backend.shutdown(grace_seconds=2.0)
            self.assertEqual(rc, 0)
            self.assertEqual(
                IP.classify_session_outcome(port, rc, user_closed=True),
                IP.SessionOutcome("window_closed", 0, 0, ""),
            )
            self.assertFalse(_pid_alive(pid))

    def test_stuck_backend_escalates_shutdown_and_is_idempotent(self) -> None:
        """验证忽略 SIGTERM 的卡死后端在 shutdown 中升级至 kill 回收且重复调用幂等。"""
        backend = IP.BackendProcess()
        self.addCleanup(
            backend.shutdown, grace_seconds=0.0, terminate_seconds=0.2
        )
        backend.start(_cmd(_FAKE_STUCK), cwd=ROOT, startup_timeout=5.0)
        pid = backend.pid
        assert pid is not None
        rc = backend.shutdown(grace_seconds=0.05, terminate_seconds=0.1)
        self.assertIsNotNone(rc)
        self.assertNotEqual(rc, 0)
        self.assertIs(backend.phase, IP.ProcessPhase.STOPPED)
        self.assertEqual(backend.shutdown(), rc)
        self.assertFalse(_pid_alive(pid))

    def test_backend_crash_before_ready_fails_fast(self) -> None:
        """验证后端在发送就绪通告前退出时快速抛出带准确 returncode 的 BackendStartupError。"""
        backend = IP.BackendProcess()
        t0 = time.monotonic()
        with self.assertRaises(IP.BackendStartupError) as ctx:
            backend.start(
                _cmd("import sys; sys.exit(42)"),
                cwd=ROOT,
                startup_timeout=5.0,
            )
        self.assertLess(time.monotonic() - t0, 0.8)
        self.assertEqual(ctx.exception.returncode, 42)
        self.assertEqual(backend.returncode, 42)
        self.assertIs(backend.phase, IP.ProcessPhase.STOPPED)

    def test_backend_unexpected_crash_mid_session(self) -> None:
        """验证后端会话中途 os._exit(2) 后前端识别异常断连并分类为 backend_crashed。"""
        with IP.BackendProcess() as backend:
            backend.start(_cmd(_FAKE_CRASH_MID), cwd=ROOT, startup_timeout=5.0)
            port, _boot = backend.connect_frontend(_CFG, connect_timeout=5.0)
            with port:
                ep = port.attach(backend.auth_token).controller_epoch
                self.assertIsInstance(
                    port.receive(ep, timeout=2.0), P.RenderChunk
                )
                pause = port.receive(ep, timeout=2.0)
                self.assertIsInstance(pause, P.Pause)
                assert isinstance(pause, P.Pause)
                self.assertTrue(port.submit(P.Continue(ep, pause.request_id)))
                self.assertIsNone(port.receive(ep, timeout=2.0))
                self.assertTrue(port.peer_disconnected_unexpectedly)
                self.assertIn(
                    port.disconnect_kind,
                    (
                        P.DisconnectKind.PEER_EOF,
                        P.DisconnectKind.TRANSPORT_ERROR,
                    ),
                )
            rc = backend.shutdown(grace_seconds=2.0)
            self.assertEqual(rc, 2)
            outcome = IP.classify_session_outcome(port, rc)
            self.assertEqual(
                (outcome.kind, outcome.exit_code, outcome.backend_returncode),
                ("backend_crashed", 1, 2),
            )
            self.assertTrue(outcome.detail)

    def test_spoofed_ready_connection_rejected_while_real_child_succeeds(
        self,
    ) -> None:
        """验证伪造 nonce 或畸形就绪帧被静默拒绝，真实子进程随后通告并正常完成握手。"""
        with IP.BackendProcess() as backend:
            backend.start(_cmd(_FAKE_SPOOF), cwd=ROOT, startup_timeout=5.0)
            port, _boot = backend.connect_frontend(_CFG, connect_timeout=5.0)
            with port:
                ep = port.attach(backend.auth_token).controller_epoch
                self.assertIsInstance(port.receive(ep, timeout=2.0), P.Exit)
            self.assertEqual(backend.shutdown(grace_seconds=2.0), 0)

    def test_linux_pdeathsig_kills_grandchild_when_parent_sigkilled(
        self,
    ) -> None:
        """在 Linux 上验证中间父进程被 SIGKILL 后，注册 PR_SET_PDEATHSIG 的孙进程自动退出。"""
        if not sys.platform.startswith("linux"):
            self.skipTest("PR_SET_PDEATHSIG is Linux-specific")
        p1 = subprocess.Popen(
            _cmd(_P1_ORPHAN),
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        p2_pid: int | None = None

        def _cleanup() -> None:
            if p1.poll() is None:
                p1.kill()
                p1.wait(timeout=1.0)
            if p2_pid is not None and _pid_alive(p2_pid):
                try:
                    os.kill(p2_pid, signal.SIGKILL)
                except OSError:
                    pass

        self.addCleanup(_cleanup)
        assert p1.stdin is not None and p1.stdout is not None
        p1.stdin.write(_P2_ORPHAN)
        p1.stdin.close()
        line = p1.stdout.readline().strip()
        p2_pid = int(line)
        self.assertTrue(_pid_alive(p2_pid))
        os.kill(p1.pid, signal.SIGKILL)
        p1.wait(timeout=1.0)
        deadline = time.monotonic() + 0.5
        while _pid_alive(p2_pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(_pid_alive(p2_pid))

    def test_windows_creation_flags_and_job_object_layout(self) -> None:
        """验证跨平台 Windows 创建标志计算、Win32 Job Object 结构体精确字节大小与非零退出分类。"""
        self.assertEqual(
            IP.windows_creation_flags(platform="win32", has_console=False),
            IP.CREATE_NO_WINDOW,
        )
        self.assertEqual(
            IP.windows_creation_flags(platform="win32", has_console=True), 0
        )
        self.assertEqual(
            IP.windows_creation_flags(platform="linux", has_console=False), 0
        )
        self.assertEqual(ctypes.sizeof(OP.IO_COUNTERS), 48)
        is_64 = ctypes.sizeof(ctypes.c_size_t) == 8
        self.assertEqual(
            ctypes.sizeof(OP.JOBOBJECT_BASIC_LIMIT_INFORMATION),
            64 if is_64 else 48,
        )
        self.assertEqual(
            ctypes.sizeof(OP.JOBOBJECT_EXTENDED_LIMIT_INFORMATION),
            144 if is_64 else 112,
        )
        info = OP.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            OP.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        self.assertEqual(info.BasicLimitInformation.LimitFlags, 0x2000)
        fake_port = mock.Mock(spec=P.IpcFrontendPort)
        fake_port.peer_disconnected_unexpectedly = False
        fake_port.disconnect_kind = P.DisconnectKind.CLEAN_EXIT
        fake_port.exit_event = P.Exit("s", 1, "normal")
        outcome = IP.classify_session_outcome(fake_port, 3)
        self.assertEqual(
            (outcome.kind, outcome.exit_code), ("backend_crashed", 1)
        )
        fake_port.exit_event = P.Exit("s", 1, "cancelled")
        closed = IP.classify_session_outcome(fake_port, -15, user_closed=True)
        self.assertEqual((closed.kind, closed.exit_code), ("window_closed", 0))

    def test_startup_envelope_passes_zero_secrets_in_argv_or_env(self) -> None:
        """验证 auth_token 与 ready_nonce 仅经 stdin 传递，绝不出现在子进程 argv 或环境变量中。"""
        with IP.BackendProcess() as backend:
            backend.start(_cmd(_FAKE_SECRETS), cwd=ROOT, startup_timeout=5.0)
            self.assertEqual(len(backend.auth_token), 64)
            port, _boot = backend.connect_frontend(_CFG, connect_timeout=5.0)
            with port:
                ep = port.attach(backend.auth_token).controller_epoch
                ev = port.receive(ep, timeout=2.0)
                self.assertIsInstance(ev, P.RenderChunk)
                assert isinstance(ev, P.RenderChunk)
                self.assertEqual(ev.ops, (P.TextOp("secrets-clean"),))
                self.assertIsInstance(port.receive(ep, timeout=2.0), P.Exit)
            self.assertEqual(backend.shutdown(grace_seconds=2.0), 0)
