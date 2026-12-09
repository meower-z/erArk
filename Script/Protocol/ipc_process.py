"""
双进程回环 IPC 的子进程生命周期管理、启动编排与会话结果分类模块。
仅依赖 Python 标准库与 Script.Protocol，不含任何前端或界面依赖。
"""

import enum
import math
import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from Script.Protocol import _ipc
from Script.Protocol import messages as _m
from Script.Protocol._os_process import (
    CREATE_NO_WINDOW,
    _WindowsJobObject,
    install_parent_death_signal,
    windows_creation_flags,
)
from Script.Protocol._process_wire import (
    ReadyAnnouncement,
    StartupEnvelope,
    announce_ready,
    encode_startup_envelope,
    read_ready_announcement,
    read_startup_envelope,
)
from Script.Protocol.bootstrap import FrontendBootstrap
from Script.Protocol.ipc_frontend import IpcFrontendPort

_POLL_SLICE: float = 0.05
_CONN_TIMEOUT: float = 1.0

type OutcomeKind = Literal[
    "clean_exit",
    "window_closed",
    "startup_failed",
    "handshake_failed",
    "backend_crashed",
]


class ProcessPhase(enum.Enum):
    """后端子进程生命周期状态枚举。"""

    IDLE = "idle"
    STARTING = "starting"
    READY = "ready"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    """双进程会话结束后的统一分类结果，汇总退出类别、前端退出码、后端返回码与诊断信息。"""

    kind: OutcomeKind
    exit_code: int
    backend_returncode: int | None
    detail: str


class BackendStartupError(RuntimeError):
    """后端子进程启动失败、提前退出或等待就绪超时时抛出的异常，附带后端返回码。"""

    def __init__(self, message: str, *, returncode: int | None = None) -> None:
        """初始化启动异常消息及可选的后端子进程退出码。"""
        super().__init__(message)
        self.returncode: int | None = returncode


