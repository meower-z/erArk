"""Register allocator, constant pool builder, and typed op emission helpers."""

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from enum import IntEnum
import struct

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
)
from plugins.rulec.ir import (
    CmpOp,
    ConstPool,
    Instr,
    MAX_REGS,
    Opcode,
    ValType,
)

_I32_MIN = -(1 << 31)
_I32_MAX = (1 << 31) - 1


class RowOrigin(IntEnum):
    """Provenance of a row register for 4-class dependency tracking."""

    NONE = 0
    SELF = 1
    PLAYER = 2
    REF = 3
    OTHER = 4


@dataclass(frozen=True, slots=True)
class RegState:
    """Typed register allocation with optional row provenance."""

    reg: int
    vtype: ValType
    origin: RowOrigin = RowOrigin.NONE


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


class ConstPoolBuilder:
    """Deduplicating constant pool builder shared across compiled functions."""

    def __init__(self) -> None:
        self._ints: list[int] = []
        self._int_idx: dict[int, int] = {}
        self._floats: list[float] = []
        self._float_idx: dict[bytes, int] = {}
        self._symbols: list[str] = []
        self._sym_idx: dict[str, int] = {}
        self._sets: list[tuple[int, ...]] = []
        self._set_idx: dict[tuple[int, ...], int] = {}
        self._tables: list[tuple[int, ...]] = []
        self._table_id_map: dict[int, int] = {}

    @staticmethod
    def _intern[K, V](
        index: dict[K, int], items: list[V], key: K, val: V
    ) -> int:
        idx = index.get(key)
        if idx is None:
            idx = len(items)
            items.append(val)
            index[key] = idx
        return idx

    def add_int(self, val: int) -> int:
        return self._intern(self._int_idx, self._ints, val, val)

    def add_float(self, val: float) -> int:
        return self._intern(
            self._float_idx, self._floats, struct.pack("<d", val), val
        )

    def add_symbol(self, sym: str) -> int:
        return self._intern(self._sym_idx, self._symbols, sym, sym)

    def add_int_set(self, items: Iterable[int]) -> int:
        key = tuple(sorted(set(items)))
        return self._intern(self._set_idx, self._sets, key, key)

    def add_const_table(self, table_id: int, values: tuple[int, ...]) -> int:
        return self._intern(self._table_id_map, self._tables, table_id, values)

    def build(self) -> ConstPool:
        return ConstPool(
            ints=tuple(self._ints),
            floats=tuple(self._floats),
            symbols=tuple(self._symbols),
            int_sets=tuple(self._sets),
            const_tables=tuple(self._tables),
        )


