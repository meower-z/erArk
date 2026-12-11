"""尾返回与表达式中常量序列辅助函数的卫生内联特化助手。"""

import ast
from collections.abc import Callable, Mapping
from copy import deepcopy
import importlib
import inspect
import sys
from typing import Protocol

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    assigned_names,
    copy_loc,
    dotted_path,
    is_scalar_const,
    make_const_node,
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
    stmts: list[ast.stmt], ret_var: str, src: ast.AST
) -> list[ast.stmt] | None:
    """将结构化早返回语句序列改写为向结果变量赋值的单出口语句块。"""
    if not stmts:
        tgt = copy_loc(ast.Name(ret_var, ast.Store()), src)
        return [
            copy_loc(ast.Assign([tgt], copy_loc(ast.Constant(0), src)), src)
        ]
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
        if b_ret or e_ret:
            b_src = first.body if b_ret else [*first.body, *rest]
            e_src = (
                first.orelse
                if e_ret
                else (rest if not first.orelse else [*first.orelse, *rest])
            )
            tb = _returns_to_assign(b_src, ret_var, src)
            eb = _returns_to_assign(e_src, ret_var, src)
            if tb is None or eb is None:
                return None
            return [copy_loc(ast.If(first.test, tb, eb), first)]
    if _has_return([first]):
        return None
    tail = _returns_to_assign(rest, ret_var, src)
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
            assigned = _returns_to_assign(body, ret_var, node)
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
        right_pre: list[ast.stmt] = []
        right = _hoist_expr_calls(ctx, node.right, cur_lc, parse_fn, right_pre)
        if right_pre:
            if not isinstance(left, (ast.Constant, ast.Name)):
                lhs_var = f"{ctx.next_inline_prefix()}lhs"
                prelude.append(
                    copy_loc(
                        ast.Assign(
                            [
                                copy_loc(
                                    ast.Name(lhs_var, ast.Store()), node.left
                                )
                            ],
                            ctx.expr(left, cur_lc),
                        ),
                        node.left,
                    )
                )
                left = copy_loc(ast.Name(lhs_var, ast.Load()), node.left)
            prelude.extend(right_pre)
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
        if not prefix:
            return []
        if not _always_returns(body):
            body = [
                *body,
                copy_loc(ast.Return(copy_loc(ast.Constant(0), stmt)), stmt),
            ]
        return [*binds, *body]
    prelude: list[ast.stmt] = []
    rewritten = _hoist_expr_calls(ctx, stmt.value, cur_lc, parse_fn, prelude)
    if not prelude:
        return None
    return [*prelude, copy_loc(ast.Return(ctx.expr(rewritten, cur_lc)), stmt)]


def resolve_local_import(
    stmt: ast.Import | ast.ImportFrom,
    module_name: str | None,
    cur_lc: dict[str, object],
    wrap_callable: Callable[[object], object],
) -> bool:
    """在编译期解析函数体内的静态导入并将导入符号写入局部常量表。"""
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            if alias.name == "*":
                return False
            try:
                mod = importlib.import_module(alias.name)
            except Exception:
                return False
            if alias.asname is not None:
                cur_lc[alias.asname] = mod
            else:
                top = alias.name.split(".", 1)[0]
                try:
                    cur_lc[top] = importlib.import_module(top)
                except Exception:
                    return False
        return True
    if any(alias.name == "*" for alias in stmt.names):
        return False
    pkg: str | None = None
    if stmt.level > 0:
        if not module_name:
            return False
        mod_obj = sys.modules.get(module_name)
        pkg = getattr(mod_obj, "__package__", None)
        if pkg is None:
            pkg = module_name.rpartition(".")[0]
        if not pkg:
            return False
    rel = "." * stmt.level + (stmt.module or "")
    try:
        base_mod = importlib.import_module(rel, package=pkg)
    except Exception:
        return False
    for alias in stmt.names:
        bind_name = alias.asname or alias.name
        if hasattr(base_mod, alias.name):
            obj = getattr(base_mod, alias.name)
        else:
            full = f"{base_mod.__name__}.{alias.name}"
            try:
                obj = importlib.import_module(full)
            except Exception:
                return False
        cur_lc[bind_name] = wrap_callable(obj)
    return True


def apply_local_import(
    stmt: ast.Import | ast.ImportFrom,
    module_name: str | None,
    cur_lc: dict[str, object],
    live: set[str],
    wrap_callable: Callable[[object], object],
) -> list[ast.stmt]:
    """解析局部导入并同步更新常量表与已存活运行期局部变量，不安全时原样保留。"""
    bound: dict[str, object] = {}
    if not resolve_local_import(stmt, module_name, bound, wrap_callable) or any(
        k in live and not is_scalar_const(v) for k, v in bound.items()
    ):
        return [stmt]
    cur_lc.update(bound)
    emitted: list[ast.stmt] = []
    for k, v in bound.items():
        if k in live:
            cnode = make_const_node(v, stmt)
            assert cnode is not None
            tgt = copy_loc(ast.Name(k, ast.Store()), stmt)
            emitted.append(copy_loc(ast.Assign([tgt], cnode), stmt))
    return emitted


def desugar_tuple_assign(
    stmt: ast.Assign,
    val: ast.expr,
    next_prefix: Callable[[], str],
) -> list[ast.stmt] | None:
    """将等长定元解包赋值拆解为无别名冲突的单目标赋值序列。"""
    if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Tuple):
        return None
    if not isinstance(val, ast.Tuple):
        return None
    lhs = stmt.targets[0].elts
    if len(lhs) != len(val.elts) or not all(
        isinstance(t, ast.Name) for t in lhs
    ):
        return None
    prefix = next_prefix()
    temps: list[str] = []
    out: list[ast.stmt] = []
    for idx, rhs_expr in enumerate(val.elts):
        tname = f"{prefix}u{idx}"
        temps.append(tname)
        out.append(
            copy_loc(
                ast.Assign(
                    [copy_loc(ast.Name(tname, ast.Store()), stmt)], rhs_expr
                ),
                stmt,
            )
        )
    for tgt, tname in zip(lhs, temps, strict=True):
        assert isinstance(tgt, ast.Name)
        out.append(
            copy_loc(
                ast.Assign(
                    [copy_loc(ast.Name(tgt.id, ast.Store()), tgt)],
                    copy_loc(ast.Name(tname, ast.Load()), tgt),
                ),
                stmt,
            )
        )
    return out
