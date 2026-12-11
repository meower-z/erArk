"""尾返回与表达式中常量序列辅助函数的卫生内联特化助手。"""

import ast
from collections.abc import Callable, Mapping
from copy import deepcopy
import inspect
from typing import Protocol

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    assigned_names,
    copy_loc,
    dotted_path,
)
from plugins.rulec.env import CompileEnv

MAX_INLINE_DEPTH = 4


class _ParsedLike(Protocol):
    """已特化函数结果的最小协议。"""

    @property
    def args(self) -> tuple[str, ...]: ...

    @property
    def body(self) -> tuple[ast.stmt, ...]: ...


class _ParseFn(Protocol):
    """前端解析入口回调协议。"""

    def __call__(
        self,
        func: Callable[..., object],
        env: CompileEnv,
        *,
        name: str | None = None,
        _const_pos_args: Mapping[int, object] | None = None,
        _expected_argc: int | None = None,
        _inline_depth: int = 0,
    ) -> _ParsedLike: ...


class _InlineCtx(Protocol):
    """特化器向辅助函数内联助手暴露的最小上下文协议。"""

    env: CompileEnv
    inline_depth: int
    diagnostics: list[BlockerDiagnostic]

    def next_inline_prefix(self) -> str: ...

    def resolve(
        self, node: ast.expr, lc: Mapping[str, object]
    ) -> tuple[bool, object]: ...

    def expr(self, node: ast.expr, lc: Mapping[str, object]) -> ast.expr: ...


def rename_locals(
    stmts: list[ast.stmt], names: set[str], prefix: str
) -> list[ast.stmt]:
    """深拷贝语句列表并将指定局部名称统一加前缀以实现卫生内联。"""
    cloned = deepcopy(stmts)
    for stmt in cloned:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and node.id in names:
                node.id = f"{prefix}{node.id}"
    return cloned


def _has_return(stmts: list[ast.stmt]) -> bool:
    """判断语句列表中是否包含任意 return 语句。"""
    return any(isinstance(n, ast.Return) for s in stmts for n in ast.walk(s))


def _always_returns(stmts: list[ast.stmt]) -> bool:
    """判断语句序列是否沿所有路径必然返回。"""
    for s in stmts:
        if isinstance(s, ast.Return):
            return True
        if (
            isinstance(s, ast.If)
            and s.orelse
            and _always_returns(s.body)
            and _always_returns(s.orelse)
        ):
            return True
    return False


def _returns_to_assign(
    stmts: list[ast.stmt], ret_var: str
) -> list[ast.stmt] | None:
    """将结构化早返回语句序列改写为向结果变量赋值的单出口语句块。"""
    if not stmts:
        return []
    first, rest = stmts[0], stmts[1:]
    if isinstance(first, ast.Return):
        val = (
            copy_loc(ast.Constant(0), first)
            if first.value is None
            else first.value
        )
        tgt = copy_loc(ast.Name(ret_var, ast.Store()), first)
        return [copy_loc(ast.Assign([tgt], val), first)]
    if isinstance(first, ast.If):
        b_ret = _always_returns(first.body)
        e_ret = bool(first.orelse) and _always_returns(first.orelse)
        if b_ret and e_ret:
            tb = _returns_to_assign(first.body, ret_var)
            eb = _returns_to_assign(first.orelse, ret_var)
            if tb is None or eb is None:
                return None
            return [copy_loc(ast.If(first.test, tb, eb), first)]
        if b_ret and not first.orelse:
            tb = _returns_to_assign(first.body, ret_var)
            eb = _returns_to_assign(rest, ret_var)
            if tb is None or eb is None:
                return None
            return [copy_loc(ast.If(first.test, tb, eb), first)]
        if b_ret:
            tb = _returns_to_assign(first.body, ret_var)
            eb = _returns_to_assign([*first.orelse, *rest], ret_var)
            if tb is None or eb is None:
                return None
            return [copy_loc(ast.If(first.test, tb, eb), first)]
        if e_ret:
            tb = _returns_to_assign([*first.body, *rest], ret_var)
            eb = _returns_to_assign(first.orelse, ret_var)
            if tb is None or eb is None:
                return None
            return [copy_loc(ast.If(first.test, tb, eb), first)]
    if _has_return([first]):
        return None
    tail = _returns_to_assign(rest, ret_var)
    if tail is None:
        return None
    return [first, *tail]