def _non_negative(value: float, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")
    return float(value)


def _wait_proc(proc: subprocess.Popen[bytes], timeout: float) -> int | None:
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


class BackendProcess:
    """管理后端子进程的拉起、stdin 启动信封派发、nonce 校验就绪通告、前端握手与分级回收。"""

    def __init__(self) -> None:
        """初始化处于 IDLE 阶段的后端子进程管理器。"""
        self._phase: ProcessPhase = ProcessPhase.IDLE
        self._proc: subprocess.Popen[bytes] | None = None
        self._job: _WindowsJobObject | None = None
        self._auth_token: str = ""
        self._ready: ReadyAnnouncement | None = None
        self._returncode: int | None = None

    @property
    def phase(self) -> ProcessPhase:
        """返回当前后端子进程生命周期阶段。"""
        return self._phase

    @property
    def pid(self) -> int | None:
        """返回后端子进程 PID，尚未启动时为 None。"""
        return None if self._proc is None else self._proc.pid

    @property
    def auth_token(self) -> str:
        """返回本次会话随机生成的 IPC 鉴权令牌，尚未启动时为空字符串。"""
        return self._auth_token

    @property
    def ready_address(self) -> tuple[str, int] | None:
        """返回已验证就绪的后端回环监听 (host, port)，未就绪时为 None。"""
        return (
            None
            if self._ready is None
            else (self._ready.host, self._ready.port)
        )

    @property
    def returncode(self) -> int | None:
        """查询并返回后端子进程退出码，进程仍在运行或尚未启动时为 None。"""
        if self._proc is not None and (rc := self._proc.poll()) is not None:
            self._returncode = rc
        return self._returncode

    def __enter__(self) -> "BackendProcess":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.shutdown()

    def start(
        self,
        command: Sequence[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        startup_timeout: float | None = 120.0,
    ) -> ReadyAnnouncement:
        """拉起后端子进程、通过 stdin 下发启动信封并等待带有效 nonce 的就绪通告。"""
        if self._phase is not ProcessPhase.IDLE:
            raise RuntimeError("BackendProcess can only be started once")
        if not command:
            raise ValueError("command must be a non-empty sequence")
        timeout = (
            None
            if startup_timeout is None
            else _ipc.validate_timeout(startup_timeout, "startup_timeout")
        )
        token, nonce = secrets.token_hex(32), secrets.token_hex(16)
        listener, r_host, r_port = _ipc.bind_loopback_listener(
            _ipc.LOOPBACK_HOST, 0
        )
        self._phase, self._auth_token = ProcessPhase.STARTING, token
        try:
            try:
                proc = subprocess.Popen(
                    list(command),
                    stdin=subprocess.PIPE,
                    stdout=None,
                    stderr=None,
                    cwd=cwd,
                    env=env,
                    creationflags=windows_creation_flags(),
                )
            except OSError as exc:
                self._phase = ProcessPhase.STOPPED
                raise BackendStartupError(
                    f"failed to spawn backend process: {exc}"
                ) from exc
            self._proc = proc
            if sys.platform == "win32":
                self._job = _WindowsJobObject()
                self._job.assign(proc)
            env_msg = StartupEnvelope(token, os.getpid(), r_host, r_port, nonce)
            self._send_envelope(proc, env_msg)
            self._ready = self._wait_ready(
                proc, listener, nonce.encode("utf-8"), timeout
            )
            self._phase = ProcessPhase.READY
            return self._ready
        except BaseException:
            self.shutdown(grace_seconds=0.0, terminate_seconds=1.0)
            raise
        finally:
            _ipc.shutdown_and_close(listener)

    def _send_envelope(
        self, proc: subprocess.Popen[bytes], envelope: StartupEnvelope
    ) -> None:
        stdin = proc.stdin
        if stdin is None:
            return
        try:
            stdin.write(encode_startup_envelope(envelope))
            stdin.flush()
        except OSError:
            pass
        finally:
            try:
                stdin.close()
            except OSError:
                pass

    def _wait_ready(
        self,
        proc: subprocess.Popen[bytes],
        listener: socket.socket,
        nonce_bytes: bytes,
        timeout: float | None,
    ) -> ReadyAnnouncement:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if (rc := proc.poll()) is not None:
                self._returncode = rc
                raise BackendStartupError(
                    f"backend process exited during startup with code {rc}",
                    returncode=rc,
                )
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    self._returncode = proc.poll()
                    raise BackendStartupError(
                        f"timed out after {timeout:g}s waiting for backend ready",
                        returncode=self._returncode,
                    )
                slice_timeout = min(_POLL_SLICE, rem)
            else:
                slice_timeout = _POLL_SLICE
            listener.settimeout(slice_timeout)
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            conn_dl = time.monotonic() + _CONN_TIMEOUT
            if deadline is not None:
                conn_dl = min(conn_dl, deadline)
            ann = read_ready_announcement(conn, nonce_bytes, conn_dl)
            if ann is not None:
                return ann

    def connect_frontend(
        self,
        init_config: _m.FrontendInitConfig,
        *,
        connect_timeout: float = 15.0,
    ) -> tuple[IpcFrontendPort, FrontendBootstrap]:
        """在后端就绪后建立回环 TCP 前端端口并完成 hello 与 bootstrap 握手。"""
        if self._phase is not ProcessPhase.READY or self._ready is None:
            raise RuntimeError("BackendProcess is not in READY phase")
        port = IpcFrontendPort(
            self._ready.host,
            self._ready.port,
            init_config,
            connect_timeout=connect_timeout,
        )
        try:
            bootstrap = port.connect(self._auth_token)
        except BaseException:
            port.close()
            raise
        return port, bootstrap

    def shutdown(
        self, *, grace_seconds: float = 5.0, terminate_seconds: float = 2.0
    ) -> int | None:
        """幂等地按宽限等待、terminate、kill 三级回收后端子进程并释放作业对象句柄。"""
        if self._phase is ProcessPhase.STOPPED:
            return self._returncode
        grace = _non_negative(grace_seconds, "grace_seconds")
        term = _non_negative(terminate_seconds, "terminate_seconds")
        if (proc := self._proc) is not None:
            rc = proc.poll()
            if rc is None and grace > 0:
                rc = _wait_proc(proc, grace)
            for kill in (False, True):
                if rc is not None:
                    break
                try:
                    proc.kill() if kill else proc.terminate()
                except OSError:
                    pass
                rc = _wait_proc(proc, term)
            self._returncode = proc.poll() if rc is None else rc
        if self._job is not None:
            self._job.close()
            self._job = None
        self._phase = ProcessPhase.STOPPED
        return self._returncode


def classify_session_outcome(
    port: IpcFrontendPort,
    backend_returncode: int | None,
    *,
    user_closed: bool = False,
) -> SessionOutcome:
    """结合前端端口断连分类、用户关窗标记与后端进程退出码，归类双进程会话最终结果。"""
    kind = port.disconnect_kind
    if port.peer_disconnected_unexpectedly:
        err = port.disconnect_error or kind.value
        msg = (
            f"backend disconnected unexpectedly ({kind.value}: {err}, "
            f"returncode={backend_returncode})"
        )
        return SessionOutcome("backend_crashed", 1, backend_returncode, msg)
    if kind is _ipc.DisconnectKind.CLEAN_EXIT:
        ev = port.exit_event
        if user_closed and ev is not None and ev.reason == "cancelled":
            return SessionOutcome("window_closed", 0, backend_returncode, "")
        if backend_returncode not in (0, None):
            msg = (
                "backend exited with non-zero code after Exit frame "
                f"(returncode={backend_returncode})"
            )
            return SessionOutcome("backend_crashed", 1, backend_returncode, msg)
        return SessionOutcome("clean_exit", 0, backend_returncode, "")
    if user_closed or kind is _ipc.DisconnectKind.DETACHED:
        return SessionOutcome("window_closed", 0, backend_returncode, "")
    msg = (
        f"session ended abnormally (disconnect_kind={kind.value}, "
        f"returncode={backend_returncode})"
    )
    return SessionOutcome("backend_crashed", 1, backend_returncode, msg)


__all__ = [
    "BackendProcess",
    "BackendStartupError",
    "CREATE_NO_WINDOW",
    "OutcomeKind",
    "ProcessPhase",
    "ReadyAnnouncement",
    "SessionOutcome",
    "StartupEnvelope",
    "announce_ready",
    "classify_session_outcome",
    "install_parent_death_signal",
    "read_startup_envelope",
    "windows_creation_flags",
]
