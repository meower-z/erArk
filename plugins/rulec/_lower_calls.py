"""访问器模式与结构体下标降级，并导出内建/随机数降级入口。"""

import ast
from typing import Any, Protocol

from plugins.rulec._frontend_validate import (
    CompileBlockerError,
    dotted_path,
)
from plugins.rulec._lower_builtins import lower_builtin_or_rng
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    RowOrigin,
    coerce_store,
    emit_const,
    row_to_cid,
)
from plugins.rulec.env import (
    AccessorKind,
    AccessorPattern,
    ColumnMeta,
    CompileEnv,
)
from plugins.rulec.ir import Instr, Opcode, ValType

__all__ = [
    "LowerCtx",
    "emit_callpy",
    "emit_callpy_regs",
    "lower_accessor",
    "lower_builtin_or_rng",
    "lower_subscript",
]

_CLOCK_OPS: dict[str, tuple[Opcode, str]] = {
    "clock": (Opcode.LD_CLOCK, "clock_min"),
    "hour": (Opcode.LD_HOUR, "clock_hour"),
    "minute": (Opcode.LD_MIN, "clock_min"),
    "dow": (Opcode.LD_DOW, "clock_day"),
}


class LowerCtx(Protocol):
    """调用与下标降级助手依赖的 _Lowerer 最小上下文协议。"""

    func_name: str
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
    has_untracked_escape: bool
    scans_roster: bool
    callees: list[int]
    call_sites: list[tuple[int, int]]
    py_escapes: list[int]
    view_aliases: dict[str, Any]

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


def _col_val_type(ctx: LowerCtx, node: ast.AST, meta: ColumnMeta) -> ValType:
    """解析列槽位的虚拟机值类型，不可内联列转为编译阻断异常。"""
    try:
        return meta.val_type()
    except ValueError as exc:
        raise ctx.fail(node, "UNSUPPORTED_COLUMN", str(exc)) from exc


def emit_callpy_regs(
    ctx: LowerCtx, py_fn_id: int, vals: list[RegState], ret_type: ValType
) -> RegState:
    """用已求值寄存器列表发射只读宿主回调指令 CALLPY 并释放临时实参寄存器。"""
    ctx.py_escapes.append(py_fn_id)
    base = ctx.alloc.alloc_block(len(vals))
    for i, v in enumerate(vals):
        ctx.code.append(Instr(Opcode.MOV, base + i, v.reg))
        ctx.alloc.free_temp(v.reg)
    dst = ctx.alloc.alloc_temp(ret_type)
    ctx.code.append(Instr(Opcode.CALLPY, dst.reg, base, len(vals), py_fn_id))
    ctx.alloc.free_block(base, len(vals))
    return dst


def emit_callpy(
    ctx: LowerCtx, py_fn_id: int, args: list[ast.expr], ret_type: ValType
) -> RegState:
    """发射带连续参数寄存器块的只读宿主回调指令 CALLPY，支持常量字符串符号编号。"""
    vals: list[RegState] = []
    for a in args:
        if isinstance(a, ast.Constant) and type(a.value) is str:
            sym_idx = ctx.pool.add_symbol(a.value)
            vals.append(emit_const(ctx.code, ctx.pool, ctx.alloc, sym_idx))
        else:
            vals.append(row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(a)))
    return emit_callpy_regs(ctx, py_fn_id, vals, ret_type)


def lower_subscript(ctx: LowerCtx, node: ast.Subscript) -> RegState:
    """将已注册的结构体视图常量下标折叠为直接列加载指令。"""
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
            dst = ctx.alloc.alloc_temp(_col_val_type(ctx, node, meta))
            ctx.code.append(
                Instr(Opcode.LD_CHAR, dst.reg, row.reg, imm=meta.slot_id)
            )
            ctx.alloc.free_temp(row.reg)
            return dst
        if pat is not None and pat.kind is AccessorKind.GLOBAL_STRUCT:
            meta = ctx.env.schema.global_slot(pat.table, field_name)
            ctx.global_cols.add(meta.slot_id)
            dst = ctx.alloc.alloc_temp(_col_val_type(ctx, node, meta))
            ctx.code.append(Instr(Opcode.LD_GLOBAL, dst.reg, imm=meta.slot_id))
            return dst
    raise ctx.fail(node, "UNSUPPORTED_SUBSCRIPT", "unregistered subscript")


