"""值类型统一、寄存器类型转换与截断/下取整指令生成助手。"""

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
)
from plugins.rulec._lower_state import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
)
from plugins.rulec.ir import Instr, NUM_SCALE, Opcode, RowOrigin, ValType

_I32_MIN = -(1 << 31)
_I32_MAX = (1 << 31) - 1
_NUMERIC_ORDER: dict[ValType, int] = {
    ValType.BOOL: 0,
    ValType.INT: 1,
    ValType.NUM: 2,
    ValType.F64: 3,
}


def blocker_err(
    fn_name: str, code: str, msg: str, lineno: int
) -> CompileBlockerError:
    """构造带错误码与行号的编译阻断异常。"""
    return CompileBlockerError(fn_name, (BlockerDiagnostic(code, msg, lineno),))


def unify_vtype(a: ValType, b: ValType) -> ValType | None:
    """计算两个值类型的最小公共数值上界，不兼容类型返回 None。"""
    if a is b:
        return a
    ra = _NUMERIC_ORDER.get(a)
    rb = _NUMERIC_ORDER.get(b)
    if ra is not None and rb is not None:
        return a if ra >= rb else b
    return None


def unify_origin(a: RowOrigin, b: RowOrigin, vtype: ValType) -> RowOrigin:
    """在控制流汇合点保守合并两个行来源标签。"""
    if vtype is not ValType.ROW:
        return RowOrigin.NONE
    return a if a is b else RowOrigin.UNKNOWN


def needs_coerce(src: ValType, target: ValType) -> bool:
    """判断从 src 提升到 target 是否需要发射转换指令。"""
    if src is target:
        return False
    if src is ValType.BOOL and target is ValType.INT:
        return False
    return True


def emit_inplace_coerce(
    code: list[Instr],
    reg: int,
    src: ValType,
    target: ValType,
    fn_name: str = "",
    lineno: int = 0,
) -> None:
    """对寄存器就地发射数值拓宽转换指令。"""
    if not needs_coerce(src, target):
        return
    if target is ValType.NUM and src in (ValType.INT, ValType.BOOL):
        code.append(Instr(Opcode.FX_FROM_INT, reg, reg))
        return
    if target is ValType.F64:
        if src is ValType.NUM:
            code.append(Instr(Opcode.FX_TO_F64, reg, reg))
            return
        if src in (ValType.INT, ValType.BOOL):
            code.append(Instr(Opcode.I2F, reg, reg))
            return
    raise blocker_err(
        fn_name,
        "INCOMPATIBLE_COERCE",
        f"cannot widen {src.name} to {target.name}",
        lineno,
    )


def emit_const(
    code: list[Instr],
    pool: ConstPoolBuilder,
    alloc: RegAlloc,
    val: object,
) -> RegState:
    """为标量字面量发射常量加载指令并返回新临时寄存器。"""
    if type(val) is bool:
        dst = alloc.alloc_temp(ValType.BOOL)
        code.append(Instr(Opcode.LDI, dst.reg, imm=1 if val else 0))
        return dst
    if type(val) is int:
        dst = alloc.alloc_temp(ValType.INT)
        if _I32_MIN <= val <= _I32_MAX:
            code.append(Instr(Opcode.LDI, dst.reg, imm=val))
        else:
            code.append(Instr(Opcode.LDC, dst.reg, imm=pool.add_int(val)))
        return dst
    if type(val) is float:
        dst = alloc.alloc_temp(ValType.F64)
        code.append(Instr(Opcode.LDF64, dst.reg, imm=pool.add_float(val)))
        return dst
    if type(val) is str:
        dst = alloc.alloc_temp(ValType.ENUM)
        code.append(Instr(Opcode.LDI, dst.reg, imm=pool.resolve_enum(val)))
        return dst
    dst = alloc.alloc_temp(ValType.INT)
    code.append(Instr(Opcode.LDI, dst.reg, imm=0))
    return dst


