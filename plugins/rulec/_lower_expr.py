"""Control-expression lowering: unary ops, short-circuit bools, compares, ifexp."""

import ast
from typing import Protocol

from plugins.rulec._frontend_validate import CompileBlockerError
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    emit_cmp,
    emit_const,
)
from plugins.rulec.ir import Instr, Opcode, ValType


class ExprCtx(Protocol):
    """Protocol implemented by _Lowerer for expression lowering helpers."""

    code: list[Instr]
    pool: ConstPoolBuilder
    alloc: RegAlloc
    func_name: str

    def fail(
        self, node: ast.AST, code: str, msg: str
    ) -> CompileBlockerError: ...

    def patch(self, idx: int, target_pc: int) -> None: ...

    def eval_expr(self, node: ast.expr) -> RegState: ...

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]: ...


def lower_unary(ctx: ExprCtx, node: ast.UnaryOp) -> RegState:
    """Lower unary +, -, and not."""
    val = ctx.eval_expr(node.operand)
    if isinstance(node.op, ast.UAdd):
        return val
    if isinstance(node.op, ast.USub):
        dst = ctx.alloc.alloc_temp(val.vtype)
        if val.vtype is ValType.F64:
            zero = emit_const(ctx.code, ctx.pool, ctx.alloc, 0.0)
            ctx.code.append(Instr(Opcode.FSUB, dst.reg, zero.reg, val.reg))
            ctx.alloc.free_temp(zero.reg)
        else:
            ctx.code.append(Instr(Opcode.INEG, dst.reg, val.reg))
        ctx.alloc.free_temp(val.reg)
        return dst
    if isinstance(node.op, ast.Not):
        creg, owned = ctx.truthy_reg(val)
        dst = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.INOT, dst.reg, creg))
        if owned:
            ctx.alloc.free_temp(creg)
        ctx.alloc.free_temp(val.reg)
        return dst
    raise ctx.fail(node, "UNSUPPORTED_UNARY", type(node.op).__name__)


def lower_boolop(ctx: ExprCtx, node: ast.BoolOp) -> RegState:
    """Lower short-circuiting and/or preserving Python value semantics."""
    is_and = isinstance(node.op, ast.And)
    dst = ctx.alloc.alloc_temp(ValType.INT)
    jumps: list[int] = []
    vtype = ValType.BOOL
    for idx, sub in enumerate(node.values):
        val = ctx.eval_expr(sub)
        vtype = val.vtype
        ctx.code.append(Instr(Opcode.MOV, dst.reg, val.reg))
        ctx.alloc.free_temp(val.reg)
        if idx < len(node.values) - 1:
            creg, owned = ctx.truthy_reg(RegState(dst.reg, vtype))
            jmp_op = Opcode.JZ if is_and else Opcode.JNZ
            ctx.code.append(Instr(jmp_op, a=creg, imm=0))
            jumps.append(len(ctx.code) - 1)
            if owned:
                ctx.alloc.free_temp(creg)
    end_pc = len(ctx.code)
    for ji in jumps:
        ctx.patch(ji, end_pc)
    return RegState(dst.reg, vtype)


def _lower_membership(
    ctx: ExprCtx,
    lhs: RegState,
    comp: ast.expr,
    negated: bool,
    node: ast.Compare,
) -> RegState:
    if (
        isinstance(comp, ast.Call)
        and isinstance(comp.func, ast.Name)
        and comp.func.id == "range"
        and len(comp.args) in (1, 2)
    ):
        lo = (
            emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
            if len(comp.args) == 1
            else ctx.eval_expr(comp.args[0])
        )
        hi = ctx.eval_expr(comp.args[-1])
        ge = ctx.alloc.alloc_temp(ValType.BOOL)
        lt = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IGE, ge.reg, lhs.reg, lo.reg))
        ctx.code.append(Instr(Opcode.ILT, lt.reg, lhs.reg, hi.reg))
        dst = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IMUL, dst.reg, ge.reg, lt.reg))
        for reg in (lo.reg, hi.reg, ge.reg, lt.reg):
            ctx.alloc.free_temp(reg)
        if negated:
            ctx.code.append(Instr(Opcode.INOT, dst.reg, dst.reg))
        return dst
    if isinstance(comp, ast.Tuple):
        items: list[int] = []
        for elt in comp.elts:
            if not isinstance(elt, ast.Constant):
                raise ctx.fail(node, "NON_CONST_SET", "const tuple only")
            if type(elt.value) is int:
                items.append(elt.value)
            elif type(elt.value) is str:
                items.append(ctx.pool.add_symbol(elt.value) + 1)
            else:
                raise ctx.fail(node, "NON_INT_SET", type(elt.value).__name__)
        dst = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(
            Instr(
                Opcode.IN_CONST_SET,
                dst.reg,
                lhs.reg,
                imm=ctx.pool.add_int_set(items),
            )
        )
        if negated:
            ctx.code.append(Instr(Opcode.INOT, dst.reg, dst.reg))
        return dst
    raise ctx.fail(node, "UNSUPPORTED_IN", "in requires const tuple or range")


