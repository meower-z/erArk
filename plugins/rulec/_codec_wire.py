"""底层 ERAR 二进制读写原语与虚拟机程序结构合法性校验器。"""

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
    """二进制或 JSON 编解码遇到格式错误或结构越界时抛出的异常。"""


class WireWriter:
    """小端序 ERAR 二进制流写入器。"""

    def __init__(self) -> None:
        """初始化空字节缓冲区。"""
        self.buf = bytearray()

    def u8(self, v: int) -> None:
        """写入单个无符号 8 位整数。"""
        self.buf.extend(_U8.pack(v))

    def u32(self, v: int) -> None:
        """写入小端序无符号 32 位整数。"""
        self.buf.extend(_U32.pack(v))

    def i64(self, v: int) -> None:
        """写入小端序有符号 64 位整数。"""
        self.buf.extend(_I64.pack(v))

    def u64(self, v: int) -> None:
        """写入小端序无符号 64 位整数。"""
        self.buf.extend(_U64.pack(v & _MASK64))

    def f64(self, v: float) -> None:
        """写入 IEEE-754 小端序双精度浮点数。"""
        self.buf.extend(_F64.pack(v))

    def text(self, s: str) -> None:
        """写入带 32 位字节长度前缀的 UTF-8 字符串。"""
        raw = s.encode("utf-8")
        self.u32(len(raw))
        self.buf.extend(raw)

    def u32_slice(self, items: Sequence[int]) -> None:
        """写入带长度前缀的无符号 32 位整数切片。"""
        self.u32(len(items))
        for item in items:
            self.u32(item)

    def i64_slice(self, items: Sequence[int]) -> None:
        """写入带长度前缀的有符号 64 位整数切片。"""
        self.u32(len(items))
        for item in items:
            self.i64(item)

    def f64_slice(self, items: Sequence[float]) -> None:
        """写入带长度前缀的双精度浮点切片。"""
        self.u32(len(items))
        for item in items:
            self.f64(item)

    def mask(self, m: PremiseMask) -> None:
        """写入 4x64 位前提失效掩码。"""
        self.buf.extend(_MASK.pack(m[0], m[1], m[2], m[3]))

    def mask_slice(self, items: Sequence[PremiseMask]) -> None:
        """写入带长度前缀的前提掩码切片。"""
        self.u32(len(items))
        for m in items:
            self.mask(m)

    def opt_u32(self, v: int | None) -> None:
        """写入带 1 字节存在标志的可选无符号 32 位整数。"""
        self.u8(0 if v is None else 1)
        self.u32(0 if v is None else v)

    def opt_i64(self, v: int | None) -> None:
        """写入带 1 字节存在标志的可选有符号 64 位整数。"""
        self.u8(0 if v is None else 1)
        self.i64(0 if v is None else v)


