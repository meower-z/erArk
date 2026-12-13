"""
跨日结算钩子登记表（plugins.new_day_registry）
============================================
基础设施插件：维护按当前对局会话重建的跨日结算钩子处理表，
统一承接跨日主流程（day）与基地日结（base）两个阶段，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from Script.Kernel import contract

PHASE_DAY = "day"
""" 跨日主流程阶段（past_day_settle.update_new_day） """

PHASE_BASE = "base"
""" 基地每日资源结算阶段（basement.update_base_resouce_newday） """

PHASES: tuple[str, ...] = (PHASE_DAY, PHASE_BASE)
""" 登记表支持的全部跨日结算阶段标识 """

_VALID_PHASES: frozenset[str] = frozenset(PHASES)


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


type NewDayHandler = Callable[
    [contract.BaseView, NewDayContext], contract.Changes
]
""" 单个跨日结算钩子处理函数签名：(view, context) -> tuple[Change, ...] """


@dataclass(frozen=True, slots=True)
class NewDayEntry:
    """已登记的单个跨日结算钩子项"""

    name: str
    phase: str
    owner: str
    handler: NewDayHandler
    order: int = 0
    always_on: bool = False


def _check_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError(
            f"new-day hook name must be non-empty str, got {name!r}"
        )
    return name


def _check_phase(phase: object) -> str:
    if not isinstance(phase, str) or phase not in _VALID_PHASES:
        raise ValueError(
            f"new-day phase must be one of {PHASES!r}, got {phase!r}"
        )
    return phase


def _check_context(context: object) -> NewDayContext:
    if not isinstance(context, NewDayContext):
        raise TypeError(
            f"new-day context must be NewDayContext, got {context!r}"
        )
    return context


def _check_changes(result: object, name: str) -> contract.Changes:
    if not isinstance(result, tuple) or not all(
        contract.is_change(c) for c in result
    ):
        raise TypeError(
            f"new_day_registry {name!r} must return tuple[Change, ...], got {result!r}"
        )
    return cast(contract.Changes, result)


class NewDayRegistry:
    """按会话活跃归属与显式排序位就地重建的跨日结算钩子登记表"""

    def __init__(self) -> None:
        self._active: dict[str, list[NewDayEntry]] = {
            phase: [] for phase in PHASES
        }
        self._defs: dict[str, tuple[int, NewDayEntry]] = {}
        self._seq: int = 0
        self._active_owners: tuple[str, ...] = ()

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按排序位、常驻优先、活跃归属顺序与登记顺序就地重建各阶段激活钩子表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        owner_rank = {owner: idx for idx, owner in enumerate(deduped)}
        selected: dict[str, list[tuple[int, int, int, NewDayEntry]]] = {
            phase: [] for phase in PHASES
        }
        for seq, entry in self._defs.values():
            if entry.always_on:
                rank = -1
            elif entry.owner in owner_rank:
                rank = owner_rank[entry.owner]
            else:
                continue
            selected[entry.phase].append((entry.order, rank, seq, entry))
        for phase in PHASES:
            bucket = selected[phase]
            bucket.sort(key=lambda item: (item[0], item[1], item[2]))
            active = self._active[phase]
            active.clear()
            active.extend(item[3] for item in bucket)

    def register(
        self,
        name: str,
        handler: NewDayHandler,
        *,
        phase: str = PHASE_DAY,
        owner: str | None = None,
        order: int = 0,
        always_on: bool = False,
    ) -> None:
        """登记跨日结算钩子函数；常驻或归属处于当前会话活跃列表时立即生效"""
        checked_name = _check_name(name)
        checked_phase = _check_phase(phase)
        if not callable(handler):
            raise TypeError(
                f"new-day handler for {checked_name!r} must be callable, got {handler!r}"
            )
        resolved_owner = handler.__module__ if owner is None else owner
        if not isinstance(resolved_owner, str) or not resolved_owner:
            raise ValueError(
                f"new-day owner must be non-empty str, got {resolved_owner!r}"
            )
        if type(order) is not int:
            raise TypeError(
                f"new-day order for {checked_name!r} must be int, got {order!r}"
            )
        if not isinstance(always_on, bool):
            raise TypeError(
                f"new-day always_on for {checked_name!r} must be bool, got {always_on!r}"
            )
        prev = self._defs.get(checked_name)
        if prev is not None and prev[1].owner == resolved_owner:
            seq = prev[0]
        else:
            self._seq += 1
            seq = self._seq
        entry = NewDayEntry(
            name=checked_name,
            phase=checked_phase,
            owner=resolved_owner,
            handler=handler,
            order=order,
            always_on=always_on,
        )
        was_active = prev is not None and (
            prev[1].always_on or prev[1].owner in self._active_owners
        )
        self._defs[checked_name] = (seq, entry)
        if always_on or resolved_owner in self._active_owners or was_active:
            self.rebuild(self._active_owners)

    def unregister(self, name: str, *, owner: str | None = None) -> None:
        """移除已登记的跨日结算钩子并在当前会话受影响时同步重建"""
        checked_name = _check_name(name)
        if owner is not None and (not isinstance(owner, str) or not owner):
            raise ValueError(
                f"new-day owner must be non-empty str, got {owner!r}"
            )
        existing = self._defs.get(checked_name)
        if existing is None:
            return
        entry = existing[1]
        if owner is not None and entry.owner != owner:
            return
        self._defs.pop(checked_name, None)
        if entry.always_on or entry.owner in self._active_owners:
            self.rebuild(self._active_owners)

    def active_hooks(self, phase: str | None = None) -> tuple[NewDayEntry, ...]:
        """按执行顺序返回指定阶段或全部阶段当前会话已激活的跨日结算钩子项"""
        if phase is None:
            return tuple(
                entry for stage in PHASES for entry in self._active[stage]
            )
        checked_phase = _check_phase(phase)
        return tuple(self._active[checked_phase])

    def hook_names(self, phase: str | None = None) -> tuple[str, ...]:
        """按执行顺序返回指定阶段或全部阶段当前会话已激活的跨日结算钩子名称"""
        return tuple(entry.name for entry in self.active_hooks(phase))

    def collect_phase(
        self,
        phase: str,
        view: contract.BaseView,
        context: NewDayContext,
    ) -> contract.Changes:
        """使用指定只读视图纯函数式收集指定阶段全部激活钩子返回的变更，不提交内核"""
        checked_phase = _check_phase(phase)
        checked_context = _check_context(context)
        collected: list[contract.Change] = []
        for entry in tuple(self._active[checked_phase]):
            changes = _check_changes(
                entry.handler(view, checked_context), entry.name
            )
            if changes:
                collected.extend(changes)
        return tuple(collected)

    def run_phase(self, phase: str, context: NewDayContext) -> None:
        """按活跃顺序执行指定阶段全部激活钩子，并在本阶段结束后统一提交契约变更"""
        checked_phase = _check_phase(phase)
        checked_context = _check_context(context)
        entries = tuple(self._active[checked_phase])
        collected: list[contract.Change] = []
        for entry in entries:
            view = contract.view(entry.owner)
            changes = _check_changes(
                entry.handler(view, checked_context), entry.name
            )
            if changes:
                collected.extend(changes)
        if collected:
            contract.submit(tuple(collected))


_REGISTRY = NewDayRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_hook = _REGISTRY.register
unregister_hook = _REGISTRY.unregister
active_hooks = _REGISTRY.active_hooks
hook_names = _REGISTRY.hook_names
collect_phase = _REGISTRY.collect_phase
run_phase = _REGISTRY.run_phase

__all__ = (
    "NewDayContext",
    "NewDayEntry",
    "NewDayHandler",
    "NewDayRegistry",
    "PHASES",
    "PHASE_BASE",
    "PHASE_DAY",
    "active_hooks",
    "collect_phase",
    "hook_names",
    "register_hook",
    "run_phase",
    "unregister_hook",
)
