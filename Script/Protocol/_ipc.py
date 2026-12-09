"""
回环 TCP 进程间通信协议端口的共享传输常量、断连分类枚举、握手与帧读写辅助函数。
仅依赖 Python 标准库与 Script.Protocol 内部编解码、分帧及消息定义。
"""

import enum
import hmac
import math
import socket
import threading
import time
from collections.abc import Callable

from Script.Protocol import codec as _c
from Script.Protocol import messages as _m
from Script.Protocol._core import _text_fits
from Script.Protocol.bootstrap import FrontendBootstrap
from Script.Protocol.framing import (
    FrameError,
    encode_frame,
    read_frame,
    write_frame,
)

LOOPBACK_HOST: str = "127.0.0.1"
DEFAULT_HANDSHAKE_TIMEOUT: float = 10.0
DEFAULT_CLOSE_WRITE_TIMEOUT: float = 0.25
DEFAULT_INIT_CONFIG: _m.FrontendInitConfig = _m.FrontendInitConfig(
    1280, 720, 80, 14, "#000000"
)


class IpcHandshakeError(ConnectionError):
    """回环 TCP 握手阶段收到畸形帧、非法编码或错误信封类型时抛出的异常。"""


class DisconnectKind(enum.Enum):
    """前端 IPC 会话端口的显式断连原因分类枚举。"""

    NONE = "none"
    CLEAN_EXIT = "clean_exit"
    DETACHED = "detached"
    PEER_EOF = "peer_eof"
    PROTOCOL_ERROR = "protocol_error"
    TRANSPORT_ERROR = "transport_error"


class _DeadlineReader:
    """按整帧墙钟截止时间限制 recv 超时的套接字包装器，防止慢速滴流绕过握手超时。"""

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def recv(self, size: int) -> bytes:
        rem = self._deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("IPC handshake frame deadline exceeded")
        self._sock.settimeout(rem)
        return self._sock.recv(size)


def encode_token(token: str, *, allow_empty: bool) -> bytes:
    """校验鉴权令牌为合法 UTF-8 字符串并返回字节串；非字符串抛 TypeError，空串或孤立代理抛 ValueError。"""
    if type(token) is not str:
        raise TypeError("auth_token must be a str")
    if not allow_empty and not token:
        raise ValueError("auth_token must be a non-empty string")
    try:
        return token.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("auth_token must be valid UTF-8") from exc


def validate_loopback_host(host: str) -> str:
    """校验主机地址必须为 IPv4 回环地址 127.0.0.1，否则抛出 ValueError。"""
    if type(host) is not str or host != LOOPBACK_HOST:
        raise ValueError(
            f"IPC host must be loopback {LOOPBACK_HOST!r}, got {host!r}"
        )
    return host


def validate_port(port: int, *, allow_ephemeral: bool) -> int:
    """校验 TCP 端口号为合法整数；按 allow_ephemeral 允许 0 或限定 1..65535。"""
    low = 0 if allow_ephemeral else 1
    if type(port) is not int or not (low <= port <= 65535):
        raise ValueError(
            f"IPC port must be an int in [{low}, 65535], got {port!r}"
        )
    return port


def validate_timeout(timeout: float, name: str) -> float:
    """校验超时参数为有限正数且非布尔值，合法时返回浮点数秒数。"""
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError(f"{name} must be a finite positive number")
    return float(timeout)


def validate_max_frame_bytes(limit: int) -> int:
    """校验单帧最大字节上限为 1..0xFFFFFFFF 范围内的精确整数。"""
    if type(limit) is not int or not (1 <= limit <= 0xFFFFFFFF):
        raise ValueError(f"invalid max_frame_bytes: {limit!r}")
    return limit


def validate_positive_int(value: int, name: str) -> int:
    """校验容量等配置参数为大于等于 1 的精确整数。"""
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be positive, got {value!r}")
    return value


def configure_socket(sock: socket.socket) -> None:
    """为已建立的 TCP 套接字启用 TCP_NODELAY 以消除交互小帧延迟。"""
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


