"""Low-level ERAR binary primitives and VmProgram structural validator."""

from collections.abc import Sequence
import struct

from plugins.rulec.ir import (
    ABI_VERSION,
    Instr,
    MAX_REGS,
    NO_COMPILED_FN,
    Opcode,
    PROGRAM_FORMAT_VERSION,
    PremiseMask,
    ProgramArtifact,
)

MAX_SECTION_ITEMS = 1 << 20
MAX_CODE_LEN = 1 << 22
_MAX_STRING_BYTES = 65_536
_MAX_MEMO_PREMISES = 256
_I64_MAX = (1 << 63) - 1
_MASK64 = 0xFFFFFFFFFFFFFFFF

_U8 = struct.Struct("<B")
_U32 = struct.Struct("<I")
_I64 = struct.Struct("<q")
_U64 = struct.Struct("<Q")
_F64 = struct.Struct("<d")
_MASK = struct.Struct("<4Q")

_NO_REG_OPS: frozenset[Opcode] = frozenset(
    (Opcode.NOP, Opcode.JMP, Opcode.DEOPT)
)
_DST_ONLY_OPS: frozenset[Opcode] = frozenset(
    (
        Opcode.LDI,
        Opcode.LDC,
        Opcode.LDF64,
        Opcode.LD_GLOBAL,
        Opcode.LD_CLOCK,
        Opcode.RNG_RANDOM,
    )
)
_A_ONLY_OPS: frozenset[Opcode] = frozenset(
    (Opcode.JZ, Opcode.JNZ, Opcode.RET, Opcode.ST_GLOBAL, Opcode.DEL_CHAR)
)
_DST_A_OPS: frozenset[Opcode] = frozenset(
    (
        Opcode.MOV,
        Opcode.INEG,
        Opcode.IABS,
        Opcode.INOT,
        Opcode.IBOOL,
        Opcode.FX_FROM_INT,
        Opcode.FX_FLOOR,
        Opcode.FX_TO_F64,
        Opcode.I2F,
        Opcode.F2I_TRUNC,
        Opcode.IN_CONST_SET,
        Opcode.LD_CHAR,
        Opcode.LD_ROW_OF_CID,
        Opcode.LD_CID_OF_ROW,
        Opcode.LD_HOUR,
        Opcode.LD_MIN,
        Opcode.LD_DOW,
        Opcode.LD_CONST_TBL,
        Opcode.MEMO_PROBE,
        Opcode.TARGET_KNOWN_FALSE,
        Opcode.SCAN_TIER,
        Opcode.RNG_RANDBELOW,
    )
)


class CodecError(ValueError):
    """Raised when binary or JSON program decoding encounters invalid data."""


class WireWriter:
    """Little-endian ERAR binary writer."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def u8(self, v: int) -> None:
        self.buf.extend(_U8.pack(v))

    def u32(self, v: int) -> None:
        self.buf.extend(_U32.pack(v))

    def i64(self, v: int) -> None:
        self.buf.extend(_I64.pack(v))

    def u64(self, v: int) -> None:
        self.buf.extend(_U64.pack(v & _MASK64))

    def f64(self, v: float) -> None:
        self.buf.extend(_F64.pack(v))

    def text(self, s: str) -> None:
        raw = s.encode("utf-8")
        self.u32(len(raw))
        self.buf.extend(raw)

    def u32_slice(self, items: Sequence[int]) -> None:
        self.u32(len(items))
        for item in items:
            self.u32(item)

    def i64_slice(self, items: Sequence[int]) -> None:
        self.u32(len(items))
        for item in items:
            self.i64(item)

    def f64_slice(self, items: Sequence[float]) -> None:
        self.u32(len(items))
        for item in items:
            self.f64(item)

    def mask(self, m: PremiseMask) -> None:
        self.buf.extend(_MASK.pack(m[0], m[1], m[2], m[3]))

    def mask_slice(self, items: Sequence[PremiseMask]) -> None:
        self.u32(len(items))
        for m in items:
            self.mask(m)

    def opt_u32(self, v: int | None) -> None:
        self.u8(0 if v is None else 1)
        self.u32(0 if v is None else v)

    def opt_i64(self, v: int | None) -> None:
        self.u8(0 if v is None else 1)
        self.i64(0 if v is None else v)


class WireReader:
    """Bounds-checked little-endian ERAR binary reader."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise CodecError("unexpected EOF while decoding ERAR program")
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        return int(_U8.unpack(self.take(1))[0])

    def u32(self) -> int:
        return int(_U32.unpack(self.take(4))[0])

    def i64(self) -> int:
        return int(_I64.unpack(self.take(8))[0])

    def u64(self) -> int:
        return int(_U64.unpack(self.take(8))[0])

    def f64(self) -> float:
        return float(_F64.unpack(self.take(8))[0])

    def count(self, limit: int, label: str) -> int:
        n = self.u32()
        if n > limit:
            raise CodecError(f"section {label} count {n} exceeds {limit}")
        return n

    def text(self) -> str:
        raw = self.take(self.count(_MAX_STRING_BYTES, "string"))
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CodecError("invalid UTF-8 in function name") from exc

    def u32_vec(self, limit: int = MAX_SECTION_ITEMS) -> tuple[int, ...]:
        n = self.count(limit, "u32 vec")
        raw = self.take(n * 4)
        return tuple(int(v[0]) for v in _U32.iter_unpack(raw))

    def i64_vec(self, limit: int = MAX_SECTION_ITEMS) -> tuple[int, ...]:
        n = self.count(limit, "i64 vec")
        raw = self.take(n * 8)
        return tuple(int(v[0]) for v in _I64.iter_unpack(raw))

    def f64_vec(self, limit: int = MAX_SECTION_ITEMS) -> tuple[float, ...]:
        n = self.count(limit, "f64 vec")
        raw = self.take(n * 8)
        return tuple(float(v[0]) for v in _F64.iter_unpack(raw))

    def mask(self) -> PremiseMask:
        w0, w1, w2, w3 = _MASK.unpack(self.take(32))
        return (int(w0), int(w1), int(w2), int(w3))

    def mask_vec(
        self, limit: int = MAX_SECTION_ITEMS
    ) -> tuple[PremiseMask, ...]:
        n = self.count(limit, "mask vec")
        if n * 32 > self.remaining():
            raise CodecError("unexpected EOF while decoding mask vector")
        return tuple(self.mask() for _ in range(n))

    def opt_u32(self) -> int | None:
        present = self.u8()
        val = self.u32()
        return val if present != 0 else None

    def opt_i64(self) -> int | None:
        present = self.u8()
        val = self.i64()
        return val if present != 0 else None


