"""
玩法与内核的唯一后端无关契约入口（Script.Kernel.contract）
========================================================
玩法插件仅需导入本模块（及标准库与已声明依赖的公开导出）即可声明状态、
只读边界视图、不可变变更、行动、零耗时管理命令、事件、派生索引、键控随机数与迁移。
底层存储（World、Journal、列槽位、原生实现）完全隐藏于本模块之后。
"""

from __future__ import annotations

from Script.Kernel._contract_changes import (
    Change as Change,
    Changes as Changes,
    ClaimContext as ClaimContext,
    ConflictingWrites as ConflictingWrites,
    ContractError as ContractError,
    Emit as Emit,
    FieldAdd as FieldAdd,
    FieldSet as FieldSet,
    InterruptChange as InterruptChange,
    MapDelete as MapDelete,
    MapPut as MapPut,
    ReadOnlyViolationError as ReadOnlyViolationError,
    StaleReadError as StaleReadError,
    StaleViewError as StaleViewError,
    UndeclaredLegacyReadError as UndeclaredLegacyReadError,
    UndeclaredWatchError as UndeclaredWatchError,
    emit as emit,
    interrupt as interrupt,
    is_change as is_change,
)
from Script.Kernel._contract_commit import (
    commit_changes as commit_changes,
    set_stale_read_check as set_stale_read_check,
    stale_read_enabled as stale_read_enabled,
    stale_read_guard as stale_read_guard,
)
from Script.Kernel._contract_fields import (
    NUM_SCALE as NUM_SCALE,
    WATCH_ACTIONS as ACTIONS,
    WATCH_CLOCK as CLOCK,
    WATCH_ROSTER as ROSTER,
    CharacterField as CharacterField,
    CharacterMap as CharacterMap,
    EventScope as EventScope,
    GlobalField as GlobalField,
    GlobalMap as GlobalMap,
    IndexDef as IndexDef,
    ValueKind as ValueKind,
    WatchTarget as WatchTarget,
)
from Script.Kernel._contract_plugin import (
    ActionDef as ActionDef,
    ClaimDef as ClaimDef,
    CommandDef as CommandDef,
    EmitSubDef as EmitSubDef,
    EventDef as EventDef,
    Plugin as Plugin,
)
from Script.Kernel._contract_rng import (
    SAVE_SEED_KEY as SAVE_SEED_KEY,
    KeyedRng as KeyedRng,
    Xoshiro256StarStar as Xoshiro256StarStar,
)
from Script.Kernel._contract_runtime import (
    RUNTIME as _RUNTIME,
    ContractRuntime as ContractRuntime,
)
from Script.Kernel._contract_session import (
    SESSION_ACTIVATION as _SESSION_ACTIVATION,
    SessionActivation as SessionActivation,
)
from Script.Kernel._contract_synthetic import (
    SyntheticTriggerView as SyntheticTriggerView,
    SyntheticView as SyntheticView,
)
from Script.Kernel._contract_view import (
    BaseView as BaseView,
    TriggerView as TriggerView,
    View as View,
    WatchSet as WatchSet,
    compile_watch as compile_watch,
)

mount_plugins = _RUNTIME.mount_plugins
unmount_plugins = _RUNTIME.unmount_plugins
active_plugins = _RUNTIME.active_plugins
active_plugin = _RUNTIME.plugin
legacy_reads_of = _RUNTIME.legacy_reads_of
active_owners = _SESSION_ACTIVATION.active_owners
on_activate = _SESSION_ACTIVATION.on_activate
view = _RUNTIME.view
submit = _RUNTIME.submit
run_command = _RUNTIME.run_command
set_strict_watch = _RUNTIME.set_strict_watch
refresh_indexes = _RUNTIME.refresh_indexes
verify_index_parity = _RUNTIME.verify_index_parity
run_claim_and_adopt = _RUNTIME.run_claim_and_adopt

__all__ = (
    "ACTIONS",
    "ActionDef",
    "BaseView",
    "CLOCK",
    "Change",
    "Changes",
    "CharacterField",
    "CharacterMap",
    "ClaimContext",
    "ClaimDef",
    "CommandDef",
    "ConflictingWrites",
    "ContractError",
    "ContractRuntime",
    "Emit",
    "EmitSubDef",
    "EventDef",
    "EventScope",
    "FieldAdd",
    "FieldSet",
    "GlobalField",
    "GlobalMap",
    "IndexDef",
    "InterruptChange",
    "KeyedRng",
    "NUM_SCALE",
    "Plugin",
    "ROSTER",
    "ReadOnlyViolationError",
    "SAVE_SEED_KEY",
    "SessionActivation",
    "StaleReadError",
    "StaleViewError",
    "SyntheticTriggerView",
    "SyntheticView",
    "TriggerView",
    "UndeclaredLegacyReadError",
    "UndeclaredWatchError",
    "ValueKind",
    "View",
    "WatchSet",
    "WatchTarget",
    "Xoshiro256StarStar",
    "active_owners",
    "active_plugin",
    "active_plugins",
    "commit_changes",
    "compile_watch",
    "emit",
    "interrupt",
    "is_change",
    "legacy_reads_of",
    "mount_plugins",
    "on_activate",
    "refresh_indexes",
    "run_claim_and_adopt",
    "run_command",
    "set_stale_read_check",
    "set_strict_watch",
    "stale_read_enabled",
    "stale_read_guard",
    "submit",
    "unmount_plugins",
    "verify_index_parity",
    "view",
)
