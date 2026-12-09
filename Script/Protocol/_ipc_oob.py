"""
回环 TCP 后端带外诊断帧的非阻塞缓冲与异步唤醒排空模块。
提供 OobDrainer，确保主事件写锁竞争或套接字短暂背压时不会阻塞诊断提交，
并在套接字恢复可写或写锁释放后持续排空队列直至送达或连接结束。
"""

import select
import socket
import threading
from collections import deque
from collections.abc import Callable

from Script.Protocol import _ipc


class OobDrainer:
    """管理后端带外诊断帧的有界缓冲、写锁下排空与后台异步唤醒重试线程。"""

    def __init__(
        self,
        cond: threading.Condition,
        write_lock: threading.Lock,
        capacity: int,
        thread_name: str,
        is_active: Callable[[socket.socket], bool],
    ) -> None:
        self._cond = cond
        self._write_lock = write_lock
        self._pending: deque[bytes] = deque(maxlen=capacity)
        self._thread_name = thread_name
        self._is_active = is_active
        self._thread: threading.Thread | None = None

    def append_locked(self, frame: bytes) -> None:
        self._pending.append(frame)

    def clear_locked(self) -> None:
        self._pending.clear()

    def detach_thread_locked(self) -> threading.Thread | None:
        thread, self._thread = self._thread, None
        return thread

    def drain_under_write_lock(
        self, sock: socket.socket, *, non_blocking: bool
    ) -> bool:
        """在调用方已持写锁时按序写出待发诊断帧；非阻塞遇不可写即停，传输异常返回 False。"""
        while True:
            if non_blocking:
                with self._cond:
                    if not self._is_active(sock) or not self._pending:
                        return True
                try:
                    _, writable, _ = select.select([], [sock], [], 0.0)
                except (OSError, ValueError):
                    return False
                if not writable:
                    return True
            with self._cond:
                if not self._is_active(sock) or not self._pending:
                    return True
                frame = self._pending.popleft()
            try:
                sock.sendall(frame)
            except OSError:
                return False

    def try_drain(self, sock: socket.socket) -> None:
        """尝试非阻塞获取写锁并排空当前可写的带外诊断帧。"""
        if not self._write_lock.acquire(blocking=False):
            return
        try:
            self.drain_under_write_lock(sock, non_blocking=True)
        finally:
            self._write_lock.release()

    def wake_locked(self, sock: socket.socket) -> None:
        """在调用方已持条件锁且仍有滞留诊断帧时确保后台排空线程运行并唤醒。"""
        if not self._pending or not self._is_active(sock):
            return
        if self._thread is None:
            self._thread = _ipc.start_daemon(
                self._loop, (sock,), self._thread_name
            )
        self._cond.notify_all()

    def _loop(self, sock: socket.socket) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(
                    lambda: not self._is_active(sock) or bool(self._pending)
                )
                if not self._is_active(sock):
                    return
            try:
                _, writable, _ = select.select([], [sock], [], 0.05)
            except (OSError, ValueError):
                return
            if not writable or not self._write_lock.acquire(timeout=0.05):
                continue
            try:
                if not self.drain_under_write_lock(sock, non_blocking=True):
                    return
            finally:
                self._write_lock.release()
