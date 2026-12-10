"""Domain-free register VM bytecode ISA, IR nodes, and program artifacts."""

from dataclasses import dataclass
from enum import IntEnum
import struct

MAGIC: bytes = b"ERAR"
ABI_VERSION: int = 1
NUM_SCALE: int = 10_000
MAX_REGS: int = 64

COL_ABSENT: int = 0
COL_INLINE: int = 1
COL_SPILLED: int = 2

_INSTR_STRUCT = struct.Struct("<BBBBi")
_I32_MIN = -(1 << 31)
_I32_MAX = (1 << 31) - 1


class ValType(IntEnum):
    """Static register value representation tags."""

    INT = 0
    BOOL = 1
    NUM = 2
    F64 = 3
    ENUM = 4
    ROW = 5


class CmpOp(IntEnum):
    """Comparison predicate codes for fixed-point comparison opcodes."""

    EQ = 0
    NE = 1
    LT = 2
    LE = 3
    GT = 4
    GE = 5


class Opcode(IntEnum):
    """Fixed-width 64-bit register VM opcode set."""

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

    FX_FROM_INT = 0x30
    FX_FLOOR = 0x31
    FX_ADD = 0x32
    FX_SUB = 0x33
    FX_MUL = 0x34
    FX_DIV = 0x35
    FX_TO_F64 = 0x36
    FX_CMP_INT = 0x37
    FX_CMP_FX = 0x38

    FADD = 0x40
    FSUB = 0x41
    FMUL = 0x42
    FDIV = 0x43
    FMAX = 0x44
    FLT = 0x45
    FLE = 0x46
    FGT = 0x47
    FGE = 0x48
    FEQ = 0x49
    I2F = 0x4A
    F2I_TRUNC = 0x4B
    FNEG = 0x4C
    FABS = 0x4D
    FMIN = 0x4E
    FNE = 0x4F

    JMP = 0x50
    JZ = 0x51
    JNZ = 0x52
    IN_CONST_SET = 0x53
    CALL_RULE = 0x54
    RET = 0x55

    LD_CHAR = 0x60
    LD_GLOBAL = 0x61
    LD_ROW_OF_CID = 0x62
    LD_CID_OF_ROW = 0x63
    LD_CLOCK = 0x64
    LD_HOUR = 0x65
    LD_MIN = 0x66
    LD_DOW = 0x67
    LD_CONST_TBL = 0x68
    READ_FAM_INT = 0x69

    ST_CHAR = 0x70
    ST_GLOBAL = 0x71
    DEL_CHAR = 0x72

    MEMO_PROBE = 0x80
    TARGET_KNOWN_FALSE = 0x81
    SCAN_TIER = 0x82

    RNG_RANDOM = 0x90
    RNG_RANDBELOW = 0x91
    RNG_RANDINT = 0x92
    RNG_CHOICES_IDX = 0x93

    CALLPY = 0xA0
    EMIT = 0xA1
    DEOPT = 0xA2


class YieldReason(IntEnum):
    """Explicit VM yield and deoptimization taxonomy."""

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


class DepClass(IntEnum):
    """Four-class premise memo dependency classification plus uncacheable."""

    GLOBAL = 0
    SELF = 1
    PAIR = 2
    ROOM = 3
    UNCACHEABLE = 4


@dataclass(frozen=True, slots=True)
class Instr:
    """Single 64-bit packed VM instruction (op, dst, a, b, imm32)."""

    op: Opcode
    dst: int = 0
    a: int = 0
    b: int = 0
    imm: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.op, Opcode):
            raise TypeError(f"op must be Opcode, got {self.op!r}")
        for name, val in (("dst", self.dst), ("a", self.a), ("b", self.b)):
            if type(val) is not int or not (0 <= val <= 255):
                raise ValueError(f"{name} must be u8, got {val!r}")
        if type(self.imm) is not int or not (_I32_MIN <= self.imm <= _I32_MAX):
            raise ValueError(f"imm must be i32, got {self.imm!r}")

    def to_bytes(self) -> bytes:
        """Encode this instruction as 8 little-endian bytes."""
        return _INSTR_STRUCT.pack(
            int(self.op), self.dst, self.a, self.b, self.imm
        )

    def pack(self) -> int:
        """Pack this instruction into an unsigned 64-bit integer word."""
        return int.from_bytes(self.to_bytes(), "little")

    @classmethod
    def from_bytes(cls, data: bytes) -> "Instr":
        """Decode an instruction from 8 little-endian bytes."""
        if len(data) != 8:
            raise ValueError(f"expected 8 bytes, got {len(data)}")
        op_code, dst, a, b, imm = _INSTR_STRUCT.unpack(data)
        return cls(Opcode(op_code), dst, a, b, imm)

    @classmethod
    def unpack(cls, word: int) -> "Instr":
        """Unpack an instruction from an unsigned 64-bit integer word."""
        return cls.from_bytes(word.to_bytes(8, "little"))