def _field_arg(
    ctx: LowerCtx, pat: AccessorPattern, node: ast.Call
) -> str | None:
    """提取访问器绑定的固定字段名或常量字符串参数字段名。"""
    if pat.field_arg_index is None:
        return pat.field
    farg = node.args[pat.field_arg_index]
    if not (isinstance(farg, ast.Constant) and type(farg.value) is str):
        raise ctx.fail(node, "DYNAMIC_FIELD", pat.expr_path)
    return farg.value


def _lower_ref_row(
    ctx: LowerCtx, pat: AccessorPattern, node: ast.Call
) -> RegState:
    """降级角色引用行查询，按来源追踪 REF/UNKNOWN 并处理行下标直存列。"""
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
    if row.origin is RowOrigin.SELF and pat.is_target_ref:
        out_origin = RowOrigin.REF
    else:
        ctx.scans_roster = True
        out_origin = RowOrigin.UNKNOWN
    if pat.is_target_ref and ctx.env.target_col_is_row_index:
        dst = ctx.alloc.alloc_temp(ValType.ROW, out_origin)
        ctx.code.append(
            Instr(Opcode.LD_CHAR, dst.reg, row.reg, imm=meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        return dst
    cid = ctx.alloc.alloc_temp(ValType.INT)
    ctx.code.append(Instr(Opcode.LD_CHAR, cid.reg, row.reg, imm=meta.slot_id))
    ctx.alloc.free_temp(row.reg)
    dst = ctx.alloc.alloc_temp(ValType.ROW, out_origin)
    ctx.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, cid.reg))
    ctx.alloc.free_temp(cid.reg)
    return dst


