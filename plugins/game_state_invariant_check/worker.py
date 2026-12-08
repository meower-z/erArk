# -*- coding: UTF-8 -*-
"""
静态检查系统 - 后台异步工作线程
在独立守护线程中持有单个 IncrementalContractEngine，异步消费不可变 GameState 快照。
发现新违例时按检查级去重写盘，并经 ui_hooks.emit_diagnostic 发布带外诊断通知；
所有异常均严格隔离并仅写入自身异常日志，绝不阻塞或中断主流程。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
import threading
import time

from Script.Kernel import core
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import ui_hooks
from Script.Protocol.diagnostic_events import DiagnosticLevel
from plugins.game_state_invariant_check import check_log
from plugins.game_state_invariant_check.check_registry import CheckFailure
from plugins.game_state_invariant_check.engine import (
    IncrementalContractEngine,
)

NOTICE_SOURCE = "静态自检"
""" 后台静态检查发出带外诊断通知时使用的来源标识。 """


class WorkerState(StrEnum):
    """后台静态检查工作线程的生命周期状态枚举。"""

    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class CheckTask:
    """提交给后台静态检查工作线程的单次不可变检查任务。"""

    game: core.GameState
    recent_inputs: tuple[str, ...]
    reset_engine: bool = False
    source: str = ""


def _format_notice(
    written: tuple[CheckFailure, ...],
) -> tuple[DiagnosticLevel, str, str]:
    level: DiagnosticLevel = (
        "error" if any(f.is_error for f in written) else "warning"
    )
    ids = tuple(f.check_id for f in written)
    preview = ", ".join(ids[:3]) + (f" 等{len(ids)}项" if len(ids) > 3 else "")
    log_path = check_log.LOG_PATH
    if level == "error":
        summary = f"检测到游戏逻辑状态异常（{preview}），详情已写入 {log_path}"
    else:
        summary = f"检测到游戏状态诊断警告（{preview}），详情已写入 {log_path}"
    detail = f"首项: {written[0].check_name} · 日志: {log_path}"
    return level, summary, detail


class StaticCheckWorker:
    """
    后台静态检查工作线程控制器。
    以有界 FIFO 队列接收不可变状态快照并去重同帧提交；支持排空等待与幂等停机。
    """

    def __init__(
        self,
        *,
        engine_factory: Callable[
            [], IncrementalContractEngine
        ] = IncrementalContractEngine,
        log_recorder: Callable[
            ..., tuple[CheckFailure, ...]
        ] = check_log.record_error_log,
        self_error_logger: Callable[
            [Exception], None
        ] = check_log.write_self_error_log,
        notice_emitter: ui_hooks.DiagnosticEmitter = ui_hooks.emit_diagnostic,
        max_pending: int = 16,
        thread_name: str = "static-check-worker",
    ) -> None:
        """初始化后台检查工作线程，允许注入引擎、日志与通知依赖以便测试。"""
        if max_pending < 1:
            raise ValueError(f"max_pending must be >= 1, got {max_pending!r}")
        self._engine_factory = engine_factory
        self._log_recorder = log_recorder
        self._self_error_logger = self_error_logger
        self._notice_emitter = notice_emitter
        self._max_pending = max_pending
        self._thread_name = thread_name

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[CheckTask] = deque()
        self._state: WorkerState = WorkerState.IDLE
        self._busy: bool = False
        self._pending_reset: bool = False
        self._last_submitted_game: core.GameState | None = None
        self._thread: threading.Thread | None = None

    @property
    def state(self) -> WorkerState:
        """返回工作线程当前生命周期状态。"""
        with self._lock:
            return self._state

    def is_alive(self) -> bool:
        """返回后台工作线程是否仍在运行。"""
        with self._lock:
            thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        """幂等启动单个后台守护线程；仅在 IDLE 状态实际创建线程。"""
        with self._cond:
            if self._state is not WorkerState.IDLE:
                return
            self._state = WorkerState.RUNNING
            thread = threading.Thread(
                target=self._run,
                name=self._thread_name,
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def submit(self, task: CheckTask) -> bool:
        """
        非阻塞 O(1) 提交一条状态快照检查任务。
        非 RUNNING 状态或连续相同快照的非重置提交将被跳过并返回 False；
        队列满时淘汰最旧任务并保留其 reset_engine 标记。
        """
        with self._cond:
            if self._state is not WorkerState.RUNNING:
                return False
            if not task.reset_engine and task.game is self._last_submitted_game:
                return False
            self._last_submitted_game = task.game
            if len(self._queue) >= self._max_pending:
                dropped = self._queue.popleft()
                if dropped.reset_engine:
                    self._pending_reset = True
            self._queue.append(task)
            self._cond.notify_all()
            return True

    def flush(self, timeout: float = 5.0) -> bool:
        """阻塞等待队列排空且当前无执行中任务（或线程已停止），超时返回 False。"""
        deadline = time.monotonic() + timeout
        with self._cond:
            while (
                self._state is not WorkerState.STOPPED
                and self._state is not WorkerState.IDLE
                and (bool(self._queue) or self._busy)
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return not self._queue and not self._busy

    def stop(self, timeout: float = 5.0) -> bool:
        """幂等停止工作线程、清空待检队列并等待退出，返回线程是否已完全退出。"""
        with self._cond:
            if self._state is WorkerState.IDLE:
                self._state = WorkerState.STOPPED
                return True
            if self._state is WorkerState.RUNNING:
                self._state = WorkerState.STOPPING
            self._queue.clear()
            self._pending_reset = False
            self._cond.notify_all()
            thread = self._thread
        if thread is None:
            with self._cond:
                self._state = WorkerState.STOPPED
                self._cond.notify_all()
            return True
        if thread is not threading.current_thread():
            thread.join(timeout)
        alive = thread.is_alive()
        if not alive:
            with self._cond:
                self._state = WorkerState.STOPPED
                self._cond.notify_all()
        return not alive

    def _is_running(self) -> bool:
        with self._lock:
            return self._state is WorkerState.RUNNING

    def _report_self_error(self, exc: Exception) -> None:
        try:
            self._self_error_logger(exc)
        except Exception:
            pass

    def _create_engine(self) -> IncrementalContractEngine | None:
        try:
            return self._engine_factory()
        except Exception as exc:
            self._report_self_error(exc)
            return None

    def _process_task(
        self,
        engine: IncrementalContractEngine,
        task: CheckTask,
        effective_reset: bool,
    ) -> None:
        raw_id = task.game.data.get(identity.KEY)
        if not isinstance(raw_id, Mapping) or "0" not in raw_id:
            engine.reset()
            return
        if effective_reset:
            engine.reset()
        report = engine.evaluate(task.game)
        if not self._is_running() or not report.failures:
            return
        written = self._log_recorder(
            list(report.failures),
            game=task.game,
            recent_inputs=task.recent_inputs,
        )
        if not written or not self._is_running():
            return
        level, summary, detail = _format_notice(written)
        self._notice_emitter(
            level,
            summary,
            detail=detail,
            source=NOTICE_SOURCE,
            count=len(written),
        )

    def _run(self) -> None:
        engine: IncrementalContractEngine | None = None
        try:
            engine = self._create_engine()
            while True:
                with self._cond:
                    while (
                        self._state is WorkerState.RUNNING and not self._queue
                    ):
                        self._cond.wait()
                    if self._state is not WorkerState.RUNNING:
                        return
                    task = self._queue.popleft()
                    effective_reset = task.reset_engine or self._pending_reset
                    self._pending_reset = False
                    self._busy = True
                try:
                    if engine is None:
                        engine = self._create_engine()
                    if engine is not None:
                        self._process_task(engine, task, effective_reset)
                except Exception as exc:
                    self._report_self_error(exc)
                finally:
                    with self._cond:
                        self._busy = False
                        self._cond.notify_all()
        finally:
            with self._cond:
                self._busy = False
                self._state = WorkerState.STOPPED
                self._cond.notify_all()
