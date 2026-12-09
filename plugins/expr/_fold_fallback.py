"""
启动期表达式常量折叠与代数化简的纯 Python 回退实现（_fold_fallback）：
与 Rust plugins/expr/src/fold.rs 保持严格语义等价，
执行布尔短路折叠、比较/集合归并、精确有理数算术化简与条件分支消去。
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
import math
import operator
from typing import Any

from plugins.expr._fallback import (
    validate_bool_spec,
    validate_formula_spec,
)
from plugins.expr._fold_validate import (
    FoldEnv,
    exact_spec_eq,
    exact_spec_key,
    is_total_bool,
    is_total_formula,
    resolve_ref,
    validate_dead_bool,
    validate_dead_formula,
)
from plugins.expr._values import (
    as_bool_value,
    as_rational_value,
    contains_scalar_value,
    eq_scalar_value,
)

__all__ = [
    "FoldEnv",
    "fold_bool_spec",
    "fold_formula_spec",
]

_CMP_FUNCS: dict[str, Callable[[Fraction, Fraction], bool]] = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
}


def _push_unique(
    out: list[tuple[Any, ...]],
    seen: set[Any],
    item: tuple[Any, ...],
    flatten_tag: str,
) -> None:
    if item[0] == flatten_tag:
        for sub in item[1]:
            key = exact_spec_key(sub)
            if key not in seen:
                seen.add(key)
                out.append(sub)
        return
    key = exact_spec_key(item)
    if key not in seen:
        seen.add(key)
        out.append(item)


def _fold_logic_terms(
    terms: tuple[tuple[Any, ...], ...],
    env: FoldEnv,
    is_and: bool,
    out: list[tuple[Any, ...]],
    seen: set[Any],
    short: list[bool],
) -> None:
    tag = "and" if is_and else "or"
    short_val = not is_and
    for term in terms:
        if short[0]:
            validate_dead_bool(term, env)
            continue
        if term[0] == tag:
            _fold_logic_terms(term[1], env, is_and, out, seen, short)
            continue
        folded = _fold_bool_inner(term, env)
        if folded[0] == "const":
            if folded[1] is short_val:
                short[0] = True
            continue
        _push_unique(out, seen, folded, tag)


def _fold_bool_inner(spec: tuple[Any, ...], env: FoldEnv) -> tuple[Any, ...]:
    tag = spec[0]
    if tag == "const":
        return ("const", bool(spec[1]))
    if tag == "not":
        inner = _fold_bool_inner(spec[1], env)
        if inner[0] == "const":
            return ("const", not inner[1])
        return inner[1] if inner[0] == "not" else ("not", inner)
    if tag in ("and", "or"):
        is_and = tag == "and"
        out: list[tuple[Any, ...]] = []
        seen: set[Any] = set()
        short = [False]
        _fold_logic_terms(spec[1], env, is_and, out, seen, short)
        if short[0]:
            if all(is_total_bool(item, env) for item in out):
                return ("const", not is_and)
            out.append(("const", not is_and))
            return (tag, tuple(out))
        if not out:
            return ("const", is_and)
        return out[0] if len(out) == 1 else (tag, tuple(out))
    if tag == "cmp":
        lhs = _fold_formula_inner(spec[2], env)
        rhs = _fold_formula_inner(spec[3], env)
        if lhs[0] == "const" and rhs[0] == "const":
            return (
                "const",
                _CMP_FUNCS[spec[1]](
                    Fraction(lhs[1], lhs[2]), Fraction(rhs[1], rhs[2])
                ),
            )
        return ("cmp", spec[1], lhs, rhs)
    if tag == "attr_eq":
        res = resolve_ref(spec[1], env)
        if res[0] == "const":
            return ("const", eq_scalar_value(res[1], spec[2]))
        return ("attr_eq", res[1], spec[2])
    if tag == "attr_in":
        res = resolve_ref(spec[1], env)
        vals = spec[2]
        if not vals:
            return ("const", False)
        if res[0] == "const":
            return ("const", any(eq_scalar_value(res[1], v) for v in vals))
        if len(vals) == 1:
            return ("attr_eq", res[1], vals[0])
        return ("attr_in", res[1], vals)
    if tag == "attr_contains":
        res = resolve_ref(spec[1], env)
        if res[0] == "const":
            return ("const", contains_scalar_value(res[1], spec[2]))
        if res[2] not in ("container", "scalar"):
            raise TypeError(
                f"symbol {spec[1]!r} of kind {res[2]!r} does not support contains"
            )
        return ("attr_contains", res[1], spec[2])
    if tag in ("map_eq", "map_in", "map_present", "map_has_attr_key"):
        return spec
    res = resolve_ref(spec[1], env)
    if res[0] == "const":
        return ("const", as_bool_value(res[1]))
    if res[2] != "bool":
        raise TypeError(
            f"bool callback symbol {spec[1]!r} requires kind 'bool', got {res[2]!r}"
        )
    return ("callback", res[1])


def _const_spec(frac: Fraction) -> tuple[Any, ...]:
    return ("const", frac.numerator, frac.denominator)


def _fold_neg_spec(spec: tuple[Any, ...]) -> tuple[Any, ...]:
    if spec[0] == "const":
        return _const_spec(-Fraction(spec[1], spec[2]))
    return spec[1] if spec[0] == "neg" else ("neg", spec)


def _flatten_assoc(
    term: tuple[Any, ...],
    tag: str,
    acc: list[Fraction],
    dyn: list[tuple[Any, ...]],
) -> None:
    if term[0] == "const":
        val = Fraction(term[1], term[2])
        acc[0] = acc[0] + val if tag == "add" else acc[0] * val
    elif term[0] == tag:
        for sub in term[1]:
            _flatten_assoc(sub, tag, acc, dyn)
    else:
        dyn.append(term)


def _flatten_minmax(
    term: tuple[Any, ...],
    is_min: bool,
    best: list[Fraction | None],
    dyn: list[tuple[Any, ...]],
    seen: set[Any],
) -> None:
    if term[0] == "const":
        val = Fraction(term[1], term[2])
        cur = best[0]
        if cur is None or (val < cur if is_min else val > cur):
            best[0] = val
    elif term[0] == ("min" if is_min else "max"):
        for sub in term[1]:
            _flatten_minmax(sub, is_min, best, dyn, seen)
    else:
        key = exact_spec_key(term)
        if key not in seen:
            seen.add(key)
            dyn.append(term)


def _fold_formula_inner(spec: tuple[Any, ...], env: FoldEnv) -> tuple[Any, ...]:
    tag = spec[0]
    if tag == "const":
        return spec
    if tag in ("attr", "callback"):
        res = resolve_ref(spec[1], env)
        if res[0] == "const":
            return _const_spec(as_rational_value(res[1]))
        if res[2] in ("bool", "container"):
            raise TypeError(
                f"formula {tag} symbol {spec[1]!r} cannot have kind {res[2]!r}"
            )
        return (tag, res[1])
    if tag == "neg":
        return _fold_neg_spec(_fold_formula_inner(spec[1], env))
    if tag == "abs":
        inner = _fold_formula_inner(spec[1], env)
        if inner[0] == "const":
            return _const_spec(abs(Fraction(inner[1], inner[2])))
        return inner if inner[0] == "abs" else ("abs", inner)
    if tag == "floor":
        inner = _fold_formula_inner(spec[1], env)
        if inner[0] == "const":
            return _const_spec(
                Fraction(math.floor(Fraction(inner[1], inner[2])), 1)
            )
        return inner if inner[0] == "floor" else ("floor", inner)
    if tag == "trunc":
        inner = _fold_formula_inner(spec[1], env)
        if inner[0] == "const":
            return _const_spec(
                Fraction(math.trunc(Fraction(inner[1], inner[2])), 1)
            )
        return inner if inner[0] == "trunc" else ("trunc", inner)
    if tag == "jitter":
        if spec[2] > spec[3]:
            raise ValueError("clamp lower bound exceeds upper bound")
        return (
            "jitter",
            _fold_formula_inner(spec[1], env),
            spec[2],
            spec[3],
            spec[4],
        )
    if tag == "map_attr":
        return spec
    if tag == "add":
        acc = [Fraction(0, 1)]
        dyn: list[tuple[Any, ...]] = []
        for item in spec[1]:
            _flatten_assoc(_fold_formula_inner(item, env), "add", acc, dyn)
        if not dyn:
            return _const_spec(acc[0])
        if acc[0] != 0:
            dyn.append(_const_spec(acc[0]))
        return dyn[0] if len(dyn) == 1 else ("add", tuple(dyn))
    if tag == "sub":
        lhs = _fold_formula_inner(spec[1], env)
        rhs = _fold_formula_inner(spec[2], env)
        if lhs[0] == "const" and rhs[0] == "const":
            return _const_spec(
                Fraction(lhs[1], lhs[2]) - Fraction(rhs[1], rhs[2])
            )
        if rhs[0] == "const" and rhs[1] == 0:
            return lhs
        if lhs[0] == "const" and lhs[1] == 0:
            return _fold_neg_spec(rhs)
        return ("sub", lhs, rhs)
    if tag == "mul":
        acc = [Fraction(1, 1)]
        dyn = []
        for item in spec[1]:
            _flatten_assoc(_fold_formula_inner(item, env), "mul", acc, dyn)
        if not dyn:
            return _const_spec(acc[0])
        if acc[0] == 0:
            if all(is_total_formula(t, env) for t in dyn):
                return ("const", 0, 1)
            dyn.insert(0, ("const", 0, 1))
            return ("mul", tuple(dyn))
        if acc[0] != 1:
            dyn.append(_const_spec(acc[0]))
        return dyn[0] if len(dyn) == 1 else ("mul", tuple(dyn))
    if tag == "div":
        lhs = _fold_formula_inner(spec[1], env)
        rhs = _fold_formula_inner(spec[2], env)
        if rhs[0] == "const":
            rv = Fraction(rhs[1], rhs[2])
            if rv == 0:
                raise ZeroDivisionError(
                    "division by zero in formula expression"
                )
            if lhs[0] == "const":
                return _const_spec(Fraction(lhs[1], lhs[2]) / rv)
            if rv == 1:
                return lhs
        return ("div", lhs, rhs)
    if tag in ("min", "max"):
        if not spec[1]:
            raise ValueError(f"variadic {tag!r} requires at least one operand")
        best: list[Fraction | None] = [None]
        dyn = []
        seen: set[Any] = set()
        for item in spec[1]:
            _flatten_minmax(
                _fold_formula_inner(item, env), tag == "min", best, dyn, seen
            )
        if best[0] is not None:
            dyn.append(_const_spec(best[0]))
        return dyn[0] if len(dyn) == 1 else (tag, tuple(dyn))
    if tag == "clamp":
        val = _fold_formula_inner(spec[1], env)
        lo = _fold_formula_inner(spec[2], env)
        hi = _fold_formula_inner(spec[3], env)
        if lo[0] == "const" and hi[0] == "const":
            lv, hv = Fraction(lo[1], lo[2]), Fraction(hi[1], hi[2])
            if lv > hv:
                raise ValueError("clamp lower bound exceeds upper bound")
            if val[0] == "const":
                vv = Fraction(val[1], val[2])
                return _const_spec(lv if vv < lv else (hv if vv > hv else vv))
        return ("clamp", val, lo, hi)
    cond = _fold_bool_inner(spec[1], env)
    if cond[0] == "const":
        if cond[1]:
            validate_dead_formula(spec[3], env)
            return _fold_formula_inner(spec[2], env)
        validate_dead_formula(spec[2], env)
        return _fold_formula_inner(spec[3], env)
    then_f = _fold_formula_inner(spec[2], env)
    else_f = _fold_formula_inner(spec[3], env)
    if exact_spec_eq(then_f, else_f) and is_total_bool(cond, env):
        return then_f
    return ("if_else", cond, then_f, else_f)


def fold_bool_spec(spec: tuple[Any, ...], env: FoldEnv) -> tuple[Any, ...]:
    """校验并常量折叠布尔表达式规格元组。"""
    norm = validate_bool_spec(spec, 1)
    return validate_bool_spec(_fold_bool_inner(norm, env), 1)


def fold_formula_spec(spec: tuple[Any, ...], env: FoldEnv) -> tuple[Any, ...]:
    """校验并常量折叠精确有理数公式规格元组。"""
    norm = validate_formula_spec(spec, 1)
    return validate_formula_spec(_fold_formula_inner(norm, env), 1)
