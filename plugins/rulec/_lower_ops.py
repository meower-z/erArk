"""类型引导的二元算术与比较指令发射器，并汇总导出降级辅助原语。"""

import ast

from plugins.rulec._lower_coerce import (
    blocker_err,
    coerce,
    coerce_store,
    emit_const,
    emit_floor,
    emit_inplace_coerce,
    emit_int_trunc,
    needs_coerce,
    row_to_cid,
    unify_origin,
    unify_vtype,
)
from plugins.rulec._lower_state import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
)
from plugins.rulec.ir import CmpOp, Instr, Opcode, RowOrigin, ValType

__all__ = [
    "CMP_MAP",
    "ConstPoolBuilder",
    "FLIP_CMP",
    "FLT_CMP_OPS",
    "INT_CMP_OPS",
    "RegAlloc",
    "RegState",
    "RowOrigin",
    "coerce",
    "coerce_store",
    "emit_binop",
    "emit_cmp",
    "emit_const",
    "emit_floor",
    "emit_inplace_coerce",
    "emit_int_trunc",
    "needs_coerce",
    "row_to_cid",
    "unify_origin",
    "unify_vtype",
]

CMP_MAP: dict[type[ast.cmpop], CmpOp] = {
    ast.Eq: CmpOp.EQ,
    ast.NotEq: CmpOp.NE,
    ast.Lt: CmpOp.LT,
    ast.LtE: CmpOp.LE,
    ast.Gt: CmpOp.GT,
    ast.GtE: CmpOp.GE,
}

FLIP_CMP: dict[CmpOp, CmpOp] = {
    CmpOp.EQ: CmpOp.EQ,
    CmpOp.NE: CmpOp.NE,
    CmpOp.LT: CmpOp.GT,
    CmpOp.LE: CmpOp.GE,
    CmpOp.GT: CmpOp.LT,
    CmpOp.GE: CmpOp.LE,
}

INT_CMP_OPS: dict[CmpOp, Opcode] = {
    CmpOp.EQ: Opcode.IEQ,
    CmpOp.NE: Opcode.INE,
    CmpOp.LT: Opcode.ILT,
    CmpOp.LE: Opcode.ILE,
    CmpOp.GT: Opcode.IGT,
    CmpOp.GE: Opcode.IGE,
}

FLT_CMP_OPS: dict[CmpOp, Opcode] = {
    CmpOp.EQ: Opcode.FEQ,
    CmpOp.LT: Opcode.FLT,
    CmpOp.LE: Opcode.FLE,
    CmpOp.GT: Opcode.FGT,
    CmpOp.GE: Opcode.FGE,
}


