"""
双进程启动信封与就绪通告的线缆序列化与校验辅助模块。
父进程经子进程标准输入发送单行 JSON StartupEnvelope，子进程经临时回环端口回报带随机 nonce 的就绪帧。
"""

import dataclasses
import hmac
import json
import socket
import sys
from dataclasses import dataclass
from typing import BinaryIO

from Script.Protocol import _ipc
from Script.Protocol.framing import FrameError, read_frame, write_frame

_MAX_READY_BYTES: int = 4096
_MAX_ENVELOPE_BYTES: int = 65536


@dataclass(frozen=True, slots=True)
class StartupEnvelope:
    """父进程经子进程标准输入单行 JSON 传入的不可变启动信封，不在命令行或环境变量暴露密钥。"""

    auth_token: str
    parent_pid: int
    ready_host: str
    ready_port: int
    ready_nonce: str


@dataclass(frozen=True, slots=True)
class ReadyAnnouncement:
    """后端子进程完成初始化并绑定 IPC 监听后向父进程回报的不可变就绪地址。"""

    host: str
    port: int


def encode_startup_envelope(envelope: StartupEnvelope) -> bytes:
    """将启动信封编码为单行 ASCII JSON UTF-8 字节串。"""
    text = json.dumps(
        dataclasses.asdict(envelope), separators=(",", ":"), ensure_ascii=True
    )
    return (text + "\n").encode("utf-8")


def read_startup_envelope(stream: BinaryIO | None = None) -> StartupEnvelope:
    """从二进制输入流读取并校验父进程发送的单行 JSON StartupEnvelope。"""
    source: BinaryIO = sys.stdin.buffer if stream is None else stream
    raw = source.readline(_MAX_ENVELOPE_BYTES)
    if not raw or not raw.endswith(b"\n"):
        raise ValueError("incomplete or empty startup envelope on stdin")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid startup envelope JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("startup envelope must be a JSON object")
    tok, pid = data.get("auth_token"), data.get("parent_pid")
    host, port = data.get("ready_host"), data.get("ready_port")
    nonce = data.get("ready_nonce")
    if type(tok) is not str:
        raise ValueError("auth_token must be a non-empty string")
    _ipc.encode_token(tok, allow_empty=False)
    if type(pid) is not int or pid <= 0:
        raise ValueError(f"invalid parent_pid: {pid!r}")
    if type(host) is not str:
        raise ValueError(f"invalid ready_host: {host!r}")
    valid_host = _ipc.validate_loopback_host(host)
    if type(port) is not int:
        raise ValueError(f"invalid ready_port: {port!r}")
    valid_port = _ipc.validate_port(port, allow_ephemeral=False)
    if type(nonce) is not str:
        raise ValueError("ready_nonce must be a non-empty string")
    _ipc.encode_token(nonce, allow_empty=False)
    return StartupEnvelope(tok, pid, valid_host, valid_port, nonce)


def announce_ready(
    envelope: StartupEnvelope, host: str, port: int, *, timeout: float = 5.0
) -> None:
    """由后端子进程向父进程临时回环端口发送带随机 nonce 的长度前缀就绪通告帧。"""
    valid_host = _ipc.validate_loopback_host(host)
    valid_port = _ipc.validate_port(port, allow_ephemeral=False)
    valid_timeout = _ipc.validate_timeout(timeout, "timeout")
    body = {
        "nonce": envelope.ready_nonce,
        "host": valid_host,
        "port": valid_port,
    }
    payload = json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(valid_timeout)
        sock.connect((envelope.ready_host, envelope.ready_port))
        _ipc.configure_socket(sock)
        write_frame(sock, payload, max_frame_bytes=_MAX_READY_BYTES)
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
    finally:
        _ipc.shutdown_and_close(sock)


def read_ready_announcement(
    conn: socket.socket, expected_nonce: bytes, deadline: float
) -> ReadyAnnouncement | None:
    """在截止时间内读取并校验就绪通告帧；非法 nonce、畸形帧或超时返回 None 并关闭连接。"""
    try:
        _ipc.configure_socket(conn)
        raw = read_frame(
            _ipc._DeadlineReader(conn, deadline),
            max_frame_bytes=_MAX_READY_BYTES,
        )
        if raw is None:
            return None
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        nonce, host, port = (
            data.get("nonce"),
            data.get("host"),
            data.get("port"),
        )
        if (
            type(nonce) is not str
            or not hmac.compare_digest(nonce.encode("utf-8"), expected_nonce)
            or type(host) is not str
            or host != _ipc.LOOPBACK_HOST
            or type(port) is not int
            or not (1 <= port <= 65535)
        ):
            return None
        return ReadyAnnouncement(host, port)
    except (
        FrameError,
        UnicodeDecodeError,
        UnicodeEncodeError,
        json.JSONDecodeError,
        TimeoutError,
        OSError,
    ):
        return None
    finally:
        _ipc.shutdown_and_close(conn)
