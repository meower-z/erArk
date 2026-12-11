"""控制流语句降级与分支/循环回边类型及行来源汇合校验。"""

import ast
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from plugins.rulec._frontend_validate import CompileBlockerError
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    emit_const,
    emit_inplace_coerce,
    needs_coerce,
    unify_origin,
    unify_vtype,
)
from plugins.rulec._lower_views import ViewAlias, merge_view_aliases
from plugins.rulec.ir import Instr, Opcode, ValType


@dataclass(slots=True)
class LoopFrame:
    """单个活跃 range 循环的跳转补丁列表与头端期望局部变量状态。"""

    header_locals: dict[str, RegState]
    header_views: dict[str, ViewAlias] = field(default_factory=dict)
    breaks: list[int] = field(default_factory=list)
    conts: list[int] = field(default_factory=list)
    break_states: list[dict[str, RegState]] = field(default_factory=list)
    cont_states: list[dict[str, RegState]] = field(default_factory=list)
    break_views: list[dict[str, ViewAlias]] = field(default_factory=list)
    cont_views: list[dict[str, ViewAlias]] = field(default_factory=list)


class CfgCtx(Protocol):
    """控制流降级助手依赖的 _Lowerer 最小上下文协议。"""

    func_name: str
    code: list[Instr]
    pool: ConstPoolBuilder
    alloc: RegAlloc
    loops: list[LoopFrame]
    view_aliases: dict[str, ViewAlias]

    def fail(
        self, node: ast.AST, code: str, msg: str
    ) -> CompileBlockerError: ...

    def patch(self, idx: int, target_pc: int) -> None: ...

    def eval_expr(self, node: ast.expr) -> RegState: ...

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]: ...

    def lower_stmt(self, stmt: ast.stmt) -> None: ...

    def snapshot_side_state(self) -> object: ...

    def restore_side_state(self, snap: object) -> None: ...


def stmts_always_return(stmts: Sequence[ast.stmt]) -> bool:
    """判断语句序列是否沿所有控制流路径必然返回。"""
    for s in stmts:
        if isinstance(s, ast.Return):
            return True
        if isinstance(s, ast.If):
            if (
                s.orelse
                and stmts_always_return(s.body)
                and stmts_always_return(s.orelse)
            ):
                return True
    return False


def stmts_always_exit(stmts: Sequence[ast.stmt]) -> bool:
    """判断语句序列是否必然通过 return、break 或 continue 退出顺序执行。"""
    for s in stmts:
        if isinstance(s, (ast.Return, ast.Break, ast.Continue)):
            return True
        if isinstance(s, ast.If):
            if (
                s.orelse
                and stmts_always_exit(s.body)
                and stmts_always_exit(s.orelse)
            ):
                return True
    return False


def has_branch_to_end(code: Sequence[Instr]) -> bool:
    """检查字节码中是否存在以 len(code) 为目标地址的跳转指令。"""
    end = len(code)
    for idx, ins in enumerate(code):
        if ins.op in (Opcode.JMP, Opcode.JZ, Opcode.JNZ):
            if idx + 1 + ins.imm == end:
                return True
    return False


def _merge_branch_locals(
    ctx: CfgCtx,
    stmt: ast.AST,
    left: dict[str, RegState],
    right: dict[str, RegState],
) -> tuple[
    dict[str, RegState],
    list[tuple[int, ValType, ValType]],
    list[tuple[int, ValType, ValType]],
]:
    """合并两分支局部状态，返回统一表与左右两侧待补发的就地转换列表。"""
    merged: dict[str, RegState] = {}
    left_fixes: list[tuple[int, ValType, ValType]] = []
    right_fixes: list[tuple[int, ValType, ValType]] = []
    for name in sorted(set(left) & set(right)):
        ls = left[name]
        rs = right[name]
        vt = unify_vtype(ls.vtype, rs.vtype)
        if vt is None:
            raise ctx.fail(
                stmt,
                "INCOMPATIBLE_BRANCH_TYPES",
                f"{name}: {ls.vtype.name} vs {rs.vtype.name}",
            )
        orig = unify_origin(ls.origin, rs.origin, vt)
        merged[name] = RegState(ls.reg, vt, orig)
        if needs_coerce(ls.vtype, vt):
            left_fixes.append((ls.reg, ls.vtype, vt))
        if needs_coerce(rs.vtype, vt):
            right_fixes.append((rs.reg, rs.vtype, vt))
    return merged, left_fixes, right_fixes


def _emit_fixes(
    ctx: CfgCtx,
    fixes: list[tuple[int, ValType, ValType]],
    lineno: int,
) -> None:
    """批量对寄存器发射就地类型拓宽转换指令。"""
    for reg, src_vt, dst_vt in fixes:
        emit_inplace_coerce(
            ctx.code, reg, src_vt, dst_vt, ctx.func_name, lineno
        )