class WireReader:
    """带严格边界校验的小端序 ERAR 二进制流读取器。"""

    def __init__(self, data: bytes) -> None:
        """绑定输入字节串并复位读取偏移。"""
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        """返回尚未读取的剩余字节数。"""
        return len(self.data) - self.pos

    def take(self, n: int) -> bytes:
        """消费并返回接下来的 n 个字节，不足时抛出 CodecError。"""
        if n < 0 or self.pos + n > len(self.data):
            raise CodecError("unexpected EOF while decoding ERAR program")
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        """读取单个无符号 8 位整数。"""
        return int(_U8.unpack(self.take(1))[0])

    def u32(self) -> int:
        """读取小端序无符号 32 位整数。"""
        return int(_U32.unpack(self.take(4))[0])

    def i64(self) -> int:
        """读取小端序有符号 64 位整数。"""
        return int(_I64.unpack(self.take(8))[0])

    def u64(self) -> int:
        """读取小端序无符号 64 位整数。"""
        return int(_U64.unpack(self.take(8))[0])

    def f64(self) -> float:
        """读取小端序 IEEE-754 双精度浮点数。"""
        return float(_F64.unpack(self.take(8))[0])

    def count(self, limit: int, label: str) -> int:
        """读取分区元素计数并校验不超过防御性上限。"""
        n = self.u32()
        if n > limit:
            raise CodecError(f"section {label} count {n} exceeds {limit}")
        return n

    def text(self) -> str:
        """读取带长度前缀的 UTF-8 字符串并校验编码合法。"""
        raw = self.take(self.count(_MAX_STRING_BYTES, "string"))
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CodecError("invalid UTF-8 in function name") from exc

    def u32_vec(self, limit: int = MAX_SECTION_ITEMS) -> tuple[int, ...]:
        """读取无符号 32 位整数序列。"""
        n = self.count(limit, "u32 vec")
        raw = self.take(n * 4)
        return tuple(int(v[0]) for v in _U32.iter_unpack(raw))

    def i64_vec(self, limit: int = MAX_SECTION_ITEMS) -> tuple[int, ...]:
        """读取有符号 64 位整数序列。"""
        n = self.count(limit, "i64 vec")
        raw = self.take(n * 8)
        return tuple(int(v[0]) for v in _I64.iter_unpack(raw))

    def f64_vec(self, limit: int = MAX_SECTION_ITEMS) -> tuple[float, ...]:
        """读取双精度浮点数序列。"""
        n = self.count(limit, "f64 vec")
        raw = self.take(n * 8)
        return tuple(float(v[0]) for v in _F64.iter_unpack(raw))

    def mask(self) -> PremiseMask:
        """读取单个 4x64 位前提失效掩码。"""
        w0, w1, w2, w3 = _MASK.unpack(self.take(32))
        return (int(w0), int(w1), int(w2), int(w3))

    def mask_vec(
        self, limit: int = MAX_SECTION_ITEMS
    ) -> tuple[PremiseMask, ...]:
        """读取前提失效掩码序列。"""
        n = self.count(limit, "mask vec")
        if n * 32 > self.remaining():
            raise CodecError("unexpected EOF while decoding mask vector")
        return tuple(self.mask() for _ in range(n))

    def opt_u32(self) -> int | None:
        """读取可选无符号 32 位整数。"""
        present = self.u8()
        val = self.u32()
        return val if present != 0 else None

    def opt_i64(self) -> int | None:
        """读取可选有符号 64 位整数。"""
        present = self.u8()
        val = self.i64()
        return val if present != 0 else None


def _check_reg(index: int, reg: int, reg_limit: int) -> None:
    """校验单个寄存器操作数位于 0..reg_limit 范围内。"""
    if reg < 0 or reg >= reg_limit:
        raise CodecError(
            f"register {reg} out of range (limit {reg_limit}) at instr {index}"
        )


def validate_instr(index: int, ins: Instr, reg_limit: int = MAX_REGS) -> None:
    """校验单条指令的所有寄存器操作数不超过给定寄存器上限。"""
    op = ins.op
    if op in _NO_REG_OPS:
        return
    if op in _DST_ONLY_OPS:
        _check_reg(index, ins.dst, reg_limit)
    elif op in _A_ONLY_OPS:
        _check_reg(index, ins.a, reg_limit)
    elif op in _DST_A_OPS:
        _check_reg(index, ins.dst, reg_limit)
        _check_reg(index, ins.a, reg_limit)
    elif op is Opcode.ST_CHAR:
        _check_reg(index, ins.a, reg_limit)
        _check_reg(index, ins.b, reg_limit)
    elif op in (Opcode.CALL_RULE, Opcode.CALLPY):
        _check_reg(index, ins.dst, reg_limit)
        if ins.a + ins.b > reg_limit:
            raise CodecError(f"arg block out of range at instruction {index}")
    elif op is Opcode.EMIT:
        if ins.a + ins.b > reg_limit:
            raise CodecError(f"emit block out of range at instruction {index}")
    else:
        _check_reg(index, ins.dst, reg_limit)
        _check_reg(index, ins.a, reg_limit)
        _check_reg(index, ins.b, reg_limit)


