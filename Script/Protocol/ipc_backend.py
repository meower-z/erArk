"""
基于回环 TCP 套接字的阻塞式后端协议端口实现模块。
提供继承自 PortCore 并实现 UiPort 的 IpcBackendPort，负责监听握手、顺序写帧、
非阻塞带外诊断缓冲投递与后台读线程响应接收。
"""

import contextlib
import dataclasses
import socket
import threading
import time
from collections.abc import Generator
from typing import override

from Script.Protocol import _ipc
from Script.Protocol import _ipc_oob
from Script.Protocol import codec as _c
from Script.Protocol import messages as _m
from Script.Protocol._core import Phase, PortCore
from Script.Protocol.bootstrap import FrontendBootstrap
from Script.Protocol.diagnostic_events import DiagnosticNotice
from Script.Protocol.framing import DEFAULT_MAX_FRAME_BYTES, FrameError
from Script.Protocol.threaded import OOB_CAPACITY


class IpcBackendPort(PortCore):
    """
    基于 127.0.0.1 回环 TCP 的游戏逻辑侧 UiPort 实现。
    绑定监听端口后经 accept 完成鉴权握手与引导快照下发，随后经独立写锁序列化发送
    主事件与带外诊断帧，并由守护读线程接收前端响应、取消请求与对端断连信号。
    """

    def __init__(
        self,
        auth_token: str,
        bootstrap: FrontendBootstrap | None = None,
        *,
        session_id: str = "session",
        host: str = _ipc.LOOPBACK_HOST,
        port: int = 0,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        handshake_timeout: float = _ipc.DEFAULT_HANDSHAKE_TIMEOUT,
    ) -> None:
        """初始化回环监听套接字、认证令牌、引导配置、带外诊断缓冲与独立写锁。"""
        try:
            encoded_token = _ipc.encode_token(auth_token, allow_empty=False)
        except TypeError as exc:
            raise ValueError("auth_token must be a non-empty string") from exc
        valid_host = _ipc.validate_loopback_host(host)
        valid_port = _ipc.validate_port(port, allow_ephemeral=True)
        self._max_frame_bytes = _ipc.validate_max_frame_bytes(max_frame_bytes)
        self._handshake_timeout = _ipc.validate_timeout(
            handshake_timeout, "handshake_timeout"
        )
        super().__init__(session_id)
        self._auth_token = encoded_token
        self._bootstrap = (
            bootstrap if bootstrap is not None else FrontendBootstrap()
        )
        self._write_lock = threading.Lock()
        self._teardown_lock = threading.Lock()
        self._rejected_handshakes = 0
        self._sock: socket.socket | None = None
        self._handshaking_sock: socket.socket | None = None
        self._init_config: _m.FrontendInitConfig | None = None
        self._reader_thread: threading.Thread | None = None
        self._exit_sent = self._peer_lost = False
        self._pending_close_exit: _m.Exit | None = None
        self._oob = _ipc_oob.OobDrainer(
            self._cond,
            self._write_lock,
            OOB_CAPACITY,
            f"erark-ipc-backend-oob-{self._session_id}",
            self._oob_active,
        )
        listener, self._host, self._port = _ipc.bind_loopback_listener(
            valid_host, valid_port
        )
        self._listener: socket.socket | None = listener

    @property
    def host(self) -> str:
        """返回监听套接字实际绑定的回环主机地址。"""
        return self._host

    @property
    def port(self) -> int:
        """返回监听套接字实际绑定的 TCP 端口号。"""
        return self._port

    @property
    def address(self) -> tuple[str, int]:
        """返回监听套接字绑定的 (host, port) 二元组。"""
        return (self._host, self._port)

    @property
    def init_config(self) -> _m.FrontendInitConfig | None:
        """返回已通过握手接入的前端初始化配置，未接入时为 None。"""
        with self._cond:
            return self._init_config

    @property
    def bootstrap(self) -> FrontendBootstrap:
        """返回后端下发给前端的不可变引导配置载荷。"""
        return self._bootstrap

    @property
    def rejected_handshakes(self) -> int:
        """返回监听期间因鉴权失败、协议错误或传输中断被拒绝的握手次数。"""
        with self._cond:
            return self._rejected_handshakes

    def __enter__(self) -> "IpcBackendPort":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def accept(self, timeout: float | None = None) -> _m.FrontendInitConfig:
        """阻塞等待合法前端连接完成 hello 与 bootstrap 握手，非法连接会被拒绝并继续监听。"""
        deadline = (
            None
            if timeout is None
            else time.monotonic() + _ipc.validate_timeout(timeout, "timeout")
        )
        with self._cond:
            self._require_open()
            if self._attached:
                raise RuntimeError("IPC backend port already accepted a client")
            listener = self._listener
            if listener is None:
                raise _m.SessionCancelled(self._close_reason or "closed")
        while True:
            with self._cond:
                self._require_open()
            rem = None if deadline is None else deadline - time.monotonic()
            if rem is not None and rem <= 0:
                raise TimeoutError("timed out waiting for IPC handshake")
            try:
                listener.settimeout(rem)
                conn, _ = listener.accept()
            except TimeoutError:
                raise TimeoutError(
                    "timed out waiting for IPC handshake"
                ) from None
            except OSError:
                with self._cond:
                    self._require_open()
                raise
            config = self._try_handshake(conn, deadline)
            if config is not None:
                return config

    def _build_bootstrap_frame(self) -> tuple[int, bytes]:
        self._require_open()
        epoch = self._epoch + 1
        pending = (
            None
            if self._pending is None
            else dataclasses.replace(self._pending, controller_epoch=epoch)
        )
        snap = _m.AttachmentSnapshot(
            self._session_id,
            epoch,
            self._seq,
            self._projection.snapshot(),
            pending,
            self._skip,
        )
        frame = _ipc.encode_wire_frame(
            _c.BootstrapEnvelope(self._bootstrap, snap),
            max_frame_bytes=self._max_frame_bytes,
        )
        self._epoch, self._pending = epoch, pending
        return epoch, frame

    def _reject_conn(self, conn: socket.socket) -> None:
        _ipc.shutdown_and_close(conn)
        with self._cond:
            self._require_open()
            self._rejected_handshakes += 1

    def _clear_unattached_locked(self, conn: socket.socket) -> None:
        if self._sock is conn:
            self._sock = None
            self._oob.clear_locked()

    def _oob_active(self, sock: socket.socket) -> bool:
        return (
            self._attached
            and self._sock is sock
            and self._phase is Phase.OPEN
            and not self._exit_sent
        )

    def _try_handshake(
        self, conn: socket.socket, deadline: float | None
    ) -> _m.FrontendInitConfig | None:
        handed_off = closed = False
        listener: socket.socket | None = None
        try:
            with self._cond:
                self._require_open()
                self._handshaking_sock = conn
            env = _ipc.read_hello_envelope(
                conn,
                self._auth_token,
                max_frame_bytes=self._max_frame_bytes,
                handshake_timeout=self._handshake_timeout,
                deadline=deadline,
            )
            if env is None:
                self._reject_conn(conn)
                return None

            with self._write_lock:
                with self._cond:
                    epoch, boot_frame = self._build_bootstrap_frame()
                    self._sock = conn
                try:
                    conn.sendall(boot_frame)
                except OSError:
                    with self._cond:
                        self._clear_unattached_locked(conn)
                    self._reject_conn(conn)
                    return None
                with self._cond:
                    listener, self._listener = self._listener, None
                    self._handshaking_sock = None
                    closed = self._phase is not Phase.OPEN
                    if closed:
                        self._clear_unattached_locked(conn)
                    else:
                        self._attached, self._init_config = True, env.config
                        self._reader_thread = _ipc.start_daemon(
                            self._reader_loop,
                            (conn, epoch),
                            f"erark-ipc-backend-reader-{self._session_id}",
                        )
                        handed_off = True
                if handed_off:
                    self._oob.drain_under_write_lock(conn, non_blocking=True)
                    with self._cond:
                        self._oob.wake_locked(conn)
            _ipc.shutdown_and_close(listener)
            if closed:
                with self._cond:
                    self._require_open()
            return env.config
        finally:
            with self._cond:
                if self._handshaking_sock is conn:
                    self._handshaking_sock = None
                if not handed_off:
                    self._clear_unattached_locked(conn)
            if not handed_off:
                _ipc.shutdown_and_close(conn)

    @contextlib.contextmanager
    def _without_cond(self) -> Generator[None]:
        self._cond.release()
        try:
            yield
        finally:
            self._cond.acquire()

    def _write_event_frame(
        self, sock: socket.socket, frame: bytes, is_exit: bool
    ) -> tuple[bool, str | None]:
        with self._write_lock:
            with self._cond:
                if self._sock is not sock or (is_exit and self._exit_sent):
                    return True, None
            try:
                if not self._oob.drain_under_write_lock(
                    sock, non_blocking=False
                ):
                    raise OSError("oob write failed")
                sock.sendall(frame)
                if is_exit:
                    with self._cond:
                        self._exit_sent = True
                        self._pending_close_exit = None
                        self._cond.notify_all()
                else:
                    self._oob.drain_under_write_lock(sock, non_blocking=True)
            except OSError:
                with self._cond:
                    self._peer_lost = True
                return False, "peer disconnected"
        return False, None

    @override
    def _deliver(self, event: _m.BackendEvent) -> None:
        if self._phase is Phase.CLOSED:
            raise _m.SessionCancelled(self._close_reason)
        sock = self._sock
        if sock is None:
            return
        is_exit = isinstance(event, _m.Exit)
        skipped, fail_reason = False, None
        with self._without_cond():
            try:
                frame = _ipc.encode_wire_frame(
                    _c.EventEnvelope(event),
                    max_frame_bytes=self._max_frame_bytes,
                )
            except (FrameError, _c.WireCodecError):
                fail_reason = "protocol error"
            else:
                skipped, fail_reason = self._write_event_frame(
                    sock, frame, is_exit
                )
        if fail_reason is not None:
            if self._phase is Phase.OPEN:
                self._peer_lost = True
                self._close(fail_reason)
            raise _m.SessionCancelled(self._close_reason)
        if (skipped or not is_exit) and self._phase is Phase.CLOSED:
            raise _m.SessionCancelled(self._close_reason)
        if not skipped and not is_exit:
            self._oob.wake_locked(sock)

    @override
    def _deliver_oob(self, notice: DiagnosticNotice) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            frame = _ipc.encode_wire_frame(
                _c.DiagnosticEnvelope(notice),
                max_frame_bytes=self._max_frame_bytes,
            )
        except (FrameError, _c.WireCodecError):
            return
        self._oob.append_locked(frame)
        with self._without_cond():
            self._oob.try_drain(sock)
        self._oob.wake_locked(sock)

    @override
    def _wait_answer(self) -> None:
        self._cond.wait_for(
            lambda: self._answer is not None or self._phase is not Phase.OPEN
        )

    @override
    def _cancelled(self, exit_event: _m.Exit) -> None:
        self._oob.clear_locked()
        if not self._peer_lost and not self._exit_sent:
            self._pending_close_exit = exit_event

    @override
    def close(self, reason: str = "closed") -> None:
        """关闭后端会话并在需要时向对端发送终止 Exit 帧，随后回收监听与连接资源。"""
        with self._cond:
            self._close(reason)
        self._teardown_transport(send_exit=True)

    def _can_send_close_exit(self) -> bool:
        with self._cond:
            return not self._peer_lost and not self._exit_sent

    def _teardown_transport(self, *, send_exit: bool) -> None:
        with self._teardown_lock:
            with self._cond:
                listener, self._listener = self._listener, None
                hs_sock, self._handshaking_sock = self._handshaking_sock, None
                sock, self._sock = self._sock, None
                reader, self._reader_thread = self._reader_thread, None
                oob_thread = self._oob.detach_thread_locked()
                if sock is hs_sock:
                    sock = None
                pending = self._pending_close_exit if send_exit else None
                if send_exit:
                    self._pending_close_exit = None
                if self._peer_lost or self._exit_sent:
                    pending = None
                self._cond.notify_all()
            _ipc.shutdown_and_close(listener)
            _ipc.shutdown_and_close(hs_sock)
            if sock is not None:
                if _ipc.send_exit_and_shutdown_wr(
                    sock,
                    self._write_lock,
                    pending,
                    max_frame_bytes=self._max_frame_bytes,
                    should_send=self._can_send_close_exit,
                ):
                    with self._cond:
                        self._exit_sent = True
                _ipc.shutdown_and_close(sock, how=socket.SHUT_RDWR)
        for thread in (reader, oob_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=1.0)

    def _reader_loop(self, sock: socket.socket, epoch: int) -> None:
        reason: str | None = None
        while True:
            try:
                env = _ipc.recv_envelope(
                    sock, max_frame_bytes=self._max_frame_bytes
                )
            except (FrameError, _c.WireCodecError):
                reason = "protocol error"
                break
            except OSError:
                reason = "peer disconnected"
                break
            if env is None or not isinstance(env, _c.ResponseEnvelope):
                reason = (
                    "peer disconnected" if env is None else "protocol error"
                )
                break
            payload = env.payload
            with self._cond:
                ok = self._accept(payload) if self._epoch == epoch else False
            if ok and isinstance(payload, _m.Cancel):
                self._teardown_transport(send_exit=True)
                return
        with self._cond:
            if reason and self._phase is Phase.OPEN and self._epoch == epoch:
                self._peer_lost = True
                self._close(reason)
        self._teardown_transport(send_exit=False)
