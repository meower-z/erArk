"""结构体与表族视图别名、属性字段读取与定点原语降级助手。"""

import ast
from dataclasses import dataclass
from typing import Any

from plugins.rulec._frontend_validate import dotted_path
from plugins.rulec._lower_calls import (
    LowerCtx,
    col_val_type,
    emit_callpy_arg,
    emit_callpy_regs,
)
from plugins.rulec._lower_ops import emit_const, row_to_cid, unify_origin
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

_ROW_VIEW_KINDS: frozenset[AccessorKind] = frozenset(
    (
        AccessorKind.CHAR_STRUCT,
        AccessorKind.CHAR_FAMILY,
        AccessorKind.IDENTITY_VIEW,
        AccessorKind.CHAR_COL,
    )
)


@dataclass(frozen=True, slots=True)
class ViewAlias:
    """局部变量或内联调用绑定的只读视图描述符，持有绑定时已求值的行寄存器。"""

    pat: AccessorPattern
    row: RegState | None = None
    vec_meta: ColumnMeta | None = None


def merge_view_aliases(
    left: dict[str, ViewAlias],
    right: dict[str, ViewAlias],
) -> dict[str, ViewAlias]:
    """在分支汇合点仅保留两侧绑定同类视图与同寄存器的别名并保守合并行来源。"""
    merged: dict[str, ViewAlias] = {}
    for name in sorted(set(left) & set(right)):
        la = left[name]
        ra = right[name]
        if la.pat != ra.pat or la.vec_meta != ra.vec_meta:
            continue
        if la.row is None and ra.row is None:
            merged[name] = la
        elif (
            la.row is not None
            and ra.row is not None
            and la.row.reg == ra.row.reg
        ):
            orig = unify_origin(la.row.origin, ra.row.origin, ValType.ROW)
            merged[name] = ViewAlias(
                la.pat, RegState(la.row.reg, ValType.ROW, orig), la.vec_meta
            )
    return merged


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


def _match_view_call(
    env: CompileEnv, node: ast.expr
) -> tuple[AccessorPattern, ast.Call, ColumnMeta | None] | None:
    """匹配可作为视图别名的结构体、表族、身份或向量列调用节点。"""
    if not isinstance(node, ast.Call):
        return None
    path = dotted_path(node.func)
    if path is None:
        return None
    pat = env.accessors.get(path)
    if pat is None:
        return None
    if pat.kind in _VIEW_KINDS:
        return pat, node, None
    if pat.kind is AccessorKind.CHAR_COL and env.vec_read_py_fn_id is not None:
        meta = _col_meta_for_call(env, pat, node)
        if (
            meta is not None
            and meta.kind.lower() == "vec"
            and meta.kind.lower() not in pat.reject_kinds
        ):
            return pat, node, meta
    return None


def _eval_view_row(
    ctx: LowerCtx, pat: AccessorPattern, call: ast.Call, node: ast.AST
) -> RegState | None:
    """按访问器定义一次性求值视图关联的角色行参数并返回临时行寄存器。"""
    if pat.kind not in _ROW_VIEW_KINDS:
        return None
    if pat.row_arg_index is None or pat.row_arg_index >= len(call.args):
        raise ctx.fail(node, "BAD_ACCESSOR_ARGS", pat.expr_path)
    return ctx.to_row(call.args[pat.row_arg_index])


def bind_view_alias(
    ctx: Any, target_name: str, node: ast.expr
) -> ViewAlias | None:
    """在赋值点一次性求值并固定视图别名行寄存器，供后续多次属性与下标复用。"""
    matched = _match_view_call(ctx.env, node)
    if matched is None:
        return None
    pat, call, vec_meta = matched
    raw_row = _eval_view_row(ctx, pat, call, node)
    if raw_row is None:
        return ViewAlias(pat, None, vec_meta)
    pinned = ctx.alloc.alloc_view_reg(
        target_name, raw_row.vtype, raw_row.origin
    )
    if pinned.reg != raw_row.reg:
        ctx.code.append(Instr(Opcode.MOV, pinned.reg, raw_row.reg))
        ctx.alloc.free_temp(raw_row.reg)
    return ViewAlias(pat, pinned, vec_meta)