@dataclass(frozen=True, slots=True)
class ReadSet:
    """Static state read summary used for memo invalidation."""

    self_cols: frozenset[int] = frozenset()
    global_cols: frozenset[int] = frozenset()
    player_cols: frozenset[int] = frozenset()
    ref_cols: frozenset[int] = frozenset()
    room_cols: frozenset[int] = frozenset()
    clock_min: bool = False
    clock_hour: bool = False
    clock_day: bool = False
    reads_room: bool = False
    uses_rng: bool = False
    has_untracked_escape: bool = False
    scans_roster: bool = False

    def union(self, other: "ReadSet") -> "ReadSet":
        """Return the sound union of two static read sets."""
        return ReadSet(
            self_cols=self.self_cols | other.self_cols,
            global_cols=self.global_cols | other.global_cols,
            player_cols=self.player_cols | other.player_cols,
            ref_cols=self.ref_cols | other.ref_cols,
            room_cols=self.room_cols | other.room_cols,
            clock_min=self.clock_min or other.clock_min,
            clock_hour=self.clock_hour or other.clock_hour,
            clock_day=self.clock_day or other.clock_day,
            reads_room=self.reads_room or other.reads_room,
            uses_rng=self.uses_rng or other.uses_rng,
            has_untracked_escape=(
                self.has_untracked_escape or other.has_untracked_escape
            ),
            scans_roster=self.scans_roster or other.scans_roster,
        )


EMPTY_READ_SET: ReadSet = ReadSet()


@dataclass(frozen=True, slots=True)
class ConstPool:
    """Immutable constant pools shared across compiled functions."""

    ints: tuple[int, ...] = ()
    floats: tuple[float, ...] = ()
    symbols: tuple[str, ...] = ()
    int_sets: tuple[tuple[int, ...], ...] = ()
    const_tables: tuple[tuple[int, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class FuncIR:
    """Compiled function bytecode, register budget, and dependency data."""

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


@dataclass(frozen=True, slots=True)
class TargetSpec:
    """Compiled candidate entry within a priority tier."""

    target_id: int
    state_machine_id: int
    premise_ids: tuple[int, ...]
    req_mask: tuple[int, int, int, int] = (0, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class TierSpec:
    """Priority tier specification for native target cascade scanning."""

    tier_index: int
    first_only: bool
    threshold: int
    targets: tuple[TargetSpec, ...]


@dataclass(frozen=True, slots=True)
class PyEscapeSpec:
    """Registered read-only Python escape callable descriptor."""

    py_fn_id: int
    qualname: str
    read_only: bool = True
    read_set: ReadSet | None = None


@dataclass(frozen=True, slots=True)
class SinkSpec:
    """Registered outbox sink descriptor for EMIT instructions."""

    sink_id: int
    name: str
    arg_count: int


@dataclass(frozen=True, slots=True)
class FuncFingerprint:
    """Canonical SHA-256 code fingerprint and binding target for a rule."""

    fn_id: int
    module_name: str
    attr_name: str
    registry_key: str
    code_sha256: bytes

    def hex_digest(self) -> str:
        """Return lowercase hex encoding of code_sha256."""
        return self.code_sha256.hex()


@dataclass(frozen=True, slots=True)
class ProgramArtifact:
    """Self-contained compiled rulebook artifact for binary/JSON transport."""

    abi_version: int
    layout_hash: int
    config_hash: int
    num_scale: int
    const_pool: ConstPool
    functions: tuple[FuncIR, ...]
    tiers: tuple[TierSpec, ...] = ()
    py_escapes: tuple[PyEscapeSpec, ...] = ()
    sinks: tuple[SinkSpec, ...] = ()
    fingerprints: tuple[FuncFingerprint, ...] = ()
    premise_fn_ids: tuple[int, ...] = ()
