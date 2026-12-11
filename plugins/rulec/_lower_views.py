"""结构体与表族视图别名、属性字段读取与定点原语降级助手。"""

import ast
from dataclasses import dataclass

from plugins.rulec._frontend_validate import dotted_path
from plugins.rulec._lower_calls import LowerCtx, emit_callpy_regs
from plugins.rulec._lower_ops import emit_const, row_to_cid
from plugins.rulec._lower_state import RegState
from plugins.rulec.env import (
    AccessorKind,
    AccessorPattern,
    ColumnMeta,
    CompileEnv,
)
from plugins.rulec.ir import Instr, Opcode, RowOrigin, ValType

_VIEW_KINDS: frozenset[AccessorKind] = frozenset(
    (
        AccessorKind.CHAR_STRUCT,
        AccessorKind.GLOBAL_STRUCT,
        AccessorKind.CHAR_FAMILY,
        AccessorKind.IDENTITY_VIEW,
    )
)


@dataclass(frozen=True, slots=True)
class ViewAlias:
    """局部变量或内联调用绑定的只读视图访问器描述符。"""

    pat: AccessorPattern
    call: ast.Call


def _col_meta_for_call(
    env: CompileEnv, pat: AccessorPattern, call: ast.Call
) -> ColumnMeta | None:
    """解析 CHAR_COL 调用对应的列元数据，动态字段或缺失时返回 None。"""
    if pat.field_arg_index is None:
        fld = pat.field
    else:
        if pat.field_arg_index >= len(call.args):
            return None
        farg = call.args[pat.field_arg_index]
        if not (isinstance(farg, ast.Constant) and type(farg.value) is str):
            return None
        fld = farg.value
    return env.schema.char_columns.get((pat.table, fld))


def match_view_alias(env: CompileEnv, node: ast.expr) -> ViewAlias | None:
    """判断表达式是否为可绑定为视图别名的结构体、表族、身份或向量列调用。"""
    if not isinstance(node, ast.Call):
        return None
    path = dotted_path(node.func)
    if path is None:
        return None
    pat = env.accessors.get(path)
    if pat is None:
        return None
    if pat.kind in _VIEW_KINDS:
        return ViewAlias(pat, node)
    if pat.kind is AccessorKind.CHAR_COL and env.vec_read_py_fn_id is not None:
        meta = _col_meta_for_call(env, pat, node)
        if meta is not None and meta.kind.lower() == "vec":
            return ViewAlias(pat, node)
    return None


def resolve_view(ctx: LowerCtx, node: ast.expr) -> ViewAlias | None:
    """将局部视图变量名或直接调用解析为 ViewAlias。"""
    if isinstance(node, ast.Name):
        return ctx.view_aliases.get(node.id)
    return match_view_alias(ctx.env, node)


def _col_val_type(ctx: LowerCtx, node: ast.AST, meta: ColumnMeta) -> ValType:
    """解析列槽位的虚拟机值类型，不可内联列转为编译阻断异常。"""
    try:
        return meta.val_type()
    except ValueError as exc:
        raise ctx.fail(node, "UNSUPPORTED_COLUMN", str(exc)) from exc


def _load_struct_field(
    ctx: LowerCtx,
    va: ViewAlias,
    field_name: str,
    node: ast.AST,
) -> tuple[RegState, ColumnMeta]:
    """从结构体视图加载指定字段列并返回寄存器状态与列元数据。"""
    pat = va.pat
    if pat.kind is AccessorKind.CHAR_STRUCT:
        if pat.row_arg_index is None or pat.row_arg_index >= len(va.call.args):
            raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
        row = ctx.to_row(va.call.args[pat.row_arg_index])
        meta = ctx.env.schema.char_columns.get((pat.table, field_name))
        if meta is None:
            ctx.alloc.free_temp(row.reg)
            raise ctx.fail(node, "UNKNOWN_FIELD", f"{pat.table}.{field_name}")
        ctx.record_char_read(row.origin, meta.slot_id)
        dst = ctx.alloc.alloc_temp(_col_val_type(ctx, node, meta))
        ctx.code.append(
            Instr(Opcode.LD_CHAR, dst.reg, row.reg, imm=meta.slot_id)
        )
        ctx.alloc.free_temp(row.reg)
        return dst, meta
    meta = ctx.env.schema.global_columns.get((pat.table, field_name))
    if meta is None:
        raise ctx.fail(node, "UNKNOWN_FIELD", f"{pat.table}.{field_name}")
    ctx.global_cols.add(meta.slot_id)
    dst = ctx.alloc.alloc_temp(_col_val_type(ctx, node, meta))
    ctx.code.append(Instr(Opcode.LD_GLOBAL, dst.reg, imm=meta.slot_id))
    return dst, meta