class RegAlloc:
    """Linear-scan register allocator bounded to MAX_REGS (r0..r63)."""

    def __init__(self, fn_name: str) -> None:
        self.fn_name = fn_name
        self.locals: dict[str, RegState] = {}
        self._pinned: set[int] = set()
        self._temps: set[int] = set()
        self.peak: int = 0

    def _check(self, reg: int) -> None:
        if reg >= MAX_REGS:
            raise CompileBlockerError(
                self.fn_name,
                (
                    BlockerDiagnostic(
                        "REG_OVERFLOW", f"exceeded {MAX_REGS} regs"
                    ),
                ),
            )
        if reg + 1 > self.peak:
            self.peak = reg + 1

    def _first_free(self) -> int:
        used = self._pinned | self._temps
        for reg in range(MAX_REGS):
            if reg not in used:
                return reg
        self._check(MAX_REGS)
        return MAX_REGS

    def bind_arg(
        self, name: str, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        reg = len(self.locals)
        self._check(reg)
        self._pinned.add(reg)
        st = RegState(reg, vtype, origin)
        self.locals[name] = st
        return st

    def set_local(
        self, name: str, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        existing = self.locals.get(name)
        reg = existing.reg if existing is not None else self._first_free()
        self._check(reg)
        self._pinned.add(reg)
        st = RegState(reg, vtype, origin)
        self.locals[name] = st
        return st

    def alloc_temp(
        self, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        reg = self._first_free()
        self._check(reg)
        self._temps.add(reg)
        return RegState(reg, vtype, origin)

    def free_temp(self, reg: int) -> None:
        if reg in self._temps and reg not in self._pinned:
            self._temps.discard(reg)

    def alloc_block(self, count: int) -> int:
        if count == 0:
            return 0
        used = self._pinned | self._temps
        for base in range(MAX_REGS - count + 1):
            if all((base + i) not in used for i in range(count)):
                for i in range(count):
                    self._check(base + i)
                    self._temps.add(base + i)
                return base
        self._check(MAX_REGS)
        return 0

    def free_block(self, base: int, count: int) -> None:
        for i in range(count):
            self.free_temp(base + i)


def emit_const(
    code: list[Instr],
    pool: ConstPoolBuilder,
    alloc: RegAlloc,
    val: object,
) -> RegState:
    """Emit constant load instruction for scalar literals."""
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
        code.append(Instr(Opcode.LDI, dst.reg, imm=pool.add_symbol(val) + 1))
        return dst
    dst = alloc.alloc_temp(ValType.INT)
    code.append(Instr(Opcode.LDI, dst.reg, imm=0))
    return dst


def coerce(
    code: list[Instr],
    alloc: RegAlloc,
    src: RegState,
    target: ValType,
) -> RegState:
    """Convert src register to target ValType when needed."""
    if src.vtype is target:
        return src
    dst = alloc.alloc_temp(target)
    if target is ValType.F64:
        op = Opcode.FX_TO_F64 if src.vtype is ValType.NUM else Opcode.I2F
        code.append(Instr(op, dst.reg, src.reg))
    elif target is ValType.NUM:
        code.append(Instr(Opcode.FX_FROM_INT, dst.reg, src.reg))
    elif target is ValType.INT:
        if src.vtype is ValType.NUM:
            code.append(Instr(Opcode.FX_FLOOR, dst.reg, src.reg))
        elif src.vtype is ValType.F64:
            code.append(Instr(Opcode.F2I_TRUNC, dst.reg, src.reg))
        else:
            code.append(Instr(Opcode.MOV, dst.reg, src.reg))
    elif target is ValType.BOOL:
        code.append(Instr(Opcode.IBOOL, dst.reg, src.reg))
    else:
        code.append(Instr(Opcode.MOV, dst.reg, src.reg))
    alloc.free_temp(src.reg)
    return dst


def emit_binop(
    code: list[Instr],
    alloc: RegAlloc,
    op: ast.operator,
    lhs: RegState,
    rhs: RegState,
    fn_name: str,
    lineno: int,
) -> RegState:
    """Emit type-directed integer, fixed-point NUM, or f64 binary op."""
    if lhs.vtype is ValType.F64 or rhs.vtype is ValType.F64:
        lf = coerce(code, alloc, lhs, ValType.F64)
        rf = coerce(code, alloc, rhs, ValType.F64)
        fmap: dict[type[ast.operator], Opcode] = {
            ast.Add: Opcode.FADD,
            ast.Sub: Opcode.FSUB,
            ast.Mult: Opcode.FMUL,
            ast.Div: Opcode.FDIV,
        }
        fop = fmap.get(type(op))
        if fop is None:
            diag = BlockerDiagnostic(
                "UNSUPPORTED_FLOAT_OP", type(op).__name__, lineno
            )
            raise CompileBlockerError(fn_name, (diag,))
        dst = alloc.alloc_temp(ValType.F64)
        code.append(Instr(fop, dst.reg, lf.reg, rf.reg))
        alloc.free_temp(lf.reg)
        alloc.free_temp(rf.reg)
        return dst
    if lhs.vtype is ValType.NUM or rhs.vtype is ValType.NUM:
        ln = coerce(code, alloc, lhs, ValType.NUM)
        rn = coerce(code, alloc, rhs, ValType.NUM)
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
        lf = coerce(code, alloc, lhs, ValType.F64)
        rf = coerce(code, alloc, rhs, ValType.F64)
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
    """Emit type-directed comparison producing a ValType.BOOL register."""
    cmp_code = CMP_MAP.get(type(op))
    if cmp_code is None:
        raise CompileBlockerError(
            fn_name,
            (BlockerDiagnostic("UNSUPPORTED_CMP", type(op).__name__, lineno),),
        )
    dst = alloc.alloc_temp(ValType.BOOL)
    if lhs.vtype is ValType.F64 or rhs.vtype is ValType.F64:
        lf = coerce(code, alloc, lhs, ValType.F64)
        rf = coerce(code, alloc, rhs, ValType.F64)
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