def lower_if_stmt(ctx: CfgCtx, stmt: ast.If) -> None:
    """降级条件分支语句，在汇合点统一局部变量值类型与行来源。"""
    cond = ctx.eval_expr(stmt.test)
    creg, owned = ctx.truthy_reg(cond)
    ctx.code.append(Instr(Opcode.JZ, a=creg, imm=0))
    jz_idx = len(ctx.code) - 1
    if owned:
        ctx.alloc.free_temp(creg)
    ctx.alloc.free_temp(cond.reg)
    pre_locals = dict(ctx.alloc.locals)
    pre_views = dict(ctx.view_aliases)
    for s in stmt.body:
        ctx.lower_stmt(s)
    then_locals = dict(ctx.alloc.locals)
    then_views = dict(ctx.view_aliases)
    then_falls = not stmts_always_exit(stmt.body)
    if stmt.orelse:
        jmp_then: int | None = None
        if then_falls:
            ctx.code.append(Instr(Opcode.JMP, imm=0))
            jmp_then = len(ctx.code) - 1
        ctx.patch(jz_idx, len(ctx.code))
        ctx.alloc.locals = dict(pre_locals)
        ctx.view_aliases = dict(pre_views)
        for s in stmt.orelse:
            ctx.lower_stmt(s)
        else_locals = dict(ctx.alloc.locals)
        else_views = dict(ctx.view_aliases)
        else_falls = not stmts_always_exit(stmt.orelse)
        if then_falls and else_falls:
            merged, then_fixes, else_fixes = _merge_branch_locals(
                ctx, stmt, then_locals, else_locals
            )
            _emit_fixes(ctx, else_fixes, stmt.lineno)
            if then_fixes and jmp_then is not None:
                ctx.code.append(Instr(Opcode.JMP, imm=0))
                jmp_else_end = len(ctx.code) - 1
                ctx.patch(jmp_then, len(ctx.code))
                _emit_fixes(ctx, then_fixes, stmt.lineno)
                ctx.patch(jmp_else_end, len(ctx.code))
            elif jmp_then is not None:
                ctx.patch(jmp_then, len(ctx.code))
            ctx.alloc.locals = merged
            ctx.view_aliases = merge_view_aliases(then_views, else_views)
        elif then_falls:
            if jmp_then is not None:
                ctx.patch(jmp_then, len(ctx.code))
            ctx.alloc.locals = then_locals
            ctx.view_aliases = then_views
        elif else_falls:
            ctx.alloc.locals = else_locals
            ctx.view_aliases = else_views
        else:
            ctx.alloc.locals = dict(pre_locals)
            ctx.view_aliases = dict(pre_views)
    else:
        if then_falls:
            merged, then_fixes, pre_fixes = _merge_branch_locals(
                ctx, stmt, then_locals, pre_locals
            )
            _emit_fixes(ctx, then_fixes, stmt.lineno)
            if pre_fixes:
                ctx.code.append(Instr(Opcode.JMP, imm=0))
                jmp_then_end = len(ctx.code) - 1
                ctx.patch(jz_idx, len(ctx.code))
                _emit_fixes(ctx, pre_fixes, stmt.lineno)
                ctx.patch(jmp_then_end, len(ctx.code))
            else:
                ctx.patch(jz_idx, len(ctx.code))
            ctx.alloc.locals = merged
            ctx.view_aliases = merge_view_aliases(then_views, pre_views)
        else:
            ctx.patch(jz_idx, len(ctx.code))
            ctx.alloc.locals = dict(pre_locals)
            ctx.view_aliases = dict(pre_views)


def _extract_const_step(node: ast.expr) -> int | None:
    """提取 range 第三参数的编译期整数步长，未知符号返回 None。"""
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    ):
        return -node.operand.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.UAdd)
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    ):
        return node.operand.value
    return None


def coerce_to_loop_header(ctx: CfgCtx, frame: LoopFrame, lineno: int) -> None:
    """在循环回边或跳出前将当前局部寄存器转换到循环头期望类型。"""
    for name, hst in frame.header_locals.items():
        cur = ctx.alloc.locals.get(name)
        if cur is not None and needs_coerce(cur.vtype, hst.vtype):
            if unify_vtype(cur.vtype, hst.vtype) is hst.vtype:
                emit_inplace_coerce(
                    ctx.code,
                    cur.reg,
                    cur.vtype,
                    hst.vtype,
                    ctx.func_name,
                    lineno,
                )


def _compute_widened_header(
    ctx: CfgCtx,
    stmt: ast.For,
    header: dict[str, RegState],
    edge_states: list[dict[str, RegState]],
) -> tuple[dict[str, RegState], bool]:
    """汇总所有回边与跳出边状态，检查循环头局部变量是否需要拓宽。"""
    next_header = dict(header)
    changed = False
    for state in edge_states:
        for name, hst in list(next_header.items()):
            est = state.get(name)
            if est is None:
                del next_header[name]
                changed = True
                continue
            vt = unify_vtype(hst.vtype, est.vtype)
            if vt is None:
                raise ctx.fail(
                    stmt,
                    "INCOMPATIBLE_LOOP_TYPES",
                    f"{name}: {hst.vtype.name} vs {est.vtype.name}",
                )
            orig = unify_origin(hst.origin, est.origin, vt)
            if vt is not hst.vtype or orig is not hst.origin:
                next_header[name] = RegState(hst.reg, vt, orig)
                changed = True
    return next_header, changed


