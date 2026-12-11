"""受限 Python 语法树前端：常量折叠、死分支裁剪与确定性循环展开。"""

import ast
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import inspect
import textwrap

from plugins.rulec._frontend_inline import (
    apply_local_import,
    desugar_tuple_assign,
    try_inline_return,
)
from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    assigned_names,
    copy_loc,
    dotted_path,
    extract_consts,
    extract_func_def,
    has_loop_jump,
    make_const_node,
    resolve_const_expr,
    validate_stmts,
)
from plugins.rulec.env import CompileEnv

_MAX_UNROLL = 64
DIRECT_RULE_PREFIX = "__rule__:"


@dataclass(frozen=True, slots=True)
class ParsedFunc:
    """完成校验与常量特化的函数语法树，供字节码降级使用。"""

    name: str
    args: tuple[str, ...]
    body: tuple[ast.stmt, ...]


@dataclass(frozen=True, slots=True)
class _RuleRef:
    """可调用对象解析到的目标规则名内部包装。"""

    rule_name: str


class _Specializer:
    """执行常量折叠、静态表分派解析与常量序列循环展开的特化器。"""

    def __init__(
        self,
        env: CompileEnv,
        globals_map: Mapping[str, object],
        runtime_names: frozenset[str],
        inline_depth: int = 0,
        module_name: str | None = None,
    ) -> None:
        """初始化特化器，记录编译环境、全局常量表、运行期变量与内联深度。"""
        self.env = env
        self.globals_map = globals_map
        self.runtime_names = runtime_names
        self.inline_depth = inline_depth
        self.module_name = module_name
        self._inline_seq = 0
        self.diagnostics: list[BlockerDiagnostic] = []

    def _err(self, node: ast.AST, code: str, msg: str) -> None:
        """在指定节点处记录一条阻断诊断。"""
        self.diagnostics.append(
            BlockerDiagnostic(
                code,
                msg,
                getattr(node, "lineno", 0),
                getattr(node, "col_offset", 0),
            )
        )

    def _wrap_callable(self, val: object) -> object:
        """仅当对象为已注册规则可调用体时包装为规则引用，避免误吞普通字符串。"""
        if callable(val) and val in self.env.rule_by_callable:
            return _RuleRef(self.env.rule_by_callable[val])
        return val

    def resolve(
        self, node: ast.expr, lc: Mapping[str, object]
    ) -> tuple[bool, object]:
        """在语义安全前提下将表达式解析为编译期常量对象。"""
        return resolve_const_expr(
            node,
            lc,
            self.globals_map,
            self.runtime_names,
            self.env,
            self._wrap_callable,
        )

    def expr(self, node: ast.expr, lc: Mapping[str, object]) -> ast.expr:
        """折叠常量表达式并特化静态已知的直接规则调用。"""
        if isinstance(node, ast.Call):
            return self._call(node, lc)
        ok, val = self.resolve(node, lc)
        if ok:
            folded = make_const_node(val, node)
            if folded is not None:
                return folded
        if isinstance(node, ast.UnaryOp):
            return copy_loc(
                ast.UnaryOp(node.op, self.expr(node.operand, lc)), node
            )
        if isinstance(node, ast.BinOp):
            return copy_loc(
                ast.BinOp(
                    self.expr(node.left, lc), node.op, self.expr(node.right, lc)
                ),
                node,
            )
        if isinstance(node, ast.BoolOp):
            return copy_loc(
                ast.BoolOp(node.op, [self.expr(v, lc) for v in node.values]),
                node,
            )
        if isinstance(node, ast.Compare):
            return copy_loc(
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
            return copy_loc(
                ast.IfExp(
                    test, self.expr(node.body, lc), self.expr(node.orelse, lc)
                ),
                node,
            )
        if isinstance(node, ast.Subscript):
            return copy_loc(
                ast.Subscript(
                    self.expr(node.value, lc),
                    self.expr(node.slice, lc),
                    node.ctx,
                ),
                node,
            )
        if isinstance(node, ast.Attribute):
            return copy_loc(
                ast.Attribute(self.expr(node.value, lc), node.attr, node.ctx),
                node,
            )
        if isinstance(node, ast.Tuple):
            return copy_loc(
                ast.Tuple([self.expr(e, lc) for e in node.elts], node.ctx), node
            )
        return node

    def _call(self, node: ast.Call, lc: Mapping[str, object]) -> ast.expr:
        """特化调用节点，将已解析规则函数改写为直接规则调用前缀。"""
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
            fn_node = copy_loc(
                ast.Name(f"{DIRECT_RULE_PREFIX}{rule_name}", ast.Load()),
                node.func,
            )
            return copy_loc(ast.Call(fn_node, args, kws), node)
        fn_expr = (
            node.func
            if dotted_path(node.func) in self.env.accessors
            else self.expr(node.func, lc)
        )
        return copy_loc(ast.Call(fn_expr, args, kws), node)

    def _materialize(
        self,
        names: set[str],
        cur_lc: dict[str, object],
        src: ast.AST,
        live: set[str],
    ) -> list[ast.stmt]:
        """在分支或循环改写常量循环变量前，将其物化为运行期赋值并移出 lc。"""
        emitted: list[ast.stmt] = []
        for name in sorted(names):
            val = cur_lc.pop(name)
            cnode = make_const_node(val, src)
            if cnode is not None:
                live.add(name)
                target = copy_loc(ast.Name(name, ast.Store()), src)
                emitted.append(copy_loc(ast.Assign([target], cnode), src))
        return emitted

    def stmts(
        self,
        items: list[ast.stmt],
        cur_lc: dict[str, object],
        live: set[str],
    ) -> list[ast.stmt]:
        """在可变局部常量表上顺序特化语句，追踪对展开变量的覆写。"""
        out: list[ast.stmt] = []
        for s in items:
            if isinstance(s, ast.If):
                test = self.expr(s.test, cur_lc)
                if isinstance(test, ast.Constant):
                    branch = s.body if bool(test.value) else s.orelse
                    out.extend(self.stmts(branch, cur_lc, live))
                else:
                    mut = set(cur_lc) & (
                        assigned_names(s.body) | assigned_names(s.orelse)
                    )
                    out.extend(self._materialize(mut, cur_lc, s, live))
                    t_live, e_live = set(live), set(live)
                    tb = self.stmts(s.body, dict(cur_lc), t_live)
                    eb = self.stmts(s.orelse, dict(cur_lc), e_live)
                    out.append(copy_loc(ast.If(test, tb, eb), s))
                    live |= t_live | e_live
            elif isinstance(s, ast.For):
                out.extend(self._for(s, cur_lc, live))
            elif isinstance(s, ast.Return):
                inlined = try_inline_return(self, s, cur_lc, parse_function)
                if inlined is not None:
                    out.extend(inlined)
                    continue
                val = None if s.value is None else self.expr(s.value, cur_lc)
                out.append(copy_loc(ast.Return(val), s))
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                out.extend(
                    apply_local_import(
                        s, self.module_name, cur_lc, live, self._wrap_callable
                    )
                )
            elif isinstance(s, ast.Assign):
                val = self.expr(s.value, cur_lc)
                for tgt in s.targets:
                    for n in ast.walk(tgt):
                        if isinstance(n, ast.Name):
                            cur_lc.pop(n.id, None)
                            live.add(n.id)
                unpacked = desugar_tuple_assign(s, val, self.next_inline_prefix)
                if unpacked is not None:
                    out.extend(unpacked)
                else:
                    out.append(copy_loc(ast.Assign(list(s.targets), val), s))
            elif isinstance(s, ast.AnnAssign):
                val = None if s.value is None else self.expr(s.value, cur_lc)
                if isinstance(s.target, ast.Name):
                    cur_lc.pop(s.target.id, None)
                    if val is not None:
                        live.add(s.target.id)
                out.append(
                    copy_loc(
                        ast.AnnAssign(s.target, s.annotation, val, s.simple), s
                    )
                )
            elif isinstance(s, ast.AugAssign):
                rhs = self.expr(s.value, cur_lc)
                if isinstance(s.target, ast.Name):
                    live.add(s.target.id)
                    if s.target.id in cur_lc:
                        cnode = make_const_node(
                            cur_lc.pop(s.target.id), s.target
                        )
                        if cnode is not None:
                            expr = self.expr(
                                copy_loc(ast.BinOp(cnode, s.op, rhs), s), cur_lc
                            )
                            tgt = copy_loc(
                                ast.Name(s.target.id, ast.Store()), s
                            )
                            out.append(copy_loc(ast.Assign([tgt], expr), s))
                            continue
                out.append(copy_loc(ast.AugAssign(s.target, s.op, rhs), s))
            elif isinstance(s, ast.Expr):
                out.append(copy_loc(ast.Expr(self.expr(s.value, cur_lc)), s))
            else:
                out.append(s)
        return out

    def _for(
        self, s: ast.For, cur_lc: dict[str, object], live: set[str]
    ) -> list[ast.stmt]:
        """特化 range 循环或按确定顺序展开常量元组、列表与冻结集合循环。"""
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
            iter_expr = self.expr(s.iter, cur_lc)
            mut = (set(cur_lc) - {s.target.id}) & assigned_names(s.body)
            prefix = self._materialize(mut, cur_lc, s, live)
            cur_lc.pop(s.target.id, None)
            live.add(s.target.id)
            body_live = set(live)
            b_stmts = self.stmts(s.body, dict(cur_lc), body_live)
            loop = copy_loc(ast.For(s.target, iter_expr, b_stmts, []), s)
            live |= body_live
            return [*prefix, loop]
        ok, seq = self.resolve(s.iter, cur_lc)
        if not ok or not isinstance(seq, (tuple, frozenset, list)):
            self._err(
                s, "UNSUPPORTED_FOR_ITER", "for requires range or const tuple"
            )
            return []
        if len(seq) > _MAX_UNROLL:
            self._err(s, "UNROLL_LIMIT", f"const loop > {_MAX_UNROLL}")
            return []
        if has_loop_jump(s.body):
            self._err(s, "UNSUPPORTED_UNROLL_JUMP", "jump in unrolled loop")
            return []
        ordered = (
            sorted(seq, key=lambda x: (type(x).__name__, repr(x)))
            if isinstance(seq, frozenset)
            else seq
        )
        mut = (set(cur_lc) - {s.target.id}) & assigned_names(s.body)
        unrolled: list[ast.stmt] = self._materialize(mut, cur_lc, s, live)
        for elem in ordered:
            sub = dict(cur_lc)
            sub[s.target.id] = elem
            unrolled.extend(self.stmts(deepcopy(s.body), sub, live))
        cur_lc.pop(s.target.id, None)
        return unrolled

    def next_inline_prefix(self) -> str:
        """为一次尾返回辅助函数内联分配唯一局部变量前缀。"""
        prefix = f"__inl{self.inline_depth}_{self._inline_seq}_"
        self._inline_seq += 1
        return prefix


def parse_function(
    func: Callable[..., object],
    env: CompileEnv,
    *,
    name: str | None = None,
    _const_pos_args: Mapping[int, object] | None = None,
    _expected_argc: int | None = None,
    _inline_depth: int = 0,
) -> ParsedFunc:
    """解析、特化并校验受限 Python 函数，返回 ParsedFunc。"""
    fn_name = name or str(getattr(func, "__name__", "<rule>"))
    try:
        src = textwrap.dedent(inspect.getsource(func))
    except (OSError, TypeError) as exc:
        raise CompileBlockerError(
            fn_name, (BlockerDiagnostic("NO_SOURCE", str(exc)),)
        ) from exc
    arg_names, body_raw = extract_func_def(
        fn_name, ast.parse(src), _expected_argc
    )
    init_lc = {arg_names[i]: v for i, v in (_const_pos_args or {}).items()}
    runtime_names = (frozenset(arg_names) - set(init_lc)) | assigned_names(
        body_raw
    )
    spec = _Specializer(
        env,
        extract_consts(func, env),
        runtime_names,
        _inline_depth,
        getattr(func, "__module__", None),
    )
    body = spec.stmts(body_raw, dict(init_lc), set(arg_names) - set(init_lc))
    errs = list(spec.diagnostics)
    validate_stmts(body, errs)
    if errs:
        raise CompileBlockerError(fn_name, tuple(errs))
    return ParsedFunc(name=fn_name, args=arg_names, body=tuple(body))