def _specialize_helper_call(
    ctx: _InlineCtx,
    src: ast.AST,
    call: ast.Call,
    cur_lc: Mapping[str, object],
    parse_fn: _ParseFn,
) -> tuple[str, list[ast.stmt], list[ast.stmt]] | None:
    """特化常量序列辅助调用，返回前缀、实参赋值列表与卫生改名后的函数体。"""
    if ctx.inline_depth >= MAX_INLINE_DEPTH or call.keywords:
        return None
    if any(isinstance(a, ast.Starred) for a in call.args):
        return None
    if dotted_path(call.func) in ctx.env.accessors:
        return None
    ok_f, fn_val = ctx.resolve(call.func, cur_lc)
    if not (
        ok_f
        and inspect.isfunction(fn_val)
        and fn_val not in ctx.env.rule_by_callable
    ):
        return None
    const_seq: dict[int, object] = {}
    for idx, arg in enumerate(call.args):
        ok_a, val_a = ctx.resolve(arg, cur_lc)
        if ok_a and isinstance(val_a, (tuple, frozenset, list)):
            const_seq[idx] = val_a
    if not const_seq:
        return None
    try:
        pf = parse_fn(
            fn_val,
            ctx.env,
            _const_pos_args=const_seq,
            _expected_argc=len(call.args),
            _inline_depth=ctx.inline_depth + 1,
        )
    except CompileBlockerError as exc:
        ctx.diagnostics.extend(exc.diagnostics)
        return ("", [], [])
    const_names = {pf.args[i] for i in const_seq}
    local_names = (set(pf.args) - const_names) | assigned_names(list(pf.body))
    prefix = ctx.next_inline_prefix()
    binds: list[ast.stmt] = []
    for idx, pname in enumerate(pf.args):
        if idx in const_seq:
            continue
        tgt = copy_loc(ast.Name(f"{prefix}{pname}", ast.Store()), src)
        binds.append(
            copy_loc(ast.Assign([tgt], ctx.expr(call.args[idx], cur_lc)), src)
        )
    return (prefix, binds, rename_locals(list(pf.body), local_names, prefix))


def _hoist_expr_calls(
    ctx: _InlineCtx,
    node: ast.expr,
    cur_lc: Mapping[str, object],
    parse_fn: _ParseFn,
    prelude: list[ast.stmt],
) -> ast.expr:
    """在无条件求值的表达式位置提升常量序列辅助调用并改写为临时变量引用。"""
    if isinstance(node, ast.Call):
        spec = _specialize_helper_call(ctx, node, node, cur_lc, parse_fn)
        if spec is not None:
            prefix, binds, body = spec
            if not prefix:
                return copy_loc(ast.Constant(0), node)
            ret_var = f"{prefix}_ret"
            assigned = _returns_to_assign(body, ret_var)
            if assigned is not None:
                prelude.extend(binds)
                prelude.extend(assigned)
                return copy_loc(ast.Name(ret_var, ast.Load()), node)
        return node
    if isinstance(node, ast.UnaryOp):
        inner = _hoist_expr_calls(ctx, node.operand, cur_lc, parse_fn, prelude)
        return copy_loc(ast.UnaryOp(node.op, inner), node)
    if isinstance(node, ast.BinOp):
        left = _hoist_expr_calls(ctx, node.left, cur_lc, parse_fn, prelude)
        right = _hoist_expr_calls(ctx, node.right, cur_lc, parse_fn, prelude)
        return copy_loc(ast.BinOp(left, node.op, right), node)
    return node


def try_inline_return(
    ctx: _InlineCtx,
    stmt: ast.Return,
    cur_lc: Mapping[str, object],
    parse_fn: _ParseFn,
) -> list[ast.stmt] | None:
    """特化 return 中的直接尾调用或无条件算术子表达式中的常量序列辅助调用。"""
    if stmt.value is None:
        return None
    if isinstance(stmt.value, ast.Call):
        spec = _specialize_helper_call(ctx, stmt, stmt.value, cur_lc, parse_fn)
        if spec is None:
            return None
        prefix, binds, body = spec
        return [] if not prefix else [*binds, *body]
    prelude: list[ast.stmt] = []
    rewritten = _hoist_expr_calls(ctx, stmt.value, cur_lc, parse_fn, prelude)
    if not prelude:
        return None
    return [*prelude, copy_loc(ast.Return(ctx.expr(rewritten, cur_lc)), stmt)]
