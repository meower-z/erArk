"""Restricted-Python AST subset validator and constant extraction helpers."""

import ast
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TypeGuard

from plugins.rulec.env import CompileEnv


@dataclass(frozen=True, slots=True)
class BlockerDiagnostic:
    """Structured diagnostic emitted when a rule uses unsupported Python."""

    code: str
    message: str
    lineno: int = 0
    col_offset: int = 0


class CompileBlockerError(Exception):
    """Raised when a rule cannot be lowered inside the restricted subset."""

    def __init__(
        self, func_name: str, diagnostics: tuple[BlockerDiagnostic, ...]
    ) -> None:
        self.func_name = func_name
        self.diagnostics = diagnostics
        summary = "; ".join(
            f"{d.code}@{d.lineno}: {d.message}" for d in diagnostics
        )
        super().__init__(f"{func_name}: {summary}")


def dotted_path(node: ast.expr) -> str | None:
    """Extract a dotted attribute path such as 'a.b.c', or None."""
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return ".".join(parts)
    return None


def is_scalar_const(
    val: object,
) -> TypeGuard[bool | int | float | str | None]:
    """Return True for scalar literal values representable in the subset."""
    return val is None or type(val) in (bool, int, float, str)


def make_const_node(val: object, src: ast.AST) -> ast.expr | None:
    """Convert a compile-time scalar, tuple, or frozenset into an AST node."""
    if is_scalar_const(val):
        return ast.copy_location(ast.Constant(value=val), src)
    if isinstance(val, (tuple, frozenset)):
        elts: list[ast.expr] = []
        seq = (
            sorted(val, key=lambda x: (type(x).__name__, repr(x)))
            if isinstance(val, frozenset)
            else val
        )
        for x in seq:
            if not is_scalar_const(x):
                return None
            elts.append(ast.Constant(value=x))
        return ast.copy_location(ast.Tuple(elts, ast.Load()), src)
    return None


def extract_consts(
    func: Callable[..., object], env: CompileEnv
) -> dict[str, object]:
    """Gather compile-time constants from globals, closure cells, and env."""
    consts: dict[str, object] = {}
    raw_globals = getattr(func, "__globals__", None)
    if isinstance(raw_globals, Mapping):
        for k, v in raw_globals.items():
            if isinstance(k, str):
                consts[k] = v
    code = getattr(func, "__code__", None)
    closure = getattr(func, "__closure__", None)
    if code is not None and closure is not None:
        for name, cell in zip(code.co_freevars, closure, strict=True):
            try:
                consts[name] = cell.cell_contents
            except ValueError:
                continue
    consts.update(env.constants)
    return consts