def lower_accessor(
    ctx: LowerCtx, pat: AccessorPattern, node: ast.Call
) -> RegState:
    """将已注册的 AccessorPattern 调用降级为虚拟机字节码。"""
    kind = pat.kind
    if kind is AccessorKind.CHAR_COL:
        assert pat.row_arg_index is not None
        row = ctx.to_row(node.args[pat.row_arg_index])
        meta = ctx.env.schema.char_slot(pat.table, _field_arg(ctx, pat, node))
        if meta.kind.lower() in pat.reject_kinds:
            ctx.alloc.free_temp(row.reg)
            raise ctx.fail(
                node, "UNSUPPORTED_COLUMN", f"{pat.table}.{meta.field}"
            )
        ctx.record_char_read(row.origin, meta.slot_id)
        dst = ctx.alloc.alloc_temp(_col_val_type(ctx, node, meta))
        ctx.code.append(
            Instr(Opcode.LD_CHAR, dst.reg, row.reg, imm=meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        return dst
    if kind is AccessorKind.GLOBAL_COL:
        meta = ctx.env.schema.global_slot(pat.table, _field_arg(ctx, pat, node))
        ctx.global_cols.add(meta.slot_id)
        dst = ctx.alloc.alloc_temp(_col_val_type(ctx, node, meta))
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
        tbl_vals = ctx.env.const_tables[pat.const_table_id]
        pool_idx = ctx.pool.add_const_table(pat.const_table_id, tbl_vals)
        idx_r = ctx.eval_expr(node.args[0])
        dst = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(
            Instr(Opcode.LD_CONST_TBL, dst.reg, idx_r.reg, imm=pool_idx)
        )
        ctx.alloc.free_temp(idx_r.reg)
        return dst
    if kind is AccessorKind.REF_ROW:
        return _lower_ref_row(ctx, pat, node)
    if kind is AccessorKind.ROOM_QUERY:
        ctx.reads_room = True
        ctx.room_cols.update(pat.room_cols)
        if pat.py_fn_id is not None:
            return emit_callpy(ctx, pat.py_fn_id, node.args, pat.return_type)
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 1)
    if kind is AccessorKind.RULE_TABLE:
        if pat.field is not None:
            rname = pat.field
            if pat.is_player_ref:
                rarg: ast.expr = ast.Constant(ctx.env.pinned_player_cid)
            else:
                ridx = 0 if pat.row_arg_index is None else pat.row_arg_index
                if ridx >= len(node.args):
                    raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
                rarg = node.args[ridx]
        else:
            fidx = 0 if pat.field_arg_index is None else pat.field_arg_index
            ridx = 1 if pat.row_arg_index is None else pat.row_arg_index
            if fidx == ridx or fidx >= len(node.args) or ridx >= len(node.args):
                raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
            knode = node.args[fidx]
            if not (
                isinstance(knode, ast.Constant) and type(knode.value) is str
            ):
                raise ctx.fail(node, "DYNAMIC_RULE_KEY", pat.expr_path)
            rname = knode.value
            rarg = node.args[ridx]
        if rname in ctx.env.premise_ids:
            row = ctx.to_row(rarg)
            if rname in ctx.env.rule_names:
                rid = ctx.env.rule_names[rname]
                ctx.callees.append(rid)
                ctx.call_sites.append((rid, int(row.origin)))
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
        return ctx.call_rule(rname, [rarg], node)
    if kind is AccessorKind.PY_ESCAPE:
        if not pat.read_only or pat.py_fn_id is None:
            raise ctx.fail(node, "UNSAFE_PY_ESCAPE", pat.expr_path)
        if pat.table:
            c_meta = ctx.env.schema.char_columns.get((pat.table, pat.field))
            g_meta = ctx.env.schema.global_columns.get((pat.table, pat.field))
            if c_meta is not None and pat.row_arg_index is not None:
                ridx = pat.row_arg_index
                if ridx >= len(node.args):
                    raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
                vals: list[RegState] = []
                for i, a in enumerate(node.args):
                    if i == ridx:
                        row = ctx.to_row(a)
                        ctx.record_char_read(row.origin, c_meta.slot_id)
                        vals.append(row_to_cid(ctx.code, ctx.alloc, row))
                    elif isinstance(a, ast.Constant) and type(a.value) is str:
                        sym = ctx.pool.add_symbol(a.value)
                        vals.append(
                            emit_const(ctx.code, ctx.pool, ctx.alloc, sym)
                        )
                    else:
                        vals.append(
                            row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(a))
                        )
                return emit_callpy_regs(
                    ctx, pat.py_fn_id, vals, pat.return_type
                )
            if g_meta is not None:
                ctx.global_cols.add(g_meta.slot_id)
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
        raw_val = ctx.eval_expr(node.args[pat.value_arg_index])
        meta = ctx.env.schema.char_slot(pat.table, pat.field)
        val = coerce_store(
            ctx.code,
            ctx.pool,
            ctx.alloc,
            raw_val,
            _col_val_type(ctx, node, meta),
            ctx.func_name,
            node.lineno,
        )
        ctx.code.append(
            Instr(Opcode.ST_CHAR, 0, row.reg, val.reg, meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        ctx.alloc.free_temp(val.reg)
        return emit_const(ctx.code, ctx.pool, ctx.alloc, 0)
    if kind is AccessorKind.GLOBAL_WRITE:
        raw_val = ctx.eval_expr(node.args[0])
        meta = ctx.env.schema.global_slot(pat.table, pat.field)
        val = coerce_store(
            ctx.code,
            ctx.pool,
            ctx.alloc,
            raw_val,
            _col_val_type(ctx, node, meta),
            ctx.func_name,
            node.lineno,
        )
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
