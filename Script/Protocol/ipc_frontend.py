"""
基于回环 TCP 套接字的非阻塞式前端会话端口实现模块。
提供实现 SessionPort 的 IpcFrontendPort，负责发起鉴权握手、在后台读线程接收事件与
带外诊断、提供非阻塞队列消费与响应校验提交，以及区分正常退出与异常断连状态。
"""

import enum
import hmac
import socket
import threading
from collections import deque
from typing import override

from Script.Protocol import _ipc
from Script.Protocol import codec as _c
from Script.Protocol import messages as _m
from Script.Protocol.bootstrap import FrontendBootstrap
from Script.Protocol.diagnostic_events import DiagnosticNotice
from Script.Protocol.framing import DEFAULT_MAX_FRAME_BYTES, FrameError
from Script.Protocol.ports import SessionPort
from Script.Protocol.threaded import OOB_CAPACITY


class _ClientState(enum.Enum):
    """前端 IPC 会话端口内部状态机枚举。"""

    DISCONNECTED = 0
    CONNECTED = 1
    ATTACHED = 2
    EXITED = 3
    PEER_LOST = 4
    DETACHED = 5


_ACTIVE = frozenset({_ClientState.CONNECTED, _ClientState.ATTACHED})
_CONTROLLING = frozenset({_ClientState.ATTACHED, _ClientState.EXITED})
_UNEXPECTED = frozenset(
    {
        _ipc.DisconnectKind.PEER_EOF,
        _ipc.DisconnectKind.PROTOCOL_ERROR,
        _ipc.DisconnectKind.TRANSPORT_ERROR,
    }
)


