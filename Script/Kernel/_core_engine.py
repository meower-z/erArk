"""
内核 Rust KernelEngine 构造与绑定注入辅助
========================================
封装仅属于 Script.Kernel.core 的 Rust KernelEngine 实例化与符号绑定表组装，
使共享扩展加载器 Script.Kernel._native 保持零内核子系统依赖的纯净层级边界。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType, ModuleType
from typing import Any, Literal

from Script.Kernel._world_boundary import State
from Script.Kernel._world_commit import CommitCause
from Script.Kernel.effects import (
    AddCharacter,
    Intercept,
    Interrupt,
    Notice,
    RemoveCharacter,
    StateChange,
)
from Script.Kernel.scheduler import ActionScheduler
from Script.Kernel.state import (
    Action,
    ActionStatus,
    Character,
    GameState,
    diff_map_keys,
    frozen,
    is_persistent_map,
)
from Script.Kernel.triggers import TriggerTracker

type Phase = Literal["idle", "pick", "settle"]


class _RetiredChange:
    pass


class _EmptyCommitHooks:
    _router = object()

    @staticmethod
    def has_loaded() -> bool:
        return False


_EMPTY_COMMIT_HOOKS = _EmptyCommitHooks()
_EMPTY_OWNERS: dict[str, str] = {}


def _retired_op(*_args: object, **_kwargs: object) -> Any:
    raise RuntimeError("legacy GameState dual-track retired")


class _EngineCoreProxy:
    __slots__ = ("_mod",)

    def __init__(self, mod: ModuleType) -> None:
        object.__setattr__(self, "_mod", mod)

    def __getattribute__(self, name: str) -> Any:
        if name == "_commit_hooks":
            return _EMPTY_COMMIT_HOOKS
        if name == "_owners":
            return _EMPTY_OWNERS
        mod = object.__getattribute__(self, "_mod")
        if name == "__dict__":
            return mod.__dict__
        return getattr(mod, name)


@dataclass(slots=True)
class _RunContext:
    state: State
    boundary: State
    phase: Phase = "idle"
    dead: list[tuple[object, ...]] = field(default_factory=list)
    sub: int = 0
    unsettled: int = 0
    commit_cause: CommitCause = "direct"
    current_action: Action | None = None
    current_time_window: tuple[int, int] | None = None
    scheduler: ActionScheduler = field(default_factory=ActionScheduler)
    triggers: TriggerTracker = field(default_factory=TriggerTracker)


def build_rust_engine(
    rust_mod: Any,
    core_module: ModuleType,
    context: Any,
    bodies: Any,
    actions: Any,
    lifecycle: Any,
    orig_fire_event: Any,
    eval_trigger_check: Any,
    send_fn: Any,
    idle_name: str,
    cycle_limit: int,
    changelist_cls: Any,
    dropped_cls: Any,
    event_cycle_cls: Any,
    event_still_true_cls: Any,
    hook_sealed_cls: Any,
    pick_aborted_cls: Any,
    world_rt: Any,
) -> Any:
    """构造 Rust KernelEngine 实例并显式注入内核运行时与 WorldRuntime 绑定表"""
    if rust_mod is None:
        return None
    empty_frames: list[Any] = []
    return rust_mod.KernelEngine(
        {
            "core_module": _EngineCoreProxy(core_module),
            "context": context,
            "bodies": bodies,
            "actions": actions,
            "lifecycle": lifecycle,
            "orig_fire_event": orig_fire_event,
            "GameState": GameState,
            "Character": Character,
            "Action": Action,
            "IN_PROGRESS": ActionStatus.IN_PROGRESS,
            "FINISHED": ActionStatus.FINISHED,
            "INTERRUPTED": ActionStatus.INTERRUPTED,
            "StateChange": StateChange,
            "Change": _RetiredChange,
            "Interrupt": Interrupt,
            "AddCharacter": AddCharacter,
            "RemoveCharacter": RemoveCharacter,
            "Notice": Notice,
            "Intercept": Intercept,
            "CommitDelta": _RetiredChange,
            "Changelist": changelist_cls,
            "DroppedChanges": dropped_cls,
            "EventCycle": event_cycle_cls,
            "EventStillTrue": event_still_true_cls,
            "HookSealed": hook_sealed_cls,
            "_PickAborted": pick_aborted_cls,
            "run_rule_all": _retired_op,
            "begin_data_only_scope": _retired_op,
            "end_data_only_scope": _retired_op,
            "data_only_frames": empty_frames,
            "record_data_only_chars": _retired_op,
            "begin_rule_writes": _retired_op,
            "end_rule_writes": _retired_op,
            "rule_frames": empty_frames,
            "record_writes": _retired_op,
            "_collect_writes": _retired_op,
            "frozen": frozen,
            "is_persistent_map": is_persistent_map,
            "diff_map_keys": diff_map_keys,
            "Mapping": Mapping,
            "MappingProxyType": MappingProxyType,
            "_eval_trigger_check": eval_trigger_check,
            "transition_snapshot": _retired_op,
            "_send": send_fn,
            "idle_name": idle_name,
            "cycle_limit": cycle_limit,
            "world_rt": world_rt,
        }
    )
