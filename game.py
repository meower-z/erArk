#!/usr/bin/python3
# -*- coding: UTF-8 -*-
"""
轻量化 Tk 前端父进程入口：初始化轻量基础配置并拉起独立后端子进程，
通过回环 TCP IPC 完成握手后运行 Tk 主窗口循环，并在退出或异常时按会话结果分类返回退出码。
"""

import contextlib
import logging
import os
import signal
import sys
import threading
from collections.abc import Generator
from typing import Any

from Script.Config import normal_config
from Script.Core import game_path_config
from Script.Frontend.Tk.app import TkFrontend
from Script.Frontend.Tk.window import create_root
from Script.Protocol.ipc_process import (
    BackendProcess,
    classify_session_outcome,
)

WORKER_JOIN_SECONDS: float = 5.0
"""Tk 主循环退出后父进程等待后端子进程优雅退出的最长秒数。"""


def _backend_env(cwd: str) -> dict[str, str] | None:
    game_root = os.path.abspath(game_path_config.game_path)
    if os.path.normcase(game_root) == os.path.normcase(os.path.abspath(cwd)):
        return None
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{game_root}{os.pathsep}{existing}" if existing else game_root
    )
    return env


def _safe_destroy(root: Any) -> None:
    try:
        root.destroy()
    except Exception:
        pass


@contextlib.contextmanager
def _posix_signal_guard(frontend: TkFrontend) -> Generator[None]:
    if (
        os.name != "posix"
        or threading.current_thread() is not threading.main_thread()
    ):
        yield
        return
    signals = (signal.SIGINT, signal.SIGTERM)
    previous: dict[int, Any] = {}

    def _handle(_signum: int, _frame: Any) -> None:
        frontend.request_close()

    for sig in signals:
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, _handle)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _fail_startup(message: str, exc: BaseException) -> int:
    detail = f"{message}: {exc}"
    print(detail, file=sys.stderr, flush=True)
    logging.error(detail, exc_info=True)
    return 1


def main() -> int:
    """启动后端子进程、创建隐藏 Tk 根窗口完成 IPC 握手并运行前端主循环，返回进程退出码。"""
    logging.basicConfig(
        format="等级：%(levelname)s，函数名：%(funcName)s，信息为：%(message)s",
        level=logging.WARNING,
    )
    normal_config.init_normal_config()
    perf_monitor: int = getattr(normal_config.config_normal, "perf_monitor", 0)
    if perf_monitor:
        from Script.Core import perf_hook

        perf_hook.enabled = True
        print(
            f"性能监控已开启，每屏渲染耗时将写入 {perf_hook.get_output_path()}"
        )
    cwd = os.getcwd()
    command = [sys.executable, "-m", "Script.Core.backend_process"]
    backend = BackendProcess()
    root: Any = None
    port: Any = None
    frontend: TkFrontend | None = None
    backend_rc: int | None = None
    grace = 0.0
    try:
        try:
            backend.start(
                command, cwd=cwd, env=_backend_env(cwd), startup_timeout=None
            )
        except Exception as exc:
            return _fail_startup("后端子进程启动失败", exc)
        try:
            root, init_config = create_root(normal_config.config_normal)
        except Exception as exc:
            return _fail_startup("Tk 窗口初始化失败", exc)
        try:
            port, bootstrap = backend.connect_frontend(init_config)
        except Exception as exc:
            return _fail_startup("前后端 IPC 握手失败", exc)
        grace = WORKER_JOIN_SECONDS
        try:
            frontend = TkFrontend(
                port,
                backend.auth_token,
                bootstrap,
                root=root,
                init_config=init_config,
            )
            root = None
        except Exception as exc:
            return _fail_startup("Tk 前端装配失败", exc)
        with _posix_signal_guard(frontend):
            frontend.run()
    finally:
        if root is not None:
            _safe_destroy(root)
        if port is not None:
            port.close()
        backend_rc = backend.shutdown(grace_seconds=grace)
    assert port is not None and frontend is not None
    outcome = classify_session_outcome(
        port, backend_rc, user_closed=frontend.user_closed
    )
    if outcome.exit_code != 0 and outcome.detail:
        print(outcome.detail, file=sys.stderr, flush=True)
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
