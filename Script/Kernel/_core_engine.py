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
from Script.Kernel.commit_hooks import (
    CommitCause,
    CommitDelta,
    transition_snapshot,
)
from Script.Kernel.effects import (
    AddCharacter,
    Change,
    Intercept,
    Interrupt,
    Notice,
    RemoveCharacter,
    StateChange,
)
from Script.Kernel.read_track import (
    TrackedGameState,
    _collect_writes,
    _rule_frames,
    begin_rule_writes,
    end_rule_writes,
    record_writes,
    run_rule_all,
)
from Script.Kernel.scheduler import ActionScheduler
from Script.Kernel.state import (
    Action,
    ActionStatus,
    Character,
    GameState,
    _data_only_frames,
    _record_data_only_chars,
    begin_data_only_scope,
    diff_map_keys,
    end_data_only_scope,
    frozen,
    is_persistent_map,
)
from Script.Kernel.triggers import TriggerTracker

type Phase = Literal["idle", "pick", "settle"]


@dataclass(slots=True)
class _RunContext:
    state: State
    boundary: State
    read_view: TrackedGameState | None = None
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
    return rust_mod.KernelEngine(
        {
            "core_module": core_module,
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
            "Change": Change,
            "Interrupt": Interrupt,
            "AddCharacter": AddCharacter,
            "RemoveCharacter": RemoveCharacter,
            "Notice": Notice,
            "Intercept": Intercept,
            "CommitDelta": CommitDelta,
            "Changelist": changelist_cls,
            "DroppedChanges": dropped_cls,
            "EventCycle": event_cycle_cls,
            "EventStillTrue": event_still_true_cls,
            "HookSealed": hook_sealed_cls,
            "_PickAborted": pick_aborted_cls,
            "run_rule_all": run_rule_all,
            "begin_data_only_scope": begin_data_only_scope,
            "end_data_only_scope": end_data_only_scope,
            "data_only_frames": _data_only_frames,
            "record_data_only_chars": _record_data_only_chars,
            "begin_rule_writes": begin_rule_writes,
            "end_rule_writes": end_rule_writes,
            "rule_frames": _rule_frames,
            "record_writes": record_writes,
            "_collect_writes": _collect_writes,
            "frozen": frozen,
            "is_persistent_map": is_persistent_map,
            "diff_map_keys": diff_map_keys,
            "Mapping": Mapping,
            "MappingProxyType": MappingProxyType,
            "_eval_trigger_check": eval_trigger_check,
            "transition_snapshot": transition_snapshot,
            "_send": send_fn,
            "idle_name": idle_name,
            "cycle_limit": cycle_limit,
            "world_rt": world_rt,
        }
    )
