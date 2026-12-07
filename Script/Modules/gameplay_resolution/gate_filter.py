"""
通用声明式门控自适应筛选引擎兼容重导出入口（gate_filter）：
领域无关实现已归属至 Script.Kernel.gate_filter，本模块保留原有公开符号导入路径。
"""

from Script.Kernel.gate_filter import (
    AttrContains,
    AttrEq,
    Gate,
    GateFilter,
    GateSortKey,
    Pred,
    PredicateEvalFn,
)

__all__ = [
    "AttrContains",
    "AttrEq",
    "Gate",
    "GateFilter",
    "GateSortKey",
    "Pred",
    "PredicateEvalFn",
]