def row_to_cid(code: list[Instr], alloc: RegAlloc, src: RegState) -> RegState:
    """当源寄存器为 ROW 时发射 LD_CID_OF_ROW 转为真实角色 INT 标识。"""
    if src.vtype is not ValType.ROW:
        return src
    dst = alloc.alloc_temp(ValType.INT)
    code.append(Instr(Opcode.LD_CID_OF_ROW, dst.reg, src.reg))
    alloc.free_temp(src.reg)
    return dst


def coerce(
    code: list[Instr],
    alloc: RegAlloc,
    src: RegState,
    target: ValType,
    fn_name: str = "",
    lineno: int = 0,
) -> RegState:
    """将源寄存器转换为目标值类型，不支持的组合抛出编译阻断异常。"""
    if src.vtype is target:
        return src
    if src.vtype is ValType.ROW and target in (
        ValType.INT,
        ValType.NUM,
        ValType.F64,
        ValType.BOOL,
    ):
        src = row_to_cid(code, alloc, src)
        if src.vtype is target:
            return src
    if target is ValType.F64:
        if src.vtype is ValType.NUM:
            op = Opcode.FX_TO_F64
        elif src.vtype in (ValType.INT, ValType.BOOL):
            op = Opcode.I2F
        else:
            raise blocker_err(
                fn_name,
                "INCOMPATIBLE_COERCE",
                f"{src.vtype.name} -> F64",
                lineno,
            )
    elif target is ValType.NUM:
        if src.vtype in (ValType.INT, ValType.BOOL):
            op = Opcode.FX_FROM_INT
        else:
            raise blocker_err(
                fn_name,
                "INCOMPATIBLE_COERCE",
                f"{src.vtype.name} -> NUM",
                lineno,
            )
    elif target is ValType.INT:
        if src.vtype is ValType.NUM:
            op = Opcode.FX_FLOOR
        elif src.vtype is ValType.F64:
            op = Opcode.F2I_TRUNC
        elif src.vtype is ValType.BOOL:
            op = Opcode.MOV
        else:
            raise blocker_err(
                fn_name,
                "INCOMPATIBLE_COERCE",
                f"{src.vtype.name} -> INT",
                lineno,
            )
    elif target is ValType.BOOL:
        if src.vtype in (ValType.INT, ValType.NUM, ValType.ENUM):
            op = Opcode.IBOOL
        else:
            raise blocker_err(
                fn_name,
                "INCOMPATIBLE_COERCE",
                f"{src.vtype.name} -> BOOL",
                lineno,
            )
    else:
        raise blocker_err(
            fn_name,
            "INCOMPATIBLE_COERCE",
            f"{src.vtype.name} -> {target.name}",
            lineno,
        )
    dst = alloc.alloc_temp(target)
    code.append(Instr(op, dst.reg, src.reg))
    alloc.free_temp(src.reg)
    return dst


def coerce_store(
    code: list[Instr],
    pool: ConstPoolBuilder,
    alloc: RegAlloc,
    src: RegState,
    target: ValType,
    fn_name: str,
    lineno: int,
) -> RegState:
    """在写入状态列前将值寄存器安全转换为目标列类型，拒绝隐式损精度写入。"""
    if src.vtype is ValType.ROW and target in (
        ValType.INT,
        ValType.NUM,
        ValType.BOOL,
    ):
        src = row_to_cid(code, alloc, src)
    if src.vtype is target:
        return src
    if target is ValType.NUM and src.vtype in (ValType.INT, ValType.BOOL):
        return coerce(code, alloc, src, ValType.NUM, fn_name, lineno)
    if target is ValType.INT and src.vtype is ValType.BOOL:
        return coerce(code, alloc, src, ValType.INT, fn_name, lineno)
    if target is ValType.BOOL:
        if src.vtype is ValType.F64:
            zero = emit_const(code, pool, alloc, 0.0)
            dst = alloc.alloc_temp(ValType.BOOL)
            code.append(Instr(Opcode.FEQ, dst.reg, src.reg, zero.reg))
            code.append(Instr(Opcode.INOT, dst.reg, dst.reg))
            alloc.free_temp(zero.reg)
            alloc.free_temp(src.reg)
            return dst
        if src.vtype in (ValType.INT, ValType.NUM, ValType.ENUM):
            return coerce(code, alloc, src, ValType.BOOL, fn_name, lineno)
    raise blocker_err(
        fn_name,
        "INCOMPATIBLE_WRITE_TYPE",
        f"cannot store {src.vtype.name} into {target.name}",
        lineno,
    )


