"""
跨平台子进程防孤儿与 Windows 控制台抑制原语模块。
使用标准库 ctypes 实现 Linux PR_SET_PDEATHSIG、Windows CREATE_NO_WINDOW 与匿名 Win32 Job Object。
"""

import ctypes
import logging
import os
import signal
import subprocess
import sys
from typing import Any

CREATE_NO_WINDOW: int = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: int = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS: int = 9
_PR_SET_PDEATHSIG: int = 1
_LOG = logging.getLogger(__name__)


class IO_COUNTERS(ctypes.Structure):
    """Win32 Job Object 扩展限额结构体嵌套的 IO_COUNTERS 精确布局定义。"""

    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 JOBOBJECT_BASIC_LIMIT_INFORMATION 结构体，按精确位宽兼容 32/64 位 Windows。"""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 JOBOBJECT_EXTENDED_LIMIT_INFORMATION 结构体，用于启用关闭作业即终止子进程标志。"""

    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJobObject:
    """封装 Win32 匿名作业对象，在父进程句柄关闭时由操作系统自动终止已绑定的后端子进程。"""

    def __init__(self) -> None:
        self._handle: int | None = None
        self._kernel32: Any = None
        if sys.platform != "win32":
            return
        win_dll: Any = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return
        try:
            k32 = win_dll("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            k32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            k32.SetInformationJobObject.restype = ctypes.c_int
            k32.AssignProcessToJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            k32.AssignProcessToJobObject.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
            handle = k32.CreateJobObjectW(None, None)
            if not handle:
                _LOG.warning("CreateJobObjectW failed")
                return
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = (
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            ok = k32.SetInformationJobObject(
                handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                k32.CloseHandle(handle)
                _LOG.warning("SetInformationJobObject failed")
                return
            self._kernel32 = k32
            self._handle = int(handle)
        except OSError as exc:
            _LOG.warning("Windows Job Object init failed: %s", exc)

    def assign(self, proc: subprocess.Popen[bytes]) -> bool:
        """将子进程句柄加入当前作业对象；绑定失败时记录警告并安全关闭句柄而不中断启动。"""
        if self._handle is None or self._kernel32 is None:
            return False
        proc_handle = getattr(proc, "_handle", None)
        if proc_handle is None:
            self.close()
            return False
        ok = self._kernel32.AssignProcessToJobObject(
            self._handle, int(proc_handle)
        )
        if not ok:
            _LOG.warning("AssignProcessToJobObject failed for pid=%s", proc.pid)
            self.close()
            return False
        return True

    def close(self) -> None:
        """幂等地关闭底层 Win32 作业对象句柄。"""
        handle = self._handle
        k32 = self._kernel32
        self._handle = None
        if handle is not None and k32 is not None:
            try:
                k32.CloseHandle(handle)
            except OSError:
                pass


def _has_windows_console() -> bool:
    windll: Any = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    try:
        return bool(windll.kernel32.GetConsoleWindow())
    except OSError:
        return False


def windows_creation_flags(
    *, platform: str | None = None, has_console: bool | None = None
) -> int:
    """按目标平台与控制台状态返回子进程创建标志；无控制台的 Windows 进程返回 CREATE_NO_WINDOW。"""
    target = sys.platform if platform is None else platform
    if target != "win32":
        return 0
    console = _has_windows_console() if has_console is None else has_console
    return 0 if console else CREATE_NO_WINDOW


def install_parent_death_signal(
    expected_parent_pid: int, sig: int = signal.SIGTERM
) -> bool:
    """在 Linux 上注册 PR_SET_PDEATHSIG 并校验父进程 PID 防竞态，父进程已退出时返回 False。"""
    if not sys.platform.startswith("linux"):
        return True
    if type(expected_parent_pid) is not int or expected_parent_pid <= 0:
        raise ValueError(
            "expected_parent_pid must be a positive int, "
            f"got {expected_parent_pid!r}"
        )
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(_PR_SET_PDEATHSIG, int(sig), 0, 0, 0) != 0:
        _LOG.warning(
            "prctl(PR_SET_PDEATHSIG) failed: errno=%s", ctypes.get_errno()
        )
    return os.getppid() == expected_parent_pid
