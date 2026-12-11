"""AccessorPattern, struct-subscript, builtin, and RNG call lowering."""

import ast
from typing import Protocol

from plugins.rulec._frontend_validate import (
    CompileBlockerError,
    dotted_path,
)
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    RowOrigin,
    coerce,
    emit_const,
)
from plugins.rulec.env import AccessorKind, AccessorPattern, CompileEnv
from plugins.rulec.ir import Instr, Opcode, ValType

_CLOCK_OPS: dict[str, tuple[Opcode, str]] = {
    "clock": (Opcode.LD_CLOCK, "clock_min"),
    "hour": (Opcode.LD_HOUR, "clock_hour"),
    "minute": (Opcode.LD_MIN, "clock_min"),
    "dow": (Opcode.LD_DOW, "clock_day"),
}


class LowerCtx(Protocol):
    """Protocol implemented by _Lowerer for call and subscript helpers."""

    env: CompileEnv
    pool: ConstPoolBuilder
    code: list[Instr]
    alloc: RegAlloc
    global_cols: set[int]
    room_cols: set[int]
    clock_min: bool
    clock_hour: bool
    clock_day: bool
    reads_room: bool
    uses_rng: bool
    callees: list[int]
    py_escapes: list[int]

    def fail(
        self, node: ast.AST, code: str, msg: str
    ) -> CompileBlockerError: ...

    def record_char_read(self, origin: RowOrigin, slot_id: int) -> None: ...

    def to_row(self, arg: ast.expr) -> RegState: ...

    def eval_expr(self, node: ast.expr) -> RegState: ...

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]: ...

    def call_rule(
        self, rule_name: str, args: list[ast.expr], node: ast.Call
    ) -> RegState: ...


def emit_callpy(
    ctx: LowerCtx, py_fn_id: int, args: list[ast.expr], ret_type: ValType
) -> RegState:
    """Emit a read-only CALLPY instruction with contiguous argument block."""
    ctx.py_escapes.append(py_fn_id)
    vals = [ctx.eval_expr(a) for a in args]
    base = ctx.alloc.alloc_block(len(vals))
    for i, v in enumerate(vals):
        ctx.code.append(Instr(Opcode.MOV, base + i, v.reg))
        ctx.alloc.free_temp(v.reg)
    dst = ctx.alloc.alloc_temp(ret_type)
    ctx.code.append(Instr(Opcode.CALLPY, dst.reg, base, len(vals), py_fn_id))
    ctx.alloc.free_block(base, len(vals))
    return dst


def lower_subscript(ctx: LowerCtx, node: ast.Subscript) -> RegState:
    """Fold registered struct-view subscripts directly to LD_CHAR/LD_GLOBAL."""
    if not (
        isinstance(node.slice, ast.Constant) and type(node.slice.value) is str
    ):
        raise ctx.fail(node, "DYNAMIC_SUBSCRIPT", "constant string key needed")
    field_name = node.slice.value
    if isinstance(node.value, ast.Call):
        path = dotted_path(node.value.func)
        pat = ctx.env.accessors.get(path) if path is not None else None
        if pat is not None and pat.kind is AccessorKind.CHAR_STRUCT:
            if pat.row_arg_index is None or pat.row_arg_index >= len(
                node.value.args
            ):
                raise ctx.fail(node, "BAD_ACCESSOR_ARGS", path or "")
            row = ctx.to_row(node.value.args[pat.row_arg_index])
            meta = ctx.env.schema.char_slot(pat.table, field_name)
            ctx.record_char_read(row.origin, meta.slot_id)
            dst = ctx.alloc.alloc_temp(meta.val_type())
            ctx.code.append(
                Instr(Opcode.LD_CHAR, dst.reg, row.reg, imm=meta.slot_id)
            )
            ctx.alloc.free_temp(row.reg)
            return dst
        if pat is not None and pat.kind is AccessorKind.GLOBAL_STRUCT:
            meta = ctx.env.schema.global_slot(pat.table, field_name)
            ctx.global_cols.add(meta.slot_id)
            dst = ctx.alloc.alloc_temp(meta.val_type())
            ctx.code.append(Instr(Opcode.LD_GLOBAL, dst.reg, imm=meta.slot_id))
            return dst
    raise ctx.fail(node, "UNSUPPORTED_SUBSCRIPT", "unregistered subscript")


def _field_arg(
    ctx: LowerCtx, pat: AccessorPattern, node: ast.Call
) -> str | None:
    if pat.field_arg_index is None:
        return pat.field
    farg = node.args[pat.field_arg_index]
    if not (isinstance(farg, ast.Constant) and type(farg.value) is str):
        raise ctx.fail(node, "DYNAMIC_FIELD", pat.expr_path)
    return farg.value


