"""
声明式条件与精确有理数公式的纯 Python 校验、求值与门控提取回退实现（_expr_py）：
供 Script.Kernel.expr 在未构建 Rust 原生扩展或回退测试时复用，与 erark_expr 语义完全等价。
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
import operator
from typing import Any, Literal

from Script.Modules.gameplay_resolution.gate_filter import (
    AttrContains,
    AttrEq,
    Gate,
    Pred,
)

type ScalarValue = None | bool | int | str
type RationalInput = int | Fraction
type CmpOp = Literal["eq", "ne", "lt", "le", "gt", "ge"]
type BoolEvalFn[S] = Callable[[S, str], bool]
type FormulaEvalFn[S] = Callable[[S, str], int | Fraction]

MAX_EXPR_DEPTH = 64
""" 表达式语法树允许的最大嵌套深度 """

_MISSING = object()
_CMP_ALIASES: dict[str, CmpOp] = {
    "eq": "eq",
    "==": "eq",
    "ne": "ne",
    "!=": "ne",
    "lt": "lt",
    "<": "lt",
    "le": "le",
    "<=": "le",
    "gt": "gt",
    ">": "gt",
    "ge": "ge",
    ">=": "ge",
}
_CMP_FUNCS: dict[str, Callable[[Fraction, Fraction], bool]] = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
}


def check_scalar(value: Any) -> ScalarValue:
    """校验并返回合法标量值（None、bool、int、str）。"""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    raise TypeError(f"expected scalar value, got {type(value).__name__}")


def to_fraction(value: Any) -> Fraction:
    """将精确整数或 Fraction 转为 Fraction，严格拒绝 bool 与 float。"""
    if isinstance(value, bool):
        raise TypeError("formula value must be int or Fraction, not bool")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value, 1)
    raise TypeError(
        f"formula value must be int or Fraction, got {type(value).__name__}"
    )


def scalar_eq(actual: Any, target: ScalarValue) -> bool:
    """按 Python 等值规则比较运行时属性与标量常量，非标量一律返回 False。"""
    if actual is None:
        return target is None
    if isinstance(actual, bool):
        return (
            actual is target
            if isinstance(target, bool)
            else isinstance(target, int) and int(actual) == target
        )
    if isinstance(actual, int):
        return (
            actual == int(target)
            if isinstance(target, bool)
            else isinstance(target, int) and actual == target
        )
    if isinstance(actual, str):
        return isinstance(target, str) and actual == target
    return False


def _expect_arity(spec: tuple[Any, ...], n: int, tag: str) -> None:
    """校验规格元组长度是否匹配预期元数。"""
    if len(spec) != n:
        raise ValueError(f"expr {tag!r} expects {n} elements, got {len(spec)}")


def validate_formula_spec(spec: Any, depth: int = 1) -> tuple[Any, ...]:
    """校验并规范化公式规格元组，检查最大深度与非空变长约束。"""
    if depth > MAX_EXPR_DEPTH:
        raise ValueError(f"expression depth exceeds {MAX_EXPR_DEPTH}")
    if not isinstance(spec, tuple) or not spec:
        raise TypeError("formula spec must be a non-empty tuple")
    tag = spec[0]
    if tag == "const":
        if len(spec) == 2:
            f = to_fraction(spec[1])
            return ("const", f.numerator, f.denominator)
        _expect_arity(spec, 3, "const")
        num, den = spec[1], spec[2]
        if (
            isinstance(num, bool)
            or isinstance(den, bool)
            or not isinstance(num, int)
            or not isinstance(den, int)
        ):
            raise TypeError("rational numerator and denominator must be int")
        f = Fraction(num, den)
        return ("const", f.numerator, f.denominator)
    if tag in ("attr", "callback"):
        _expect_arity(spec, 2, tag)
        if not isinstance(spec[1], str):
            raise TypeError(f"formula {tag!r} name must be str")
        return (tag, spec[1])
    if tag in ("neg", "abs"):
        _expect_arity(spec, 2, tag)
        return (tag, validate_formula_spec(spec[1], depth + 1))
    if tag in ("sub", "div"):
        _expect_arity(spec, 3, tag)
        return (
            tag,
            validate_formula_spec(spec[1], depth + 1),
            validate_formula_spec(spec[2], depth + 1),
        )
    if tag in ("add", "mul", "min", "max"):
        _expect_arity(spec, 2, tag)
        if not isinstance(spec[1], (tuple, list)):
            raise TypeError(f"formula {tag!r} operands must be tuple or list")
        if tag in ("min", "max") and not spec[1]:
            raise ValueError(f"variadic {tag!r} requires at least one operand")
        return (
            tag,
            tuple(validate_formula_spec(x, depth + 1) for x in spec[1]),
        )
    if tag == "clamp":
        _expect_arity(spec, 4, "clamp")
        return (
            "clamp",
            validate_formula_spec(spec[1], depth + 1),
            validate_formula_spec(spec[2], depth + 1),
            validate_formula_spec(spec[3], depth + 1),
        )
    if tag == "if_else":
        _expect_arity(spec, 4, "if_else")
        return (
            "if_else",
            validate_bool_spec(spec[1], depth + 1),
            validate_formula_spec(spec[2], depth + 1),
            validate_formula_spec(spec[3], depth + 1),
        )
    raise ValueError(f"unknown formula tag {tag!r}")


def validate_bool_spec(spec: Any, depth: int = 1) -> tuple[Any, ...]:
    """校验并规范化布尔条件规格元组，检查最大深度与标量类型约束。"""
    if depth > MAX_EXPR_DEPTH:
        raise ValueError(f"expression depth exceeds {MAX_EXPR_DEPTH}")
    if not isinstance(spec, tuple) or not spec:
        raise TypeError("bool spec must be a non-empty tuple")
    tag = spec[0]
    if tag == "const":
        _expect_arity(spec, 2, "const")
        if not isinstance(spec[1], bool):
            raise TypeError("bool const requires bool")
        return ("const", spec[1])
    if tag == "not":
        _expect_arity(spec, 2, "not")
        return ("not", validate_bool_spec(spec[1], depth + 1))
    if tag in ("and", "or"):
        _expect_arity(spec, 2, tag)
        if not isinstance(spec[1], (tuple, list)):
            raise TypeError(f"bool {tag!r} operands must be tuple or list")
        return (tag, tuple(validate_bool_spec(x, depth + 1) for x in spec[1]))
    if tag == "cmp":
        _expect_arity(spec, 4, "cmp")
        if not isinstance(spec[1], str) or spec[1] not in _CMP_ALIASES:
            raise ValueError(f"unknown comparison op {spec[1]!r}")
        return (
            "cmp",
            _CMP_ALIASES[spec[1]],
            validate_formula_spec(spec[2], depth + 1),
            validate_formula_spec(spec[3], depth + 1),
        )
    if tag in ("attr_eq", "attr_contains"):
        _expect_arity(spec, 3, tag)
        if not isinstance(spec[1], str):
            raise TypeError(f"bool {tag!r} attr must be str")
        return (tag, spec[1], check_scalar(spec[2]))
    if tag == "attr_in":
        _expect_arity(spec, 3, "attr_in")
        if not isinstance(spec[1], str):
            raise TypeError("bool 'attr_in' attr must be str")
        return ("attr_in", spec[1], tuple(check_scalar(v) for v in spec[2]))
    if tag == "callback":
        _expect_arity(spec, 2, "callback")
        if not isinstance(spec[1], str):
            raise TypeError("bool 'callback' name must be str")
        return ("callback", spec[1])
    raise ValueError(f"unknown bool tag {tag!r}")


class PyEvaluator:
    """纯 Python 回退求值上下文，负责单次查询缓存与短路递归求值。"""

    __slots__ = ("_ac", "_bc", "_be", "_fc", "_fe", "_snap")

    def __init__(
        self,
        snap: Any,
        be: BoolEvalFn[Any] | None,
        fe: FormulaEvalFn[Any] | None,
        ac: dict[str, Any] | None,
        bc: dict[str, bool] | None,
        fc: dict[str, int | Fraction] | None,
    ) -> None:
        """初始化求值快照、回调与可选外部缓存。"""
        self._snap = snap
        self._be = be
        self._fe = fe
        self._ac: dict[str, Any] = {} if ac is None else ac
        self._bc: dict[str, bool] = {} if bc is None else bc
        self._fc: dict[str, int | Fraction] = {} if fc is None else fc

    def _attr(self, name: str) -> Any:
        val = self._ac.get(name, _MISSING)
        if val is _MISSING:
            val = getattr(self._snap, name)
            self._ac[name] = val
        return val

    def _bool_cb(self, name: str) -> bool:
        cached = self._bc.get(name)
        if cached is not None:
            return bool(cached)
        if self._be is not None:
            res = bool(self._be(self._snap, name))
        else:
            fn = getattr(self._snap, "eval_predicate", None)
            if not callable(fn):
                raise TypeError(f"missing bool evaluator for {name!r}")
            res = bool(fn(name))
        self._bc[name] = res
        return res

    def _formula_cb(self, name: str) -> Fraction:
        cached = self._fc.get(name)
        if cached is not None:
            return to_fraction(cached)
        if self._fe is not None:
            raw = self._fe(self._snap, name)
        else:
            fn = getattr(self._snap, "eval_formula", None)
            if not callable(fn):
                raise TypeError(f"missing formula evaluator for {name!r}")
            raw = fn(name)
        res = to_fraction(raw)
        self._fc[name] = res
        return res

    def formula(self, spec: tuple[Any, ...]) -> Fraction:
        """递归求值公式规格元组并返回精确 Fraction。"""
        tag = spec[0]
        if tag == "const":
            return Fraction(spec[1], spec[2])
        if tag == "attr":
            return to_fraction(self._attr(spec[1]))
        if tag == "callback":
            return self._formula_cb(spec[1])
        if tag == "neg":
            return -self.formula(spec[1])
        if tag == "abs":
            return abs(self.formula(spec[1]))
        if tag == "add":
            return sum((self.formula(x) for x in spec[1]), Fraction(0, 1))
        if tag == "sub":
            return self.formula(spec[1]) - self.formula(spec[2])
        if tag == "mul":
            acc = Fraction(1, 1)
            for item in spec[1]:
                acc *= self.formula(item)
            return acc
        if tag == "div":
            lhs, rhs = self.formula(spec[1]), self.formula(spec[2])
            if rhs == 0:
                raise ZeroDivisionError("division by zero in formula")
            return lhs / rhs
        if tag == "min":
            return min(self.formula(x) for x in spec[1])
        if tag == "max":
            return max(self.formula(x) for x in spec[1])
        if tag == "clamp":
            val, lo, hi = (
                self.formula(spec[1]),
                self.formula(spec[2]),
                self.formula(spec[3]),
            )
            if lo > hi:
                raise ValueError("clamp lower bound exceeds upper bound")
            return lo if val < lo else (hi if val > hi else val)
        return self.formula(spec[2] if self.boolean(spec[1]) else spec[3])

    def boolean(self, spec: tuple[Any, ...]) -> bool:
        """递归求值布尔条件规格元组，支持短路与记忆化。"""
        tag = spec[0]
        if tag == "const":
            return bool(spec[1])
        if tag == "not":
            return not self.boolean(spec[1])
        if tag == "and":
            return all(self.boolean(x) for x in spec[1])
        if tag == "or":
            return any(self.boolean(x) for x in spec[1])
        if tag == "cmp":
            return _CMP_FUNCS[spec[1]](
                self.formula(spec[2]), self.formula(spec[3])
            )
        if tag == "attr_eq":
            return scalar_eq(self._attr(spec[1]), spec[2])
        if tag == "attr_in":
            actual = self._attr(spec[1])
            return any(scalar_eq(actual, c) for c in spec[2])
        if tag == "attr_contains":
            return bool(spec[2] in self._attr(spec[1]))
        return self._bool_cb(spec[1])


def extract_gates_py(
    spec: tuple[Any, ...],
) -> tuple[tuple[Gate, ...], tuple[Any, ...] | None]:
    """纯 Python 展平顶层合取并提取声明式门控与残余条件规格。"""
    terms: list[tuple[Any, ...]] = []
    stack: list[tuple[Any, ...]] = [spec]
    while stack:
        node = stack.pop()
        if node[0] == "and":
            stack.extend(reversed(node[1]))
        else:
            terms.append(node)
    gates: list[Gate] = []
    seen: set[tuple[Any, ...]] = set()
    residual: list[tuple[Any, ...]] = []
    for term in terms:
        tag = term[0]
        if tag == "const":
            if not term[1]:
                return ((), ("const", False))
            continue
        if tag == "attr_eq" or (tag == "attr_in" and len(term[2]) == 1):
            val = term[2] if tag == "attr_eq" else term[2][0]
            key: tuple[Any, ...] = (0, term[1], type(val), val)
            if key not in seen:
                seen.add(key)
                gates.append(AttrEq(term[1], val))
        elif tag == "attr_contains":
            key = (1, term[1], type(term[2]), term[2])
            if key not in seen:
                seen.add(key)
                gates.append(AttrContains(term[1], term[2]))
        elif tag == "callback":
            key = (2, term[1])
            if key not in seen:
                seen.add(key)
                gates.append(Pred(term[1]))
        else:
            residual.append(term)
    if not residual:
        return (tuple(gates), None)
    if len(residual) == 1:
        return (tuple(gates), residual[0])
    return (tuple(gates), ("and", tuple(residual)))
