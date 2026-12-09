"""
领域无关纯只读声明式条件与精确有理数公式表达式（_expr）：
提供不可变布尔条件 BoolExpr 与精确有理数公式 FormulaExpr 门面，
原生扩展可用时委托给 Rust expr 引擎，缺失时回退至等价纯 Python 求值器，
并支持将顶层合取条件提取为可供 ConditionFilter 使用的声明式条件与残余条件。
"""

from __future__ import annotations

from collections.abc import Iterable
from fractions import Fraction
from typing import Any

from Script.Kernel._native import load_native
from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    Condition,
    Pred,
)
from plugins.expr._fallback import (
    BoolEvalFn,
    CmpOp,
    FormulaEvalFn,
    PyEvaluator,
    RationalInput,
    ScalarValue,
    extract_conditions_py,
    to_fraction,
    validate_bool_spec,
    validate_formula_spec,
)

_rust = load_native()


def _decode_rust_condition(entry: tuple[int, str, Any]) -> Condition:
    """将 Rust 返回的提取条件三元组转换为 Condition 对象。"""
    kind, name, value = entry
    if kind == 0:
        return AttrEq(name, value)
    if kind == 1:
        return AttrContains(name, value)
    return Pred(name)


class _ExprBase:
    """不可变声明式表达式公共基类，提供规格访问、相等性、哈希与调试表示。"""

    __slots__ = ("_native", "_spec")

    def __init__(self, spec: tuple[Any, ...], native: Any = None) -> None:
        """使用已校验规格元组与可选原生句柄初始化表达式对象。"""
        self._spec = spec
        self._native = native

    @property
    def spec(self) -> tuple[Any, ...]:
        """返回规范化后的不可变规格元组。"""
        return self._spec

    def __eq__(self, other: object) -> bool:
        """按同类与规范化规格元组判定等价。"""
        if type(self) is not type(other):
            return NotImplemented
        assert isinstance(other, _ExprBase)
        return self._spec == other._spec

    def __hash__(self) -> int:
        """基于类型名与规范化规格元组计算哈希。"""
        return hash((type(self).__name__, self._spec))

    def __repr__(self) -> str:
        """返回可读的表达式调试表示。"""
        return f"{type(self).__name__}({self._spec!r})"