def lower_compare(ctx: ExprCtx, node: ast.Compare) -> RegState:
    """Lower simple and short-circuiting chained comparisons."""
    if len(node.ops) == 1:
        op = node.ops[0]
        lhs = ctx.eval_expr(node.left)
        if isinstance(op, (ast.In, ast.NotIn)):
            res = _lower_membership(
                ctx, lhs, node.comparators[0], isinstance(op, ast.NotIn), node
            )
            ctx.alloc.free_temp(lhs.reg)
            return res
        rhs = ctx.eval_expr(node.comparators[0])
        return emit_cmp(
            ctx.code, ctx.alloc, op, lhs, rhs, ctx.func_name, node.lineno
        )
    res = ctx.alloc.alloc_temp(ValType.BOOL)
    cur = ctx.eval_expr(node.left)
    jumps: list[int] = []
    for idx, (op, comp) in enumerate(
        zip(node.ops, node.comparators, strict=True)
    ):
        if isinstance(op, (ast.In, ast.NotIn)):
            cr = _lower_membership(
                ctx, cur, comp, isinstance(op, ast.NotIn), node
            )
            ctx.alloc.free_temp(cur.reg)
            ctx.code.append(Instr(Opcode.MOV, res.reg, cr.reg))
            ctx.alloc.free_temp(cr.reg)
            if idx < len(node.ops) - 1:
                ctx.code.append(Instr(Opcode.JZ, a=res.reg, imm=0))
                jumps.append(len(ctx.code) - 1)
                cur = ctx.eval_expr(comp)
        else:
            nxt = ctx.eval_expr(comp)
            keep = ctx.alloc.alloc_temp(nxt.vtype, nxt.origin)
            ctx.code.append(Instr(Opcode.MOV, keep.reg, nxt.reg))
            cr = emit_cmp(
                ctx.code, ctx.alloc, op, cur, nxt, ctx.func_name, node.lineno
            )
            ctx.code.append(Instr(Opcode.MOV, res.reg, cr.reg))
            ctx.alloc.free_temp(cr.reg)
            if idx < len(node.ops) - 1:
                ctx.code.append(Instr(Opcode.JZ, a=res.reg, imm=0))
                jumps.append(len(ctx.code) - 1)
                cur = keep
            else:
                ctx.alloc.free_temp(keep.reg)
    end_pc = len(ctx.code)
    for ji in jumps:
        ctx.patch(ji, end_pc)
    return res


def lower_ifexp(ctx: ExprCtx, node: ast.IfExp) -> RegState:
    """Lower short-circuiting conditional ternary expression."""
    cond = ctx.eval_expr(node.test)
    creg, owned = ctx.truthy_reg(cond)
    ctx.code.append(Instr(Opcode.JZ, a=creg, imm=0))
    jz_idx = len(ctx.code) - 1
    if owned:
        ctx.alloc.free_temp(creg)
    ctx.alloc.free_temp(cond.reg)
    dst = ctx.alloc.alloc_temp(ValType.INT)
    tval = ctx.eval_expr(node.body)
    ctx.code.append(Instr(Opcode.MOV, dst.reg, tval.reg))
    ctx.alloc.free_temp(tval.reg)
    ctx.code.append(Instr(Opcode.JMP, imm=0))
    jmp_end = len(ctx.code) - 1
    ctx.patch(jz_idx, len(ctx.code))
    fval = ctx.eval_expr(node.orelse)
    ctx.code.append(Instr(Opcode.MOV, dst.reg, fval.reg))
    ctx.alloc.free_temp(fval.reg)
    ctx.patch(jmp_end, len(ctx.code))
    vt = ValType.F64 if ValType.F64 in (tval.vtype, fval.vtype) else tval.vtype
    return RegState(dst.reg, vt)