def lower_view_subscript(ctx: LowerCtx, node: ast.Subscript) -> RegState:
    """降级结构体、表族与向量列视图的下标读取表达式。"""
    va = resolve_view(ctx, node.value)
    if va is None:
        raise ctx.fail(node, "UNSUPPORTED_SUBSCRIPT", "unregistered subscript")
    pat = va.pat
    if pat.kind in (AccessorKind.CHAR_STRUCT, AccessorKind.GLOBAL_STRUCT):
        if not (
            isinstance(node.slice, ast.Constant)
            and type(node.slice.value) is str
        ):
            raise ctx.fail(
                node, "DYNAMIC_SUBSCRIPT", "constant string key needed"
            )
        dst, _ = _load_struct_field(ctx, va, node.slice.value, node)
        return dst
    if pat.kind is AccessorKind.CHAR_FAMILY:
        if not pat.read_only or pat.py_fn_id is None:
            raise ctx.fail(node, "UNSUPPORTED_FAMILY", pat.table)
        if pat.row_arg_index is None or pat.row_arg_index >= len(va.call.args):
            raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
        row = ctx.to_row(va.call.args[pat.row_arg_index])
        meta = ctx.env.schema.char_columns.get((pat.table, pat.field))
        if meta is not None:
            ctx.record_char_read(row.origin, meta.slot_id)
        elif pat.declared_read_set is None and row.origin is not RowOrigin.SELF:
            ctx.has_untracked_escape = True
        cid_reg = row_to_cid(ctx.code, ctx.alloc, row)
        key_reg = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.slice))
        return emit_callpy_regs(
            ctx, pat.py_fn_id, [cid_reg, key_reg], pat.return_type
        )
    if (
        pat.kind is AccessorKind.CHAR_COL
        and ctx.env.vec_read_py_fn_id is not None
    ):
        meta = _col_meta_for_call(ctx.env, pat, va.call)
        if meta is not None and meta.kind.lower() == "vec":
            if pat.row_arg_index is None or pat.row_arg_index >= len(
                va.call.args
            ):
                raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
            row = ctx.to_row(va.call.args[pat.row_arg_index])
            ctx.record_char_read(row.origin, meta.slot_id)
            cid_reg = row_to_cid(ctx.code, ctx.alloc, row)
            slot_reg = emit_const(ctx.code, ctx.pool, ctx.alloc, meta.slot_id)
            idx_reg = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.slice))
            return emit_callpy_regs(
                ctx,
                ctx.env.vec_read_py_fn_id,
                [cid_reg, slot_reg, idx_reg],
                ValType.INT,
            )
    raise ctx.fail(node, "UNSUPPORTED_SUBSCRIPT", pat.expr_path)


def lower_attribute(ctx: LowerCtx, node: ast.Attribute) -> RegState:
    """降级结构体视图字段属性、身份视图行属性与时间列小时/分钟属性。"""
    if node.attr in ("hour", "minute") and isinstance(
        node.value, ast.Attribute
    ):
        inner_va = resolve_view(ctx, node.value.value)
        if inner_va is not None and inner_va.pat.kind in (
            AccessorKind.CHAR_STRUCT,
            AccessorKind.GLOBAL_STRUCT,
        ):
            t_reg, meta = _load_struct_field(
                ctx, inner_va, node.value.attr, node.value
            )
            if meta.kind.lower() != "time":
                ctx.alloc.free_temp(t_reg.reg)
                raise ctx.fail(node, "UNSUPPORTED_ATTR", node.attr)
            op = Opcode.LD_HOUR if node.attr == "hour" else Opcode.LD_MIN
            dst = ctx.alloc.alloc_temp(ValType.INT)
            ctx.code.append(Instr(op, dst.reg, t_reg.reg))
            ctx.alloc.free_temp(t_reg.reg)
            return dst
    va = resolve_view(ctx, node.value)
    if va is None:
        raise ctx.fail(node, "UNSUPPORTED_ATTR", node.attr)
    pat = va.pat
    if pat.kind is AccessorKind.IDENTITY_VIEW and pat.field == node.attr:
        if pat.row_arg_index is None or pat.row_arg_index >= len(va.call.args):
            raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
        return ctx.to_row(va.call.args[pat.row_arg_index])
    if pat.kind in (AccessorKind.CHAR_STRUCT, AccessorKind.GLOBAL_STRUCT):
        dst, _ = _load_struct_field(ctx, va, node.attr, node)
        return dst
    raise ctx.fail(node, "UNSUPPORTED_ATTR", node.attr)


def lower_fixed_op(
    ctx: LowerCtx, pat: AccessorPattern, node: ast.Call
) -> RegState:
    """降级声明式定点标量原语（恒等、整数升标、下取整与反缩放浮点）。"""
    if len(node.args) != 1:
        raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
    op = pat.fixed_op
    if op == "identity":
        return ctx.eval_expr(node.args[0])
    arg = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.args[0]))
    if op == "from_int":
        dst = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.FX_FROM_INT, dst.reg, arg.reg))
    elif op == "floor":
        dst = ctx.alloc.alloc_temp(ValType.INT)
        ctx.code.append(Instr(Opcode.FX_FLOOR, dst.reg, arg.reg))
    elif op == "to_float":
        dst = ctx.alloc.alloc_temp(ValType.F64)
        ctx.code.append(Instr(Opcode.FX_TO_F64, dst.reg, arg.reg))
    else:
        ctx.alloc.free_temp(arg.reg)
        raise ctx.fail(node, "UNSUPPORTED_FIXED_OP", op)
    ctx.alloc.free_temp(arg.reg)
    return dst