class FormulaExpr(_ExprBase):
    """不可变纯只读精确有理数公式表达式。"""

    __slots__ = ()

    @classmethod
    def from_spec(cls, spec: tuple[Any, ...]) -> FormulaExpr:
        """从规格元组构造并校验精确有理数公式表达式。"""
        norm = validate_formula_spec(spec, 1)
        native = (
            None if _rust is None else _rust.RustFormulaExpr.from_spec(norm)
        )
        return cls(norm, native)

    @classmethod
    def const(cls, value: RationalInput) -> FormulaExpr:
        """构造精确有理数常量公式。"""
        f = to_fraction(value)
        return cls.from_spec(("const", f.numerator, f.denominator))

    @classmethod
    def attr(cls, name: str) -> FormulaExpr:
        """构造读取快照数值属性的公式。"""
        return cls.from_spec(("attr", name))

    @classmethod
    def callback(cls, name: str) -> FormulaExpr:
        """构造读取命名数值回调的公式。"""
        return cls.from_spec(("callback", name))

    @classmethod
    def neg(cls, expr: FormulaExpr) -> FormulaExpr:
        """构造取反公式。"""
        return cls.from_spec(("neg", expr._spec))

    @classmethod
    def abs(cls, expr: FormulaExpr) -> FormulaExpr:
        """构造绝对值公式。"""
        return cls.from_spec(("abs", expr._spec))

    @classmethod
    def floor(cls, expr: FormulaExpr) -> FormulaExpr:
        """构造向下取整公式。"""
        return cls.from_spec(("floor", expr._spec))

    @classmethod
    def trunc(cls, expr: FormulaExpr) -> FormulaExpr:
        """构造向零截断取整公式。"""
        return cls.from_spec(("trunc", expr._spec))

    @classmethod
    def jitter(
        cls, base: FormulaExpr, low: int, high: int, salt: str
    ) -> FormulaExpr:
        """构造确定性整百分比均匀抖动公式 base * UniformInt[low, high] / 100。"""
        return cls.from_spec(("jitter", base._spec, low, high, salt))

    @classmethod
    def map_attr(
        cls,
        root_attr: str,
        path: Iterable[str],
        default: RationalInput = 0,
    ) -> FormulaExpr:
        """构造从映射属性按路径读取数值的公式，缺失或为 None 时返回 default。"""
        f = to_fraction(default)
        return cls.from_spec(
            ("map_attr", root_attr, tuple(path), f.numerator, f.denominator)
        )

    @classmethod
    def add(cls, *exprs: FormulaExpr) -> FormulaExpr:
        """构造多项求和公式。"""
        return cls.from_spec(("add", tuple(e._spec for e in exprs)))

    @classmethod
    def sub(cls, lhs: FormulaExpr, rhs: FormulaExpr) -> FormulaExpr:
        """构造减法公式。"""
        return cls.from_spec(("sub", lhs._spec, rhs._spec))

    @classmethod
    def mul(cls, *exprs: FormulaExpr) -> FormulaExpr:
        """构造多项连乘公式。"""
        return cls.from_spec(("mul", tuple(e._spec for e in exprs)))

    @classmethod
    def div(cls, lhs: FormulaExpr, rhs: FormulaExpr) -> FormulaExpr:
        """构造精确有理数除法公式。"""
        return cls.from_spec(("div", lhs._spec, rhs._spec))

    @classmethod
    def min(cls, *exprs: FormulaExpr) -> FormulaExpr:
        """构造非空最小值公式。"""
        return cls.from_spec(("min", tuple(e._spec for e in exprs)))

    @classmethod
    def max(cls, *exprs: FormulaExpr) -> FormulaExpr:
        """构造非空最大值公式。"""
        return cls.from_spec(("max", tuple(e._spec for e in exprs)))

    @classmethod
    def clamp(
        cls, value: FormulaExpr, lo: FormulaExpr, hi: FormulaExpr
    ) -> FormulaExpr:
        """构造闭区间夹紧公式（求值时校验 lo <= hi）。"""
        return cls.from_spec(("clamp", value._spec, lo._spec, hi._spec))

    @classmethod
    def if_else(
        cls, cond: BoolExpr, then_expr: FormulaExpr, else_expr: FormulaExpr
    ) -> FormulaExpr:
        """构造短路条件分支公式。"""
        return cls.from_spec(
            ("if_else", cond._spec, then_expr._spec, else_expr._spec)
        )

    def eval[S](
        self,
        snapshot: S,
        bool_eval: BoolEvalFn[S] | None = None,
        formula_eval: FormulaEvalFn[S] | None = None,
        attr_cache: dict[str, Any] | None = None,
        bool_cache: dict[str, bool] | None = None,
        formula_cache: dict[str, int | Fraction] | None = None,
    ) -> Fraction:
        """在给定只读快照与可选缓存上求值，返回精确 Fraction。"""
        if self._native is not None:
            return self._native.eval(
                snapshot,
                bool_eval,
                formula_eval,
                attr_cache,
                bool_cache,
                formula_cache,
            )
        return PyEvaluator(
            snapshot,
            bool_eval,
            formula_eval,
            attr_cache,
            bool_cache,
            formula_cache,
        ).formula(self._spec)