def lower_accessor(
    ctx: LowerCtx, pat: AccessorPattern, node: ast.Call
) -> RegState:
    """Lower a registered AccessorPattern call to VM bytecode."""
    kind = pat.kind
    if kind is AccessorKind.CHAR_COL:
        assert pat.row_arg_index is not None
        row = ctx.to_row(node.args[pat.row_arg_index])
        meta = ctx.env.schema.char_slot(pat.table, _field_arg(ctx, pat, node))
        ctx.record_char_read(row.origin, meta.slot_id)
        dst = ctx.alloc.alloc_temp(meta.val_type())
        ctx.code.append(
            Instr(Opcode.LD_CHAR, dst.reg, row.reg, imm=meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        return dst
    if kind is AccessorKind.GLOBAL_COL:
        meta = ctx.env.schema.global_slot(pat.table, _field_arg(ctx, pat, node))
        ctx.global_cols.add(meta.slot_id)
        dst = ctx.alloc.alloc_temp(meta.val_type())
        ctx.code.append(Instr(Opcode.LD_GLOBAL, dst.reg, imm=meta.slot_id))
        return dst
    if kind is AccessorKind.CHAR_FAMILY:
        if pat.read_only and pat.py_fn_id is not None:
            return emit_callpy(ctx, pat.py_fn_id, node.args, pat.return_type)
        raise ctx.fail(node, "UNSUPPORTED_FAMILY", pat.table)
    if kind is AccessorKind.CLOCK:
        op, flag = _CLOCK_OPS[pat.clock_op]
        setattr(ctx, flag, True)
        dst = ctx.alloc.alloc_temp(ValType.INT)
        if op is Opcode.LD_CLOCK:
            ctx.code.append(Instr(Opcode.LD_CLOCK, dst.reg))
        elif node.args:
            m = ctx.eval_expr(node.args[0])
            ctx.code.append(Instr(op, dst.reg, m.reg))
            ctx.alloc.free_temp(m.reg)
        else:
            clk = ctx.alloc.alloc_temp(ValType.INT)
            ctx.code.append(Instr(Opcode.LD_CLOCK, clk.reg))
            ctx.code.append(Instr(op, dst.reg, clk.reg))
            ctx.alloc.free_temp(clk.reg)
        return dst
    if kind is AccessorKind.CONST_TABLE:
        assert pat.const_table_id is not None
        vals = ctx.env.const_tables[pat.const_table_id]
        pool_idx = ctx.pool.add_const_table(pat.const_table_id, vals)
        idx_r = ctx.eval_expr(node.args[0])
        dst = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(
            Instr(Opcode.LD_CONST_TBL, dst.reg, idx_r.reg, imm=pool_idx)
        )
        ctx.alloc.free_temp(idx_r.reg)
        return dst
    if kind is AccessorKind.REF_ROW:
        if pat.is_player_ref:
            cid = emit_const(
                ctx.code, ctx.pool, ctx.alloc, ctx.env.pinned_player_cid
            )
            dst = ctx.alloc.alloc_temp(ValType.ROW, RowOrigin.PLAYER)
            ctx.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, cid.reg))
            ctx.alloc.free_temp(cid.reg)
            return dst
        assert pat.row_arg_index is not None
        row = ctx.to_row(node.args[pat.row_arg_index])
        meta = ctx.env.schema.char_slot(pat.table, pat.field)
        ctx.record_char_read(row.origin, meta.slot_id)
        cid = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(
            Instr(Opcode.LD_CHAR, cid.reg, row.reg, imm=meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        dst = ctx.alloc.alloc_temp(ValType.ROW, RowOrigin.REF)
        ctx.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, cid.reg))
        ctx.alloc.free_temp(cid.reg)
        return dst
    if kind is AccessorKind.ROOM_QUERY:
        ctx.reads_room = True
        ctx.room_cols.update(pat.room_cols)
        if pat.py_fn_id is not None:
            return emit_callpy(ctx, pat.py_fn_id, node.args, pat.return_type)
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 1)
    if kind is AccessorKind.RULE_TABLE:
        fidx = 0 if pat.field_arg_index is None else pat.field_arg_index
        ridx = 1 if pat.row_arg_index is None else pat.row_arg_index
        knode = node.args[fidx]
        if not (isinstance(knode, ast.Constant) and type(knode.value) is str):
            raise ctx.fail(node, "DYNAMIC_RULE_KEY", pat.expr_path)
        rname = knode.value
        if rname in ctx.env.rule_names:
            ctx.callees.append(ctx.env.rule_names[rname])
        if rname in ctx.env.premise_ids:
            row = ctx.to_row(node.args[ridx])
            dst = ctx.alloc.alloc_temp(ValType.F64)
            ctx.code.append(
                Instr(
                    Opcode.MEMO_PROBE,
                    dst.reg,
                    row.reg,
                    imm=ctx.env.premise_ids[rname],
                )
            )
            ctx.alloc.free_temp(row.reg)
            return dst
        return ctx.call_rule(rname, [node.args[ridx]], node)
    if kind is AccessorKind.PY_ESCAPE:
        if not pat.read_only or pat.py_fn_id is None:
            raise ctx.fail(node, "UNSAFE_PY_ESCAPE", pat.expr_path)
        return emit_callpy(ctx, pat.py_fn_id, node.args, pat.return_type)
    if kind is AccessorKind.SINK:
        assert pat.sink_id is not None
        vals = [ctx.eval_expr(a) for a in node.args]
        base = ctx.alloc.alloc_block(len(vals))
        for i, v in enumerate(vals):
            ctx.code.append(Instr(Opcode.MOV, base + i, v.reg))
            ctx.alloc.free_temp(v.reg)
        ctx.code.append(Instr(Opcode.EMIT, 0, base, len(vals), pat.sink_id))
        ctx.alloc.free_block(base, len(vals))
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
    if kind is AccessorKind.CHAR_WRITE:
        assert pat.row_arg_index is not None and pat.value_arg_index is not None
        row = ctx.to_row(node.args[pat.row_arg_index])
        val = ctx.eval_expr(node.args[pat.value_arg_index])
        meta = ctx.env.schema.char_slot(pat.table, pat.field)
        ctx.code.append(
            Instr(Opcode.ST_CHAR, 0, row.reg, val.reg, meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        ctx.alloc.free_temp(val.reg)
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
    if kind is AccessorKind.GLOBAL_WRITE:
        val = ctx.eval_expr(node.args[0])
        meta = ctx.env.schema.global_slot(pat.table, pat.field)
        ctx.code.append(Instr(Opcode.ST_GLOBAL, 0, val.reg, 0, meta.slot_id))
        ctx.alloc.free_temp(val.reg)
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
    if kind is AccessorKind.CHAR_DELETE:
        assert pat.row_arg_index is not None
        row = ctx.to_row(node.args[pat.row_arg_index])
        meta = ctx.env.schema.char_slot(pat.table, pat.field)
        ctx.code.append(Instr(Opcode.DEL_CHAR, 0, row.reg, 0, meta.slot_id))
        ctx.alloc.free_temp(row.reg)
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
    raise ctx.fail(node, "UNSUPPORTED_ACCESSOR", pat.expr_path)


def lower_builtin_or_rng(ctx: LowerCtx, path: str, node: ast.Call) -> RegState:
    """Lower supported scalar builtins and MT19937 RNG calls."""
    if path in ("min", "max") and len(node.args) == 2:
        a = ctx.eval_expr(node.args[0])
        b = ctx.eval_expr(node.args[1])
        if a.vtype is ValType.F64 or b.vtype is ValType.F64:
            a = coerce(ctx.code, ctx.alloc, a, ValType.F64)
            b = coerce(ctx.code, ctx.alloc, b, ValType.F64)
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
                a = coerce(ctx.code, ctx.alloc, a, ValType.NUM)
                b = coerce(ctx.code, ctx.alloc, b, ValType.NUM)
                dst = ctx.alloc.alloc_temp(ValType.NUM)
            else:
                dst = ctx.alloc.alloc_temp(ValType.INT)
            op = Opcode.IMIN if path == "min" else Opcode.IMAX
            ctx.code.append(Instr(op, dst.reg, a.reg, b.reg))
        ctx.alloc.free_temp(a.reg)
        ctx.alloc.free_temp(b.reg)
        return dst
    if path == "abs" and len(node.args) == 1:
        a = ctx.eval_expr(node.args[0])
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
    if path in ("int", "math.floor", "num.whole") and len(node.args) == 1:
        return coerce(
            ctx.code, ctx.alloc, ctx.eval_expr(node.args[0]), ValType.INT
        )
    if path == "float" and len(node.args) == 1:
        return coerce(
            ctx.code, ctx.alloc, ctx.eval_expr(node.args[0]), ValType.F64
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
