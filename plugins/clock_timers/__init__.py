"""
通用时钟定时器插件（plugins.clock_timers）
=========================================
在不可变 GameState 全局数据中维护纯止钟定时器表（支持一次性时间戳与可修改固定间隔周期定时器），
钩住内核 clamp_time_elapse 严格按 > now 夹紧推进终点；不发出壳事件、不依赖虚拟角色，
且过期一次性定时器不会导致时钟死锁。
"""

from __future__ import annotations

from Script.Kernel import core
from plugins.clock_timers._timers import (
    KEY,
    OneShotTimer,
    PeriodicTimer,
    TimerEntry,
    all_timers,
    apply_timer_change,
    cancel,
    clamp_end,
    get_timer,
    next_stop_after,
    set_oneshot,
    set_periodic,
)


@core.rule(KEY)
def apply(game: core.GameState, change: core.Change) -> core.GameState:
    """clock_timers.table 键的所有者规则：纯函数式应用定时器的登记、修改与取消。"""
    return apply_timer_change(game, change)


@core.input_hook(
    core.clamp_time_elapse, native_id="clock_timers.clamp_time_elapse"
)
def clamp_time_elapse(start: int, end: int) -> tuple[int, int]:
    """在内核推进时间前将目标终点夹紧到最早且严格大于 start 的定时器止钟分钟。"""
    return (start, clamp_end(core.state(), start, end))


__all__ = [
    "KEY",
    "OneShotTimer",
    "PeriodicTimer",
    "TimerEntry",
    "all_timers",
    "apply",
    "cancel",
    "clamp_end",
    "clamp_time_elapse",
    "get_timer",
    "next_stop_after",
    "set_oneshot",
    "set_periodic",
]
