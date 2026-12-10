//! Fixed-width 64-bit register VM bytecode ISA.
//!
//! Each instruction packs `(op: u8, dst: u8, a: u8, b: u8, imm: i32)` into a single `u64`:
//! - bits `0..8`: opcode (`op`)
//! - bits `8..16`: destination register (`dst`, `0..64`)
//! - bits `16..24`: source register A / arg base (`a`, `0..64`)
//! - bits `24..32`: source register B / arg count / flag (`b`)
//! - bits `32..64`: signed 32-bit immediate (`imm`) or unsigned index (`imm_u32`)
//!
//! Branch offsets (`Jmp`, `Jz`, `Jnz`) are PC-relative to the instruction **after** the branch
//! (so `imm == 0` falls through to the next instruction, `imm == 1` skips 1 instruction, and
//! `imm == -1` jumps back to the branch instruction itself).

/// Comparison predicate encoded in `imm` for `FxCmpInt` and `FxCmpFx`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum CmpOp {
    Eq = 0,
    Ne = 1,
    Lt = 2,
    Le = 3,
    Gt = 4,
    Ge = 5,
    /// Three-way ordering returning `-1`, `0`, or `1`.
    Ord = 6,
}

impl CmpOp {
    /// Decode comparison kind from an immediate value.
    pub const fn from_i32(raw: i32) -> Option<Self> {
        match raw {
            0 => Some(Self::Eq),
            1 => Some(Self::Ne),
            2 => Some(Self::Lt),
            3 => Some(Self::Le),
            4 => Some(Self::Gt),
            5 => Some(Self::Ge),
            6 => Some(Self::Ord),
            _ => None,
        }
    }

    /// Evaluate a `std::cmp::Ordering` according to this comparison operator.
    #[inline]
    pub const fn eval(self, ord: std::cmp::Ordering) -> i64 {
        match self {
            Self::Eq => matches!(ord, std::cmp::Ordering::Equal) as i64,
            Self::Ne => (!matches!(ord, std::cmp::Ordering::Equal)) as i64,
            Self::Lt => matches!(ord, std::cmp::Ordering::Less) as i64,
            Self::Le => (!matches!(ord, std::cmp::Ordering::Greater)) as i64,
            Self::Gt => matches!(ord, std::cmp::Ordering::Greater) as i64,
            Self::Ge => (!matches!(ord, std::cmp::Ordering::Less)) as i64,
            Self::Ord => match ord {
                std::cmp::Ordering::Less => -1,
                std::cmp::Ordering::Equal => 0,
                std::cmp::Ordering::Greater => 1,
            },
        }
    }
}

/// Complete domain-free VM opcode table matching `s2_rulec_vm_plan.md` §2.3.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum Opcode {
    // --- Constants & Moves ---
    Nop = 0x00,
    Ldi = 0x01,
    Ldc = 0x02,
    Mov = 0x03,
    Ldf64 = 0x04,

    // --- Integer (i64) ---
    IAdd = 0x10,
    ISub = 0x11,
    IMul = 0x12,
    IFloorDiv = 0x13,
    IMod = 0x14,
    INeg = 0x15,
    IAbs = 0x16,
    IMin = 0x17,
    IMax = 0x18,
    IEq = 0x19,
    INe = 0x1A,
    ILt = 0x1B,
    ILe = 0x1C,
    IGt = 0x1D,
    IGe = 0x1E,
    INot = 0x1F,
    IBool = 0x20,

    // --- Fixed-Point (NUM_SCALE = 10_000) ---
    FxFromInt = 0x28,
    FxFloor = 0x29,
    FxAdd = 0x2A,
    FxSub = 0x2B,
    FxMul = 0x2C,
    FxDiv = 0x2D,
    FxToF64 = 0x2E,
    FxCmpInt = 0x2F,
    FxCmpFx = 0x30,

    // --- Float (f64, bit-cast in i64 registers) ---
    FAdd = 0x38,
    FSub = 0x39,
    FMul = 0x3A,
    FDiv = 0x3B,
    FMax = 0x3C,
    FLt = 0x3D,
    FLe = 0x3E,
    FGt = 0x3F,
    FGe = 0x40,
    FEq = 0x41,
    I2F = 0x42,
    F2ITrunc = 0x43,

    // --- Control Flow ---
    Jmp = 0x48,
    Jz = 0x49,
    Jnz = 0x4A,
    InConstSet = 0x4B,
    CallRule = 0x4C,
    Ret = 0x4D,

    // --- World Reads (Zero-Copy) ---
    LdChar = 0x58,
    LdGlobal = 0x59,
    LdRowOfCid = 0x5A,
    LdCidOfRow = 0x5B,
    LdClock = 0x5C,
    LdHour = 0x5D,
    LdMin = 0x5E,
    LdDow = 0x5F,
    LdConstTbl = 0x60,

    // --- World Writes (Read-Write Phases) ---
    StChar = 0x68,
    StGlobal = 0x69,
    DelChar = 0x6A,

    // --- Memo & Tier Cascade ---
    MemoProbe = 0x70,
    TargetKnownFalse = 0x71,
    ScanTier = 0x72,

    // --- RNG (CPython 3.12 MT19937) ---
    RngRandom = 0x78,
    RngRandBelow = 0x79,
    RngRandInt = 0x7A,
    RngChoicesIdx = 0x7B,

    // --- Escapes & Sinks ---
    CallPy = 0x80,
    Emit = 0x81,
    Deopt = 0x82,
}

