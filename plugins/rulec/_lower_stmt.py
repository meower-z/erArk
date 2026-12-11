"""语句级降级与统一返回类型发射助手。"""

import ast
from typing import Protocol

from plugins.rulec._frontend_validate import CompileBlockerError
from plugins.rulec._lower_cfg import (
    LoopFrame,
    coerce_to_loop_header,
    lower_for_range_stmt,
    lower_if_stmt,
)
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    coerce,
    emit_binop,
    emit_const,
    needs_coerce,
    row_to_cid,
    unify_vtype,
)
from plugins.rulec._lower_views import ViewAlias, bind_view_alias
from plugins.rulec.env import CompileEnv
from plugins.rulec.ir import Instr, Opcode, ValType


class StmtCtx(Protocol):
    """语句降级助手依赖的 _Lowerer 最小上下文协议。"""

    func_name: str
    env: CompileEnv
    code: list[Instr]
    pool: ConstPoolBuilder
    alloc: RegAlloc
    loops: list[LoopFrame]
    view_aliases: dict[str, ViewAlias]
    forced_ret_type: ValType | None
    ret_type: ValType | None
    seen_ret_types: list[ValType]

    def fail(
        self, node: ast.AST, code: str, msg: str
    ) -> CompileBlockerError: ...

    def patch(self, idx: int, target_pc: int) -> None: ...

    def to_row(self, arg: ast.expr) -> RegState: ...

    def eval_expr(self, node: ast.expr) -> RegState: ...

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]: ...

    def lower_stmt(self, stmt: ast.stmt) -> None: ...

    def snapshot_side_state(self) -> object: ...

    def restore_side_state(self, snap: object) -> None: ...


def emit_fallthrough_return(ctx: StmtCtx) -> None:
    """在末尾可达时发射按统一返回类型编码的隐式零值返回。"""
    target = ctx.forced_ret_type or ctx.ret_type or ValType.INT
    if target is ValType.F64:
        z = emit_const(ctx.code, ctx.pool, ctx.alloc, 0.0)
    elif target is ValType.NUM:
        z = ctx.alloc.alloc_temp(ValType.NUM)
        ctx.code.append(Instr(Opcode.LDI, z.reg, imm=0))
    else:
        z = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.LDI, z.reg, imm=0))
    ctx.seen_ret_types.append(target)
    if ctx.ret_type is None:
        ctx.ret_type = target
    ctx.code.append(Instr(Opcode.RET, a=z.reg))
    ctx.alloc.free_temp(z.reg)


def lower_return_stmt(ctx: StmtCtx, stmt: ast.Return) -> None:
    """降级 return 语句并按统一返回类型执行合法拓宽。"""
    val = (
        emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
        if stmt.value is None
        else row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(stmt.value))
    )
    if ctx.forced_ret_type is not None:
        if needs_coerce(val.vtype, ctx.forced_ret_type):
            val = coerce(
                ctx.code,
                ctx.alloc,
                val,
                ctx.forced_ret_type,
                ctx.func_name,
                stmt.lineno,
            )
        ctx.seen_ret_types.append(ctx.forced_ret_type)
    else:
        ctx.seen_ret_types.append(val.vtype)
        if ctx.ret_type is None:
            ctx.ret_type = val.vtype
        else:
            unified = unify_vtype(ctx.ret_type, val.vtype)
            if unified is None:
                ctx.alloc.free_temp(val.reg)
                raise ctx.fail(
                    stmt,
                    "INCOMPATIBLE_RETURN_TYPES",
                    f"{ctx.ret_type.name} vs {val.vtype.name}",
                )
            if unified is ctx.ret_type and needs_coerce(val.vtype, unified):
                val = coerce(
                    ctx.code,
                    ctx.alloc,
                    val,
                    unified,
                    ctx.func_name,
                    stmt.lineno,
                )
            ctx.ret_type = unified
    ctx.code.append(Instr(Opcode.RET, a=val.reg))
    ctx.alloc.free_temp(val.reg)


def lower_stmt_dispatch(ctx: StmtCtx, stmt: ast.stmt) -> None:
    """降级单条受限 Python 语句并维护当前控制流点局部状态。"""
    if isinstance(stmt, ast.Pass):
        return
    if isinstance(stmt, ast.Return):
        lower_return_stmt(ctx, stmt)
        return
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        target = (
            stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
        )
        assert isinstance(target, ast.Name) and stmt.value is not None
        va = bind_view_alias(ctx, target.id, stmt.value)
        if va is not None:
            ctx.alloc.locals.pop(target.id, None)
            ctx.view_aliases[target.id] = va
            return
        val = ctx.eval_expr(stmt.value)
        ctx.view_aliases.pop(target.id, None)
        dst = ctx.alloc.set_local(target.id, val.vtype, val.origin)
        if dst.reg != val.reg:
            ctx.code.append(Instr(Opcode.MOV, dst.reg, val.reg))
            ctx.alloc.free_temp(val.reg)
        return
    if isinstance(stmt, ast.AugAssign):
        assert isinstance(stmt.target, ast.Name)
        cur = ctx.alloc.locals.get(stmt.target.id)
        if cur is None:
            raise ctx.fail(stmt, "UNBOUND_LOCAL", stmt.target.id)
        rhs = ctx.eval_expr(stmt.value)
        res = emit_binop(
            ctx.code,
            ctx.alloc,
            stmt.op,
            cur,
            rhs,
            ctx.func_name,
            stmt.lineno,
        )
        dst = ctx.alloc.set_local(stmt.target.id, res.vtype, res.origin)
        if dst.reg != res.reg:
            ctx.code.append(Instr(Opcode.MOV, dst.reg, res.reg))
            ctx.alloc.free_temp(res.reg)
        return
    if isinstance(stmt, ast.If):
        lower_if_stmt(ctx, stmt)
    elif isinstance(stmt, ast.For):
        lower_for_range_stmt(ctx, stmt)
    elif isinstance(stmt, ast.Break):
        if not ctx.loops:
            raise ctx.fail(stmt, "BREAK_OUTSIDE_LOOP", "break")
        frame = ctx.loops[-1]
        frame.break_states.append(dict(ctx.alloc.locals))
        frame.break_views.append(dict(ctx.view_aliases))
        coerce_to_loop_header(ctx, frame, stmt.lineno)
        ctx.code.append(Instr(Opcode.JMP, imm=0))
        frame.breaks.append(len(ctx.code) - 1)
    elif isinstance(stmt, ast.Continue):
        if not ctx.loops:
            raise ctx.fail(stmt, "CONTINUE_OUTSIDE_LOOP", "continue")
        frame = ctx.loops[-1]
        frame.cont_states.append(dict(ctx.alloc.locals))
        frame.cont_views.append(dict(ctx.view_aliases))
        coerce_to_loop_header(ctx, frame, stmt.lineno)
        ctx.code.append(Instr(Opcode.JMP, imm=0))
        frame.conts.append(len(ctx.code) - 1)
    elif isinstance(stmt, ast.Expr):
        val = ctx.eval_expr(stmt.value)
        ctx.alloc.free_temp(val.reg)
    else:
        raise ctx.fail(stmt, "UNSUPPORTED_STMT", type(stmt).__name__)
