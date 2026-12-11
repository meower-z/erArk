"""领域无关的 64 位寄存器虚拟机指令集、指令打包与产物定义。"""

from dataclasses import dataclass
from enum import IntEnum
import struct

from plugins.rulec._ir_types import (
    ABI_VERSION,
    CalendarConfig,
    ConstPool,
    DepClass,
    EMPTY_MASK,
    EMPTY_READ_SET,
    FuncFingerprint,
    MemoInvalidationTables,
    NUM_SCALE,
    PROGRAM_FORMAT_VERSION,
    PremiseDesc,
    PremiseMask,
    PyEscapeSpec,
    ReadSet,
    RowOrigin,
    SinkSpec,
    TargetSpec,
    TierSpec,
    ValType,
)

MAGIC: bytes = b"ERAR"
MAX_REGS: int = 64
NO_COMPILED_FN: int = 0xFFFFFFFF

COL_ABSENT: int = 0
COL_INLINE: int = 1
COL_SPILLED: int = 2

_INSTR_STRUCT = struct.Struct("<BBBBi")
_I32_MIN = -(1 << 31)
_I32_MAX = (1 << 31) - 1

__all__ = [
    "ABI_VERSION",
    "COL_ABSENT",
    "COL_INLINE",
    "COL_SPILLED",
    "CalendarConfig",
    "CmpOp",
    "ConstPool",
    "DepClass",
    "EMPTY_MASK",
    "EMPTY_READ_SET",
    "FuncFingerprint",
    "FuncIR",
    "Instr",
    "MAGIC",
    "MAX_REGS",
    "MemoInvalidationTables",
    "NO_COMPILED_FN",
    "NUM_SCALE",
    "Opcode",
    "PROGRAM_FORMAT_VERSION",
    "PremiseDesc",
    "PremiseMask",
    "ProgramArtifact",
    "PyEscapeSpec",
    "ReadSet",
    "RowOrigin",
    "SinkSpec",
    "TargetSpec",
    "TierSpec",
    "ValType",
    "YieldReason",
]


class CmpOp(IntEnum):
    """定点数比较指令的比较谓词编码。"""

    EQ = 0
    NE = 1
    LT = 2
    LE = 3
    GT = 4
    GE = 5
    ORD = 6


class Opcode(IntEnum):
    """与 erark_vm 二进制协议严格对齐的 64 位寄存器指令集操作码。"""

    NOP = 0x00
    LDI = 0x01
    LDC = 0x02
    MOV = 0x03
    LDF64 = 0x04
    IADD = 0x10
    ISUB = 0x11
    IMUL = 0x12
    IFLOORDIV = 0x13
    IMOD = 0x14
    INEG = 0x15
    IABS = 0x16
    IMIN = 0x17
    IMAX = 0x18
    IEQ = 0x19
    INE = 0x1A
    ILT = 0x1B
    ILE = 0x1C
    IGT = 0x1D
    IGE = 0x1E
    INOT = 0x1F
    IBOOL = 0x20
    FX_FROM_INT = 0x28
    FX_FLOOR = 0x29
    FX_ADD = 0x2A
    FX_SUB = 0x2B
    FX_MUL = 0x2C
    FX_DIV = 0x2D
    FX_TO_F64 = 0x2E
    FX_CMP_INT = 0x2F
    FX_CMP_FX = 0x30
    FADD = 0x38
    FSUB = 0x39
    FMUL = 0x3A
    FDIV = 0x3B
    FMAX = 0x3C
    FLT = 0x3D
    FLE = 0x3E
    FGT = 0x3F
    FGE = 0x40
    FEQ = 0x41
    I2F = 0x42
    F2I_TRUNC = 0x43
    JMP = 0x48
    JZ = 0x49
    JNZ = 0x4A
    IN_CONST_SET = 0x4B
    CALL_RULE = 0x4C
    RET = 0x4D
    LD_CHAR = 0x58
    LD_GLOBAL = 0x59
    LD_ROW_OF_CID = 0x5A
    LD_CID_OF_ROW = 0x5B
    LD_CLOCK = 0x5C
    LD_HOUR = 0x5D
    LD_MIN = 0x5E
    LD_DOW = 0x5F
    LD_CONST_TBL = 0x60
    ST_CHAR = 0x68
    ST_GLOBAL = 0x69
    DEL_CHAR = 0x6A
    MEMO_PROBE = 0x70
    TARGET_KNOWN_FALSE = 0x71
    SCAN_TIER = 0x72
    RNG_RANDOM = 0x78
    RNG_RANDBELOW = 0x79
    RNG_RANDINT = 0x7A
    RNG_CHOICES_IDX = 0x7B
    CALLPY = 0x80
    EMIT = 0x81
    DEOPT = 0x82


