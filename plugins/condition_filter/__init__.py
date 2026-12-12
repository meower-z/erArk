"""条件筛选插件公开入口：提供声明式条件原语与共享索引树批量筛选器。"""

from plugins.condition_filter._filter import (
    AttrContains,
    AttrEq,
    Condition,
    ConditionFilter,
    ConditionSortKey,
    Pred,
    PredicateEvalFn,
)

from plugins.condition_filter._incremental import (
    FilterCursor,
    IncrementalFilter,
)

__all__ = [
    "AttrContains",
    "AttrEq",
    "Condition",
    "ConditionFilter",
    "ConditionSortKey",
    "FilterCursor",
    "IncrementalFilter",
    "Pred",
    "PredicateEvalFn",
]