def shutdown_and_close(
    sock: socket.socket | None, *, how: int = socket.SHUT_RDWR
) -> None:
    """安全关闭套接字连接并释放描述符，忽略已关闭或未连接产生的 OSError。"""
    if sock is None:
        return
    try:
        sock.shutdown(how)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def bind_loopback_listener(
    host: str, port: int
) -> tuple[socket.socket, str, int]:
    """在回环地址上绑定并监听 IPv4 TCP 套接字，不启用 SO_REUSEADDR。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        sock.listen(4)
        bound = sock.getsockname()
        return sock, str(bound[0]), int(bound[1])
    except BaseException:
        shutdown_and_close(sock)
        raise


def encode_wire_frame(
    envelope: _c.WireEnvelope, *, max_frame_bytes: int
) -> bytes:
    """将协议信封编码为校验长度上限后的 4 字节大端长度前缀二进制帧。"""
    return encode_frame(
        _c.encode_envelope(envelope), max_frame_bytes=max_frame_bytes
    )


def send_envelope(
    sock: socket.socket, envelope: _c.WireEnvelope, *, max_frame_bytes: int
) -> None:
    """将协议信封编码为紧凑 JSON 并以长度前缀帧写入 TCP 套接字。"""
    write_frame(
        sock, _c.encode_envelope(envelope), max_frame_bytes=max_frame_bytes
    )


def recv_envelope(
    reader: object, *, max_frame_bytes: int
) -> _c.WireEnvelope | None:
    """从套接字或截止时间读取器读出一帧并解码为协议信封；帧边界 EOF 返回 None。"""
    raw = read_frame(reader, max_frame_bytes=max_frame_bytes)
    return None if raw is None else _c.decode_envelope(raw)


def read_hello_envelope(
    conn: socket.socket,
    auth_token: bytes,
    *,
    max_frame_bytes: int,
    handshake_timeout: float,
    deadline: float | None,
) -> _c.HelloEnvelope | None:
    """按整帧墙钟超时读取并校验首帧 HelloEnvelope；非法令牌、畸形编码或超时返回 None。"""
    now = time.monotonic()
    hs_deadline = now + handshake_timeout
    if deadline is not None:
        if deadline <= now:
            shutdown_and_close(conn)
            raise TimeoutError("timed out waiting for IPC handshake")
        hs_deadline = min(hs_deadline, deadline)
    try:
        configure_socket(conn)
        env = recv_envelope(
            _DeadlineReader(conn, hs_deadline),
            max_frame_bytes=max_frame_bytes,
        )
        if (
            not isinstance(env, _c.HelloEnvelope)
            or env.protocol_version != _c.WIRE_PROTOCOL_VERSION
            or not hmac.compare_digest(env.token.encode("utf-8"), auth_token)
        ):
            return None
        conn.settimeout(None)
        return env
    except (FrameError, _c.WireCodecError, UnicodeEncodeError, OSError):
        return None


def client_handshake(
    host: str,
    port: int,
    *,
    timeout: float,
    auth_token: str,
    init_config: _m.FrontendInitConfig,
    max_frame_bytes: int,
) -> tuple[socket.socket, FrontendBootstrap, _m.AttachmentSnapshot]:
    """发起回环 TCP 连接并完成 hello/bootstrap 握手，失败时自动关闭套接字。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    deadline = time.monotonic() + timeout
    try:
        sock.settimeout(timeout)
        sock.connect((host, port))
        configure_socket(sock)
        try:
            send_envelope(
                sock,
                _c.HelloEnvelope(auth_token, init_config),
                max_frame_bytes=max_frame_bytes,
            )
            env = recv_envelope(
                _DeadlineReader(sock, deadline),
                max_frame_bytes=max_frame_bytes,
            )
        except (ConnectionResetError, BrokenPipeError) as exc:
            raise PermissionError("auth token rejected by backend") from exc
        except (FrameError, _c.WireCodecError) as exc:
            raise IpcHandshakeError(str(exc)) from exc
        if env is None:
            raise PermissionError("auth token rejected by backend")
        if not isinstance(env, _c.BootstrapEnvelope) or env.snapshot is None:
            raise IpcHandshakeError(
                f"unexpected handshake envelope: {type(env).__name__}"
            )
        sock.settimeout(None)
        return sock, env.bootstrap, env.snapshot
    except BaseException:
        shutdown_and_close(sock)
        raise


def start_daemon(
    target: Callable[..., object], args: tuple[object, ...], name: str
) -> threading.Thread:
    """创建并启动守护工作线程，返回已启动的线程对象。"""
    thread = threading.Thread(target=target, args=args, name=name, daemon=True)
    thread.start()
    return thread


def send_exit_and_shutdown_wr(
    sock: socket.socket,
    write_lock: threading.Lock,
    pending_exit: _m.Exit | None,
    *,
    max_frame_bytes: int,
    should_send: Callable[[], bool] | None = None,
) -> bool:
    """在写锁保护下可选发送终止 Exit 帧并关闭写半部，返回本次是否成功写出 Exit。"""
    frame: bytes | None = None
    if pending_exit is not None:
        try:
            frame = encode_wire_frame(
                _c.EventEnvelope(pending_exit), max_frame_bytes=max_frame_bytes
            )
        except (FrameError, _c.WireCodecError):
            frame = None
    if not write_lock.acquire(timeout=DEFAULT_CLOSE_WRITE_TIMEOUT):
        return False
    sent_now = False
    try:
        if frame is not None and (should_send is None or should_send()):
            try:
                sock.settimeout(DEFAULT_CLOSE_WRITE_TIMEOUT)
                sock.sendall(frame)
                sent_now = True
            except OSError:
                pass
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
    finally:
        write_lock.release()
    return sent_now


def response_matches(request: _m.UiRequest, response: _m.UiResponse) -> bool:
    """复用 PortCore 的文本校验规则，检查前端应答与当前挂起请求是否匹配。"""
    match request, response:
        case _m.Pause(), _m.Continue():
            return True
        case _m.Choose(), _m.SubmitChoice():
            return True
        case _m.InputText(), _m.SubmitText():
            return _text_fits(request, response)
        case _:
            return False
