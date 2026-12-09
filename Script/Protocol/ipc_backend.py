"""
基于回环 TCP 套接字的阻塞式后端协议端口实现模块。
提供继承自 PortCore 并实现 UiPort 的 IpcBackendPort，负责监听握手、顺序写帧、
并发带外诊断安全投递与后台读线程响应接收。
"""

import contextlib
import dataclasses
import socket
import threading
import time
from collections.abc import Generator
from typing import override

from Script.Protocol import _ipc
from Script.Protocol import codec as _c
from Script.Protocol import messages as _m
from Script.Protocol._core import Phase, PortCore
from Script.Protocol.bootstrap import FrontendBootstrap
from Script.Protocol.diagnostic_events import DiagnosticNotice
from Script.Protocol.framing import (
    DEFAULT_MAX_FRAME_BYTES,
    FrameError,
    write_frame,
)


class IpcBackendPort(PortCore):
    """
    基于 127.0.0.1 回环 TCP 的游戏逻辑侧 UiPort 实现。
    绑定监听端口后经 accept 完成鉴权握手与引导快照下发，随后经独立写锁按序发送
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
        """初始化回环监听套接字、认证令牌、引导配置与独立序列化写锁。"""
        if type(auth_token) is not str or not auth_token:
            raise ValueError("auth_token must be a non-empty string")
        valid_host = _ipc.validate_loopback_host(host)
        valid_port = _ipc.validate_port(port, allow_ephemeral=True)
        self._max_frame_bytes = _ipc.validate_max_frame_bytes(max_frame_bytes)
        self._handshake_timeout = _ipc.validate_timeout(
            handshake_timeout, "handshake_timeout"
        )
        super().__init__(session_id)
        self._auth_token = auth_token.encode("utf-8")
        self._bootstrap = (
            bootstrap if bootstrap is not None else FrontendBootstrap()
        )
        self._write_lock = threading.Lock()
        self._write_cond = threading.Condition(self._write_lock)
        self._next_ticket = self._served_ticket = self._rejected_handshakes = 0
        self._sock: socket.socket | None = None
        self._init_config: _m.FrontendInitConfig | None = None
        self._reader_thread: threading.Thread | None = None
        self._exit_sent = self._peer_lost = False
        self._pending_close_exit: _m.Exit | None = None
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
            listener.settimeout(rem)
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                raise TimeoutError(
                    "timed out waiting for IPC handshake"
                ) from None
            except OSError:
                with self._cond:
                    if self._phase is not Phase.OPEN:
                        raise _m.SessionCancelled(
                            self._close_reason or self._phase.name
                        ) from None
                raise
            config = self._try_handshake(conn, deadline)
            if config is not None:
                return config

    def _try_handshake(
        self, conn: socket.socket, deadline: float | None
    ) -> _m.FrontendInitConfig | None:
        env = _ipc.read_hello_envelope(
            conn,
            self._auth_token,
            max_frame_bytes=self._max_frame_bytes,
            handshake_timeout=self._handshake_timeout,
            deadline=deadline,
        )
        if env is None:
            with self._cond:
                self._rejected_handshakes += 1
            _ipc.shutdown_and_close(conn)
            return None

        epoch = ticket = 0
        boot_env: _c.BootstrapEnvelope | None = None
        cancel_reason: str | None = None
        with self._cond:
            if self._phase is not Phase.OPEN:
                cancel_reason = self._close_reason or self._phase.name
            else:
                self._epoch += 1
                epoch = self._epoch
                self._attached, self._sock = True, conn
                self._init_config = env.config
                if self._pending is not None:
                    self._pending = dataclasses.replace(
                        self._pending, controller_epoch=epoch
                    )
                snap = _m.AttachmentSnapshot(
                    self._session_id,
                    epoch,
                    self._seq,
                    self._projection.snapshot(),
                    self._pending,
                    self._skip,
                )
                boot_env = _c.BootstrapEnvelope(self._bootstrap, snap)
                ticket = self._next_ticket
                self._next_ticket += 1
        if cancel_reason is not None:
            _ipc.shutdown_and_close(conn)
            raise _m.SessionCancelled(cancel_reason)
        assert boot_env is not None

        try:
            self._write_ordered(conn, ticket, boot_env)
        except (OSError, FrameError, _c.WireCodecError):
            with self._cond:
                if self._sock is conn:
                    self._attached = False
                    self._sock = self._init_config = None
                self._rejected_handshakes += 1
                closed = self._phase is not Phase.OPEN
                reason = self._close_reason or self._phase.name
            _ipc.shutdown_and_close(conn)
            if closed:
                raise _m.SessionCancelled(reason) from None
            return None

        reader: threading.Thread | None = None
        with self._cond:
            listener, self._listener = self._listener, None
            if self._phase is not Phase.OPEN:
                if self._sock is conn:
                    self._sock = None
                cancel_reason = self._close_reason or self._phase.name
            else:
                reader = threading.Thread(
                    target=self._reader_loop,
                    args=(conn, epoch),
                    name=f"erark-ipc-backend-reader-{self._session_id}",
                    daemon=True,
                )
                self._reader_thread = reader
        _ipc.shutdown_and_close(listener)
        if cancel_reason is not None:
            _ipc.shutdown_and_close(conn)
            raise _m.SessionCancelled(cancel_reason)
        assert reader is not None
        reader.start()
        return env.config

    @contextlib.contextmanager
    def _without_cond(self) -> Generator[None]:
        self._cond.release()
        try:
            yield
        finally:
            self._cond.acquire()

    def _write_ordered(
        self, sock: socket.socket, ticket: int, envelope: _c.WireEnvelope
    ) -> None:
        raw: bytes | None = None
        err: _c.WireCodecError | None = None
        try:
            raw = _c.encode_envelope(envelope)
        except _c.WireCodecError as exc:
            err = exc
        with self._write_cond:
            self._write_cond.wait_for(lambda: self._served_ticket == ticket)
            try:
                if err is not None:
                    raise err
                assert raw is not None
                write_frame(sock, raw, max_frame_bytes=self._max_frame_bytes)
            finally:
                self._served_ticket += 1
                self._write_cond.notify_all()

    @override
    def _deliver(self, event: _m.BackendEvent) -> None:
        if self._phase is Phase.CLOSED:
            raise _m.SessionCancelled(self._close_reason)
        sock = self._sock
        if sock is None:
            return
        ticket = self._next_ticket
        self._next_ticket += 1
        fail_reason: str | None = None
        with self._without_cond():
            try:
                self._write_ordered(sock, ticket, _c.EventEnvelope(event))
            except OSError:
                fail_reason = "peer disconnected"
            except (FrameError, _c.WireCodecError):
                fail_reason = "protocol error"
        if fail_reason is not None:
            if self._phase is Phase.OPEN:
                self._peer_lost = True
                self._close(fail_reason)
            raise _m.SessionCancelled(self._close_reason)
        if isinstance(event, _m.Exit):
            self._exit_sent = True
        if self._phase is Phase.CLOSED:
            raise _m.SessionCancelled(self._close_reason)

    @override
    def _deliver_oob(self, notice: DiagnosticNotice) -> None:
        sock = self._sock
        if sock is None:
            return
        ticket = self._next_ticket
        self._next_ticket += 1
        with self._without_cond():
            try:
                self._write_ordered(sock, ticket, _c.DiagnosticEnvelope(notice))
            except (OSError, FrameError, _c.WireCodecError):
                pass

    @override
    def _wait_answer(self) -> None:
        self._cond.wait_for(
            lambda: self._answer is not None or self._phase is not Phase.OPEN
        )

    @override
    def _cancelled(self, exit_event: _m.Exit) -> None:
        if not self._peer_lost and not self._exit_sent:
            self._pending_close_exit = exit_event

    @override
    def close(self, reason: str = "closed") -> None:
        """关闭后端会话并在需要时向对端发送终止 Exit 帧，随后回收监听与连接资源。"""
        with self._cond:
            self._close(reason)
        self._teardown_transport(send_exit=True)

    def _flush_exit_wr(
        self, sock: socket.socket, pending: _m.Exit | None
    ) -> None:
        if _ipc.send_exit_and_shutdown_wr(
            sock,
            self._write_lock,
            pending,
            max_frame_bytes=self._max_frame_bytes,
        ):
            with self._cond:
                self._exit_sent = True

    def _teardown_transport(self, *, send_exit: bool) -> None:
        with self._cond:
            listener, self._listener = self._listener, None
            sock, self._sock = self._sock, None
            reader, self._reader_thread = self._reader_thread, None
            pending = self._pending_close_exit if send_exit else None
            if send_exit:
                self._pending_close_exit = None
            if self._peer_lost or self._exit_sent:
                pending = None
        _ipc.shutdown_and_close(listener)
        if sock is not None:
            self._flush_exit_wr(sock, pending)
            _ipc.shutdown_and_close(sock, how=socket.SHUT_RDWR)
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)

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
                pending = (
                    self._pending_close_exit
                    if ok
                    and isinstance(payload, _m.Cancel)
                    and not self._peer_lost
                    and not self._exit_sent
                    else None
                )
                if pending is not None:
                    self._pending_close_exit = None
            if ok and isinstance(payload, _m.Cancel):
                self._flush_exit_wr(sock, pending)
                return
        sock_to_close: socket.socket | None = None
        with self._cond:
            if reason and self._phase is Phase.OPEN and self._epoch == epoch:
                self._peer_lost = True
                self._close(reason)
            if self._sock is sock:
                sock_to_close, self._sock = self._sock, None
        _ipc.shutdown_and_close(sock_to_close)