def emit_binop(
    code: list[Instr],
    alloc: RegAlloc,
    op: ast.operator,
    lhs: RegState,
    rhs: RegState,
    fn_name: str,
    lineno: int,
) -> RegState:
    """按操作数静态类型生成整数、定点数或双精度浮点二元运算指令。"""
    lhs = row_to_cid(code, alloc, lhs)
    rhs = row_to_cid(code, alloc, rhs)
    if lhs.vtype is ValType.F64 or rhs.vtype is ValType.F64:
        lf = coerce(code, alloc, lhs, ValType.F64, fn_name, lineno)
        rf = coerce(code, alloc, rhs, ValType.F64, fn_name, lineno)
        fmap: dict[type[ast.operator], Opcode] = {
            ast.Add: Opcode.FADD,
            ast.Sub: Opcode.FSUB,
            ast.Mult: Opcode.FMUL,
            ast.Div: Opcode.FDIV,
        }
        fop = fmap.get(type(op))
        if fop is None:
            raise blocker_err(
                fn_name, "UNSUPPORTED_FLOAT_OP", type(op).__name__, lineno
            )
        dst = alloc.alloc_temp(ValType.F64)
        code.append(Instr(fop, dst.reg, lf.reg, rf.reg))
        alloc.free_temp(lf.reg)
        alloc.free_temp(rf.reg)
        return dst
    if lhs.vtype is ValType.NUM or rhs.vtype is ValType.NUM:
        ln = coerce(code, alloc, lhs, ValType.NUM, fn_name, lineno)
        rn = coerce(code, alloc, rhs, ValType.NUM, fn_name, lineno)
        if isinstance(op, ast.FloorDiv):
            dst = alloc.alloc_temp(ValType.INT)
            code.append(Instr(Opcode.IFLOORDIV, dst.reg, ln.reg, rn.reg))
        elif isinstance(op, ast.Mod):
            dst = alloc.alloc_temp(ValType.NUM)
            code.append(Instr(Opcode.IMOD, dst.reg, ln.reg, rn.reg))
        else:
            fxmap: dict[type[ast.operator], Opcode] = {
                ast.Add: Opcode.FX_ADD,
                ast.Sub: Opcode.FX_SUB,
                ast.Mult: Opcode.FX_MUL,
                ast.Div: Opcode.FX_DIV,
            }
            dst = alloc.alloc_temp(ValType.NUM)
            code.append(Instr(fxmap[type(op)], dst.reg, ln.reg, rn.reg))
        alloc.free_temp(ln.reg)
        alloc.free_temp(rn.reg)
        return dst
    if isinstance(op, ast.Div):
        lf = coerce(code, alloc, lhs, ValType.F64, fn_name, lineno)
        rf = coerce(code, alloc, rhs, ValType.F64, fn_name, lineno)
        dst = alloc.alloc_temp(ValType.F64)
        code.append(Instr(Opcode.FDIV, dst.reg, lf.reg, rf.reg))
        alloc.free_temp(lf.reg)
        alloc.free_temp(rf.reg)
        return dst
    imap: dict[type[ast.operator], Opcode] = {
        ast.Add: Opcode.IADD,
        ast.Sub: Opcode.ISUB,
        ast.Mult: Opcode.IMUL,
        ast.FloorDiv: Opcode.IFLOORDIV,
        ast.Mod: Opcode.IMOD,
    }
    dst = alloc.alloc_temp(ValType.INT)
    code.append(Instr(imap[type(op)], dst.reg, lhs.reg, rhs.reg))
    alloc.free_temp(lhs.reg)
    alloc.free_temp(rhs.reg)
    return dst


def emit_cmp(
    code: list[Instr],
    alloc: RegAlloc,
    op: ast.cmpop,
    lhs: RegState,
    rhs: RegState,
    fn_name: str,
    lineno: int,
) -> RegState:
    """按操作数静态类型生成比较指令，输出 BOOL 寄存器。"""
    cmp_code = CMP_MAP.get(type(op))
    if cmp_code is None:
        raise blocker_err(fn_name, "UNSUPPORTED_CMP", type(op).__name__, lineno)
    lhs = row_to_cid(code, alloc, lhs)
    rhs = row_to_cid(code, alloc, rhs)
    dst = alloc.alloc_temp(ValType.BOOL)
    if lhs.vtype is ValType.F64 or rhs.vtype is ValType.F64:
        lf = coerce(code, alloc, lhs, ValType.F64, fn_name, lineno)
        rf = coerce(code, alloc, rhs, ValType.F64, fn_name, lineno)
        if cmp_code is CmpOp.NE:
            code.append(Instr(Opcode.FEQ, dst.reg, lf.reg, rf.reg))
            code.append(Instr(Opcode.INOT, dst.reg, dst.reg))
        else:
            code.append(Instr(FLT_CMP_OPS[cmp_code], dst.reg, lf.reg, rf.reg))
        alloc.free_temp(lf.reg)
        alloc.free_temp(rf.reg)
        return dst
    if lhs.vtype is ValType.NUM and rhs.vtype is ValType.NUM:
        code.append(
            Instr(Opcode.FX_CMP_FX, dst.reg, lhs.reg, rhs.reg, int(cmp_code))
        )
    elif lhs.vtype is ValType.NUM:
        code.append(
            Instr(Opcode.FX_CMP_INT, dst.reg, lhs.reg, rhs.reg, int(cmp_code))
        )
    elif rhs.vtype is ValType.NUM:
        flipped = FLIP_CMP[cmp_code]
        code.append(
            Instr(Opcode.FX_CMP_INT, dst.reg, rhs.reg, lhs.reg, int(flipped))
        )
    else:
        code.append(Instr(INT_CMP_OPS[cmp_code], dst.reg, lhs.reg, rhs.reg))
    alloc.free_temp(lhs.reg)
    alloc.free_temp(rhs.reg)
    return dst
