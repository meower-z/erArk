"""
纯 Python 时间演化规则字节码编译器（_py_codegen）：
在 CompiledTimeElapseHook 初始化时将静态声明式规则树一次性编译为原生 Python 字节码函数，
通过全局子句提升、按角色单次字典读取与懒求值局部公共子表达式消除递归解释器开销，
同时与 eval_time_elapse_py 及 Rust 原生后端保持逐位语义等价与短路除零安全。
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Sequence
from fractions import Fraction
import math
from typing import Any

from immutables import Map

from Script.Kernel import core, state as kernel_state
from plugins.expr._change_rule import ChangeRule, coerce_rational_py
from plugins.expr._fallback import (
    _MISSING,
    _map_scalar_eq,
    _to_exact_num,
    _walk_py_mapping,
    deterministic_jitter_factor_py,
    to_fraction,
)
from plugins.expr._native_callbacks_py import (
    _ACTION_ATTRS,
    global_ids_for_rules,
)

type CharTimeElapseFn = Callable[
    [core.GameState, int, int, int, list[core.Effect | None]], None
]

_UNSET = object()
_FAST_MAPS: tuple[type, ...] = (
    (dict, Map, kernel_state._RUST_MAP)
    if kernel_state._RUST_MAP is not None
    else (dict, Map)
)

_FORMULA_TAGS = frozenset(
    (
        "const",
        "attr",
        "neg",
        "abs",
        "floor",
        "trunc",
        "jitter",
        "map_attr",
        "add",
        "sub",
        "mul",
        "div",
        "min",
        "max",
        "clamp",
        "if_else",
    )
)
_BOOL_TAGS = frozenset(
    (
        "const",
        "not",
        "and",
        "or",
        "cmp",
        "attr_eq",
        "attr_in",
        "attr_contains",
        "map_eq",
        "map_in",
        "map_present",
        "map_has_attr_key",
    )
)


def _div_exact(lhs: int | Fraction, rhs: int | Fraction) -> Fraction:
    if rhs == 0:
        raise ZeroDivisionError("division by zero in formula")
    if type(lhs) is int and type(rhs) is int:
        return Fraction(lhs, rhs)
    return to_fraction(lhs) / to_fraction(rhs)


def _clamp_exact(
    val: int | Fraction, lo: int | Fraction, hi: int | Fraction
) -> int | Fraction:
    if lo > hi:
        raise ValueError("clamp lower bound exceeds upper bound")
    return lo if val < lo else (hi if val > hi else val)


def _jitter_exact(
    base_val: int | Fraction,
    low: int,
    high: int,
    salt: str,
    clock: int,
    start: int,
    end: int,
    who: str,
) -> Fraction:
    if low > high:
        raise ValueError("clamp lower bound exceeds upper bound")
    k = deterministic_jitter_factor_py(clock, start, end, who, salt, low, high)
    return base_val * Fraction(k, 100)


def _attr_num(raw: Any) -> int | Fraction:
    if raw is None:
        return 0
    if type(raw) is int:
        return raw
    return _to_exact_num(raw)


def _get1(root: Any, seg: str) -> Any:
    if root is None:
        return _MISSING
    if type(root) in _FAST_MAPS:
        return root.get(seg, _MISSING)
    get_fn = getattr(root, "get", None)
    return _MISSING if not callable(get_fn) else get_fn(seg, _MISSING)


def _map_num1(
    root: Any, seg: str, default_val: int | Fraction
) -> int | Fraction:
    if root is None:
        return default_val
    if type(root) in _FAST_MAPS:
        leaf = root.get(seg, _MISSING)
    else:
        get_fn = getattr(root, "get", None)
        leaf = _MISSING if not callable(get_fn) else get_fn(seg, _MISSING)
    if leaf is _MISSING or leaf is None:
        return default_val
    if type(leaf) is int:
        return leaf
    return _to_exact_num(leaf)


def _map_num_path(
    root: Any, path: tuple[str, ...], default_val: int | Fraction
) -> int | Fraction:
    leaf = _walk_py_mapping(root, path)
    if leaf is _MISSING or leaf is None:
        return default_val
    if type(leaf) is int:
        return leaf
    return _to_exact_num(leaf)


def _map_eq1(root: Any, seg: str, expected: Any) -> bool:
    leaf = _get1(root, seg)
    return _map_scalar_eq(leaf, expected)


def _map_in1(root: Any, seg: str, expected_values: tuple[Any, ...]) -> bool:
    leaf = _get1(root, seg)
    for val in expected_values:
        if _map_scalar_eq(leaf, val):
            return True
    return False


def _map_in_path(
    root: Any, path: tuple[str, ...], expected_values: tuple[Any, ...]
) -> bool:
    leaf = _walk_py_mapping(root, path)
    for val in expected_values:
        if _map_scalar_eq(leaf, val):
            return True
    return False


def _map_present1(root: Any, seg: str) -> bool:
    leaf = _get1(root, seg)
    return False if leaf is _MISSING else bool(leaf)


def _map_present_path(root: Any, path: tuple[str, ...]) -> bool:
    leaf = _walk_py_mapping(root, path)
    return False if leaf is _MISSING else bool(leaf)


def _map_has_attr_key(root: Any, key_val: Any) -> bool:
    if not isinstance(key_val, str) or root is None:
        return False
    leaf = _get1(root, key_val)
    return leaf is not _MISSING and leaf is not None


def _attr_in(actual: Any, candidates: tuple[Any, ...]) -> bool:
    for item in candidates:
        if actual == item:
            return True
    return False


def _attr_contains(container: Any, needle: Any) -> bool:
    if container is None:
        return False
    return bool(needle in container)


def _action_field(act: Any, attr: str) -> Any:
    if act is None:
        return None
    if attr == "action_id":
        return act.action_id
    if attr == "action_status":
        status = act.status
        return None if status is None else getattr(status, "value", status)
    if attr == "action_duration":
        return act.duration
    if attr == "action_elapsed":
        return act.elapsed
    if attr == "action_start":
        return act.start
    return act.end_time


def _coerce_to_num(raw: Any) -> int | Fraction:
    if type(raw) is int:
        return raw
    return to_fraction(raw)


def _read_current_field(
    who: str,
    rule_key: str,
    field_name: str,
    ch_data: Any,
    pending_patches: list[
        tuple[str | None, str, Any, dict[str, int | Fraction], int]
    ],
) -> int | Fraction | None:
    for p_who, p_key, _reason, p_updates, _idx in pending_patches:
        if p_who == who and p_key == rule_key:
            if field_name in p_updates:
                return _coerce_to_num(p_updates[field_name])
            break
    hit = ch_data.get(rule_key, _MISSING)
    if hit is not _MISSING and hit is not None:
        leaf = _get1(hit, field_name)
        if leaf is not _MISSING and leaf is not None:
            return _coerce_to_num(leaf)
    return None


def _emit_field_patch(
    who: str,
    rule_key: str,
    field_name: str,
    reason: Any,
    coerced: int | Fraction,
    pending_patches: list[
        tuple[str | None, str, Any, dict[str, int | Fraction], int]
    ],
    emitted: list[core.Effect | None],
) -> None:
    for p_who, p_key, _r, p_updates, _idx in pending_patches:
        if p_who == who and p_key == rule_key:
            p_updates[field_name] = coerced
            return
    emitted_idx = len(emitted)
    emitted.append(None)
    pending_patches.append(
        (who, rule_key, reason, {field_name: coerced}, emitted_idx)
    )


def _flush_patches(
    pending_patches: list[
        tuple[str | None, str, Any, dict[str, int | Fraction], int]
    ],
    emitted: list[core.Effect | None],
) -> None:
    for p_who, p_key, reason, updates, idx in pending_patches:
        emitted[idx] = core.Change(
            p_who,
            p_key,
            "patch",
            kernel_state.frozen_data(updates),
            reason,
        )
    pending_patches.clear()


def _name(ident: str) -> ast.Name:
    return ast.Name(id=ident, ctx=ast.Load())


def _store(ident: str) -> ast.Name:
    return ast.Name(id=ident, ctx=ast.Store())


def _call(fn_name: str, *args: ast.expr) -> ast.Call:
    return ast.Call(func=_name(fn_name), args=list(args), keywords=[])


def _lazy_slot(var_name: str, compute_expr: ast.expr) -> ast.expr:
    return ast.IfExp(
        test=ast.Compare(
            left=_name(var_name),
            ops=[ast.Is()],
            comparators=[_name("_UNSET")],
        ),
        body=ast.NamedExpr(target=_store(var_name), value=compute_expr),
        orelse=_name(var_name),
    )


class _Compiler:
    def __init__(
        self,
        char_rules: Sequence[ChangeRule],
        has_dup_char: bool,
    ) -> None:
        self._rules = tuple(char_rules)
        self._has_dup = has_dup_char
        self._consts: dict[str, Any] = {}
        self._global_ids = global_ids_for_rules(self._rules)
        self._counts: dict[int, int] = {}
        self._global_attr_vars: dict[str, str] = {}
        self._char_attr_vars: dict[str, str] = {}
        self._global_cse_vars: dict[int, str] = {}
        self._char_cse_vars: dict[int, str] = {}
        self._active_cse: set[int] = set()
        self._uses_action = False

    def _const(self, val: Any) -> ast.expr:
        if val is None or type(val) in (bool, int, str):
            return ast.Constant(value=val)
        cid = f"_K{len(self._consts)}"
        self._consts[cid] = val
        return _name(cid)

    def _scan_formula(self, spec: tuple[Any, ...]) -> bool:
        tag = spec[0]
        if tag not in _FORMULA_TAGS:
            return False
        sid = id(spec)
        self._counts[sid] = self._counts.get(sid, 0) + 1
        if tag in ("const", "attr", "map_attr"):
            return True
        if tag in ("neg", "abs", "floor", "trunc", "jitter"):
            return self._scan_formula(spec[1])
        if tag in ("sub", "div"):
            return self._scan_formula(spec[1]) and self._scan_formula(spec[2])
        if tag in ("add", "mul", "min", "max"):
            return all(self._scan_formula(c) for c in spec[1])
        if tag == "clamp":
            return (
                self._scan_formula(spec[1])
                and self._scan_formula(spec[2])
                and self._scan_formula(spec[3])
            )
        if tag == "if_else":
            return (
                self._scan_bool(spec[1])
                and self._scan_formula(spec[2])
                and self._scan_formula(spec[3])
            )
        return False

    def _scan_bool(self, spec: tuple[Any, ...]) -> bool:
        tag = spec[0]
        if tag not in _BOOL_TAGS:
            return False
        sid = id(spec)
        self._counts[sid] = self._counts.get(sid, 0) + 1
        if tag in (
            "const",
            "attr_eq",
            "attr_in",
            "attr_contains",
            "map_eq",
            "map_in",
            "map_present",
            "map_has_attr_key",
        ):
            return True
        if tag == "not":
            return self._scan_bool(spec[1])
        if tag in ("and", "or"):
            return all(self._scan_bool(c) for c in spec[1])
        if tag == "cmp":
            return self._scan_formula(spec[2]) and self._scan_formula(spec[3])
        return False

    def _attr_expr(self, attr: str) -> ast.expr:
        if attr == "clock":
            return _name("_clock")
        if attr == "who":
            return _name("_who")
        if attr == "start":
            return _name("_start")
        if attr == "end":
            return _name("_end")
        if attr == "delta":
            return _name("_delta")
        if attr.startswith("global."):
            var = self._global_attr_vars.get(attr)
            if var is None:
                var = f"_ga{len(self._global_attr_vars)}"
                self._global_attr_vars[attr] = var
            key = attr[7:]
            return _lazy_slot(
                var,
                ast.Call(
                    func=ast.Attribute(
                        value=_name("_gd"), attr="get", ctx=ast.Load()
                    ),
                    args=[ast.Constant(value=key)],
                    keywords=[],
                ),
            )
        if attr.startswith("char."):
            var = self._char_attr_vars.get(attr)
            if var is None:
                var = f"_ca{len(self._char_attr_vars)}"
                self._char_attr_vars[attr] = var
            key = attr[5:]
            return _lazy_slot(
                var,
                ast.Call(
                    func=ast.Attribute(
                        value=_name("_cd"), attr="get", ctx=ast.Load()
                    ),
                    args=[ast.Constant(value=key)],
                    keywords=[],
                ),
            )
        if attr in _ACTION_ATTRS:
            self._uses_action = True
            var = self._char_attr_vars.get(attr)
            if var is None:
                var = f"_ca{len(self._char_attr_vars)}"
                self._char_attr_vars[attr] = var
            return _lazy_slot(
                var,
                _call("_action_field", _name("_act"), ast.Constant(value=attr)),
            )
        var = self._char_attr_vars.get(attr)
        if var is None:
            var = f"_ca{len(self._char_attr_vars)}"
            self._char_attr_vars[attr] = var
        return _lazy_slot(
            var,
            _call(
                "_lookup_unprefixed",
                _name("_cd"),
                _name("_gd"),
                ast.Constant(value=attr),
            ),
        )

    def _cse_wrap(
        self, spec: tuple[Any, ...], build_raw: Callable[[], ast.expr]
    ) -> ast.expr:
        sid = id(spec)
        tag = spec[0]
        if tag in ("const", "attr"):
            return build_raw()
        if sid in self._global_ids and sid not in self._active_cse:
            var = self._global_cse_vars.get(sid)
            if var is None:
                var = f"_gc{len(self._global_cse_vars)}"
                self._global_cse_vars[sid] = var
            self._active_cse.add(sid)
            try:
                raw_expr = build_raw()
            finally:
                self._active_cse.remove(sid)
            return _lazy_slot(var, raw_expr)
        if self._counts.get(sid, 0) >= 2 and sid not in self._active_cse:
            var = self._char_cse_vars.get(sid)
            if var is None:
                var = f"_cc{len(self._char_cse_vars)}"
                self._char_cse_vars[sid] = var
            self._active_cse.add(sid)
            try:
                raw_expr = build_raw()
            finally:
                self._active_cse.remove(sid)
            return _lazy_slot(var, raw_expr)
        return build_raw()

    def _emit_formula(self, spec: tuple[Any, ...]) -> ast.expr:
        return self._cse_wrap(spec, lambda: self._emit_formula_raw(spec))

    def _emit_formula_raw(self, spec: tuple[Any, ...]) -> ast.expr:
        tag = spec[0]
        if tag == "const":
            return self._const(
                spec[1] if spec[2] == 1 else Fraction(spec[1], spec[2])
            )
        if tag == "attr":
            return _call("_attr_num", self._attr_expr(spec[1]))
        if tag == "neg":
            return ast.UnaryOp(
                op=ast.USub(), operand=self._emit_formula(spec[1])
            )
        if tag == "abs":
            return _call("abs", self._emit_formula(spec[1]))
        if tag == "floor":
            return _call("_floor", self._emit_formula(spec[1]))
        if tag == "trunc":
            return _call("_trunc", self._emit_formula(spec[1]))
        if tag == "jitter":
            return _call(
                "_jitter_exact",
                self._emit_formula(spec[1]),
                ast.Constant(value=spec[2]),
                ast.Constant(value=spec[3]),
                ast.Constant(value=spec[4]),
                _name("_clock"),
                _name("_start"),
                _name("_end"),
                _name("_who"),
            )
        if tag == "map_attr":
            root_expr = self._attr_expr(spec[1])
            path: tuple[str, ...] = spec[2]
            default_val = (
                spec[3] if spec[4] == 1 else Fraction(spec[3], spec[4])
            )
            if len(path) == 1:
                return _call(
                    "_map_num1",
                    root_expr,
                    ast.Constant(value=path[0]),
                    self._const(default_val),
                )
            return _call(
                "_map_num_path",
                root_expr,
                self._const(path),
                self._const(default_val),
            )
        if tag == "add":
            items = spec[1]
            if not items:
                return ast.Constant(value=0)
            expr = self._emit_formula(items[0])
            for item in items[1:]:
                expr = ast.BinOp(
                    left=expr, op=ast.Add(), right=self._emit_formula(item)
                )
            return expr
        if tag == "sub":
            return ast.BinOp(
                left=self._emit_formula(spec[1]),
                op=ast.Sub(),
                right=self._emit_formula(spec[2]),
            )
        if tag == "mul":
            items = spec[1]
            if not items:
                return ast.Constant(value=1)
            expr = self._emit_formula(items[0])
            for item in items[1:]:
                expr = ast.BinOp(
                    left=expr, op=ast.Mult(), right=self._emit_formula(item)
                )
            return expr
        if tag == "div":
            return _call(
                "_div_exact",
                self._emit_formula(spec[1]),
                self._emit_formula(spec[2]),
            )
        if tag == "min":
            items = spec[1]
            if len(items) == 1:
                return self._emit_formula(items[0])
            return _call("min", *(self._emit_formula(it) for it in items))
        if tag == "max":
            items = spec[1]
            if len(items) == 1:
                return self._emit_formula(items[0])
            return _call("max", *(self._emit_formula(it) for it in items))
        if tag == "clamp":
            return _call(
                "_clamp_exact",
                self._emit_formula(spec[1]),
                self._emit_formula(spec[2]),
                self._emit_formula(spec[3]),
            )
        return ast.IfExp(
            test=self._emit_bool(spec[1]),
            body=self._emit_formula(spec[2]),
            orelse=self._emit_formula(spec[3]),
        )

    def _emit_bool(self, spec: tuple[Any, ...]) -> ast.expr:
        return self._cse_wrap(spec, lambda: self._emit_bool_raw(spec))

    def _emit_bool_raw(self, spec: tuple[Any, ...]) -> ast.expr:
        tag = spec[0]
        if tag == "const":
            return ast.Constant(value=bool(spec[1]))
        if tag == "not":
            return ast.UnaryOp(op=ast.Not(), operand=self._emit_bool(spec[1]))
        if tag == "and":
            items = spec[1]
            if not items:
                return ast.Constant(value=True)
            if len(items) == 1:
                return self._emit_bool(items[0])
            return ast.BoolOp(
                op=ast.And(), values=[self._emit_bool(c) for c in items]
            )
        if tag == "or":
            items = spec[1]
            if not items:
                return ast.Constant(value=False)
            if len(items) == 1:
                return self._emit_bool(items[0])
            return ast.BoolOp(
                op=ast.Or(), values=[self._emit_bool(c) for c in items]
            )
        if tag == "cmp":
            op_map: dict[str, ast.cmpop] = {
                "eq": ast.Eq(),
                "ne": ast.NotEq(),
                "lt": ast.Lt(),
                "le": ast.LtE(),
                "gt": ast.Gt(),
                "ge": ast.GtE(),
            }
            return ast.Compare(
                left=self._emit_formula(spec[2]),
                ops=[op_map[spec[1]]],
                comparators=[self._emit_formula(spec[3])],
            )
        if tag == "attr_eq":
            return _call(
                "bool",
                ast.Compare(
                    left=self._attr_expr(spec[1]),
                    ops=[ast.Eq()],
                    comparators=[self._const(spec[2])],
                ),
            )
        if tag == "attr_in":
            return _call(
                "_attr_in", self._attr_expr(spec[1]), self._const(spec[2])
            )
        if tag == "attr_contains":
            return _call(
                "_attr_contains", self._attr_expr(spec[1]), self._const(spec[2])
            )
        if tag == "map_eq":
            root_expr = self._attr_expr(spec[1])
            path: tuple[str, ...] = spec[2]
            if len(path) == 1:
                return _call(
                    "_map_eq1",
                    root_expr,
                    ast.Constant(value=path[0]),
                    self._const(spec[3]),
                )
            return _call(
                "_map_scalar_eq",
                _call("_walk_py_mapping", root_expr, self._const(path)),
                self._const(spec[3]),
            )
        if tag == "map_in":
            root_expr = self._attr_expr(spec[1])
            path_in: tuple[str, ...] = spec[2]
            if len(path_in) == 1:
                return _call(
                    "_map_in1",
                    root_expr,
                    ast.Constant(value=path_in[0]),
                    self._const(spec[3]),
                )
            return _call(
                "_map_in_path",
                root_expr,
                self._const(path_in),
                self._const(spec[3]),
            )
        if tag == "map_present":
            root_expr = self._attr_expr(spec[1])
            path_pr: tuple[str, ...] = spec[2]
            if len(path_pr) == 1:
                return _call(
                    "_map_present1", root_expr, ast.Constant(value=path_pr[0])
                )
            return _call("_map_present_path", root_expr, self._const(path_pr))
        return _call(
            "_map_has_attr_key",
            self._attr_expr(spec[1]),
            self._attr_expr(spec[2]),
        )

    def _emit_rule_stmts(self, rule: ChangeRule) -> list[ast.stmt]:
        inner: list[ast.stmt] = []
        if rule.field is not None:
            inner.extend(self._emit_field_rule_body(rule))
        else:
            inner.extend(self._emit_single_rule_body(rule))
        if rule.condition is not None:
            inner = [
                ast.If(
                    test=self._emit_bool(rule.condition.spec),
                    body=inner,
                    orelse=[],
                )
            ]
        if rule.action_ids is not None:
            inner = [
                ast.If(
                    test=ast.BoolOp(
                        op=ast.And(),
                        values=[
                            ast.Compare(
                                left=_name("_act_id"),
                                ops=[ast.IsNot()],
                                comparators=[ast.Constant(value=None)],
                            ),
                            ast.Compare(
                                left=_name("_act_id"),
                                ops=[ast.In()],
                                comparators=[self._const(rule.action_ids)],
                            ),
                        ],
                    ),
                    body=inner,
                    orelse=[],
                )
            ]
        return inner

    def _emit_clamp_and_coerce(
        self, rule: ChangeRule, raw_var: str, out_var: str
    ) -> list[ast.stmt]:
        stmts: list[ast.stmt] = []
        if rule.min_value is not None:
            lo_const = self._const(
                rule.min_value
                if type(rule.min_value) is int
                else to_fraction(rule.min_value)
            )
            stmts.append(
                ast.If(
                    test=ast.Compare(
                        left=_name(raw_var),
                        ops=[ast.Lt()],
                        comparators=[lo_const],
                    ),
                    body=[
                        ast.Assign(
                            targets=[_store(raw_var)],
                            value=lo_const,
                        )
                    ],
                    orelse=[],
                )
            )
        if rule.max_value is not None:
            hi_const = self._const(
                rule.max_value
                if type(rule.max_value) is int
                else to_fraction(rule.max_value)
            )
            stmts.append(
                ast.If(
                    test=ast.Compare(
                        left=_name(raw_var),
                        ops=[ast.Gt()],
                        comparators=[hi_const],
                    ),
                    body=[
                        ast.Assign(
                            targets=[_store(raw_var)],
                            value=hi_const,
                        )
                    ],
                    orelse=[],
                )
            )
        stmts.append(
            ast.Assign(
                targets=[_store(out_var)],
                value=_call(
                    "_coerce_rational",
                    _name(raw_var),
                    ast.Constant(value=rule.round_mode),
                ),
            )
        )
        return stmts

    def _emit_field_rule_body(self, rule: ChangeRule) -> list[ast.stmt]:
        assert rule.field is not None
        stmts: list[ast.stmt] = []
        need_cur = rule.mode == "add" or rule.skip_unchanged
        if need_cur:
            stmts.append(
                ast.Assign(
                    targets=[_store("_cur")],
                    value=_call(
                        "_read_current_field",
                        _name("_who"),
                        ast.Constant(value=rule.key),
                        ast.Constant(value=rule.field),
                        _name("_cd"),
                        _name("_patches"),
                    ),
                )
            )
        stmts.append(
            ast.Assign(
                targets=[_store("_comp")],
                value=self._emit_formula(rule.formula.spec),
            )
        )
        if rule.mode == "add":
            stmts.append(
                ast.Assign(
                    targets=[_store("_base")],
                    value=ast.IfExp(
                        test=ast.Compare(
                            left=_name("_cur"),
                            ops=[ast.Is()],
                            comparators=[ast.Constant(value=None)],
                        ),
                        body=ast.Constant(value=0),
                        orelse=_name("_cur"),
                    ),
                )
            )
            stmts.append(
                ast.Assign(
                    targets=[_store("_raw")],
                    value=ast.BinOp(
                        left=_name("_base"), op=ast.Add(), right=_name("_comp")
                    ),
                )
            )
        else:
            stmts.append(
                ast.Assign(targets=[_store("_raw")], value=_name("_comp"))
            )
        stmts.extend(self._emit_clamp_and_coerce(rule, "_raw", "_out"))
        emit_stmt: ast.stmt = ast.Expr(
            value=_call(
                "_emit_field_patch",
                _name("_who"),
                ast.Constant(value=rule.key),
                ast.Constant(value=rule.field),
                self._const(rule.reason),
                _name("_out"),
                _name("_patches"),
                _name("_emitted"),
            )
        )
        if rule.mode == "add":
            if rule.skip_unchanged:
                stmts.append(
                    ast.If(
                        test=ast.Compare(
                            left=_name("_out"),
                            ops=[ast.NotEq()],
                            comparators=[_name("_base")],
                        ),
                        body=[emit_stmt],
                        orelse=[],
                    )
                )
            else:
                stmts.append(emit_stmt)
        else:
            guards: list[ast.expr] = []
            if rule.skip_zero:
                guards.append(
                    ast.Compare(
                        left=_name("_out"),
                        ops=[ast.NotEq()],
                        comparators=[ast.Constant(value=0)],
                    )
                )
            if rule.skip_unchanged:
                guards.append(
                    ast.BoolOp(
                        op=ast.Or(),
                        values=[
                            ast.Compare(
                                left=_name("_cur"),
                                ops=[ast.Is()],
                                comparators=[ast.Constant(value=None)],
                            ),
                            ast.Compare(
                                left=_name("_out"),
                                ops=[ast.NotEq()],
                                comparators=[_name("_cur")],
                            ),
                        ],
                    )
                )
            if guards:
                cond = (
                    guards[0]
                    if len(guards) == 1
                    else ast.BoolOp(op=ast.And(), values=guards)
                )
                stmts.append(ast.If(test=cond, body=[emit_stmt], orelse=[]))
            else:
                stmts.append(emit_stmt)
        return stmts

    def _emit_single_rule_body(self, rule: ChangeRule) -> list[ast.stmt]:
        stmts: list[ast.stmt] = []
        need_old = rule.mode == "add" or rule.op is None
        if need_old:
            stmts.append(
                ast.Assign(
                    targets=[_store("_old_raw")],
                    value=_call(
                        "_read_single_old",
                        _name("_who"),
                        ast.Constant(value=rule.key),
                        _name("_cd"),
                        (
                            _name("_ov")
                            if self._has_dup
                            else ast.Constant(value=None)
                        ),
                    ),
                )
            )
            if rule.mode == "add":
                stmts.append(
                    ast.Assign(
                        targets=[_store("_base")],
                        value=ast.IfExp(
                            test=ast.Compare(
                                left=_name("_old_raw"),
                                ops=[ast.Is()],
                                comparators=[ast.Constant(value=None)],
                            ),
                            body=ast.Constant(value=0),
                            orelse=_call("_coerce_to_num", _name("_old_raw")),
                        ),
                    )
                )
        stmts.append(
            ast.Assign(
                targets=[_store("_comp")],
                value=self._emit_formula(rule.formula.spec),
            )
        )
        if rule.mode == "add":
            stmts.append(
                ast.Assign(
                    targets=[_store("_raw")],
                    value=ast.BinOp(
                        left=_name("_base"), op=ast.Add(), right=_name("_comp")
                    ),
                )
            )
        else:
            stmts.append(
                ast.Assign(targets=[_store("_raw")], value=_name("_comp"))
            )
        stmts.extend(self._emit_clamp_and_coerce(rule, "_raw", "_out"))
        emit_body: list[ast.stmt] = []
        if rule.op is None:
            if self._has_dup:
                emit_body.append(
                    ast.Assign(
                        targets=[
                            ast.Subscript(
                                value=_name("_ov"),
                                slice=ast.Tuple(
                                    elts=[
                                        _name("_who"),
                                        ast.Constant(value=rule.key),
                                    ],
                                    ctx=ast.Load(),
                                ),
                                ctx=ast.Store(),
                            )
                        ],
                        value=_name("_out"),
                    )
                )
            emit_body.append(
                ast.Expr(
                    value=ast.Call(
                        func=ast.Attribute(
                            value=_name("_emitted"),
                            attr="append",
                            ctx=ast.Load(),
                        ),
                        args=[
                            _call(
                                "_StateChange",
                                _name("_who"),
                                ast.Constant(value=rule.key),
                                _name("_old_raw"),
                                _name("_out"),
                            )
                        ],
                        keywords=[],
                    )
                )
            )
        else:
            emit_body.append(
                ast.Expr(
                    value=ast.Call(
                        func=ast.Attribute(
                            value=_name("_emitted"),
                            attr="append",
                            ctx=ast.Load(),
                        ),
                        args=[
                            _call(
                                "_Change",
                                _name("_who"),
                                ast.Constant(value=rule.key),
                                ast.Constant(value=rule.op),
                                _name("_out"),
                                self._const(rule.reason),
                            )
                        ],
                        keywords=[],
                    )
                )
            )
        if rule.mode == "add":
            if rule.skip_unchanged:
                stmts.append(
                    ast.If(
                        test=ast.Compare(
                            left=_name("_out"),
                            ops=[ast.NotEq()],
                            comparators=[_name("_base")],
                        ),
                        body=emit_body,
                        orelse=[],
                    )
                )
            else:
                stmts.extend(emit_body)
        else:
            guards: list[ast.expr] = []
            if rule.skip_zero:
                guards.append(
                    ast.Compare(
                        left=_name("_out"),
                        ops=[ast.NotEq()],
                        comparators=[ast.Constant(value=0)],
                    )
                )
            if rule.op is None and rule.skip_unchanged:
                guards.append(
                    ast.UnaryOp(
                        op=ast.Not(),
                        operand=ast.BoolOp(
                            op=ast.And(),
                            values=[
                                ast.Compare(
                                    left=_call("type", _name("_old_raw")),
                                    ops=[ast.Is()],
                                    comparators=[_call("type", _name("_out"))],
                                ),
                                ast.Compare(
                                    left=_name("_old_raw"),
                                    ops=[ast.Eq()],
                                    comparators=[_name("_out")],
                                ),
                            ],
                        ),
                    )
                )
            if guards:
                cond = (
                    guards[0]
                    if len(guards) == 1
                    else ast.BoolOp(op=ast.And(), values=guards)
                )
                stmts.append(ast.If(test=cond, body=emit_body, orelse=[]))
            else:
                stmts.extend(emit_body)
        return stmts

    def build(self) -> CharTimeElapseFn | None:
        if not self._rules:
            return None
        for rule in self._rules:
            if rule.condition is not None and not self._scan_bool(
                rule.condition.spec
            ):
                return None
            if not self._scan_formula(rule.formula.spec):
                return None

        rule_body: list[ast.stmt] = []
        any_field = any(r.field is not None for r in self._rules)
        any_filter = any(r.action_ids is not None for r in self._rules)
        all_filtered = any_filter and all(
            r.action_ids is not None for r in self._rules
        )
        union_action_ids: frozenset[str] = frozenset().union(
            *(r.action_ids for r in self._rules if r.action_ids is not None)
        )
        for rule in self._rules:
            rule_body.extend(self._emit_rule_stmts(rule))

        loop_body: list[ast.stmt] = [
            ast.Assign(
                targets=[_store("_ch")],
                value=ast.Subscript(
                    value=_name("_chars"),
                    slice=_name("_who"),
                    ctx=ast.Load(),
                ),
            ),
        ]
        if any_filter or self._uses_action:
            loop_body.append(
                ast.Assign(
                    targets=[_store("_act")],
                    value=ast.Attribute(
                        value=_name("_ch"), attr="action", ctx=ast.Load()
                    ),
                )
            )
        if any_filter:
            loop_body.append(
                ast.Assign(
                    targets=[_store("_act_id")],
                    value=ast.IfExp(
                        test=ast.Compare(
                            left=_name("_act"),
                            ops=[ast.Is()],
                            comparators=[ast.Constant(value=None)],
                        ),
                        body=ast.Constant(value=None),
                        orelse=ast.Attribute(
                            value=_name("_act"),
                            attr="action_id",
                            ctx=ast.Load(),
                        ),
                    ),
                )
            )
            if all_filtered:
                loop_body.append(
                    ast.If(
                        test=ast.BoolOp(
                            op=ast.Or(),
                            values=[
                                ast.Compare(
                                    left=_name("_act_id"),
                                    ops=[ast.Is()],
                                    comparators=[ast.Constant(value=None)],
                                ),
                                ast.Compare(
                                    left=_name("_act_id"),
                                    ops=[ast.NotIn()],
                                    comparators=[self._const(union_action_ids)],
                                ),
                            ],
                        ),
                        body=[ast.Continue()],
                        orelse=[],
                    )
                )
        loop_body.append(
            ast.Assign(
                targets=[_store("_cd")],
                value=ast.Attribute(
                    value=_name("_ch"), attr="data", ctx=ast.Load()
                ),
            )
        )
        for var in self._char_attr_vars.values():
            loop_body.append(
                ast.Assign(targets=[_store(var)], value=_name("_UNSET"))
            )
        for var in self._char_cse_vars.values():
            loop_body.append(
                ast.Assign(targets=[_store(var)], value=_name("_UNSET"))
            )
        if self._has_dup:
            loop_body.append(
                ast.Assign(
                    targets=[_store("_ov")], value=ast.Dict(keys=[], values=[])
                )
            )
        if any_field:
            loop_body.append(
                ast.Assign(
                    targets=[_store("_patches")],
                    value=ast.List(elts=[], ctx=ast.Load()),
                )
            )
        loop_body.extend(rule_body)
        if any_field:
            loop_body.append(
                ast.If(
                    test=_name("_patches"),
                    body=[
                        ast.Expr(
                            value=_call(
                                "_flush_patches",
                                _name("_patches"),
                                _name("_emitted"),
                            )
                        )
                    ],
                    orelse=[],
                )
            )

        fn_body: list[ast.stmt] = [
            ast.Assign(
                targets=[_store("_gd")],
                value=ast.Attribute(
                    value=_name("_game"), attr="data", ctx=ast.Load()
                ),
            ),
            ast.Assign(
                targets=[_store("_chars")],
                value=ast.Attribute(
                    value=_name("_game"), attr="characters", ctx=ast.Load()
                ),
            ),
            ast.Assign(
                targets=[_store("_clock")],
                value=_call(
                    "int",
                    ast.Attribute(
                        value=_name("_game"), attr="clock", ctx=ast.Load()
                    ),
                ),
            ),
        ]
        for var in self._global_attr_vars.values():
            fn_body.append(
                ast.Assign(targets=[_store(var)], value=_name("_UNSET"))
            )
        for var in self._global_cse_vars.values():
            fn_body.append(
                ast.Assign(targets=[_store(var)], value=_name("_UNSET"))
            )
        fn_body.append(
            ast.For(
                target=_store("_who"),
                iter=_call("sorted", _name("_chars")),
                body=loop_body,
                orelse=[],
            )
        )

        fn_def = ast.FunctionDef(
            name="_eval_char_time_elapse",
            args=ast.arguments(
                posonlyargs=[],
                args=[
                    ast.arg(arg="_game"),
                    ast.arg(arg="_start"),
                    ast.arg(arg="_end"),
                    ast.arg(arg="_delta"),
                    ast.arg(arg="_emitted"),
                ],
                vararg=None,
                kwonlyargs=[],
                kw_defaults=[],
                kwarg=None,
                defaults=[],
            ),
            body=fn_body,
            decorator_list=[],
            returns=None,
            type_params=[],
        )
        mod = ast.Module(body=[fn_def], type_ignores=[])
        ast.fix_missing_locations(mod)
        code = compile(mod, "<plugins.expr._py_codegen>", "exec")
        ns: dict[str, Any] = {
            "_UNSET": _UNSET,
            "_attr_num": _attr_num,
            "_attr_in": _attr_in,
            "_attr_contains": _attr_contains,
            "_action_field": _action_field,
            "_lookup_unprefixed": _lookup_unprefixed,
            "_map_num1": _map_num1,
            "_map_num_path": _map_num_path,
            "_map_eq1": _map_eq1,
            "_map_in1": _map_in1,
            "_map_in_path": _map_in_path,
            "_map_present1": _map_present1,
            "_map_present_path": _map_present_path,
            "_map_has_attr_key": _map_has_attr_key,
            "_map_scalar_eq": _map_scalar_eq,
            "_walk_py_mapping": _walk_py_mapping,
            "_div_exact": _div_exact,
            "_clamp_exact": _clamp_exact,
            "_jitter_exact": _jitter_exact,
            "_floor": math.floor,
            "_trunc": math.trunc,
            "_coerce_rational": _coerce_rational_fast,
            "_coerce_to_num": _coerce_to_num,
            "_read_current_field": _read_current_field,
            "_read_single_old": _read_single_old,
            "_emit_field_patch": _emit_field_patch,
            "_flush_patches": _flush_patches,
            "_Change": core.Change,
            "_StateChange": core.StateChange,
            "abs": abs,
            "bool": bool,
            "int": int,
            "min": min,
            "max": max,
            "sorted": sorted,
            "type": type,
            **self._consts,
        }
        exec(code, ns)
        return ns["_eval_char_time_elapse"]


def _lookup_unprefixed(ch_data: Any, global_data: Any, attr: str) -> Any:
    hit = ch_data.get(attr, _MISSING)
    if hit is not _MISSING:
        return hit
    return global_data.get(attr)


def _read_single_old(
    who: str,
    rule_key: str,
    ch_data: Any,
    overrides: dict[tuple[str | None, str], int | Fraction] | None,
) -> Any:
    if overrides is not None:
        ov_key = (who, rule_key)
        if ov_key in overrides:
            return overrides[ov_key]
    hit = ch_data.get(rule_key, _MISSING)
    return None if hit is _MISSING else hit


def _coerce_rational_fast(
    value: int | Fraction, round_mode: Any
) -> int | Fraction:
    if round_mode == "exact":
        return Fraction(value, 1) if type(value) is int else to_fraction(value)
    if type(value) is int:
        return value
    return coerce_rational_py(to_fraction(value), round_mode)


def compile_time_elapse_char_py(
    char_rules: Sequence[ChangeRule],
    has_dup_char: bool,
) -> CharTimeElapseFn | None:
    """将时间演化角色规则集编译为纯 Python 字节码函数；含不支持节点时返回 None 回退解释执行。"""
    return _Compiler(char_rules, has_dup_char).build()
