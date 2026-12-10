"""
声明式条件与精确有理数公式的纯 Python 校验、求值与条件提取回退实现（_fallback）：
供 plugins.expr 在未构建 Rust 原生扩展或回退测试时复用，与 expr crate 语义完全等价。
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
import math
import operator
from typing import Any, Literal

from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    Condition,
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
_MASK64 = (1 << 64) - 1
_FNV1A_OFFSET = 0xCBF29CE484222325
_FNV1A_PRIME = 0x100000001B3


def _fnv1a_64(text: str) -> int:
    h = _FNV1A_OFFSET
    for b in text.encode("utf-8"):
        h = ((h ^ b) * _FNV1A_PRIME) & _MASK64
    return h


def _splitmix64(x: int) -> int:
    z = (x + 0x9E3779B97F4A7C15) & _MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    return (z ^ (z >> 31)) & _MASK64


def deterministic_jitter_factor_py(
    clock: int,
    start: int,
    end: int,
    who: str,
    salt: str,
    low: int,
    high: int,
) -> int:
    """与 Rust expr::deterministic_jitter_factor 逐位等价的确定性均匀整数抽样。"""
    s = _splitmix64(clock & _MASK64)
    s = _splitmix64(s ^ (start & _MASK64))
    s = _splitmix64(s ^ (end & _MASK64))
    s = _splitmix64(s ^ _fnv1a_64(who))
    s = _splitmix64(s ^ _fnv1a_64(salt))
    span = high - low + 1
    if span == 1:
        return low
    if span < (1 << 64):
        threshold = ((1 << 64) - span) % span
        while s < threshold:
            s = _splitmix64(s)
        return low + (s % span)
    return s - (1 << 64) if s >= (1 << 63) else s


def _validate_map_path(raw: Any, tag: str) -> tuple[str, ...]:
    if isinstance(raw, str) or not isinstance(raw, (tuple, list)):
        raise TypeError(f"{tag} path must be a tuple or list of str")
    if not raw:
        raise ValueError(f"{tag} path must be non-empty")
    out: list[str] = []
    for seg in raw:
        if not isinstance(seg, str):
            raise TypeError(f"{tag} path segments must be str")
        out.append(seg)
    return tuple(out)


def _walk_py_mapping(root: Any, path: tuple[str, ...]) -> Any:
    cur = root
    for seg in path:
        if cur is None:
            return _MISSING
        get_fn = getattr(cur, "get", None)
        if not callable(get_fn):
            return _MISSING
        nxt = get_fn(seg, _MISSING)
        if nxt is _MISSING:
            return _MISSING
        cur = nxt
    return cur


def _map_scalar_eq(leaf: Any, expected: ScalarValue) -> bool:
    if leaf is _MISSING or leaf is None:
        return expected is None
    if isinstance(leaf, (bool, int, str)):
        return bool(leaf == expected)
    if isinstance(leaf, Fraction) and leaf.denominator == 1:
        return bool(leaf.numerator == expected)
    return False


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
    """校验并规范化合法标量值（None、bool、int、str），将 int/str 子类归一化为基类型。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, str):
        return str(value)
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
    if tag in ("neg", "abs", "floor", "trunc"):
        _expect_arity(spec, 2, tag)
        return (tag, validate_formula_spec(spec[1], depth + 1))
    if tag == "jitter":
        _expect_arity(spec, 5, "jitter")
        base = validate_formula_spec(spec[1], depth + 1)
        low, high, salt = spec[2], spec[3], spec[4]
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, int)
            or not isinstance(high, int)
        ):
            raise TypeError("jitter low and high bounds must be int")
        if (
            low < -(1 << 63)
            or low >= (1 << 63)
            or high < -(1 << 63)
            or high >= (1 << 63)
        ):
            raise OverflowError("jitter bounds must fit in signed 64-bit int")
        if low > high:
            raise ValueError("clamp lower bound exceeds upper bound")
        if not isinstance(salt, str):
            raise TypeError("jitter salt must be str")
        return ("jitter", base, int(low), int(high), str(salt))
    if tag == "map_attr":
        if len(spec) == 4:
            root_attr = spec[1]
            if not isinstance(root_attr, str):
                raise TypeError("map_attr root_attr must be str")
            path = _validate_map_path(spec[2], "map_attr")
            f = to_fraction(spec[3])
            return ("map_attr", root_attr, path, f.numerator, f.denominator)
        _expect_arity(spec, 5, "map_attr")
        root_attr = spec[1]
        if not isinstance(root_attr, str):
            raise TypeError("map_attr root_attr must be str")
        path = _validate_map_path(spec[2], "map_attr")
        num, den = spec[3], spec[4]
        if (
            isinstance(num, bool)
            or isinstance(den, bool)
            or not isinstance(num, int)
            or not isinstance(den, int)
        ):
            raise TypeError("rational numerator and denominator must be int")
        f = Fraction(num, den)
        return ("map_attr", root_attr, path, f.numerator, f.denominator)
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
    if tag == "map_eq":
        _expect_arity(spec, 4, "map_eq")
        if not isinstance(spec[1], str):
            raise TypeError("bool 'map_eq' root_attr must be str")
        path = _validate_map_path(spec[2], "map_eq")
        return ("map_eq", spec[1], path, check_scalar(spec[3]))
    if tag == "map_in":
        _expect_arity(spec, 4, "map_in")
        if not isinstance(spec[1], str):
            raise TypeError("bool 'map_in' root_attr must be str")
        path = _validate_map_path(spec[2], "map_in")
        return (
            "map_in",
            spec[1],
            path,
            tuple(check_scalar(v) for v in spec[3]),
        )
    if tag == "map_present":
        _expect_arity(spec, 3, "map_present")
        if not isinstance(spec[1], str):
            raise TypeError("bool 'map_present' root_attr must be str")
        path = _validate_map_path(spec[2], "map_present")
        return ("map_present", spec[1], path)
    if tag == "map_has_attr_key":
        _expect_arity(spec, 3, "map_has_attr_key")
        if not isinstance(spec[1], str) or not isinstance(spec[2], str):
            raise TypeError("bool 'map_has_attr_key' args must be str")
        return ("map_has_attr_key", spec[1], spec[2])
    if tag == "callback":
        _expect_arity(spec, 2, "callback")
        if not isinstance(spec[1], str):
            raise TypeError("bool 'callback' name must be str")
        return ("callback", spec[1])
    raise ValueError(f"unknown bool tag {tag!r}")


