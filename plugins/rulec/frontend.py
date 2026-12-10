"""Restricted-Python AST frontend with constant folding and loop unrolling."""

import ast
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import inspect
import textwrap

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    dotted_path,
    extract_consts,
    fold_binop,
    is_scalar_const,
    make_const_node,
    validate_stmts,
)
from plugins.rulec.env import CompileEnv

_MAX_UNROLL = 64
DIRECT_RULE_PREFIX = "__rule__:"


@dataclass(frozen=True, slots=True)
class ParsedFunc:
    """Validated and constant-specialized AST ready for VM lowering."""

    name: str
    args: tuple[str, ...]
    body: tuple[ast.stmt, ...]


@dataclass(frozen=True, slots=True)
class _RuleRef:
    rule_name: str


def _loc[T: ast.AST](new: T, src: ast.AST) -> T:
    return ast.copy_location(new, src)


def _assigned_names(stmts: list[ast.stmt]) -> set[str]:
    return {
        node.id
        for stmt in stmts
        for node in ast.walk(stmt)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }


def _has_loop_jump(stmts: list[ast.stmt]) -> bool:
    return any(
        isinstance(node, (ast.Break, ast.Continue))
        for stmt in stmts
        for node in ast.walk(stmt)
    )


class _Specializer:
    """Fold constants, unroll constant-tuple loops, and resolve const dicts."""

    def __init__(
        self,
        env: CompileEnv,
        globals_map: Mapping[str, object],
        runtime_names: frozenset[str],
    ) -> None:
        self.env = env
        self.globals_map = globals_map
        self.runtime_names = runtime_names
        self.diagnostics: list[BlockerDiagnostic] = []

    def _err(self, node: ast.AST, code: str, msg: str) -> None:
        self.diagnostics.append(
            BlockerDiagnostic(
                code,
                msg,
                getattr(node, "lineno", 0),
                getattr(node, "col_offset", 0),
            )
        )

    def _rule_ref(self, val: object) -> _RuleRef | None:
        if callable(val) and val in self.env.rule_by_callable:
            return _RuleRef(self.env.rule_by_callable[val])
        if isinstance(val, str) and val in self.env.rule_names:
            return _RuleRef(val)
        return None

    def resolve(
        self, node: ast.expr, lc: Mapping[str, object]
    ) -> tuple[bool, object]:
        """Resolve an expression to a compile-time constant if sound."""
        if isinstance(node, ast.Constant):
            return (True, node.value)
        if isinstance(node, ast.Name):
            if node.id in lc:
                return (True, lc[node.id])
            if (
                node.id not in self.runtime_names
                and node.id in self.globals_map
            ):
                return (True, self.globals_map[node.id])
            return (False, None)
        if isinstance(node, ast.Attribute):
            path = dotted_path(node)
            if path is not None and path in self.env.constants:
                return (True, self.env.constants[path])
            ok, base = self.resolve(node.value, lc)
            if ok and hasattr(base, node.attr):
                val = getattr(base, node.attr)
                if is_scalar_const(val) or isinstance(
                    val, (tuple, frozenset, Mapping)
                ):
                    return (True, val)
            return (False, None)
        if isinstance(node, ast.Tuple):
            items: list[object] = []
            for elt in node.elts:
                ok, v = self.resolve(elt, lc)
                if not ok:
                    return (False, None)
                items.append(v)
            return (True, tuple(items))
        if isinstance(node, ast.UnaryOp):
            ok, v = self.resolve(node.operand, lc)
            if not ok or not isinstance(v, (int, float, bool)):
                return (False, None)
            if isinstance(node.op, ast.USub):
                return (True, -v)
            if isinstance(node.op, ast.UAdd):
                return (True, +v)
            if isinstance(node.op, ast.Not):
                return (True, not v)
            return (False, None)
        if isinstance(node, ast.BinOp):
            ok_l, lv = self.resolve(node.left, lc)
            ok_r, rv = self.resolve(node.right, lc)
            if (
                ok_l
                and ok_r
                and isinstance(lv, (int, float, bool))
                and isinstance(rv, (int, float, bool))
            ):
                return fold_binop(node.op, lv, rv)
            return (False, None)
        if isinstance(node, ast.Subscript):
            ok_c, box = self.resolve(node.value, lc)
            ok_k, key = self.resolve(node.slice, lc)
            if not (ok_c and ok_k):
                return (False, None)
            if isinstance(box, Mapping) and key in box:
                val = box[key]
                ref = self._rule_ref(val)
                return (True, ref if ref is not None else val)
            if isinstance(box, (tuple, list)) and type(key) is int:
                if -len(box) <= key < len(box):
                    val = box[key]
                    ref = self._rule_ref(val)
                    return (True, ref if ref is not None else val)
            return (False, None)
        return (False, None)

    def expr(self, node: ast.expr, lc: Mapping[str, object]) -> ast.expr:
        """Fold constants and specialize direct rule calls."""
        if isinstance(node, ast.Call):
            return self._call(node, lc)
        ok, val = self.resolve(node, lc)
        if ok:
            folded = make_const_node(val, node)
            if folded is not None:
                return folded
        if isinstance(node, ast.UnaryOp):
            return _loc(ast.UnaryOp(node.op, self.expr(node.operand, lc)), node)
        if isinstance(node, ast.BinOp):
            return _loc(
                ast.BinOp(
                    self.expr(node.left, lc), node.op, self.expr(node.right, lc)
                ),
                node,
            )
        if isinstance(node, ast.BoolOp):
            return _loc(
                ast.BoolOp(node.op, [self.expr(v, lc) for v in node.values]),
                node,
            )
        if isinstance(node, ast.Compare):
            return _loc(
                ast.Compare(
                    self.expr(node.left, lc),
                    list(node.ops),
                    [self.expr(c, lc) for c in node.comparators],
                ),
                node,
            )
        if isinstance(node, ast.IfExp):
            test = self.expr(node.test, lc)
            if isinstance(test, ast.Constant):
                return self.expr(
                    node.body if bool(test.value) else node.orelse, lc
                )
            return _loc(
                ast.IfExp(
                    test, self.expr(node.body, lc), self.expr(node.orelse, lc)
                ),
                node,
            )
        if isinstance(node, ast.Subscript):
            return _loc(
                ast.Subscript(
                    self.expr(node.value, lc),
                    self.expr(node.slice, lc),
                    node.ctx,
                ),
                node,
            )
        if isinstance(node, ast.Tuple):
            return _loc(
                ast.Tuple([self.expr(e, lc) for e in node.elts], node.ctx), node
            )
        return node

    def _call(self, node: ast.Call, lc: Mapping[str, object]) -> ast.expr:
        args = [self.expr(a, lc) for a in node.args]
        kws = [
            ast.keyword(kw.arg, self.expr(kw.value, lc)) for kw in node.keywords
        ]
        ok_f, fn_val = self.resolve(node.func, lc)
        rule_name: str | None = None
        if ok_f and isinstance(fn_val, _RuleRef):
            rule_name = fn_val.rule_name
        elif ok_f and callable(fn_val) and fn_val in self.env.rule_by_callable:
            rule_name = self.env.rule_by_callable[fn_val]
        if rule_name is not None:
            fn_node = _loc(
                ast.Name(f"{DIRECT_RULE_PREFIX}{rule_name}", ast.Load()),
                node.func,
            )
            return _loc(ast.Call(fn_node, args, kws), node)
        fn_expr = (
            node.func
            if dotted_path(node.func) in self.env.accessors
            else self.expr(node.func, lc)
        )
        return _loc(ast.Call(fn_expr, args, kws), node)

    def stmts(
        self, items: list[ast.stmt], lc: Mapping[str, object]
    ) -> list[ast.stmt]:
        """Transform statements with dead-branch pruning and loop unrolling."""
        out: list[ast.stmt] = []
        for s in items:
            if isinstance(s, ast.If):
                test = self.expr(s.test, lc)
                if isinstance(test, ast.Constant):
                    branch = s.body if bool(test.value) else s.orelse
                    out.extend(self.stmts(branch, lc))
                else:
                    out.append(
                        _loc(
                            ast.If(
                                test,
                                self.stmts(s.body, lc),
                                self.stmts(s.orelse, lc),
                            ),
                            s,
                        )
                    )
            elif isinstance(s, ast.For):
                out.extend(self._for(s, lc))
            elif isinstance(s, ast.Return):
                val = None if s.value is None else self.expr(s.value, lc)
                out.append(_loc(ast.Return(val), s))
            elif isinstance(s, ast.Assign):
                out.append(
                    _loc(ast.Assign(list(s.targets), self.expr(s.value, lc)), s)
                )
            elif isinstance(s, ast.AnnAssign):
                val = None if s.value is None else self.expr(s.value, lc)
                out.append(
                    _loc(
                        ast.AnnAssign(s.target, s.annotation, val, s.simple), s
                    )
                )
            elif isinstance(s, ast.AugAssign):
                out.append(
                    _loc(
                        ast.AugAssign(s.target, s.op, self.expr(s.value, lc)), s
                    )
                )
            elif isinstance(s, ast.Expr):
                out.append(_loc(ast.Expr(self.expr(s.value, lc)), s))
            else:
                out.append(s)
        return out

    def _for(self, s: ast.For, lc: Mapping[str, object]) -> list[ast.stmt]:
        if s.orelse:
            self._err(s, "UNSUPPORTED_FOR_ELSE", "for-else unsupported")
            return []
        if not isinstance(s.target, ast.Name):
            self._err(s, "UNSUPPORTED_TARGET", "for target must be a name")
            return []
        if (
            isinstance(s.iter, ast.Call)
            and isinstance(s.iter.func, ast.Name)
            and s.iter.func.id == "range"
        ):
            inner = {k: v for k, v in lc.items() if k != s.target.id}
            return [
                _loc(
                    ast.For(
                        s.target,
                        self.expr(s.iter, lc),
                        self.stmts(s.body, inner),
                        [],
                    ),
                    s,
                )
            ]
        ok, seq = self.resolve(s.iter, lc)
        if not ok or not isinstance(seq, (tuple, frozenset, list)):
            self._err(
                s, "UNSUPPORTED_FOR_ITER", "for requires range or const tuple"
            )
            return []
        if len(seq) > _MAX_UNROLL:
            self._err(s, "UNROLL_LIMIT", f"const loop > {_MAX_UNROLL}")
            return []
        if _has_loop_jump(s.body):
            self._err(s, "UNSUPPORTED_UNROLL_JUMP", "jump in unrolled loop")
            return []
        unrolled: list[ast.stmt] = []
        for elem in seq:
            sub = dict(lc)
            sub[s.target.id] = elem
            unrolled.extend(self.stmts(deepcopy(s.body), sub))
        return unrolled