def lower_for_range_stmt(ctx: CfgCtx, stmt: ast.For) -> None:
    """降级 range 循环，支持正负常量步长并在回边与退出边保持类型稳健。"""
    assert isinstance(stmt.target, ast.Name)
    if not (
        isinstance(stmt.iter, ast.Call) and len(stmt.iter.args) in (1, 2, 3)
    ):
        raise ctx.fail(stmt, "UNSUPPORTED_RANGE", "range expects 1..3 args")
    args = stmt.iter.args
    start = (
        emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
        if len(args) == 1
        else ctx.eval_expr(args[0])
    )
    stop = ctx.eval_expr(args[0] if len(args) == 1 else args[1])
    if start.vtype not in (ValType.INT, ValType.BOOL) or stop.vtype not in (
        ValType.INT,
        ValType.BOOL,
    ):
        raise ctx.fail(stmt, "INVALID_RANGE_ARG", "range bounds must be int")
    step_val = 1
    if len(args) == 3:
        parsed_step = _extract_const_step(args[2])
        if parsed_step is None:
            raise ctx.fail(
                stmt,
                "NON_CONST_RANGE_STEP",
                "range step must be a non-zero integer constant",
            )
        if parsed_step == 0:
            raise ctx.fail(
                stmt, "ZERO_RANGE_STEP", "range step must not be zero"
            )
        step_val = parsed_step
    step = emit_const(ctx.code, ctx.pool, ctx.alloc, step_val)
    cmp_op = Opcode.ILT if step_val > 0 else Opcode.IGT
    ivar = ctx.alloc.set_local(stmt.target.id, ValType.INT)
    ctx.view_aliases.pop(stmt.target.id, None)
    ctx.code.append(Instr(Opcode.MOV, ivar.reg, start.reg))
    ctx.alloc.free_temp(start.reg)
    pre_entry = dict(ctx.alloc.locals)
    pre_views = dict(ctx.view_aliases)
    header = dict(pre_entry)
    header_views = dict(pre_views)
    pre_code_len = len(ctx.code)
    side_snap = ctx.snapshot_side_state()
    for _ in range(8):
        del ctx.code[pre_code_len:]
        ctx.restore_side_state(side_snap)
        for name, hst in header.items():
            pst = pre_entry[name]
            if needs_coerce(pst.vtype, hst.vtype):
                emit_inplace_coerce(
                    ctx.code,
                    hst.reg,
                    pst.vtype,
                    hst.vtype,
                    ctx.func_name,
                    stmt.lineno,
                )
        ctx.alloc.locals = dict(header)
        ctx.view_aliases = dict(header_views)
        cond_pc = len(ctx.code)
        cmp_r = ctx.alloc.alloc_temp(ValType.BOOL)
        ctx.code.append(Instr(cmp_op, cmp_r.reg, ivar.reg, stop.reg))
        ctx.code.append(Instr(Opcode.JZ, a=cmp_r.reg, imm=0))
        exit_idx = len(ctx.code) - 1
        ctx.alloc.free_temp(cmp_r.reg)
        frame = LoopFrame(
            header_locals=dict(header), header_views=dict(header_views)
        )
        ctx.loops.append(frame)
        for s in stmt.body:
            ctx.lower_stmt(s)
        ctx.loops.pop()
        edges = [*frame.cont_states, *frame.break_states]
        view_edges = [*frame.cont_views, *frame.break_views]
        body_falls = not stmts_always_exit(stmt.body)
        if body_falls:
            edges.append(dict(ctx.alloc.locals))
            view_edges.append(dict(ctx.view_aliases))
        new_header, widened = _compute_widened_header(ctx, stmt, header, edges)
        new_views = dict(header_views)
        for ve in view_edges:
            new_views = merge_view_aliases(new_views, ve)
        if widened or new_views != header_views:
            header = new_header
            header_views = new_views
            continue
        if body_falls:
            coerce_to_loop_header(ctx, frame, stmt.lineno)
        step_pc = len(ctx.code)
        for ci in frame.conts:
            ctx.patch(ci, step_pc)
        ctx.code.append(Instr(Opcode.IADD, ivar.reg, ivar.reg, step.reg))
        ctx.code.append(Instr(Opcode.JMP, imm=cond_pc - len(ctx.code) - 1))
        end_pc = len(ctx.code)
        ctx.patch(exit_idx, end_pc)
        for bi in frame.breaks:
            ctx.patch(bi, end_pc)
        ctx.alloc.locals = dict(header)
        ctx.view_aliases = dict(header_views)
        ctx.alloc.free_temp(stop.reg)
        ctx.alloc.free_temp(step.reg)
        return
    raise ctx.fail(stmt, "LOOP_TYPE_DIVERGE", "loop type inference diverged")
