# -*- coding: UTF-8 -*-
"""
静态检查系统 - 可选内核插件入口
通过 core.on_load / on_unload 管理后台检查工作线程生命周期，
在 core.reset 输出钩子与 core.pick_next_action 玩家输入钩子提交不可变状态快照。
严格保持无界面与异常全隔离，绝不阻断或改写任何游戏逻辑。
"""

from __future__ import annotations

import atexit
import threading

from Script.Core import input_cache
from Script.Kernel import core
from Script.Modules.gameplay_resolution import actions, player_reactions
from plugins.game_state_invariant_check import check_log
from plugins.game_state_invariant_check.worker import (
    CheckTask,
    StaticCheckWorker,
)

_lock = threading.Lock()
_worker: StaticCheckWorker | None = None


def active_worker() -> StaticCheckWorker | None:
    """返回当前挂载的后台检查工作线程实例，未挂载时返回 None。"""
    with _lock:
        return _worker


def flush_worker(timeout: float = 5.0) -> bool:
    """等待当前活跃工作线程排空队列；无活跃工作线程时立即返回 True。"""
    worker = active_worker()
    if worker is None:
        return True
    return worker.flush(timeout)


def _shutdown_at_exit() -> None:
    on_plugin_unload()


atexit.register(_shutdown_at_exit)


@core.on_load
def on_plugin_load() -> None:
    """插件挂载到内核时启动全新后台工作线程，先防御性回收旧实例。"""
    global _worker
    try:
        with _lock:
            previous = _worker
            _worker = None
        if previous is not None:
            previous.stop(5.0)
        worker = StaticCheckWorker()
        worker.start()
        with _lock:
            _worker = worker
    except Exception as exc:
        check_log.write_self_error_log(exc)


@core.on_unload
def on_plugin_unload() -> None:
    """插件从内核卸载时分离并停止后台工作线程，防止线程泄漏。"""
    global _worker
    try:
        with _lock:
            worker = _worker
            _worker = None
        if worker is not None:
            worker.stop(5.0)
    except Exception as exc:
        check_log.write_self_error_log(exc)


@core.output_hook(core.reset)
def after_reset(game: core.GameState) -> core.GameState:
    """在内核状态重置后提交带引擎重置标记的快照检查任务，始终原样返回 game。"""
    try:
        worker = active_worker()
        if worker is not None:
            recent = tuple(input_cache.input_cache[-10:])
            worker.submit(
                CheckTask(
                    game=game,
                    recent_inputs=recent,
                    reset_engine=True,
                    source="reset",
                )
            )
    except Exception as exc:
        check_log.write_self_error_log(exc)
    return game


@core.input_hook(core.pick_next_action)
def before_pick(who: str) -> tuple[str]:
    """在轮到玩家选择行动前提交当前不可变状态快照，待续强制行动期间跳过。"""
    try:
        if who == actions.PLAYER:
            worker = active_worker()
            if worker is not None:
                snap = core.state()
                if player_reactions.action_for(snap) is not None:
                    return (who,)
                recent = tuple(input_cache.input_cache[-10:])
                worker.submit(
                    CheckTask(
                        game=snap,
                        recent_inputs=recent,
                        reset_engine=False,
                        source="pick",
                    )
                )
    except Exception as exc:
        check_log.write_self_error_log(exc)
    return (who,)