def emit_int_trunc(
    code: list[Instr],
    pool: ConstPoolBuilder,
    alloc: RegAlloc,
    src: RegState,
    fn_name: str,
    lineno: int,
) -> RegState:
    """按 Python int() 向零截断语义将数值寄存器转为 INT。"""
    if src.vtype is ValType.ROW:
        return row_to_cid(code, alloc, src)
    if src.vtype is ValType.INT:
        return src
    if src.vtype in (ValType.BOOL, ValType.F64):
        return coerce(code, alloc, src, ValType.INT, fn_name, lineno)
    if src.vtype is ValType.NUM:
        q = alloc.alloc_temp(ValType.INT)
        code.append(Instr(Opcode.FX_FLOOR, q.reg, src.reg))
        zero = emit_const(code, pool, alloc, 0)
        neg = alloc.alloc_temp(ValType.BOOL)
        code.append(Instr(Opcode.ILT, neg.reg, src.reg, zero.reg))
        scale = emit_const(code, pool, alloc, NUM_SCALE)
        rem = alloc.alloc_temp(ValType.INT)
        code.append(Instr(Opcode.IMOD, rem.reg, src.reg, scale.reg))
        has_rem = alloc.alloc_temp(ValType.BOOL)
        code.append(Instr(Opcode.IBOOL, has_rem.reg, rem.reg))
        adj = alloc.alloc_temp(ValType.INT)
        code.append(Instr(Opcode.IMUL, adj.reg, neg.reg, has_rem.reg))
        dst = alloc.alloc_temp(ValType.INT)
        code.append(Instr(Opcode.IADD, dst.reg, q.reg, adj.reg))
        for r in (
            q.reg,
            zero.reg,
            neg.reg,
            scale.reg,
            rem.reg,
            has_rem.reg,
            adj.reg,
            src.reg,
        ):
            alloc.free_temp(r)
        return dst
    raise blocker_err(
        fn_name, "INCOMPATIBLE_COERCE", f"int({src.vtype.name})", lineno
    )


def emit_floor(
    code: list[Instr],
    alloc: RegAlloc,
    src: RegState,
    fn_name: str,
    lineno: int,
) -> RegState:
    """按 Python math.floor() 向负无穷取整语义将数值寄存器转为 INT。"""
    if src.vtype is ValType.ROW:
        return row_to_cid(code, alloc, src)
    if src.vtype is ValType.INT:
        return src
    if src.vtype in (ValType.BOOL, ValType.NUM):
        return coerce(code, alloc, src, ValType.INT, fn_name, lineno)
    if src.vtype is ValType.F64:
        trunc = alloc.alloc_temp(ValType.INT)
        code.append(Instr(Opcode.F2I_TRUNC, trunc.reg, src.reg))
        flt = alloc.alloc_temp(ValType.F64)
        code.append(Instr(Opcode.I2F, flt.reg, trunc.reg))
        gt = alloc.alloc_temp(ValType.BOOL)
        code.append(Instr(Opcode.FGT, gt.reg, flt.reg, src.reg))
        dst = alloc.alloc_temp(ValType.INT)
        code.append(Instr(Opcode.ISUB, dst.reg, trunc.reg, gt.reg))
        for r in (trunc.reg, flt.reg, gt.reg, src.reg):
            alloc.free_temp(r)
        return dst
    raise blocker_err(
        fn_name, "INCOMPATIBLE_COERCE", f"floor({src.vtype.name})", lineno
    )