class YieldReason(IntEnum):
    """虚拟机退出、让出与退化回退的显式原因分类。"""

    COMPLETED = 0
    PLAYER_PICK = 1
    OUTBOX_PENDING = 2
    COLD_PHASE = 3
    COLD_CALL_PY = 4
    STRUCTURAL_MUTATION = 5
    DEOPT_OVERFLOW = 6
    DEOPT_SPILL = 7
    DEOPT_TRAP = 8
    MOD_PATCHED = 9
    KEYED_RANDOM_ACTIVE = 10
    STEP_FAILED = 11


@dataclass(frozen=True, slots=True)
class Instr:
    """单条 64 位定宽虚拟机指令（op, dst, a, b, imm32）。"""

    op: Opcode
    dst: int = 0
    a: int = 0
    b: int = 0
    imm: int = 0

    def __post_init__(self) -> None:
        """校验操作码类型、寄存器字节范围与 32 位立即数范围。"""
        if not isinstance(self.op, Opcode):
            raise TypeError(f"op must be Opcode, got {self.op!r}")
        for name, val in (("dst", self.dst), ("a", self.a), ("b", self.b)):
            if type(val) is not int or not (0 <= val <= 255):
                raise ValueError(f"{name} must be u8, got {val!r}")
        if type(self.imm) is not int or not (_I32_MIN <= self.imm <= _I32_MAX):
            raise ValueError(f"imm must be i32, got {self.imm!r}")

    def imm_u32(self) -> int:
        """以无符号 32 位整数解释立即数字段。"""
        return self.imm & 0xFFFFFFFF

    def to_bytes(self) -> bytes:
        """将指令编码为 8 字节小端序字节串。"""
        return _INSTR_STRUCT.pack(
            int(self.op), self.dst, self.a, self.b, self.imm
        )

    def pack(self) -> int:
        """将指令打包为无符号 64 位整数。"""
        return int.from_bytes(self.to_bytes(), "little")

    @classmethod
    def from_bytes(cls, data: bytes) -> "Instr":
        """从 8 字节小端序字节串解码单条指令。"""
        if len(data) != 8:
            raise ValueError(f"expected 8 bytes, got {len(data)}")
        op_code, dst, a, b, imm = _INSTR_STRUCT.unpack(data)
        return cls(Opcode(op_code), dst, a, b, imm)

    @classmethod
    def unpack(cls, word: int) -> "Instr":
        """从无符号 64 位整数解包单条指令。"""
        return cls.from_bytes(word.to_bytes(8, "little"))


@dataclass(frozen=True, slots=True)
class FuncIR:
    """编译后函数的字节码、寄存器预算、调用点与依赖摘要。"""

    fn_id: int
    name: str
    arg_count: int
    reg_count: int
    return_type: ValType
    instructions: tuple[Instr, ...]
    dep_class: DepClass = DepClass.SELF
    read_set: ReadSet = EMPTY_READ_SET
    static_op_cost: int = 0
    callees: tuple[int, ...] = ()
    py_escapes: tuple[int, ...] = ()
    is_cold: bool = False
    blocker: str = ""
    py_fn_id: int = 0
    call_sites: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ProgramArtifact:
    """与 ERAR 二进制协议对齐的自包含规则编译产物。"""

    abi_version: int = ABI_VERSION
    layout_hash: int = 0
    config_hash: int = 0
    num_scale: int = NUM_SCALE
    const_pool: ConstPool = ConstPool()
    functions: tuple[FuncIR, ...] = ()
    format_version: int = PROGRAM_FORMAT_VERSION
    calendar: CalendarConfig = CalendarConfig()
    char_col_defaults: tuple[int, ...] = ()
    global_col_defaults: tuple[int, ...] = ()
    premises: tuple[PremiseDesc, ...] = ()
    targets: tuple[TargetSpec, ...] = ()
    tiers: tuple[TierSpec, ...] = ()
    memo_tables: MemoInvalidationTables = MemoInvalidationTables()
    py_escapes: tuple[PyEscapeSpec, ...] = ()
    sinks: tuple[SinkSpec, ...] = ()
    fingerprints: tuple[FuncFingerprint, ...] = ()