impl Opcode {
    /// Decode an opcode byte; returns `None` for unassigned bytes.
    pub const fn from_u8(raw: u8) -> Option<Self> {
        match raw {
            0x00 => Some(Self::Nop),
            0x01 => Some(Self::Ldi),
            0x02 => Some(Self::Ldc),
            0x03 => Some(Self::Mov),
            0x04 => Some(Self::Ldf64),

            0x10 => Some(Self::IAdd),
            0x11 => Some(Self::ISub),
            0x12 => Some(Self::IMul),
            0x13 => Some(Self::IFloorDiv),
            0x14 => Some(Self::IMod),
            0x15 => Some(Self::INeg),
            0x16 => Some(Self::IAbs),
            0x17 => Some(Self::IMin),
            0x18 => Some(Self::IMax),
            0x19 => Some(Self::IEq),
            0x1A => Some(Self::INe),
            0x1B => Some(Self::ILt),
            0x1C => Some(Self::ILe),
            0x1D => Some(Self::IGt),
            0x1E => Some(Self::IGe),
            0x1F => Some(Self::INot),
            0x20 => Some(Self::IBool),

            0x28 => Some(Self::FxFromInt),
            0x29 => Some(Self::FxFloor),
            0x2A => Some(Self::FxAdd),
            0x2B => Some(Self::FxSub),
            0x2C => Some(Self::FxMul),
            0x2D => Some(Self::FxDiv),
            0x2E => Some(Self::FxToF64),
            0x2F => Some(Self::FxCmpInt),
            0x30 => Some(Self::FxCmpFx),

            0x38 => Some(Self::FAdd),
            0x39 => Some(Self::FSub),
            0x3A => Some(Self::FMul),
            0x3B => Some(Self::FDiv),
            0x3C => Some(Self::FMax),
            0x3D => Some(Self::FLt),
            0x3E => Some(Self::FLe),
            0x3F => Some(Self::FGt),
            0x40 => Some(Self::FGe),
            0x41 => Some(Self::FEq),
            0x42 => Some(Self::I2F),
            0x43 => Some(Self::F2ITrunc),

            0x48 => Some(Self::Jmp),
            0x49 => Some(Self::Jz),
            0x4A => Some(Self::Jnz),
            0x4B => Some(Self::InConstSet),
            0x4C => Some(Self::CallRule),
            0x4D => Some(Self::Ret),

            0x58 => Some(Self::LdChar),
            0x59 => Some(Self::LdGlobal),
            0x5A => Some(Self::LdRowOfCid),
            0x5B => Some(Self::LdCidOfRow),
            0x5C => Some(Self::LdClock),
            0x5D => Some(Self::LdHour),
            0x5E => Some(Self::LdMin),
            0x5F => Some(Self::LdDow),
            0x60 => Some(Self::LdConstTbl),

            0x68 => Some(Self::StChar),
            0x69 => Some(Self::StGlobal),
            0x6A => Some(Self::DelChar),

            0x70 => Some(Self::MemoProbe),
            0x71 => Some(Self::TargetKnownFalse),
            0x72 => Some(Self::ScanTier),

            0x78 => Some(Self::RngRandom),
            0x79 => Some(Self::RngRandBelow),
            0x7A => Some(Self::RngRandInt),
            0x7B => Some(Self::RngChoicesIdx),

            0x80 => Some(Self::CallPy),
            0x81 => Some(Self::Emit),
            0x82 => Some(Self::Deopt),

            _ => None,
        }
    }
}

/// Packed 64-bit bytecode instruction word.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[repr(transparent)]
pub struct Instr(pub u64);

impl Instr {
    /// Pack raw fields `(op, dst, a, b, imm)` into a 64-bit instruction word.
    #[inline]
    pub const fn from_raw(op: u8, dst: u8, a: u8, b: u8, imm: i32) -> Self {
        let lo = (op as u64) | ((dst as u64) << 8) | ((a as u64) << 16) | ((b as u64) << 24);
        let hi = (imm as u32 as u64) << 32;
        Self(lo | hi)
    }

    /// Pack a typed `Opcode` with `(dst, a, b, imm)`.
    #[inline]
    pub const fn new(op: Opcode, dst: u8, a: u8, b: u8, imm: i32) -> Self {
        Self::from_raw(op as u8, dst, a, b, imm)
    }

    /// Pack a typed `Opcode` with an unsigned 32-bit immediate index.
    #[inline]
    pub const fn with_u32(op: Opcode, dst: u8, a: u8, b: u8, imm: u32) -> Self {
        Self::from_raw(op as u8, dst, a, b, imm as i32)
    }

    /// Raw opcode byte.
    #[inline]
    pub const fn op_raw(self) -> u8 {
        (self.0 & 0xFF) as u8
    }

    /// Decoded `Opcode`.
    #[inline]
    pub const fn opcode(self) -> Option<Opcode> {
        Opcode::from_u8(self.op_raw())
    }

    /// Destination register index (`0..64`).
    #[inline]
    pub const fn dst(self) -> u8 {
        ((self.0 >> 8) & 0xFF) as u8
    }

    /// Source register A (or argument base register).
    #[inline]
    pub const fn a(self) -> u8 {
        ((self.0 >> 16) & 0xFF) as u8
    }

    /// Source register B (or argument count / boolean flag).
    #[inline]
    pub const fn b(self) -> u8 {
        ((self.0 >> 24) & 0xFF) as u8
    }

    /// Signed 32-bit immediate payload.
    #[inline]
    pub const fn imm(self) -> i32 {
        (self.0 >> 32) as u32 as i32
    }

    /// Unsigned 32-bit immediate payload.
    #[inline]
    pub const fn imm_u32(self) -> u32 {
        (self.0 >> 32) as u32
    }

    /// Raw 64-bit word.
    #[inline]
    pub const fn bits(self) -> u64 {
        self.0
    }
}