def resolve_view(
    ctx: LowerCtx, node: ast.expr
) -> tuple[ViewAlias, bool] | None:
    """解析视图别名变量或直接视图调用，返回 (ViewAlias, 是否由调用方释放行寄存器)。"""
    if isinstance(node, ast.Name):
        va = ctx.view_aliases.get(node.id)
        return (va, False) if va is not None else None
    matched = _match_view_call(ctx.env, node)
    if matched is None:
        return None
    pat, call, vec_meta = matched
    row = _eval_view_row(ctx, pat, call, node)
    return ViewAlias(pat, row, vec_meta), True


def _release_view(ctx: LowerCtx, va: ViewAlias, owned_row: bool) -> None:
    """释放一次性内联视图持有的临时行寄存器。"""
    if owned_row and va.row is not None:
        ctx.alloc.free_temp(va.row.reg)


def _load_struct_field(
    ctx: LowerCtx,
    va: ViewAlias,
    field_name: str,
    node: ast.AST,
    *,
    owned_row: bool,
) -> tuple[RegState, ColumnMeta]:
    """从结构体视图加载指定字段列并返回寄存器状态与列元数据。"""
    pat = va.pat
    if pat.kind is AccessorKind.CHAR_STRUCT:
        assert va.row is not None
        meta = ctx.env.schema.char_columns.get((pat.table, field_name))
        if meta is None:
            _release_view(ctx, va, owned_row)
            raise ctx.fail(node, "UNKNOWN_FIELD", f"{pat.table}.{field_name}")
        if meta.kind.lower() in pat.reject_kinds:
            _release_view(ctx, va, owned_row)
            raise ctx.fail(
                node, "UNSUPPORTED_COLUMN", f"{pat.table}.{meta.field}"
            )
        ctx.record_char_read(va.row.origin, meta.slot_id)
        dst = ctx.alloc.alloc_temp(col_val_type(ctx, node, meta))
        ctx.code.append(
            Instr(Opcode.LD_CHAR, dst.reg, va.row.reg, imm=meta.slot_id)
        )
        _release_view(ctx, va, owned_row)
        return dst, meta
    meta = ctx.env.schema.global_columns.get((pat.table, field_name))
    if meta is None:
        raise ctx.fail(node, "UNKNOWN_FIELD", f"{pat.table}.{field_name}")
    if meta.kind.lower() in pat.reject_kinds:
        raise ctx.fail(node, "UNSUPPORTED_COLUMN", f"{pat.table}.{meta.field}")
    ctx.global_cols.add(meta.slot_id)
    dst = ctx.alloc.alloc_temp(col_val_type(ctx, node, meta))
    ctx.code.append(Instr(Opcode.LD_GLOBAL, dst.reg, imm=meta.slot_id))
    return dst, meta


def _row_to_cid_preserving(
    ctx: LowerCtx, row: RegState, *, owned_row: bool
) -> RegState:
    """将视图行寄存器转为角色整数标识，按所有权决定是否释放原行寄存器。"""
    if owned_row:
        return row_to_cid(ctx.code, ctx.alloc, row)
    dst = ctx.alloc.alloc_temp(ValType.INT)
    ctx.code.append(Instr(Opcode.LD_CID_OF_ROW, dst.reg, row.reg))
    return dst


