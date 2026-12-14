"""
跨日结算钩子登记表（plugins.new_day_registry）
============================================
基础设施插件：维护启动期登记的跨日结算钩子处理表，
支持任意非空阶段标识与显式排序位，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from Script.Kernel import contract

PHASE_DAY = "day"
""" 默认跨日结算阶段标识 """


@dataclass(frozen=True, slots=True)
class NewDayContext:
    """单次跨日结算的不可变日历上下文"""

    day: int
    weekday: int

    def __post_init__(self) -> None:
        if type(self.day) is not int or self.day < 0:
            raise ValueError(f"day must be non-negative int, got {self.day!r}")
        if type(self.weekday) is not int or not (0 <= self.weekday <= 6):
            raise ValueError(
                f"weekday must be int in 0..6, got {self.weekday!r}"
            )


type NewDayHandler = Callable[[contract.WriteHandle, NewDayContext], None]


@dataclass(frozen=True, slots=True)
class NewDayEntry:
    """已登记的单个跨日结算钩子项"""

    name: str
    phase: str
    owner: str
    handler: NewDayHandler
    order: int = 0


def wrap_step(fn: Callable[[], object]) -> NewDayHandler:
    if not callable(fn):
        raise TypeError(f"new-day step must be callable, got {fn!r}")

    def _run(_handle: contract.WriteHandle, _context: NewDayContext) -> None:
        fn()

    return _run


def _check_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"new-day {label} must be non-empty str, got {value!r}"
        )
    return value


def _check_context(context: object) -> NewDayContext:
    if not isinstance(context, NewDayContext):
        raise TypeError(
            f"new-day context must be NewDayContext, got {context!r}"
        )
    return context


class NewDayRegistry:
    """按显式排序位与登记顺序排列的跨日结算钩子登记表"""

    def __init__(self) -> None:
        self._active: dict[str, tuple[NewDayEntry, ...]] = {}
        self._defs: dict[str, tuple[int, NewDayEntry]] = {}
        self._seq: int = 0

    def _refresh(self) -> None:
        grouped: dict[str, list[tuple[int, int, NewDayEntry]]] = {}
        for seq, entry in self._defs.values():
            grouped.setdefault(entry.phase, []).append(
                (entry.order, seq, entry)
            )
        self._active.clear()
        for phase in sorted(grouped):
            bucket = grouped[phase]
            bucket.sort(key=lambda item: (item[0], item[1]))
            self._active[phase] = tuple(item[2] for item in bucket)

    def register(
        self,
        name: str,
        handler: NewDayHandler,
        *,
        phase: str = PHASE_DAY,
        owner: str | None = None,
        order: int = 0,
    ) -> None:
        """登记跨日结算钩子函数；跨归属重名拒绝，同归属覆盖更新"""
        checked_name = _check_str(name, "hook name")
        checked_phase = _check_str(phase, "phase")
        if not callable(handler):
            raise TypeError(
                f"new-day handler for {checked_name!r} must be callable, got {handler!r}"
            )
        resolved_owner = _check_str(
            handler.__module__ if owner is None else owner, "owner"
        )
        if type(order) is not int:
            raise TypeError(
                f"new-day order for {checked_name!r} must be int, got {order!r}"
            )
        prev = self._defs.get(checked_name)
        if prev is None:
            self._seq += 1
            seq = self._seq
        elif prev[1].owner != resolved_owner:
            raise ValueError(
                f"new-day hook {checked_name!r} already registered to "
                f"{prev[1].owner!r}, cannot register to {resolved_owner!r}"
            )
        else:
            seq = prev[0]
        entry = NewDayEntry(
            checked_name,
            checked_phase,
            resolved_owner,
            handler,
            order,
        )
        self._defs[checked_name] = (seq, entry)
        self._refresh()

    def unregister(self, name: str, *, owner: str | None = None) -> None:
        """移除已登记的跨日结算钩子"""
        checked_name = _check_str(name, "hook name")
        checked_owner = None if owner is None else _check_str(owner, "owner")
        existing = self._defs.get(checked_name)
        if existing is None:
            return
        if checked_owner is not None and existing[1].owner != checked_owner:
            return
        self._defs.pop(checked_name, None)
        self._refresh()

    def active_hooks(self, phase: str | None = None) -> tuple[NewDayEntry, ...]:
        """按执行顺序返回指定阶段或全部阶段已登记的跨日结算钩子项"""
        if phase is None:
            return tuple(
                entry for bucket in self._active.values() for entry in bucket
            )
        return self._active.get(_check_str(phase, "phase"), ())

    def hook_names(self, phase: str | None = None) -> tuple[str, ...]:
        """按执行顺序返回指定阶段或全部阶段已登记的跨日结算钩子名称"""
        return tuple(entry.name for entry in self.active_hooks(phase))

    def run_phase(
        self,
        phase: str,
        handle: contract.WriteHandle,
        context: NewDayContext,
    ) -> None:
        entries = self._active.get(_check_str(phase, "phase"), ())
        checked_context = _check_context(context)
        for entry in entries:
            entry.handler(handle.for_plugin(entry.owner), checked_context)

    def discard_owners(self, stale: Callable[[str], bool]) -> None:
        """注销全部满足 stale(owner) 的跨天结算钩子"""
        for entry in self.active_hooks():
            if stale(entry.owner):
                self.unregister(entry.name)


_REGISTRY = NewDayRegistry()

register_hook = _REGISTRY.register
unregister_hook = _REGISTRY.unregister
active_hooks = _REGISTRY.active_hooks
hook_names = _REGISTRY.hook_names
run_phase = _REGISTRY.run_phase
discard_owners = _REGISTRY.discard_owners

__all__ = (
    "NewDayContext",
    "NewDayEntry",
    "NewDayHandler",
    "NewDayRegistry",
    "PHASE_DAY",
    "active_hooks",
    "discard_owners",
    "hook_names",
    "register_hook",
    "run_phase",
    "unregister_hook",
    "wrap_step",
)