class PyEvaluator:
    """纯 Python 回退求值上下文，负责单次查询缓存与短路递归求值。"""

    __slots__ = (
        "_ac",
        "_bc",
        "_be",
        "_bm",
        "_default_none",
        "_fc",
        "_fe",
        "_fm",
        "_jitter_ctx",
        "_sbm",
        "_sfm",
        "_shared_ids",
        "_snap",
    )

    def __init__(
        self,
        snap: Any,
        be: BoolEvalFn[Any] | None,
        fe: FormulaEvalFn[Any] | None,
        ac: dict[str, Any] | None,
        bc: dict[str, bool] | None,
        fc: dict[str, int | Fraction] | None,
        *,
        default_none: bool = False,
        jitter_ctx: Callable[[], tuple[int, int, int, str]] | None = None,
        bool_memo: dict[int, bool] | None = None,
        formula_memo: dict[int, Fraction] | None = None,
        shared_ids: frozenset[int] | None = None,
        shared_bool_memo: dict[int, bool] | None = None,
        shared_formula_memo: dict[int, Fraction] | None = None,
    ) -> None:
        """初始化求值快照、回调与可选外部缓存。"""
        self._snap = snap
        self._be = be
        self._fe = fe
        self._ac: dict[str, Any] = {} if ac is None else ac
        self._bc: dict[str, bool] = {} if bc is None else bc
        self._fc: dict[str, int | Fraction] = {} if fc is None else fc
        self._default_none = default_none
        self._jitter_ctx = jitter_ctx
        self._bm = bool_memo
        self._fm = formula_memo
        self._shared_ids = shared_ids
        self._sbm = shared_bool_memo
        self._sfm = shared_formula_memo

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
        if self._fm is not None or self._sfm is not None:
            sid = id(spec)
            use_shared = (
                self._shared_ids is not None
                and self._sfm is not None
                and sid in self._shared_ids
            )
            memo = self._sfm if use_shared else self._fm
            if memo is not None:
                hit = memo.get(sid)
                if hit is not None:
                    return hit
                res = self._eval_formula(spec, tag)
                memo[sid] = res
                return res
        return self._eval_formula(spec, tag)

    def _eval_formula(self, spec: tuple[Any, ...], tag: str) -> Fraction:
        if tag == "attr":
            raw = self._attr(spec[1])
            if raw is None and self._default_none:
                return Fraction(0, 1)
            return to_fraction(raw)
        if tag == "callback":
            return self._formula_cb(spec[1])
        if tag == "neg":
            return -self.formula(spec[1])
        if tag == "abs":
            return abs(self.formula(spec[1]))
        if tag == "floor":
            return Fraction(math.floor(self.formula(spec[1])), 1)
        if tag == "trunc":
            return Fraction(math.trunc(self.formula(spec[1])), 1)
        if tag == "jitter":
            base_val = self.formula(spec[1])
            low, high, salt = spec[2], spec[3], spec[4]
            if low > high:
                raise ValueError("clamp lower bound exceeds upper bound")
            clock, start, end, who = (
                (0, 0, 0, "")
                if self._jitter_ctx is None
                else self._jitter_ctx()
            )
            k = deterministic_jitter_factor_py(
                clock, start, end, who, salt, low, high
            )
            return base_val * Fraction(k, 100)
        if tag == "map_attr":
            root = self._attr(spec[1])
            leaf = _walk_py_mapping(root, spec[2])
            if leaf is _MISSING or leaf is None:
                return Fraction(spec[3], spec[4])
            return to_fraction(leaf)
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
        if self._bm is not None or self._sbm is not None:
            sid = id(spec)
            use_shared = (
                self._shared_ids is not None
                and self._sbm is not None
                and sid in self._shared_ids
            )
            memo = self._sbm if use_shared else self._bm
            if memo is not None:
                hit = memo.get(sid)
                if hit is not None:
                    return hit
                res = self._eval_boolean(spec, tag)
                memo[sid] = res
                return res
        return self._eval_boolean(spec, tag)

    def _eval_boolean(self, spec: tuple[Any, ...], tag: str) -> bool:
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
            return bool(self._attr(spec[1]) == spec[2])
        if tag == "attr_in":
            actual = self._attr(spec[1])
            return any(bool(actual == c) for c in spec[2])
        if tag == "attr_contains":
            container = self._attr(spec[1])
            if container is None and self._default_none:
                return False
            return bool(spec[2] in container)
        if tag == "map_eq":
            leaf = _walk_py_mapping(self._attr(spec[1]), spec[2])
            return _map_scalar_eq(leaf, spec[3])
        if tag == "map_in":
            leaf = _walk_py_mapping(self._attr(spec[1]), spec[2])
            return any(_map_scalar_eq(leaf, v) for v in spec[3])
        if tag == "map_present":
            leaf = _walk_py_mapping(self._attr(spec[1]), spec[2])
            return False if leaf is _MISSING else bool(leaf)
        if tag == "map_has_attr_key":
            key_val = self._attr(spec[2])
            if not isinstance(key_val, str):
                return False
            root = self._attr(spec[1])
            if root is None:
                return False
            get_fn = getattr(root, "get", None)
            if not callable(get_fn):
                return False
            leaf = get_fn(key_val, _MISSING)
            return leaf is not _MISSING and leaf is not None
        return self._bool_cb(spec[1])


def extract_conditions_py(
    spec: tuple[Any, ...],
) -> tuple[tuple[Condition, ...], tuple[Any, ...] | None]:
    """纯 Python 展平顶层合取并提取声明式条件与残余条件规格。"""
    terms: list[tuple[Any, ...]] = []
    stack: list[tuple[Any, ...]] = [spec]
    while stack:
        node = stack.pop()
        if node[0] == "and":
            stack.extend(reversed(node[1]))
        else:
            terms.append(node)
    conditions: list[Condition] = []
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
                conditions.append(AttrEq(term[1], val))
        elif tag == "attr_contains":
            key = (1, term[1], type(term[2]), term[2])
            if key not in seen:
                seen.add(key)
                conditions.append(AttrContains(term[1], term[2]))
        elif tag == "callback":
            key = (2, term[1])
            if key not in seen:
                seen.add(key)
                conditions.append(Pred(term[1]))
        else:
            residual.append(term)
    if not residual:
        return (tuple(conditions), None)
    if len(residual) == 1:
        return (tuple(conditions), residual[0])
    return (tuple(conditions), ("and", tuple(residual)))
