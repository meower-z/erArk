"""纯表达式插件公开入口：提供无副作用布尔表达式与精确有理数公式求值器。"""

from plugins.pure_expr._expr import BoolExpr, FormulaExpr
from plugins.pure_expr._fallback import (
    MAX_EXPR_DEPTH,
    BoolEvalFn,
    CmpOp,
    FormulaEvalFn,
    RationalInput,
    ScalarValue,
)

__all__ = [
    "BoolEvalFn",
    "BoolExpr",
    "CmpOp",
    "FormulaEvalFn",
    "FormulaExpr",
    "MAX_EXPR_DEPTH",
    "RationalInput",
    "ScalarValue",
]
