"""内建标量函数与 MT19937 随机数原语调用降级助手。"""

import ast
from typing import Protocol

from plugins.rulec._frontend_validate import CompileBlockerError
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    coerce,
    emit_const,
    emit_floor,
    emit_int_trunc,
    row_to_cid,
)
from plugins.rulec.ir import Instr, Opcode, ValType


class BuiltinCtx(Protocol):
    """内建与随机数降级助手依赖的最小上下文协议。"""

    func_name: str
    pool: ConstPoolBuilder
    code: list[Instr]
    alloc: RegAlloc
    uses_rng: bool

    def fail(
        self, node: ast.AST, code: str, msg: str
    ) -> CompileBlockerError: ...

    def eval_expr(self, node: ast.expr) -> RegState: ...

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]: ...


def lower_builtin_or_rng(
    ctx: BuiltinCtx, path: str, node: ast.Call
) -> RegState:
    """降级受支持的标量内建函数与 MT19937 随机数原语调用。"""
    if path in ("min", "max") and len(node.args) == 2:
        a = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.args[0]))
        b = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.args[1]))
        if a.vtype is ValType.F64 or b.vtype is ValType.F64:
            a = coerce(
                ctx.code, ctx.alloc, a, ValType.F64, ctx.func_name, node.lineno
            )
            b = coerce(
                ctx.code, ctx.alloc, b, ValType.F64, ctx.func_name, node.lineno
            )
            dst = ctx.alloc.alloc_temp(ValType.F64)
            if path == "max":
                ctx.code.append(Instr(Opcode.FMAX, dst.reg, a.reg, b.reg))
            else:
                ctx.code.append(Instr(Opcode.MOV, dst.reg, a.reg))
                lt = ctx.alloc.alloc_temp(ValType.BOOL)
                ctx.code.append(Instr(Opcode.FLT, lt.reg, b.reg, a.reg))
                ctx.code.append(Instr(Opcode.JZ, a=lt.reg, imm=1))
                ctx.code.append(Instr(Opcode.MOV, dst.reg, b.reg))
                ctx.alloc.free_temp(lt.reg)
        else:
            if a.vtype is ValType.NUM or b.vtype is ValType.NUM:
                a = coerce(
                    ctx.code,
                    ctx.alloc,
                    a,
                    ValType.NUM,
                    ctx.func_name,
                    node.lineno,
                )
                b = coerce(
                    ctx.code,
                    ctx.alloc,
                    b,
                    ValType.NUM,
                    ctx.func_name,
                    node.lineno,
                )
                dst = ctx.alloc.alloc_temp(ValType.NUM)
            else:
                dst = ctx.alloc.alloc_temp(ValType.INT)
            op = Opcode.IMIN if path == "min" else Opcode.IMAX
            ctx.code.append(Instr(op, dst.reg, a.reg, b.reg))
        ctx.alloc.free_temp(a.reg)
        ctx.alloc.free_temp(b.reg)
        return dst
    if path == "abs" and len(node.args) == 1:
        a = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.args[0]))
        dst = ctx.alloc.alloc_temp(a.vtype)
        if a.vtype is ValType.F64:
            zero = emit_const(ctx.code, ctx.pool, ctx.alloc, 0.0)
            neg = ctx.alloc.alloc_temp(ValType.F64)
            ctx.code.append(Instr(Opcode.FSUB, neg.reg, zero.reg, a.reg))
            ctx.code.append(Instr(Opcode.FMAX, dst.reg, neg.reg, a.reg))
            ctx.alloc.free_temp(neg.reg)
            ctx.alloc.free_temp(zero.reg)
        else:
            ctx.code.append(Instr(Opcode.IABS, dst.reg, a.reg))
        ctx.alloc.free_temp(a.reg)
        return dst
    if path == "int" and len(node.args) == 1:
        return emit_int_trunc(
            ctx.code,
            ctx.pool,
            ctx.alloc,
            ctx.eval_expr(node.args[0]),
            ctx.func_name,
            node.lineno,
        )
    if path == "math.floor" and len(node.args) == 1:
        return emit_floor(
            ctx.code,
            ctx.alloc,
            ctx.eval_expr(node.args[0]),
            ctx.func_name,
            node.lineno,
        )
    if path == "float" and len(node.args) == 1:
        return coerce(
            ctx.code,
            ctx.alloc,
            ctx.eval_expr(node.args[0]),
            ValType.F64,
            ctx.func_name,
            node.lineno,
        )
    if path == "bool" and len(node.args) == 1:
        a = ctx.eval_expr(node.args[0])
        creg, owned = ctx.truthy_reg(a)
        dst = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IBOOL, dst.reg, creg))
        if owned:
            ctx.alloc.free_temp(creg)
        ctx.alloc.free_temp(a.reg)
        return dst
    if path == "random.random" and not node.args:
        ctx.uses_rng = True
        dst = ctx.alloc.alloc_temp(ValType.F64)
        ctx.code.append(Instr(Opcode.RNG_RANDOM, dst.reg))
        return dst
    if path == "random.randrange" and len(node.args) == 1:
        ctx.uses_rng = True
        n = ctx.eval_expr(node.args[0])
        dst = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.RNG_RANDBELOW, dst.reg, n.reg))
        ctx.alloc.free_temp(n.reg)
        return dst
    if path == "random.randint" and len(node.args) == 2:
        ctx.uses_rng = True
        lo = ctx.eval_expr(node.args[0])
        hi = ctx.eval_expr(node.args[1])
        dst = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.RNG_RANDINT, dst.reg, lo.reg, hi.reg))
        ctx.alloc.free_temp(lo.reg)
        ctx.alloc.free_temp(hi.reg)
        return dst
    raise ctx.fail(node, "UNSUPPORTED_CALL", path)
