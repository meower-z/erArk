"""控制类表达式降级：一元运算、短路布尔、成员测试、链式比较与三元表达式。"""

import ast
from typing import Protocol

from plugins.rulec._frontend_validate import CompileBlockerError
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    emit_cmp,
    emit_const,
    emit_inplace_coerce,
    needs_coerce,
    row_to_cid,
    unify_origin,
    unify_vtype,
)
from plugins.rulec.ir import CmpOp, Instr, NUM_SCALE, Opcode, RowOrigin, ValType


class ExprCtx(Protocol):
    """表达式降级助手依赖的 _Lowerer 最小上下文协议。"""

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
    """降级一元正号、取负与逻辑非表达式。"""
    val = ctx.eval_expr(node.operand)
    if isinstance(node.op, ast.UAdd):
        return val
    if isinstance(node.op, ast.USub):
        val = row_to_cid(ctx.code, ctx.alloc, val)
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
    """降级短路 and/or 表达式，并统一各分支结果寄存器到公共值类型。"""
    is_and = isinstance(node.op, ast.And)
    dst = ctx.alloc.alloc_temp(ValType.INT)
    jumps: list[tuple[int, ValType]] = []
    vtypes: list[ValType] = []
    origins: list[RowOrigin] = []
    for idx, sub in enumerate(node.values):
        val = ctx.eval_expr(sub)
        vtypes.append(val.vtype)
        origins.append(val.origin)
        ctx.code.append(Instr(Opcode.MOV, dst.reg, val.reg))
        ctx.alloc.free_temp(val.reg)
        if idx < len(node.values) - 1:
            creg, owned = ctx.truthy_reg(RegState(dst.reg, val.vtype))
            jmp_op = Opcode.JZ if is_and else Opcode.JNZ
            ctx.code.append(Instr(jmp_op, a=creg, imm=0))
            jumps.append((len(ctx.code) - 1, val.vtype))
            if owned:
                ctx.alloc.free_temp(creg)
    unified = vtypes[0]
    for vt in vtypes[1:]:
        nxt = unify_vtype(unified, vt)
        if nxt is None:
            raise ctx.fail(
                node,
                "INCOMPATIBLE_BOOLOP_TYPES",
                f"{unified.name} vs {vt.name}",
            )
        unified = nxt
    origin = origins[0]
    for orig in origins[1:]:
        origin = unify_origin(origin, orig, unified)
    if needs_coerce(vtypes[-1], unified):
        emit_inplace_coerce(
            ctx.code, dst.reg, vtypes[-1], unified, ctx.func_name, node.lineno
        )
    by_src: dict[ValType, list[int]] = {}
    direct_end: list[int] = []
    for ji, src_vt in jumps:
        if needs_coerce(src_vt, unified):
            by_src.setdefault(src_vt, []).append(ji)
        else:
            direct_end.append(ji)
    if by_src:
        ctx.code.append(Instr(Opcode.JMP, imm=0))
        direct_end.append(len(ctx.code) - 1)
        items = list(by_src.items())
        for pos, (src_vt, jlist) in enumerate(items):
            stub_pc = len(ctx.code)
            for ji in jlist:
                ctx.patch(ji, stub_pc)
            emit_inplace_coerce(
                ctx.code, dst.reg, src_vt, unified, ctx.func_name, node.lineno
            )
            if pos < len(items) - 1:
                ctx.code.append(Instr(Opcode.JMP, imm=0))
                direct_end.append(len(ctx.code) - 1)
    end_pc = len(ctx.code)
    for ji in direct_end:
        ctx.patch(ji, end_pc)
    return RegState(dst.reg, unified, origin)


def _lower_range_in(
    ctx: ExprCtx,
    lhs: RegState,
    comp: ast.Call,
    negated: bool,
    node: ast.Compare,
) -> RegState:
    """降级 x in range(...) 成员测试，区分 INT 与定点数 NUM 语义。"""
    lo = (
        emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
        if len(comp.args) == 1
        else ctx.eval_expr(comp.args[0])
    )
    hi = ctx.eval_expr(comp.args[-1])
    if lo.vtype not in (ValType.INT, ValType.BOOL) or hi.vtype not in (
        ValType.INT,
        ValType.BOOL,
    ):
        raise ctx.fail(
            node, "UNSUPPORTED_RANGE_BOUND", "range bounds must be int"
        )
    if lhs.vtype in (ValType.INT, ValType.BOOL, ValType.ROW):
        if lhs.vtype is ValType.ROW:
            chk = ctx.alloc.alloc_temp(ValType.INT)
            ctx.code.append(Instr(Opcode.LD_CID_OF_ROW, chk.reg, lhs.reg))
        else:
            chk = lhs
        ge = ctx.alloc.alloc_temp(ValType.BOOL)
        lt = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IGE, ge.reg, chk.reg, lo.reg))
        ctx.code.append(Instr(Opcode.ILT, lt.reg, chk.reg, hi.reg))
        dst = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IMUL, dst.reg, ge.reg, lt.reg))
        if chk.reg != lhs.reg:
            ctx.alloc.free_temp(chk.reg)
        for reg in (lo.reg, hi.reg, ge.reg, lt.reg):
            ctx.alloc.free_temp(reg)
    elif lhs.vtype is ValType.NUM:
        ge = ctx.alloc.alloc_temp(ValType.BOOL)
        lt = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(
            Instr(Opcode.FX_CMP_INT, ge.reg, lhs.reg, lo.reg, int(CmpOp.GE))
        )
        ctx.code.append(
            Instr(Opcode.FX_CMP_INT, lt.reg, lhs.reg, hi.reg, int(CmpOp.LT))
        )
        scale = emit_const(ctx.code, ctx.pool, ctx.alloc, NUM_SCALE)
        rem = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.IMOD, rem.reg, lhs.reg, scale.reg))
        is_int = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.INOT, is_int.reg, rem.reg))
        in_rng = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IMUL, in_rng.reg, ge.reg, lt.reg))
        dst = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(Opcode.IMUL, dst.reg, in_rng.reg, is_int.reg))
        for reg in (
            lo.reg,
            hi.reg,
            ge.reg,
            lt.reg,
            scale.reg,
            rem.reg,
            is_int.reg,
            in_rng.reg,
        ):
            ctx.alloc.free_temp(reg)
    else:
        for reg in (lo.reg, hi.reg):
            ctx.alloc.free_temp(reg)
        raise ctx.fail(
            node,
            "UNSUPPORTED_IN_TYPE",
            f"in range unsupported for {lhs.vtype.name}",
        )
    if negated:
        ctx.code.append(Instr(Opcode.INOT, dst.reg, dst.reg))
    return dst


