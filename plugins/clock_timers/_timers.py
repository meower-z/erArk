"""
通用时钟定时器纯函数与数据结构（_timers）
=======================================
定义不可变定时器规格（OneShotTimer、PeriodicTimer）、JSON 编解码与严格校验、
Rust/Python 双后端等价的 > now 最早止钟点计算，以及接受显式 GameState 快照并返回
标准不可变内核 Effects 的查询与变更辅助函数。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from Script.Kernel import core
from Script.Kernel._native import load_native

KEY = "clock_timers.table"
""" 定时器表在 GameState.data 中的全局状态键 """

_rust = load_native()
_RUST_MAP: type[Any] | None = None if _rust is None else _rust.PersistentMap


def _require_exact_int(value: object, name: str) -> int:
    """校验 value 为精确整数（排除 bool 与其他子类）并返回。"""
    if not isinstance(value, int) or type(value) is not int:
        raise TypeError(f"{name} must be an exact int")
    return value


def _require_timer_id(timer_id: object) -> str:
    """校验 timer_id 为非空精确字符串并返回。"""
    if not isinstance(timer_id, str) or type(timer_id) is not str:
        raise TypeError("timer_id must be an exact str")
    if not timer_id:
        raise ValueError("timer_id must be non-empty")
    return timer_id


@dataclass(frozen=True, slots=True)
class OneShotTimer:
    """一次性止钟定时器：仅在时钟严格小于 at 时提供止钟点 at。"""

    at: int

    def __post_init__(self) -> None:
        """校验目标分钟为精确整数。"""
        _require_exact_int(self.at, "at")

    def next_stop_after(self, now: int) -> int | None:
        """返回严格大于 now 的下一次止钟分钟；若 at <= now 则返回 None。"""
        clock = _require_exact_int(now, "now")
        return self.at if self.at > clock else None


@dataclass(frozen=True, slots=True)
class PeriodicTimer:
    """固定间隔周期止钟定时器：按 (t - anchor) % interval == 0 计算严格大于 now 的下一拍。"""

    interval: int
    anchor: int = 0

    def __post_init__(self) -> None:
        """校验间隔为正整数且相位锚点为精确整数。"""
        interval = _require_exact_int(self.interval, "interval")
        if interval <= 0:
            raise ValueError("periodic timer interval must be positive")
        _require_exact_int(self.anchor, "anchor")

    def next_stop_after(self, now: int) -> int:
        """返回严格大于 now 的下一次周期止钟分钟。"""
        clock = _require_exact_int(now, "now")
        rem = (clock - self.anchor) % self.interval
        return clock + (self.interval - rem)


type TimerEntry = OneShotTimer | PeriodicTimer


def encode_entry(entry: TimerEntry) -> dict[str, core.JSON]:
    """将定时器规格编码为可持久化到 GameState 的标准 JSON 字典。"""
    if isinstance(entry, OneShotTimer):
        return {"kind": "oneshot", "at": entry.at}
    if isinstance(entry, PeriodicTimer):
        return {
            "kind": "periodic",
            "interval": entry.interval,
            "anchor": entry.anchor,
        }
    raise TypeError(f"unsupported timer entry: {entry!r}")


def decode_entry(raw: object) -> TimerEntry:
    """从持久化映射解码并严格校验单条定时器规格。"""
    if not isinstance(raw, Mapping):
        raise TypeError("timer entry must be a mapping")
    kind = raw.get("kind")
    if kind == "oneshot":
        if "at" not in raw:
            raise ValueError("oneshot timer missing 'at'")
        return OneShotTimer(at=_require_exact_int(raw["at"], "at"))
    if kind == "periodic":
        if "interval" not in raw:
            raise ValueError("periodic timer missing 'interval'")
        interval = _require_exact_int(raw["interval"], "interval")
        anchor_raw = raw.get("anchor", 0)
        anchor = _require_exact_int(anchor_raw, "anchor")
        return PeriodicTimer(interval=interval, anchor=anchor)
    raise ValueError(f"unknown timer kind: {kind!r}")


def _raw_table(state: core.GameState) -> Mapping[str, core.JSON] | None:
    """读取显式 GameState 中的原始定时器表，缺失时返回 None，非法类型报错。"""
    raw = state.data.get(KEY)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise TypeError(f"{KEY} must be a mapping")
    return raw


def _can_use_rust(table: Mapping[str, Any]) -> bool:
    """判断当前后端是否可直接走 Rust 原生定时器表快速路径。"""
    return _rust is not None and (
        type(table) is dict
        or (_RUST_MAP is not None and type(table) is _RUST_MAP)
    )


def _next_stop_after_py(
    table: Mapping[str, Any] | None, now: int
) -> int | None:
    """纯 Python 计算定时器表中严格大于 now 的最早止钟分钟。"""
    if table is None:
        return None
    earliest: int | None = None
    for raw_entry in table.values():
        entry = decode_entry(raw_entry)
        candidate = entry.next_stop_after(now)
        if candidate is not None and (earliest is None or candidate < earliest):
            earliest = candidate
    return earliest


def get_timer(state: core.GameState, timer_id: str) -> TimerEntry | None:
    """从显式 GameState 快照中按名称读取单条定时器规格；缺失时返回 None。"""
    tid = _require_timer_id(timer_id)
    table = _raw_table(state)
    if table is None or tid not in table:
        return None
    return decode_entry(table[tid])


def all_timers(state: core.GameState) -> dict[str, TimerEntry]:
    """从显式 GameState 快照中读取全部命名定时器规格字典。"""
    table = _raw_table(state)
    if table is None:
        return {}
    return {
        _require_timer_id(tid): decode_entry(raw_entry)
        for tid, raw_entry in table.items()
    }


def next_stop_after(
    state: core.GameState, now: int | None = None
) -> int | None:
    """查询 state 中严格大于 now（缺省为 state.clock）的最早止钟分钟；无未来止钟点返回 None。"""
    clock = _require_exact_int(state.clock if now is None else now, "now")
    table = _raw_table(state)
    if table is None:
        return None
    if _can_use_rust(table) and _rust is not None:
        try:
            return _rust.clock_timers_next_stop(table, clock)
        except (TypeError, OverflowError):
            return _next_stop_after_py(table, clock)
    return _next_stop_after_py(table, clock)


def clamp_end(state: core.GameState, start: int, end: int) -> int:
    """将推进区间 (start, end] 的终点夹紧到最早且严格大于 start 的止钟分钟。"""
    start_min = _require_exact_int(start, "start")
    end_min = _require_exact_int(end, "end")
    table = _raw_table(state)
    if end_min <= start_min or table is None:
        return end_min
    if _can_use_rust(table) and _rust is not None:
        try:
            return _rust.clock_timers_clamp(table, start_min, end_min)
        except (TypeError, OverflowError):
            pass
    earliest = _next_stop_after_py(table, start_min)
    if earliest is not None and earliest < end_min:
        return earliest
    return end_min


def _set_timer_effects(
    state: core.GameState, timer_id: str, entry: TimerEntry
) -> core.Effects:
    """构造登记或更新单条定时器的不可变内核效果；与快照现值相同时返回空元组。"""
    tid = _require_timer_id(timer_id)
    encoded = encode_entry(entry)
    table = _raw_table(state)
    if table is not None and tid in table and decode_entry(table[tid]) == entry:
        return ()
    return (core.Change(None, KEY, "set", {"id": tid, "entry": encoded}),)


def set_oneshot(state: core.GameState, timer_id: str, at: int) -> core.Effects:
    """生成登记或更新命名一次性定时器的不可变内核效果；配置未变时返回空元组。"""
    return _set_timer_effects(state, timer_id, OneShotTimer(at=at))


def set_periodic(
    state: core.GameState,
    timer_id: str,
    interval: int,
    anchor: int = 0,
) -> core.Effects:
    """生成登记或修改命名周期定时器的不可变内核效果；配置未变时返回空元组。"""
    return _set_timer_effects(
        state, timer_id, PeriodicTimer(interval=interval, anchor=anchor)
    )


def cancel(state: core.GameState, timer_id: str) -> core.Effects:
    """生成取消命名定时器的不可变内核效果；定时器不存在时返回空元组。"""
    tid = _require_timer_id(timer_id)
    table = _raw_table(state)
    if table is None or tid not in table:
        return ()
    return (core.Change(None, KEY, "cancel", {"id": tid}),)


def apply_timer_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """应用 clock_timers.table 规则变更（set/cancel），返回更新后的不可变 GameState。"""
    if change.who is not None:
        raise ValueError(f"{KEY} is a global state key")
    operand = change.operand
    if not isinstance(operand, Mapping):
        raise TypeError("clock_timers Change operand must be a mapping")
    tid = _require_timer_id(operand.get("id"))
    if change.op == "set":
        entry = decode_entry(operand.get("entry"))
        encoded = encode_entry(entry)
        table = _raw_table(game)
        if (
            table is not None
            and tid in table
            and decode_entry(table[tid]) == entry
        ):
            return game
        return core.with_map_updates(game, None, KEY, {tid: encoded})
    if change.op == "cancel":
        table = _raw_table(game)
        if table is None or tid not in table:
            return game
        return core.with_map_updates(game, None, KEY, {tid: core.DELETE})
    raise ValueError(f"unknown clock_timers op: {change.op!r}")