def parse_function(
    func: Callable[..., object],
    env: CompileEnv,
    *,
    name: str | None = None,
) -> ParsedFunc:
    """Parse, specialize, and validate a Python function into ParsedFunc."""
    fn_name = name or str(getattr(func, "__name__", "<rule>"))
    try:
        src = textwrap.dedent(inspect.getsource(func))
    except (OSError, TypeError) as exc:
        raise CompileBlockerError(
            fn_name, (BlockerDiagnostic("NO_SOURCE", str(exc)),)
        ) from exc
    tree = ast.parse(src)
    fn_defs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if len(fn_defs) != 1:
        raise CompileBlockerError(
            fn_name, (BlockerDiagnostic("UNSUPPORTED_DEF", "single def only"),)
        )
    fdef = fn_defs[0]
    if (
        fdef.args.vararg
        or fdef.args.kwarg
        or fdef.args.kwonlyargs
        or fdef.args.defaults
    ):
        raise CompileBlockerError(
            fn_name,
            (
                BlockerDiagnostic(
                    "UNSUPPORTED_SIG",
                    "positional args only",
                    fdef.lineno,
                    fdef.col_offset,
                ),
            ),
        )
    body_raw = list(fdef.body)
    if (
        body_raw
        and isinstance(body_raw[0], ast.Expr)
        and isinstance(body_raw[0].value, ast.Constant)
        and isinstance(body_raw[0].value.value, str)
    ):
        body_raw = body_raw[1:]
    arg_names = tuple(a.arg for a in fdef.args.args)
    runtime_names = frozenset(arg_names) | _assigned_names(body_raw)
    spec = _Specializer(env, extract_consts(func, env), runtime_names)
    body = spec.stmts(body_raw, {})
    errs = list(spec.diagnostics)
    validate_stmts(body, errs)
    if errs:
        raise CompileBlockerError(fn_name, tuple(errs))
    return ParsedFunc(name=fn_name, args=arg_names, body=tuple(body))