def lower_view_subscript(ctx: LowerCtx, node: ast.Subscript) -> RegState:
    """降级结构体、表族与向量列视图的下标读取表达式。"""
    resolved = resolve_view(ctx, node.value)
    if resolved is None:
        raise ctx.fail(node, "UNSUPPORTED_SUBSCRIPT", "unregistered subscript")
    va, owned_row = resolved
    pat = va.pat
    if pat.kind in (AccessorKind.CHAR_STRUCT, AccessorKind.GLOBAL_STRUCT):
        if not (
            isinstance(node.slice, ast.Constant)
            and type(node.slice.value) is str
        ):
            _release_view(ctx, va, owned_row)
            raise ctx.fail(
                node, "DYNAMIC_SUBSCRIPT", "constant string key needed"
            )
        dst, _ = _load_struct_field(
            ctx, va, node.slice.value, node, owned_row=owned_row
        )
        return dst
    if pat.kind is AccessorKind.CHAR_FAMILY:
        if not pat.read_only or pat.py_fn_id is None:
            _release_view(ctx, va, owned_row)
            raise ctx.fail(node, "UNSUPPORTED_FAMILY", pat.table)
        assert va.row is not None
        meta = ctx.env.schema.char_columns.get((pat.table, pat.field))
        if meta is not None:
            ctx.record_char_read(va.row.origin, meta.slot_id)
        elif va.row.origin is not RowOrigin.SELF:
            rs = pat.declared_read_set
            if rs is not None and rs.self_cols:
                for slot_id in rs.self_cols:
                    ctx.record_char_read(va.row.origin, slot_id)
                if rs.ref_cols:
                    ctx.scans_roster = True
            else:
                ctx.has_untracked_escape = True
        cid_reg = _row_to_cid_preserving(ctx, va.row, owned_row=owned_row)
        key_reg = emit_callpy_arg(ctx, node.slice)
        return emit_callpy_regs(
            ctx, pat.py_fn_id, [cid_reg, key_reg], pat.return_type
        )
    if (
        pat.kind is AccessorKind.CHAR_COL
        and va.vec_meta is not None
        and ctx.env.vec_read_py_fn_id is not None
    ):
        assert va.row is not None
        meta = va.vec_meta
        ctx.record_char_read(va.row.origin, meta.slot_id)
        cid_reg = _row_to_cid_preserving(ctx, va.row, owned_row=owned_row)
        slot_reg = emit_const(ctx.code, ctx.pool, ctx.alloc, meta.slot_id)
        idx_reg = row_to_cid(ctx.code, ctx.alloc, ctx.eval_expr(node.slice))
        return emit_callpy_regs(
            ctx,
            ctx.env.vec_read_py_fn_id,
            [cid_reg, slot_reg, idx_reg],
            ValType.INT,
        )
    _release_view(ctx, va, owned_row)
    raise ctx.fail(node, "UNSUPPORTED_SUBSCRIPT", pat.expr_path)


def lower_attribute(ctx: LowerCtx, node: ast.Attribute) -> RegState:
    """降级结构体视图字段属性、身份视图行属性与时间列小时/分钟属性。"""
    if node.attr in ("hour", "minute") and isinstance(
        node.value, ast.Attribute
    ):
        inner = resolve_view(ctx, node.value.value)
        if inner is not None and inner[0].pat.kind in (
            AccessorKind.CHAR_STRUCT,
            AccessorKind.GLOBAL_STRUCT,
        ):
            inner_va, inner_owned = inner
            t_reg, meta = _load_struct_field(
                ctx,
                inner_va,
                node.value.attr,
                node.value,
                owned_row=inner_owned,
            )
            if meta.kind.lower() != "time":
                ctx.alloc.free_temp(t_reg.reg)
                raise ctx.fail(node, "UNSUPPORTED_ATTR", node.attr)
            op = Opcode.LD_HOUR if node.attr == "hour" else Opcode.LD_MIN
            dst = ctx.alloc.alloc_temp(ValType.INT)
            ctx.code.append(Instr(op, dst.reg, t_reg.reg))
            ctx.alloc.free_temp(t_reg.reg)
            return dst
    resolved = resolve_view(ctx, node.value)
    if resolved is None:
        raise ctx.fail(node, "UNSUPPORTED_ATTR", node.attr)
    va, owned_row = resolved
    pat = va.pat
    if pat.kind is AccessorKind.IDENTITY_VIEW and pat.field == node.attr:
        assert va.row is not None
        if owned_row:
            return va.row
        dst = ctx.alloc.alloc_temp(ValType.ROW, va.row.origin)
        ctx.code.append(Instr(Opcode.MOV, dst.reg, va.row.reg))
        return dst
    if pat.kind in (AccessorKind.CHAR_STRUCT, AccessorKind.GLOBAL_STRUCT):
        dst, _ = _load_struct_field(
            ctx, va, node.attr, node, owned_row=owned_row
        )
        return dst
    _release_view(ctx, va, owned_row)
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
    if arg.vtype not in (ValType.INT, ValType.BOOL, ValType.NUM):
        ctx.alloc.free_temp(arg.reg)
        raise ctx.fail(node, "INCOMPATIBLE_FIXED_OP", f"{op}({arg.vtype.name})")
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