def fold_binop(
    op: ast.operator, lv: int | float, rv: int | float
) -> tuple[bool, object]:
    """Evaluate a pure constant binary operation safely."""
    try:
        if isinstance(op, ast.Add):
            return (True, lv + rv)
        if isinstance(op, ast.Sub):
            return (True, lv - rv)
        if isinstance(op, ast.Mult):
            return (True, lv * rv)
        if isinstance(op, ast.Div):
            return (True, lv / rv)
        if isinstance(op, ast.FloorDiv):
            return (True, lv // rv)
        if isinstance(op, ast.Mod):
            return (True, lv % rv)
        if isinstance(op, ast.Pow):
            return (True, lv**rv)
    except ZeroDivisionError:
        return (False, None)
    return (False, None)


def _diag(node: ast.AST, code: str, msg: str) -> BlockerDiagnostic:
    return BlockerDiagnostic(
        code,
        msg,
        getattr(node, "lineno", 0),
        getattr(node, "col_offset", 0),
    )


def validate_expr(node: ast.expr, errs: list[BlockerDiagnostic]) -> None:
    """Validate an expression node against the restricted subset."""
    if isinstance(node, ast.Constant):
        if not is_scalar_const(node.value):
            errs.append(
                _diag(node, "UNSUPPORTED_CONST", type(node.value).__name__)
            )
    elif isinstance(node, ast.Name):
        return
    elif isinstance(node, ast.Attribute):
        if dotted_path(node) is None:
            errs.append(_diag(node, "UNSUPPORTED_ATTR", "dynamic attribute"))
    elif isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
            errs.append(
                _diag(node, "UNSUPPORTED_UNARYOP", type(node.op).__name__)
            )
        validate_expr(node.operand, errs)
    elif isinstance(node, ast.BinOp):
        if not isinstance(
            node.op,
            (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod),
        ):
            errs.append(
                _diag(node, "UNSUPPORTED_BINOP", type(node.op).__name__)
            )
        validate_expr(node.left, errs)
        validate_expr(node.right, errs)
    elif isinstance(node, ast.BoolOp):
        for v in node.values:
            validate_expr(v, errs)
    elif isinstance(node, ast.Compare):
        validate_expr(node.left, errs)
        for op, comp in zip(node.ops, node.comparators, strict=True):
            if isinstance(op, (ast.Is, ast.IsNot)):
                errs.append(
                    _diag(node, "UNSUPPORTED_CMP", "identity comparison")
                )
            validate_expr(comp, errs)
    elif isinstance(node, ast.IfExp):
        for part in (node.test, node.body, node.orelse):
            validate_expr(part, errs)
    elif isinstance(node, ast.Tuple):
        for elt in node.elts:
            validate_expr(elt, errs)
    elif isinstance(node, ast.Subscript):
        if isinstance(node.slice, ast.Slice):
            errs.append(_diag(node, "UNSUPPORTED_SLICE", "slice subscript"))
            return
        validate_expr(node.value, errs)
        validate_expr(node.slice, errs)
    elif isinstance(node, ast.Call):
        if any(isinstance(a, ast.Starred) for a in node.args) or node.keywords:
            errs.append(
                _diag(node, "UNSUPPORTED_CALL_ARGS", "starred/keyword args")
            )
        if dotted_path(node.func) is None:
            errs.append(_diag(node, "UNSUPPORTED_CALLEE", "dynamic callee"))
            validate_expr(node.func, errs)
        for arg in node.args:
            validate_expr(arg, errs)
    else:
        errs.append(_diag(node, "UNSUPPORTED_EXPR", type(node).__name__))


def validate_stmts(
    stmts: list[ast.stmt], errs: list[BlockerDiagnostic]
) -> None:
    """Validate a statement sequence against the restricted subset."""
    for s in stmts:
        if isinstance(s, (ast.Pass, ast.Break, ast.Continue)):
            continue
        if isinstance(s, ast.Return):
            if s.value is not None:
                validate_expr(s.value, errs)
        elif isinstance(s, ast.Assign):
            if len(s.targets) != 1 or not isinstance(s.targets[0], ast.Name):
                errs.append(_diag(s, "UNSUPPORTED_TARGET", "single name only"))
            validate_expr(s.value, errs)
        elif isinstance(s, ast.AnnAssign):
            if not isinstance(s.target, ast.Name) or s.value is None:
                errs.append(_diag(s, "UNSUPPORTED_TARGET", "annotated assign"))
            else:
                validate_expr(s.value, errs)
        elif isinstance(s, ast.AugAssign):
            if not isinstance(s.target, ast.Name):
                errs.append(_diag(s, "UNSUPPORTED_TARGET", "augassign target"))
            if not isinstance(s.op, (ast.Add, ast.Sub)):
                errs.append(
                    _diag(s, "UNSUPPORTED_AUGASSIGN", type(s.op).__name__)
                )
            validate_expr(s.value, errs)
        elif isinstance(s, ast.If):
            validate_expr(s.test, errs)
            validate_stmts(s.body, errs)
            validate_stmts(s.orelse, errs)
        elif isinstance(s, ast.For):
            validate_expr(s.iter, errs)
            validate_stmts(s.body, errs)
        elif isinstance(s, ast.Expr):
            validate_expr(s.value, errs)
        else:
            errs.append(_diag(s, "UNSUPPORTED_STMT", type(s).__name__))
