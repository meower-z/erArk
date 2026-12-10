"""
内核 Rust 原生扩展加载器
=======================
统一加载 Script.Kernel._erark_rust 原生扩展，并在设置环境变量
ERARK_REQUIRE_RUST=1 时强制要求扩展可用；设置 ERARK_DISABLE_RUST=1
（且未设置 ERARK_REQUIRE_RUST=1）时显式禁用原生扩展，供纯 Python 验证与基准测试使用。
"""

import importlib
import os
from collections.abc import Mapping
from types import MappingProxyType, ModuleType
from typing import Any

REQUIRE_RUST_ENV = "ERARK_REQUIRE_RUST"
""" 强制要求加载 Rust 原生扩展的环境变量名 """
DISABLE_RUST_ENV = "ERARK_DISABLE_RUST"
""" 显式禁用 Rust 原生扩展、强制走纯 Python 内核路径的环境变量名 """
EXPECTED_ABI_VERSION: tuple[int, int, int] = (0, 25, 0)
""" 当前 Python 内核期望的 Rust 原生扩展 ABI 版本号 """
_EXTENSION_MODULE = "Script.Kernel._erark_rust"
""" 原生扩展模块的完整导入路径 """
_TRUTHY_VALUES = frozenset(("1", "true", "yes", "on"))
""" 视为启用强制模式的环境变量取值集合 """


def _require_rust_enabled() -> bool:
    """
    判断环境变量 ERARK_REQUIRE_RUST 是否处于强制开启状态。
    Keyword arguments:
    无
    Return arguments:
    bool -- 强制要求原生扩展时返回 True
    """
    raw = os.environ.get(REQUIRE_RUST_ENV, "").strip().lower()
    return raw in _TRUTHY_VALUES


def _disable_rust_enabled() -> bool:
    """
    判断环境变量 ERARK_DISABLE_RUST 是否处于显式禁用原生扩展状态。
    Keyword arguments:
    无
    Return arguments:
    bool -- 显式禁用原生扩展时返回 True
    """
    raw = os.environ.get(DISABLE_RUST_ENV, "").strip().lower()
    return raw in _TRUTHY_VALUES


def load_native() -> ModuleType | None:
    """
    尝试加载 Rust 原生扩展模块；当 ERARK_DISABLE_RUST=1 且未设置 ERARK_REQUIRE_RUST=1
    时直接返回 None，缺失或 ABI 不匹配时按 ERARK_REQUIRE_RUST 决定抛错或返回 None。
    Keyword arguments:
    无
    Return arguments:
    ModuleType | None -- 加载成功返回模块对象，禁用或未强制且缺失时返回 None
    """
    if _disable_rust_enabled() and not _require_rust_enabled():
        return None
    try:
        mod = importlib.import_module(_EXTENSION_MODULE)
    except ImportError as exc:
        if _require_rust_enabled():
            raise ImportError(
                f"{_EXTENSION_MODULE} is required when {REQUIRE_RUST_ENV}=1; "
                "run `python tools/build_rust.py` to build it"
            ) from exc
        return None
    actual_abi = getattr(mod, "ABI_VERSION", None)
    if actual_abi != EXPECTED_ABI_VERSION:
        if _require_rust_enabled():
            raise ImportError(
                f"{_EXTENSION_MODULE} ABI_VERSION mismatch: expected "
                f"{EXPECTED_ABI_VERSION}, got {actual_abi!r}; "
                "run `python tools/build_rust.py` to rebuild it"
            )
        return None
    return mod


def has_native() -> bool:
    """
    检查 Rust 原生扩展是否可成功加载。
    Keyword arguments:
    无
    Return arguments:
    bool -- 可加载时为 True，否则为 False
    """
    return load_native() is not None


def require_native() -> ModuleType:
    """
    要求并返回已加载的 Rust 原生扩展模块，不可用时抛出 ImportError。
    Keyword arguments:
    无
    Return arguments:
    ModuleType -- 已加载的原生扩展模块
    """
    mod = load_native()
    if mod is None:
        raise ImportError(
            f"{_EXTENSION_MODULE} is not built; "
            "run `python tools/build_rust.py` to build it"
        )
    return mod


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
    world_rt: Any = None,
) -> Any:
    """构造 Rust KernelEngine 实例并注入内核运行时绑定表"""
    if rust_mod is None:
        return None
    resolved_world_rt = (
        world_rt
        if world_rt is not None
        else getattr(core_module, "_world_rt", None)
    )
    from Script.Kernel.commit_hooks import (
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
        _collect_writes,
        _rule_frames,
        begin_rule_writes,
        end_rule_writes,
        record_writes,
        run_rule_all,
    )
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
            "world_rt": resolved_world_rt,
        }
    )