class BoolExpr(_ExprBase):
    """不可变纯只读声明式布尔条件表达式。"""

    __slots__ = ()

    @classmethod
    def from_spec(cls, spec: tuple[Any, ...]) -> BoolExpr:
        """从规格元组构造并校验布尔条件表达式。"""
        norm = validate_bool_spec(spec, 1)
        native = None if _rust is None else _rust.RustBoolExpr.from_spec(norm)
        return cls(norm, native)

    @classmethod
    def const(cls, value: bool) -> BoolExpr:
        """构造布尔常量条件。"""
        return cls.from_spec(("const", value))

    @classmethod
    def not_(cls, expr: BoolExpr) -> BoolExpr:
        """构造逻辑非条件。"""
        return cls.from_spec(("not", expr._spec))

    @classmethod
    def and_(cls, *exprs: BoolExpr) -> BoolExpr:
        """构造短路合取条件。"""
        return cls.from_spec(("and", tuple(e._spec for e in exprs)))

    @classmethod
    def or_(cls, *exprs: BoolExpr) -> BoolExpr:
        """构造短路析取条件。"""
        return cls.from_spec(("or", tuple(e._spec for e in exprs)))

    @classmethod
    def cmp(cls, op: CmpOp, lhs: FormulaExpr, rhs: FormulaExpr) -> BoolExpr:
        """构造精确有理数比较条件。"""
        return cls.from_spec(("cmp", op, lhs._spec, rhs._spec))

    @classmethod
    def attr_eq(cls, attr: str, value: ScalarValue) -> BoolExpr:
        """构造标量属性等值条件。"""
        return cls.from_spec(("attr_eq", attr, value))

    @classmethod
    def attr_in(cls, attr: str, values: Iterable[ScalarValue]) -> BoolExpr:
        """构造标量属性集合成员条件。"""
        return cls.from_spec(("attr_in", attr, tuple(values)))

    @classmethod
    def attr_contains(cls, attr: str, value: ScalarValue) -> BoolExpr:
        """构造属性容器包含标量条件。"""
        return cls.from_spec(("attr_contains", attr, value))

    @classmethod
    def map_eq(
        cls, root_attr: str, path: Iterable[str], value: ScalarValue
    ) -> BoolExpr:
        """构造映射路径末段标量等值条件（缺键按 None 计）。"""
        return cls.from_spec(("map_eq", root_attr, tuple(path), value))

    @classmethod
    def map_in(
        cls,
        root_attr: str,
        path: Iterable[str],
        values: Iterable[ScalarValue],
    ) -> BoolExpr:
        """构造映射路径末段标量集合成员条件（缺键按 None 计）。"""
        return cls.from_spec(("map_in", root_attr, tuple(path), tuple(values)))

    @classmethod
    def map_present(cls, root_attr: str, path: Iterable[str]) -> BoolExpr:
        """构造映射路径存在且末段值为真/非空的条件。"""
        return cls.from_spec(("map_present", root_attr, tuple(path)))

    @classmethod
    def map_has_attr_key(cls, root_attr: str, key_attr: str) -> BoolExpr:
        """构造映射根属性包含由 key_attr 指定的字符串键且值非 None 的条件。"""
        return cls.from_spec(("map_has_attr_key", root_attr, key_attr))

    @classmethod
    def callback(cls, name: str) -> BoolExpr:
        """构造命名布尔回调条件。"""
        return cls.from_spec(("callback", name))

    def eval[S](
        self,
        snapshot: S,
        bool_eval: BoolEvalFn[S] | None = None,
        formula_eval: FormulaEvalFn[S] | None = None,
        attr_cache: dict[str, Any] | None = None,
        bool_cache: dict[str, bool] | None = None,
        formula_cache: dict[str, int | Fraction] | None = None,
    ) -> bool:
        """在给定只读快照与可选缓存上求值，返回布尔结果。"""
        if self._native is not None:
            return bool(
                self._native.eval(
                    snapshot,
                    bool_eval,
                    formula_eval,
                    attr_cache,
                    bool_cache,
                    formula_cache,
                )
            )
        return PyEvaluator(
            snapshot,
            bool_eval,
            formula_eval,
            attr_cache,
            bool_cache,
            formula_cache,
        ).boolean(self._spec)

    def extract_conditions(
        self,
    ) -> tuple[tuple[Condition, ...], BoolExpr | None]:
        """提取顶层合取中可索引的声明式条件及化简后的残余条件。"""
        if self._native is not None:
            raw_conditions, residual_pair = self._native.extract_conditions()
            conditions = tuple(
                _decode_rust_condition(entry) for entry in raw_conditions
            )
            if residual_pair is None:
                return (conditions, None)
            res_spec, res_native = residual_pair
            return (conditions, BoolExpr(res_spec, res_native))
        conditions, res_spec = extract_conditions_py(self._spec)
        if res_spec is None:
            return (conditions, None)
        return (conditions, BoolExpr(res_spec, None))