def _check_reg(index: int, reg: int) -> None:
    if reg >= MAX_REGS:
        raise CodecError(f"register {reg} out of range at instruction {index}")


def validate_instr(index: int, ins: Instr) -> None:
    """Validate register operands of a single instruction against MAX_REGS."""
    op = ins.op
    if op in _NO_REG_OPS:
        return
    if op in _DST_ONLY_OPS:
        _check_reg(index, ins.dst)
    elif op in _A_ONLY_OPS:
        _check_reg(index, ins.a)
    elif op in _DST_A_OPS:
        _check_reg(index, ins.dst)
        _check_reg(index, ins.a)
    elif op is Opcode.ST_CHAR:
        _check_reg(index, ins.a)
        _check_reg(index, ins.b)
    elif op in (Opcode.CALL_RULE, Opcode.CALLPY):
        _check_reg(index, ins.dst)
        if ins.a + ins.b > MAX_REGS:
            raise CodecError(f"arg block out of range at instruction {index}")
    elif op is Opcode.EMIT:
        if ins.a + ins.b > MAX_REGS:
            raise CodecError(f"emit block out of range at instruction {index}")
    else:
        _check_reg(index, ins.dst)
        _check_reg(index, ins.a)
        _check_reg(index, ins.b)


def validate_program(program: ProgramArtifact) -> None:
    """Validate structural invariants matching erark_vm::VmProgram::validate."""
    if program.format_version != PROGRAM_FORMAT_VERSION:
        raise CodecError(f"unsupported format_version {program.format_version}")
    if program.abi_version != ABI_VERSION:
        raise CodecError(f"unsupported abi_version {program.abi_version}")
    cal = program.calendar
    if (
        cal.mins_per_hour <= 0
        or cal.hours_per_day <= 0
        or cal.days_per_week <= 0
        or cal.mins_per_hour * cal.hours_per_day > _I64_MAX
    ):
        raise CodecError("calendar divisors must be positive")
    memo = program.memo_tables
    if memo.premise_count > _MAX_MEMO_PREMISES:
        raise CodecError("memo premise_count exceeds 256")
    if memo.mins_per_hour <= 0 or memo.mins_per_day <= 0:
        raise CodecError("memo calendar divisors must be positive")
    for s in program.const_pool.int_sets:
        if any(s[i] > s[i + 1] for i in range(len(s) - 1)):
            raise CodecError("const set must be sorted")
    rw = memo.room_watched_cols
    if any(rw[i] > rw[i + 1] for i in range(len(rw) - 1)):
        raise CodecError("room_watched_cols must be sorted")
    for fn in program.functions:
        if fn.reg_count > MAX_REGS or fn.arg_count > fn.reg_count:
            raise CodecError(f"invalid register counts for {fn.name}")
        for idx, ins in enumerate(fn.instructions):
            validate_instr(idx, ins)
    fn_count = len(program.functions)
    for prem in program.premises:
        if prem.fn_id != NO_COMPILED_FN and prem.fn_id >= fn_count:
            raise CodecError("premise fn_id out of bounds")
    prem_count = len(program.premises)
    for tgt in program.targets:
        if any(pid >= prem_count for pid in tgt.premise_ids):
            raise CodecError("target premise_id out of bounds")
    tgt_count = len(program.targets)
    for tier in program.tiers:
        if any(tidx >= tgt_count for tidx in tier.target_indices):
            raise CodecError("tier target index out of bounds")
