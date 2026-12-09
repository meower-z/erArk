"""大端 uint32 长度前缀二进制帧编解码与流式读写辅助模块，仅依赖 Python 标准库。"""

import struct
from collections.abc import Callable
from typing import Protocol, runtime_checkable

HEADER_SIZE: int = 4
DEFAULT_MAX_FRAME_BYTES: int = 16 * 1024 * 1024
_HEADER = struct.Struct(">I")


class FrameError(ValueError):
    """长度前缀二进制帧编解码或流式传输失败时抛出的基类异常。"""


class FrameTooLargeError(FrameError):
    """帧长度超过 max_frame_bytes 上限时抛出的异常。"""


class TruncatedFrameError(FrameError):
    """流在帧头或帧体尚未读满时遇到意外 EOF 抛出的异常。"""


@runtime_checkable
class _SocketWriter(Protocol):
    def sendall(self, data: bytes, /) -> object: ...


@runtime_checkable
class _StreamWriter(Protocol):
    def write(self, data: memoryview, /) -> int | None: ...


@runtime_checkable
class _Flushable(Protocol):
    def flush(self) -> object: ...


@runtime_checkable
class _SocketReader(Protocol):
    def recv(self, size: int, /) -> bytes: ...


@runtime_checkable
class _StreamReader(Protocol):
    def read(self, size: int, /) -> bytes: ...


def _check_limit(limit: int) -> None:
    if type(limit) is not int or not (1 <= limit <= 0xFFFFFFFF):
        raise FrameError(f"invalid max_frame_bytes: {limit!r}")


def _read_exact(
    read_fn: Callable[[int], bytes], size: int, *, allow_eof: bool
) -> bytes | None:
    buf = bytearray()
    while len(buf) < size:
        chunk = read_fn(size - len(buf))
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise FrameError(
                f"reader returned non-bytes {type(chunk).__name__}"
            )
        if not chunk:
            if allow_eof and not buf:
                return None
            raise TruncatedFrameError(f"EOF after {len(buf)}/{size} bytes")
        buf.extend(chunk)
    return bytes(buf)


def encode_frame(
    body: bytes | bytearray | memoryview,
    *,
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
) -> bytes:
    """校验非空与长度上限后，将载荷编码为 4 字节大端长度前缀帧。"""
    _check_limit(max_frame_bytes)
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise FrameError("frame body must be bytes-like")
    view = memoryview(body)
    if view.nbytes == 0:
        raise FrameError("frame body must not be empty")
    if view.nbytes > max_frame_bytes:
        raise FrameTooLargeError(f"frame {view.nbytes} > {max_frame_bytes}")
    return _HEADER.pack(view.nbytes) + view.tobytes()


def write_frame(
    writer: object,
    body: bytes | bytearray | memoryview,
    *,
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
) -> None:
    """将载荷封装并写入套接字或字节流，循环处理部分写入并在支持时刷新。"""
    frame = encode_frame(body, max_frame_bytes=max_frame_bytes)
    if isinstance(writer, _SocketWriter):
        writer.sendall(frame)
        return
    if not isinstance(writer, _StreamWriter):
        raise FrameError("writer must implement sendall or write")
    view = memoryview(frame)
    sent = 0
    while sent < len(view):
        n = writer.write(view[sent:])
        if type(n) is not int or n <= 0:
            raise FrameError(f"short write returned {n!r}")
        sent += n
    if isinstance(writer, _Flushable):
        writer.flush()


def read_frame(
    reader: object, *, max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES
) -> bytes | None:
    """从套接字或字节流读取一帧载荷；帧边界 EOF 返回 None，超限前先拒绝。"""
    _check_limit(max_frame_bytes)
    read_fn = (
        reader.recv
        if isinstance(reader, _SocketReader)
        else reader.read if isinstance(reader, _StreamReader) else None
    )
    if read_fn is None:
        raise FrameError("reader must implement recv or read")
    header = _read_exact(read_fn, HEADER_SIZE, allow_eof=True)
    if header is None:
        return None
    (length,) = _HEADER.unpack(header)
    if length == 0:
        raise FrameError("zero-length frame is not allowed")
    if length > max_frame_bytes:
        raise FrameTooLargeError(f"frame {length} > {max_frame_bytes}")
    body = _read_exact(read_fn, length, allow_eof=False)
    if body is None:
        raise TruncatedFrameError("unexpected EOF reading frame body")
    return body