def _lower_tuple_in(
    ctx: ExprCtx,
    lhs: RegState,
    comp: ast.Tuple,
    negated: bool,
    node: ast.Compare,
) -> RegState:
    """降级 x in (常量元组) 成员测试，严格匹配左值类型并缩放 NUM 常量。"""
    if lhs.vtype is ValType.F64:
        raise ctx.fail(
            node,
            "UNSUPPORTED_IN_TYPE",
            f"in set unsupported for {lhs.vtype.name}",
        )
    chk_reg = lhs.reg
    own_chk = False
    if lhs.vtype is ValType.ROW:
        chk_tmp = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.LD_CID_OF_ROW, chk_tmp.reg, lhs.reg))
        chk_reg = chk_tmp.reg
        own_chk = True
    items: list[int] = []
    for elt in comp.elts:
        if not isinstance(elt, ast.Constant):
            raise ctx.fail(node, "NON_CONST_SET", "const tuple only")
        val = elt.value
        if lhs.vtype is ValType.ENUM:
            if type(val) is not str:
                raise ctx.fail(
                    node, "INCOMPATIBLE_IN_SET", "enum set requires str"
                )
            items.append(ctx.pool.resolve_enum(val))
        elif lhs.vtype is ValType.NUM:
            if isinstance(val, (int, bool)):
                items.append(int(val) * NUM_SCALE)
            else:
                raise ctx.fail(
                    node, "INCOMPATIBLE_IN_SET", "num set requires int"
                )
        elif isinstance(val, (int, bool)):
            items.append(int(val))
        else:
            raise ctx.fail(node, "INCOMPATIBLE_IN_SET", type(val).__name__)
    dst = ctx.alloc.alloc_temp(ValType.BOOL)
    ctx.code.append(
        Instr(
            Opcode.IN_CONST_SET,
            dst.reg,
            chk_reg,
            imm=ctx.pool.add_int_set(items),
        )
    )
    if own_chk:
        ctx.alloc.free_temp(chk_reg)
    if negated:
        ctx.code.append(Instr(Opcode.INOT, dst.reg, dst.reg))
    return dst


def _lower_membership(
    ctx: ExprCtx,
    lhs: RegState,
    comp: ast.expr,
    negated: bool,
    node: ast.Compare,
) -> RegState:
    """分派 range 与常量元组两类成员测试降级。"""
    if (
        isinstance(comp, ast.Call)
        and isinstance(comp.func, ast.Name)
        and comp.func.id == "range"
        and len(comp.args) in (1, 2)
    ):
        return _lower_range_in(ctx, lhs, comp, negated, node)
    if isinstance(comp, ast.Tuple):
        return _lower_tuple_in(ctx, lhs, comp, negated, node)
    raise ctx.fail(node, "UNSUPPORTED_IN", "in requires const tuple or range")


def lower_compare(ctx: ExprCtx, node: ast.Compare) -> RegState:
    """降级单步比较与短路单次求值的链式比较表达式。"""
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
    """降级短路三元条件表达式，并把真假分支结果统一转换到公共类型。"""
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
    jmp_true = len(ctx.code) - 1
    ctx.patch(jz_idx, len(ctx.code))
    fval = ctx.eval_expr(node.orelse)
    unified = unify_vtype(tval.vtype, fval.vtype)
    if unified is None:
        ctx.alloc.free_temp(fval.reg)
        raise ctx.fail(
            node,
            "INCOMPATIBLE_IFEXP_TYPES",
            f"{tval.vtype.name} vs {fval.vtype.name}",
        )
    origin = unify_origin(tval.origin, fval.origin, unified)
    ctx.code.append(Instr(Opcode.MOV, dst.reg, fval.reg))
    ctx.alloc.free_temp(fval.reg)
    if needs_coerce(fval.vtype, unified):
        emit_inplace_coerce(
            ctx.code, dst.reg, fval.vtype, unified, ctx.func_name, node.lineno
        )
    if needs_coerce(tval.vtype, unified):
        ctx.code.append(Instr(Opcode.JMP, imm=0))
        jmp_false_end = len(ctx.code) - 1
        ctx.patch(jmp_true, len(ctx.code))
        emit_inplace_coerce(
            ctx.code, dst.reg, tval.vtype, unified, ctx.func_name, node.lineno
        )
        ctx.patch(jmp_false_end, len(ctx.code))
    else:
        ctx.patch(jmp_true, len(ctx.code))
    return RegState(dst.reg, unified, origin)
