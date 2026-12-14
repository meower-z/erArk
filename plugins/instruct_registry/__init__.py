"""
指令处理登记表（plugins.instruct_registry）
===========================================
基础设施插件：维护启动期登记的指令处理函数与行动开始阶段钩子表，
统一承接旧版指令系统与玩法插件的指令登记与派发，不携带任何玩法领域语义。
"""

from __future__ import annotations

from plugins.instruct_registry._models import (
    InstructContext as InstructContext,
    InstructEntry as InstructEntry,
    InstructHandler as InstructHandler,
    InstructPlan as InstructPlan,
    InstructResult as InstructResult,
    InstructStartContext as InstructStartContext,
    StartPartEntry as StartPartEntry,
    StartPartHandler as StartPartHandler,
)
from plugins.instruct_registry._registry import (
    InstructRegistry as InstructRegistry,
)

_REGISTRY = InstructRegistry()

register_instruct = _REGISTRY.register
unregister_instruct = _REGISTRY.unregister
get_instruct = _REGISTRY.get
has_instruct = _REGISTRY.has
active_instructs = _REGISTRY.active_instructs
instruct_ids = _REGISTRY.instruct_ids
run_instruct = _REGISTRY.run_instruct
on_change = _REGISTRY.on_change
register_start_part = _REGISTRY.register_start_part
unregister_start_part = _REGISTRY.unregister_start_part
get_start_part = _REGISTRY.get_start_part
has_start_part = _REGISTRY.has_start_part
active_start_parts = _REGISTRY.active_start_parts
start_part_names = _REGISTRY.start_part_names
run_start_part = _REGISTRY.run_start_part
on_start_change = _REGISTRY.on_start_change
discard_owners = _REGISTRY.discard_owners

__all__ = (
    "InstructContext",
    "InstructEntry",
    "InstructHandler",
    "InstructPlan",
    "InstructRegistry",
    "InstructResult",
    "InstructStartContext",
    "StartPartEntry",
    "StartPartHandler",
    "active_instructs",
    "active_start_parts",
    "discard_owners",
    "get_instruct",
    "get_start_part",
    "has_instruct",
    "has_start_part",
    "instruct_ids",
    "on_change",
    "on_start_change",
    "register_instruct",
    "register_start_part",
    "run_instruct",
    "run_start_part",
    "start_part_names",
    "unregister_instruct",
    "unregister_start_part",
)
