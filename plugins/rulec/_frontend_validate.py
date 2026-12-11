"""受限 Python 语法树子集校验、常量提取与辅助遍历工具。"""

import ast
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TypeGuard

from plugins.rulec.env import CompileEnv


@dataclass(frozen=True, slots=True)
class BlockerDiagnostic:
    """规则触碰受限子集外语法时产生的结构化阻断诊断。"""

    code: str
    message: str
    lineno: int = 0
    col_offset: int = 0


class CompileBlockerError(Exception):
    """规则无法降级为受限子集字节码时抛出的编译阻断异常。"""

    def __init__(
        self, func_name: str, diagnostics: tuple[BlockerDiagnostic, ...]
    ) -> None:
        """保存目标函数名与诊断元组并构造可读错误摘要。"""
        self.func_name = func_name
        self.diagnostics = diagnostics
        summary = "; ".join(
            f"{d.code}@{d.lineno}: {d.message}" for d in diagnostics
        )
        super().__init__(f"{func_name}: {summary}")


def copy_loc[T: ast.AST](new: T, src: ast.AST) -> T:
    """将源 AST 节点的行列位置信息复制到新节点并返回。"""
    return ast.copy_location(new, src)


def assigned_names(stmts: list[ast.stmt]) -> set[str]:
    """收集语句列表中所有写入目标的变量名集合。"""
    return {
        node.id
        for stmt in stmts
        for node in ast.walk(stmt)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }


def has_loop_jump(stmts: list[ast.stmt]) -> bool:
    """判断语句列表中是否包含 break 或 continue 跳转。"""
    return any(
        isinstance(node, (ast.Break, ast.Continue))
        for stmt in stmts
        for node in ast.walk(stmt)
    )


def dotted_path(node: ast.expr) -> str | None:
    """提取形如 a.b.c 的静态点分属性路径，动态表达式返回 None。"""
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
    """判断值是否为受限子集支持的标量字面量类型。"""
    return val is None or type(val) in (bool, int, float, str)


def make_const_node(val: object, src: ast.AST) -> ast.expr | None:
    """将编译期标量、元组或确定性排序后的冻结集合转为 AST 常量节点。"""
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
    """从函数全局命名空间、闭包单元与编译环境收集静态常量表。"""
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
    """安全折叠纯常量二元算术运算，除零或不支持运算返回 False。"""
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


def resolve_const_expr(
    node: ast.expr,
    lc: Mapping[str, object],
    globals_map: Mapping[str, object],
    runtime_names: frozenset[str],
    env: CompileEnv,
    wrap_callable: Callable[[object], object],
) -> tuple[bool, object]:
    """在语义安全前提下将表达式解析为编译期常量对象或规则引用。"""
    if isinstance(node, ast.Constant):
        return (True, node.value)
    if isinstance(node, ast.Name):
        if node.id in lc:
            return (True, lc[node.id])
        if node.id not in runtime_names and node.id in globals_map:
            return (True, globals_map[node.id])
        return (False, None)
    if isinstance(node, ast.Attribute):
        path = dotted_path(node)
        if path is not None and path in env.constants:
            return (True, env.constants[path])
        ok, base = resolve_const_expr(
            node.value, lc, globals_map, runtime_names, env, wrap_callable
        )
        if ok and hasattr(base, node.attr):
            val = getattr(base, node.attr)
            if is_scalar_const(val) or isinstance(
                val, (tuple, frozenset, Mapping)
            ):
                return (True, val)
            if callable(val) and (path is None or path not in env.accessors):
                return (True, wrap_callable(val))
        return (False, None)
    if isinstance(node, ast.Tuple):
        items: list[object] = []
        for elt in node.elts:
            ok, v = resolve_const_expr(
                elt, lc, globals_map, runtime_names, env, wrap_callable
            )
            if not ok:
                return (False, None)
            items.append(v)
        return (True, tuple(items))
    if isinstance(node, ast.Set):
        set_items: list[object] = []
        for elt in node.elts:
            ok, v = resolve_const_expr(
                elt, lc, globals_map, runtime_names, env, wrap_callable
            )
            if not ok or not is_scalar_const(v):
                return (False, None)
            set_items.append(v)
        return (True, frozenset(set_items))
    if isinstance(node, ast.UnaryOp):
        ok, v = resolve_const_expr(
            node.operand, lc, globals_map, runtime_names, env, wrap_callable
        )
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
        ok_l, lv = resolve_const_expr(
            node.left, lc, globals_map, runtime_names, env, wrap_callable
        )
        ok_r, rv = resolve_const_expr(
            node.right, lc, globals_map, runtime_names, env, wrap_callable
        )
        if (
            ok_l
            and ok_r
            and isinstance(lv, (int, float, bool))
            and isinstance(rv, (int, float, bool))
        ):
            return fold_binop(node.op, lv, rv)
        return (False, None)
    if isinstance(node, ast.Subscript):
        ok_c, box = resolve_const_expr(
            node.value, lc, globals_map, runtime_names, env, wrap_callable
        )
        ok_k, key = resolve_const_expr(
            node.slice, lc, globals_map, runtime_names, env, wrap_callable
        )
        if not (ok_c and ok_k):
            return (False, None)
        if isinstance(box, Mapping) and key in box:
            return (True, wrap_callable(box[key]))
        if isinstance(box, (tuple, list)) and type(key) is int:
            if -len(box) <= key < len(box):
                return (True, wrap_callable(box[key]))
        return (False, None)
    return (False, None)


def _diag(node: ast.AST, code: str, msg: str) -> BlockerDiagnostic:
    """构造绑定到指定 AST 节点行列号的阻断诊断。"""
    return BlockerDiagnostic(
        code,
        msg,
        getattr(node, "lineno", 0),
        getattr(node, "col_offset", 0),
    )


def validate_expr(node: ast.expr, errs: list[BlockerDiagnostic]) -> None:
    """按受限子集白名单递归校验表达式节点并追加诊断。"""
    if isinstance(node, ast.Constant):
        if not is_scalar_const(node.value):
            errs.append(
                _diag(node, "UNSUPPORTED_CONST", type(node.value).__name__)
            )
    elif isinstance(node, ast.Name):
        return
    elif isinstance(node, ast.Attribute):
        if dotted_path(node) is None:
            if isinstance(node.value, (ast.Call, ast.Attribute)):
                validate_expr(node.value, errs)
            else:
                errs.append(
                    _diag(node, "UNSUPPORTED_ATTR", "dynamic attribute")
                )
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
    """按受限子集白名单递归校验语句序列并追加诊断。"""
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


def extract_func_def(
    fn_name: str, tree: ast.Module, expected_argc: int | None
) -> tuple[tuple[str, ...], list[ast.stmt]]:
    """校验单函数定义与纯位置参数签名，返回参数名元组与去文档语句体。"""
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
            (_diag(fdef, "UNSUPPORTED_SIG", "positional args only"),),
        )
    body = list(fdef.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    arg_names = tuple(a.arg for a in (*fdef.args.posonlyargs, *fdef.args.args))
    if expected_argc is not None and len(arg_names) != expected_argc:
        raise CompileBlockerError(
            fn_name,
            (BlockerDiagnostic("BAD_ARITY", f"expected {expected_argc}"),),
        )
    return arg_names, body
