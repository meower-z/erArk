"""
角色可用性标记插件公开入口：
提供 7 个 erArk 预设可用性标记、开放无冲突共登与逻辑 OR 贡献注册表、派生组合标记、
pure_expr 表达式构造辅助以及基于 expr_symbols.SymbolEngine 的只读已编译查询门面。
"""

from plugins.character_availability_flag_registry._compiled import (
    CompiledAvailabilityFlags,
)
from plugins.character_availability_flag_registry._registry import (
    AvailabilityFlagRegistry,
)
from plugins.character_availability_flag_registry._types import (
    ABNORMAL_ATTIRE,
    FLAG_SYMBOL_PREFIX,
    HIGH_PRIORITY_ERRAND,
    IMMOBILIZED,
    IMPAIRED_CONSCIOUSNESS,
    OFF_ISLAND,
    PHYSIOLOGICAL_NEEDS,
    PLUGIN_ID,
    PRESET_FLAG_NAMES,
    PRESET_FLAGS,
    UNCONSCIOUS,
    AvailabilityFlagError,
    FlagConflictError,
    FlagContribution,
    FlagKind,
    FlagSpec,
    FlagSpecSource,
    InvalidFlagNameError,
    UnknownFlagError,
    all_flags_expr,
    any_flag_expr,
    flag_expr,
    flag_ref,
    flag_symbol,
    none_flags_expr,
    validate_flag_name,
)

__all__ = (
    "ABNORMAL_ATTIRE",
    "AvailabilityFlagError",
    "AvailabilityFlagRegistry",
    "CompiledAvailabilityFlags",
    "FLAG_SYMBOL_PREFIX",
    "FlagConflictError",
    "FlagContribution",
    "FlagKind",
    "FlagSpec",
    "FlagSpecSource",
    "HIGH_PRIORITY_ERRAND",
    "IMMOBILIZED",
    "IMPAIRED_CONSCIOUSNESS",
    "InvalidFlagNameError",
    "OFF_ISLAND",
    "PHYSIOLOGICAL_NEEDS",
    "PLUGIN_ID",
    "PRESET_FLAGS",
    "PRESET_FLAG_NAMES",
    "UNCONSCIOUS",
    "UnknownFlagError",
    "all_flags_expr",
    "any_flag_expr",
    "flag_expr",
    "flag_ref",
    "flag_symbol",
    "none_flags_expr",
    "validate_flag_name",
)