class IpcFrontendPort(SessionPort):
    """
    基于 127.0.0.1 回环 TCP 的前端界面侧 SessionPort 实现。
    通过 connect/attach 完成握手与引导数据接收，随后由守护读线程持续拉取后端事件与带外诊断，
    所有 drain、controls、pending_exit 与 submit 均保持非阻塞与线程安全。
    """

    def __init__(
        self,
        host: str,
        port: int,
        init_config: _m.FrontendInitConfig | None = None,
        *,
        capacity: int = 1024,
        oob_capacity: int = OOB_CAPACITY,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        connect_timeout: float = _ipc.DEFAULT_HANDSHAKE_TIMEOUT,
    ) -> None:
        """校验回环连接参数与队列容量，初始化本地有界队列及连接状态机。"""
        self._host = _ipc.validate_loopback_host(host)
        self._port = _ipc.validate_port(port, allow_ephemeral=False)
        self._capacity = _ipc.validate_positive_int(capacity, "capacity")
        valid_oob = _ipc.validate_positive_int(oob_capacity, "oob_capacity")
        self._max_frame_bytes = _ipc.validate_max_frame_bytes(max_frame_bytes)
        self._connect_timeout = _ipc.validate_timeout(
            connect_timeout, "connect_timeout"
        )
        self._init_config = (
            _ipc.DEFAULT_INIT_CONFIG if init_config is None else init_config
        )
        self._cond = threading.Condition()
        self._connect_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._state = _ClientState.DISCONNECTED
        self._attached_once = self._local_cancel = False
        self._sock: socket.socket | None = None
        self._reader_thread: threading.Thread | None = None
        self._token_bytes, self._epoch, self._disconnect_error = b"", 0, ""
        self._bootstrap: FrontendBootstrap | None = None
        self._initial_snapshot: _m.AttachmentSnapshot | None = None
        self._pending: _m.UiRequest | None = None
        self._exit: _m.Exit | None = None
        self._events: deque[_m.BackendEvent] = deque()
        self._diagnostics: deque[DiagnosticNotice] = deque(maxlen=valid_oob)
        self._disconnect_kind = _ipc.DisconnectKind.NONE

    @property
    def bootstrap(self) -> FrontendBootstrap | None:
        """返回握手成功后收到的后端引导载荷，未连接时为 None。"""
        with self._cond:
            return self._bootstrap

    @property
    def disconnect_kind(self) -> _ipc.DisconnectKind:
        """返回当前会话的显式断连分类状态。"""
        with self._cond:
            return self._disconnect_kind

    @property
    def disconnect_error(self) -> str:
        """返回异常断连或协议错误时的诊断描述文本，无异常时为空串。"""
        with self._cond:
            return self._disconnect_error

    @property
    def peer_disconnected_unexpectedly(self) -> bool:
        """当后端在未发送 Exit 帧的情况下断开或出现协议/传输错误时返回 True。"""
        with self._cond:
            return self._disconnect_kind in _UNEXPECTED

    @property
    def exit_event(self) -> _m.Exit | None:
        """返回已收到的后端终止 Exit 事件，尚未收到时为 None。"""
        with self._cond:
            return self._exit

    def __enter__(self) -> "IpcFrontendPort":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def connect(self, auth_token: str) -> FrontendBootstrap:
        """建立回环 TCP 连接并完成 hello/bootstrap 握手，启动后台读线程并返回引导配置。"""
        try:
            tok_bytes = _ipc.encode_token(auth_token, allow_empty=True)
        except ValueError as exc:
            raise PermissionError("auth token must be valid UTF-8") from exc
        with self._connect_lock:
            with self._cond:
                if self._state is not _ClientState.DISCONNECTED:
                    raise ConnectionError("IPC frontend port already connected")
            sock, boot, snap = _ipc.client_handshake(
                self._host,
                self._port,
                timeout=self._connect_timeout,
                auth_token=auth_token,
                init_config=self._init_config,
                max_frame_bytes=self._max_frame_bytes,
            )
            started = False
            with self._cond:
                if self._state is _ClientState.DISCONNECTED:
                    self._sock = sock
                    self._token_bytes = tok_bytes
                    self._bootstrap, self._initial_snapshot = boot, snap
                    self._epoch = snap.controller_epoch
                    self._pending = snap.pending_request
                    self._state = _ClientState.CONNECTED
                    reader = threading.Thread(
                        target=self._reader_loop,
                        args=(sock,),
                        name=f"erark-ipc-frontend-reader-{self._epoch}",
                        daemon=True,
                    )
                    reader.start()
                    self._reader_thread = reader
                    started = True
            if not started:
                _ipc.shutdown_and_close(sock)
                raise ConnectionError("IPC frontend port closed during connect")
            return boot

    @override
    def attach(self, auth_token: str) -> _m.AttachmentSnapshot:
        """按令牌接管会话控制权；若尚未连接则先执行握手，随后返回初始接入快照。"""
        try:
            tok = _ipc.encode_token(auth_token, allow_empty=True)
        except ValueError as exc:
            raise PermissionError("auth token must be valid UTF-8") from exc
        with self._cond:
            need_connect = self._state is _ClientState.DISCONNECTED
        if need_connect:
            self.connect(auth_token)
        with self._cond:
            if self._token_bytes and not hmac.compare_digest(
                tok, self._token_bytes
            ):
                raise PermissionError("auth token does not match the session")
            if (
                not self._attached_once
                and self._initial_snapshot is not None
                and self._state in (_ClientState.CONNECTED, _ClientState.EXITED)
            ):
                self._attached_once = True
                if self._state is _ClientState.CONNECTED:
                    self._state = _ClientState.ATTACHED
                return self._initial_snapshot
            raise ConnectionError("IPC frontend port cannot re-attach")

    def _controls_locked(self, epoch: int) -> bool:
        return (
            self._attached_once
            and self._state in _CONTROLLING
            and epoch == self._epoch
        )

    @override
    def controls(self, controller_epoch: int) -> bool:
        with self._cond:
            return self._controls_locked(controller_epoch)

    @override
    def pending_exit(self, controller_epoch: int) -> _m.Exit | None:
        with self._cond:
            return (
                self._exit if self._controls_locked(controller_epoch) else None
            )

    def _pop[T](self, q: deque[T], ep: int, n: int, notify: bool) -> list[T]:
        with self._cond:
            if not self._controls_locked(ep) or n <= 0:
                return []
            out = [q.popleft() for _ in range(min(n, len(q)))]
            if notify and out:
                self._cond.notify_all()
            return out

    @override
    def drain(
        self, controller_epoch: int, max_events: int = 64
    ) -> list[_m.BackendEvent]:
        return self._pop(self._events, controller_epoch, max_events, True)

    @override
    def drain_diagnostics(
        self, controller_epoch: int, max_events: int = 64
    ) -> list[DiagnosticNotice]:
        return self._pop(self._diagnostics, controller_epoch, max_events, False)

    @override
    def receive(
        self, controller_epoch: int, timeout: float | None = None
    ) -> _m.BackendEvent | None:
        with self._cond:
            self._cond.wait_for(
                lambda: not self._controls_locked(controller_epoch)
                or bool(self._events)
                or self._state is _ClientState.EXITED,
                timeout,
            )
            if not self._controls_locked(controller_epoch) or not self._events:
                return None
            ev = self._events.popleft()
            self._cond.notify_all()
            return ev

    @override
    def submit(self, response: _m.UiResponse) -> bool:
        try:
            frame = _ipc.encode_wire_frame(
                _c.ResponseEnvelope(response),
                max_frame_bytes=self._max_frame_bytes,
            )
        except (FrameError, _c.WireCodecError):
            return False
        with self._cond:
            if (
                self._state is not _ClientState.ATTACHED
                or self._local_cancel
                or response.controller_epoch != self._epoch
            ):
                return False
            if isinstance(response, _m.Cancel):
                self._local_cancel = True
            else:
                req = self._pending
                if (
                    req is None
                    or response.request_id != req.request_id
                    or not _ipc.response_matches(req, response)
                ):
                    return False
            self._pending, sock = None, self._sock
        if sock is None:
            return False
        try:
            with self._write_lock:
                sock.sendall(frame)
            return True
        except OSError as exc:
            self._close_lost(
                sock, (_ipc.DisconnectKind.TRANSPORT_ERROR, str(exc))
            )
            return False

    @override
    def detach(self, controller_epoch: int) -> None:
        self._teardown(controller_epoch)

    def close(self) -> None:
        """幂等地关闭前端 IPC 连接并停止后台读线程，保留已记录的退出或异常断连分类。"""
        self._teardown(None)

    def _teardown(self, expected_epoch: int | None) -> None:
        with self._cond:
            if self._state is _ClientState.DETACHED:
                return
            if expected_epoch is not None and (
                expected_epoch != self._epoch
                or self._state is _ClientState.DISCONNECTED
            ):
                return
            if self._disconnect_kind is _ipc.DisconnectKind.NONE:
                self._disconnect_kind = _ipc.DisconnectKind.DETACHED
            self._state, self._pending = _ClientState.DETACHED, None
            self._events.clear()
            self._diagnostics.clear()
            sock, self._sock = self._sock, None
            reader, self._reader_thread = self._reader_thread, None
            self._cond.notify_all()
        if sock is not None:
            _ipc.send_exit_and_shutdown_wr(
                sock,
                self._write_lock,
                None,
                max_frame_bytes=self._max_frame_bytes,
            )
            _ipc.shutdown_and_close(sock, how=socket.SHUT_RDWR)
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)

    def _close_lost(
        self, sock: socket.socket, lost: tuple[_ipc.DisconnectKind, str] | None
    ) -> None:
        sock_to_close: socket.socket | None = None
        with self._cond:
            if lost is not None and self._state in _ACTIVE:
                if self._disconnect_kind is _ipc.DisconnectKind.NONE:
                    self._disconnect_kind, self._disconnect_error = lost
                self._state, self._pending = _ClientState.PEER_LOST, None
                self._cond.notify_all()
            if self._sock is sock:
                sock_to_close, self._sock = self._sock, None
        _ipc.shutdown_and_close(sock_to_close)

    def _enqueue_event(self, event: _m.BackendEvent) -> bool:
        with self._cond:
            if self._state not in _ACTIVE:
                return False
            if isinstance(event, _m.Exit):
                self._exit, self._pending = event, None
                self._state = _ClientState.EXITED
                self._disconnect_kind = _ipc.DisconnectKind.CLEAN_EXIT
                self._events.append(event)
                self._cond.notify_all()
                return False
            self._cond.wait_for(
                lambda: len(self._events) < self._capacity
                or self._state not in _ACTIVE
            )
            if self._state not in _ACTIVE:
                return False
            if isinstance(event, (_m.Pause, _m.Choose, _m.InputText)):
                self._pending = event
            self._events.append(event)
            self._cond.notify_all()
            return True

    def _reader_loop(self, sock: socket.socket) -> None:
        lost: tuple[_ipc.DisconnectKind, str] | None = None
        while True:
            try:
                env = _ipc.recv_envelope(
                    sock, max_frame_bytes=self._max_frame_bytes
                )
            except (FrameError, _c.WireCodecError) as exc:
                lost = (_ipc.DisconnectKind.PROTOCOL_ERROR, str(exc))
                break
            except OSError as exc:
                lost = (_ipc.DisconnectKind.TRANSPORT_ERROR, str(exc))
                break
            if isinstance(env, _c.DiagnosticEnvelope):
                with self._cond:
                    if self._state in _ACTIVE:
                        self._diagnostics.append(env.payload)
            elif isinstance(env, _c.EventEnvelope):
                if not self._enqueue_event(env.payload):
                    break
            else:
                lost = (
                    (
                        _ipc.DisconnectKind.PEER_EOF,
                        "backend closed without Exit",
                    )
                    if env is None
                    else (
                        _ipc.DisconnectKind.PROTOCOL_ERROR,
                        f"unexpected envelope: {type(env).__name__}",
                    )
                )
                break
        self._close_lost(sock, lost)