def _validate_instr_targets(
    idx: int,
    ins: Instr,
    code_len: int,
    fn_count: int,
    program: ProgramArtifact,
) -> None:
    """校验跳转目标、常量池下标、被调函数编号与比较谓词立即数越界。"""
    op = ins.op
    cp = program.const_pool
    if op in (Opcode.JMP, Opcode.JZ, Opcode.JNZ):
        target = idx + 1 + ins.imm
        if target < 0 or target >= code_len:
            raise CodecError(
                f"jump target {target} out of 0..{code_len} at instr {idx}"
            )
    elif op is Opcode.LDC:
        if ins.imm < 0 or ins.imm >= len(cp.ints):
            raise CodecError(f"LDC index {ins.imm} out of bounds at {idx}")
    elif op is Opcode.LDF64:
        if ins.imm < 0 or ins.imm >= len(cp.floats):
            raise CodecError(f"LDF64 index {ins.imm} out of bounds at {idx}")
    elif op is Opcode.IN_CONST_SET:
        if ins.imm < 0 or ins.imm >= len(cp.int_sets):
            raise CodecError(
                f"IN_CONST_SET index {ins.imm} out of bounds at {idx}"
            )
    elif op is Opcode.LD_CONST_TBL:
        if ins.imm < 0 or ins.imm >= len(cp.const_tables):
            raise CodecError(
                f"LD_CONST_TBL index {ins.imm} out of bounds at {idx}"
            )
    elif op is Opcode.CALL_RULE:
        if ins.imm < 0 or ins.imm >= fn_count:
            raise CodecError(
                f"CALL_RULE fn_id {ins.imm} out of bounds at {idx}"
            )
    elif op in (Opcode.FX_CMP_INT, Opcode.FX_CMP_FX):
        if not (0 <= ins.imm <= 6):
            raise CodecError(f"invalid CmpOp {ins.imm} at {idx}")


def validate_program(program: ProgramArtifact) -> None:
    """校验程序产物的所有版本、非负计数、寄存器、跳转与常量池不变量。"""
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
    if memo.premise_count < 0 or memo.premise_count > _MAX_MEMO_PREMISES:
        raise CodecError("memo premise_count out of 0..256")
    if memo.mins_per_hour <= 0 or memo.mins_per_day <= 0:
        raise CodecError("memo calendar divisors must be positive")
    for s in program.const_pool.int_sets:
        if any(s[i] > s[i + 1] for i in range(len(s) - 1)):
            raise CodecError("const set must be sorted")
    rw = memo.room_watched_cols
    if any(rw[i] > rw[i + 1] for i in range(len(rw) - 1)):
        raise CodecError("room_watched_cols must be sorted")
    fn_count = len(program.functions)
    for fn in program.functions:
        if (
            fn.fn_id < 0
            or fn.arg_count < 0
            or fn.reg_count < 0
            or fn.py_fn_id < 0
            or fn.reg_count > MAX_REGS
            or fn.arg_count > fn.reg_count
        ):
            raise CodecError(f"invalid counts for {fn.name}")
        code_len = len(fn.instructions)
        for idx, ins in enumerate(fn.instructions):
            validate_instr(idx, ins, fn.reg_count)
            _validate_instr_targets(idx, ins, code_len, fn_count, program)
    for prem in program.premises:
        if prem.prem_id < 0 or prem.py_fn_id < 0:
            raise CodecError("negative premise descriptor count")
        if prem.fn_id != NO_COMPILED_FN and (
            prem.fn_id < 0 or prem.fn_id >= fn_count
        ):
            raise CodecError("premise fn_id out of bounds")
    prem_count = len(program.premises)
    for tgt in program.targets:
        if tgt.target_id < 0 or tgt.sort_rank < 0:
            raise CodecError("negative target descriptor count")
        if any(pid < 0 or pid >= prem_count for pid in tgt.premise_ids):
            raise CodecError("target premise_id out of bounds")
    tgt_count = len(program.targets)
    for tier in program.tiers:
        if tier.tier_id < 0:
            raise CodecError("negative tier_id")
        if any(tidx < 0 or tidx >= tgt_count for tidx in tier.target_indices):
            raise CodecError("tier target index out of bounds")
