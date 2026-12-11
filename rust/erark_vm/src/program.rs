//! Compiled `VmProgram` structures and strict bounds-checked `ERAR` binary codec.
//!
//! All tables, defaults, calendar divisors, tier target lists, and priority thresholds live in
//! `VmProgram` data so the VM remains 100% domain-free.

use std::fmt;

use crate::abi::ABI_VERSION;
use crate::isa::{Instr, Opcode};
use crate::memo::{DepClass, MemoInvalidationTables, PremiseMask, MAX_MEMO_PREMISES, MAX_MEMO_WORDS};
use crate::vm::MAX_REGS;

/// Four-byte file header magic for compiled rulebook binaries.
pub const PROGRAM_MAGIC: [u8; 4] = *b"ERAR";

/// Current `ERAR` binary format version.
pub const PROGRAM_FORMAT_VERSION: u32 = 1;

/// Sentinel `fn_id` indicating a premise has no compiled bytecode and always invokes `CALLPY`.
pub const NO_COMPILED_FN: u32 = u32::MAX;

/// Defensive upper bounds on decoded section lengths to prevent OOM on corrupt binaries.
const MAX_SECTION_ITEMS: usize = 1 << 20;
const MAX_CODE_LEN: usize = 1 << 22;
const MAX_STRING_BYTES: usize = 65_536;

/// Calendar divisors supplied by the compiled rulebook for `LD_HOUR`/`LD_MIN`/`LD_DOW`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CalendarConfig {
    pub mins_per_hour: i64,
    pub hours_per_day: i64,
    pub days_per_week: i64,
    pub day_offset: i64,
}

impl Default for CalendarConfig {
    fn default() -> Self {
        Self {
            mins_per_hour: 60,
            hours_per_day: 24,
            days_per_week: 7,
            day_offset: 0,
        }
    }
}

impl CalendarConfig {
    /// Total minutes per day (`mins_per_hour * hours_per_day`).
    #[inline]
    pub fn mins_per_day(&self) -> Option<i64> {
        self.mins_per_hour.checked_mul(self.hours_per_day)
    }
}

/// Immutable constant pool referenced by `LDC`, `LDF64`, `IN_CONST_SET`, and `LD_CONST_TBL`.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ConstPool {
    /// 64-bit integer constants indexed by `LDC`.
    pub ints: Vec<i64>,
    /// IEEE-754 `f64` constants indexed by `LDF64`.
    pub floats: Vec<f64>,
    /// Sorted `i64` membership sets indexed by `IN_CONST_SET` (`binary_search`).
    pub sets: Vec<Vec<i64>>,
    /// Dense `i64` lookup tables indexed by `LD_CONST_TBL`.
    pub tables: Vec<Vec<i64>>,
}

/// Metadata descriptor for a compiled VM function.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FuncDesc {
    pub id: u32,
    pub name: String,
    pub arg_count: u8,
    pub reg_count: u8,
    pub code_offset: u32,
    pub code_len: u32,
    pub dep_class: DepClass,
    pub is_py_fallback: bool,
    pub py_fn_id: u32,
}

/// Metadata descriptor for a premise slot probed by `MEMO_PROBE` and `SCAN_TIER`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PremiseDesc {
    pub prem_id: u32,
    /// Compiled function index in `VmProgram::functions`, or [`NO_COMPILED_FN`] for pure `CALLPY`.
    pub fn_id: u32,
    /// Host callback ID used when `fn_id == NO_COMPILED_FN` or when overridden at runtime.
    pub py_fn_id: u32,
    pub dep_class: DepClass,
}

/// Metadata descriptor for a target entry scanned by `SCAN_TIER`.
#[derive(Debug, Clone, PartialEq)]
pub struct TargetDesc {
    pub target_id: u32,
    /// Domain-free integer outcome identifier returned when this target is selected.
    pub outcome_id: i64,
    /// Deterministic tie-break sort rank (matching `sorted(bucket)` without strings in Rust).
    pub sort_rank: u32,
    /// Precomputed 4x`u64` bitmask of memoized premises required by this target.
    pub req_mask: PremiseMask,
    /// Ordered list of premise IDs evaluated and summed for this target.
    pub premise_ids: Vec<u32>,
    /// Weight used when `premise_ids` is empty (typically `1.0`).
    pub base_weight: f64,
    /// Optional target-specific immediate-selection threshold (`<= 0.0` defers to tier threshold).
    pub priority_threshold: f64,
}

/// Metadata descriptor for a candidate tier scanned by `SCAN_TIER`.
#[derive(Debug, Clone, PartialEq)]
pub struct TierDesc {
    pub tier_id: u32,
    /// Ordered indices into `VmProgram::targets`.
    pub target_indices: Vec<u32>,
    /// Immediate-selection weight threshold supplied by program data (`<= 0.0` disables).
    pub priority_threshold: f64,
}

/// Errors returned by [`VmProgram::from_bytes`] or [`VmProgram::validate`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DecodeError {
    Truncated,
    BadMagic([u8; 4]),
    UnsupportedVersion(u32),
    UnsupportedAbiVersion(u32),
    InvalidUtf8,
    InvalidOpcode { index: usize, raw: u8 },
    InvalidRegister { index: usize, reg: u8 },
    InvalidDepClass(u8),
    InvalidBounds(&'static str),
    LimitExceeded(&'static str),
    TrailingBytes(usize),
}

impl fmt::Display for DecodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Truncated => write!(f, "unexpected end of program bytes"),
            Self::BadMagic(m) => write!(f, "invalid program magic: {m:?}"),
            Self::UnsupportedVersion(v) => write!(f, "unsupported program format version: {v}"),
            Self::UnsupportedAbiVersion(v) => write!(f, "unsupported ABI version: {v}"),
            Self::InvalidUtf8 => write!(f, "invalid UTF-8 in function name"),
            Self::InvalidOpcode { index, raw } => {
                write!(f, "invalid opcode 0x{raw:02x} at instruction {index}")
            }
            Self::InvalidRegister { index, reg } => {
                write!(f, "register index {reg} out of range at instruction {index}")
            }
            Self::InvalidDepClass(raw) => write!(f, "invalid DepClass byte: {raw}"),
            Self::InvalidBounds(msg) => write!(f, "invalid program bounds: {msg}"),
            Self::LimitExceeded(msg) => write!(f, "program section limit exceeded: {msg}"),
            Self::TrailingBytes(n) => write!(f, "{n} trailing unread bytes in program"),
        }
    }
}

impl std::error::Error for DecodeError {}

/// Immutable compiled rulebook program executed by [`crate::VmEngine`].
#[derive(Debug, Clone, PartialEq)]
pub struct VmProgram {
    pub format_version: u32,
    pub abi_version: u32,
    pub layout_hash: u64,
    pub calendar: CalendarConfig,
    pub char_col_defaults: Vec<i64>,
    pub global_col_defaults: Vec<i64>,
    pub consts: ConstPool,
    pub code: Vec<Instr>,
    pub functions: Vec<FuncDesc>,
    pub premises: Vec<PremiseDesc>,
    pub targets: Vec<TargetDesc>,
    pub tiers: Vec<TierDesc>,
    pub memo_tables: MemoInvalidationTables,
}

impl Default for VmProgram {
    fn default() -> Self {
        Self {
            format_version: PROGRAM_FORMAT_VERSION,
            abi_version: ABI_VERSION,
            layout_hash: 0,
            calendar: CalendarConfig::default(),
            char_col_defaults: Vec::new(),
            global_col_defaults: Vec::new(),
            consts: ConstPool::default(),
            code: Vec::new(),
            functions: Vec::new(),
            premises: Vec::new(),
            targets: Vec::new(),
            tiers: Vec::new(),
            memo_tables: MemoInvalidationTables::default(),
        }
    }
}

impl VmProgram {
    /// Validate structural invariants of every section and instruction.
    pub fn validate(&self) -> Result<(), DecodeError> {
        if self.format_version != PROGRAM_FORMAT_VERSION {
            return Err(DecodeError::UnsupportedVersion(self.format_version));
        }
        if self.abi_version != ABI_VERSION {
            return Err(DecodeError::UnsupportedAbiVersion(self.abi_version));
        }
        if self.calendar.mins_per_hour <= 0
            || self.calendar.hours_per_day <= 0
            || self.calendar.days_per_week <= 0
            || self.calendar.mins_per_day().is_none()
        {
            return Err(DecodeError::InvalidBounds("calendar divisors must be positive"));
        }
        if self.memo_tables.premise_count > MAX_MEMO_PREMISES {
            return Err(DecodeError::LimitExceeded("memo premise_count > 256"));
        }
        if self.memo_tables.mins_per_hour <= 0 || self.memo_tables.mins_per_day <= 0 {
            return Err(DecodeError::InvalidBounds(
                "memo calendar divisors must be positive",
            ));
        }
        for set in &self.consts.sets {
            if !set.windows(2).all(|w| w[0] <= w[1]) {
                return Err(DecodeError::InvalidBounds("const set must be sorted"));
            }
        }
        if !self
            .memo_tables
            .room_watched_cols
            .windows(2)
            .all(|w| w[0] <= w[1])
        {
            return Err(DecodeError::InvalidBounds(
                "room_watched_cols must be sorted",
            ));
        }

        for (idx, instr) in self.code.iter().enumerate() {
            let op = instr.opcode().ok_or(DecodeError::InvalidOpcode {
                index: idx,
                raw: instr.op_raw(),
            })?;
            validate_instr_regs(idx, op, *instr)?;
        }

        for func in &self.functions {
            if (func.reg_count as usize) > MAX_REGS {
                return Err(DecodeError::InvalidBounds("func reg_count > MAX_REGS"));
            }
            if func.arg_count > func.reg_count {
                return Err(DecodeError::InvalidBounds("func arg_count > reg_count"));
            }
            let end = (func.code_offset as usize)
                .checked_add(func.code_len as usize)
                .ok_or(DecodeError::InvalidBounds("func code span overflow"))?;
            if end > self.code.len() {
                return Err(DecodeError::InvalidBounds("func code span out of bounds"));
            }
        }

        for prem in &self.premises {
            if prem.fn_id != NO_COMPILED_FN && (prem.fn_id as usize) >= self.functions.len() {
                return Err(DecodeError::InvalidBounds("premise fn_id out of bounds"));
            }
        }

        for target in &self.targets {
            for &pid in &target.premise_ids {
                if (pid as usize) >= self.premises.len() {
                    return Err(DecodeError::InvalidBounds("target premise_id out of bounds"));
                }
            }
        }

        for tier in &self.tiers {
            for &tidx in &tier.target_indices {
                if (tidx as usize) >= self.targets.len() {
                    return Err(DecodeError::InvalidBounds("tier target index out of bounds"));
                }
            }
        }

        Ok(())
    }

    /// Decode a versioned little-endian `ERAR` binary artifact with strict bounds checks.
    ///
    /// Never panics on malformed, truncated, or adversarial byte inputs.
    pub fn from_bytes(bytes: &[u8]) -> Result<Self, DecodeError> {
        let mut r = ByteReader::new(bytes);

        let magic = r.read_array::<4>()?;
        if magic != PROGRAM_MAGIC {
            return Err(DecodeError::BadMagic(magic));
        }
        let format_version = r.read_u32()?;
        if format_version != PROGRAM_FORMAT_VERSION {
            return Err(DecodeError::UnsupportedVersion(format_version));
        }
        let abi_version = r.read_u32()?;
        if abi_version != ABI_VERSION {
            return Err(DecodeError::UnsupportedAbiVersion(abi_version));
        }
        let layout_hash = r.read_u64()?;

        let calendar = CalendarConfig {
            mins_per_hour: r.read_i64()?,
            hours_per_day: r.read_i64()?,
            days_per_week: r.read_i64()?,
            day_offset: r.read_i64()?,
        };

        let char_col_defaults = r.read_i64_vec(MAX_SECTION_ITEMS)?;
        let global_col_defaults = r.read_i64_vec(MAX_SECTION_ITEMS)?;

        // ConstPool
        let ints = r.read_i64_vec(MAX_SECTION_ITEMS)?;
        let floats = r.read_f64_vec(MAX_SECTION_ITEMS)?;
        let set_count = r.read_count(MAX_SECTION_ITEMS, "const sets")?;
        let mut sets = Vec::with_capacity(set_count.min(r.remaining() / 4));
        for _ in 0..set_count {
            sets.push(r.read_i64_vec(MAX_SECTION_ITEMS)?);
        }
        let table_count = r.read_count(MAX_SECTION_ITEMS, "const tables")?;
        let mut tables = Vec::with_capacity(table_count.min(r.remaining() / 4));
        for _ in 0..table_count {
            tables.push(r.read_i64_vec(MAX_SECTION_ITEMS)?);
        }
        let consts = ConstPool {
            ints,
            floats,
            sets,
            tables,
        };

        // Instructions
        let code_count = r.read_count(MAX_CODE_LEN, "code")?;
        let mut code = Vec::with_capacity(code_count.min(r.remaining() / 8));
        for _ in 0..code_count {
            code.push(Instr(r.read_u64()?));
        }

        // Functions (min record: u32 id + u32 name_len + 4*u8 + 3*u32 = 24 bytes)
        let fn_count = r.read_count(MAX_SECTION_ITEMS, "functions")?;
        let mut functions = Vec::with_capacity(fn_count.min(r.remaining() / 24));
        for _ in 0..fn_count {
            let id = r.read_u32()?;
            let name = r.read_string()?;
            let arg_count = r.read_u8()?;
            let reg_count = r.read_u8()?;
            let dep_raw = r.read_u8()?;
            let dep_class =
                DepClass::from_u8(dep_raw).ok_or(DecodeError::InvalidDepClass(dep_raw))?;
            let is_py_fallback = r.read_u8()? != 0;
            let code_offset = r.read_u32()?;
            let code_len = r.read_u32()?;
            let py_fn_id = r.read_u32()?;
            functions.push(FuncDesc {
                id,
                name,
                arg_count,
                reg_count,
                code_offset,
                code_len,
                dep_class,
                is_py_fallback,
                py_fn_id,
            });
        }

        // Premises (min record: 3*u32 + u8 = 13 bytes)
        let prem_count = r.read_count(MAX_SECTION_ITEMS, "premises")?;
        let mut premises = Vec::with_capacity(prem_count.min(r.remaining() / 13));
        for _ in 0..prem_count {
            let prem_id = r.read_u32()?;
            let fn_id = r.read_u32()?;
            let py_fn_id = r.read_u32()?;
            let dep_raw = r.read_u8()?;
            let dep_class =
                DepClass::from_u8(dep_raw).ok_or(DecodeError::InvalidDepClass(dep_raw))?;
            premises.push(PremiseDesc {
                prem_id,
                fn_id,
                py_fn_id,
                dep_class,
            });
        }

        // Targets (min record: u32 + i64 + u32 + 4*u64 + u32 len + 2*f64 = 68 bytes)
        let target_count = r.read_count(MAX_SECTION_ITEMS, "targets")?;
        let mut targets = Vec::with_capacity(target_count.min(r.remaining() / 68));
        for _ in 0..target_count {
            let target_id = r.read_u32()?;
            let outcome_id = r.read_i64()?;
            let sort_rank = r.read_u32()?;
            let req_mask = r.read_mask()?;
            let premise_ids = r.read_u32_vec(MAX_SECTION_ITEMS)?;
            let base_weight = r.read_f64()?;
            let priority_threshold = r.read_f64()?;
            targets.push(TargetDesc {
                target_id,
                outcome_id,
                sort_rank,
                req_mask,
                premise_ids,
                base_weight,
                priority_threshold,
            });
        }

        // Tiers (min record: u32 + u32 len + f64 = 16 bytes)
        let tier_count = r.read_count(MAX_SECTION_ITEMS, "tiers")?;
        let mut tiers = Vec::with_capacity(tier_count.min(r.remaining() / 16));
        for _ in 0..tier_count {
            let tier_id = r.read_u32()?;
            let target_indices = r.read_u32_vec(MAX_SECTION_ITEMS)?;
            let priority_threshold = r.read_f64()?;
            tiers.push(TierDesc {
                tier_id,
                target_indices,
                priority_threshold,
            });
        }

        // Memo invalidation tables
        let memo_premise_count = r.read_u32()? as usize;
        let char_self_mask = r.read_mask_vec(MAX_SECTION_ITEMS)?;
        let char_player_mask = r.read_mask_vec(MAX_SECTION_ITEMS)?;
        let char_ref_mask = r.read_mask_vec(MAX_SECTION_ITEMS)?;
        let all_ref_mask = r.read_mask()?;
        let global_col_mask = r.read_mask_vec(MAX_SECTION_ITEMS)?;
        let global_all_mask = r.read_mask()?;
        let clock_min_mask = r.read_mask()?;
        let clock_hour_mask = r.read_mask()?;
        let clock_day_mask = r.read_mask()?;
        let room_dep_mask = r.read_mask()?;
        let room_watched_cols = r.read_u32_vec(MAX_SECTION_ITEMS)?;
        let action_mask = r.read_mask()?;
        let target_col_slot = r.read_opt_u32()?;
        let target_col_is_row_index = r.read_u8()? != 0;
        let room_col_slot = r.read_opt_u32()?;
        let primary_int_key = r.read_opt_i64()?;
        let memo_mins_per_hour = r.read_i64()?;
        let memo_mins_per_day = r.read_i64()?;

        if r.remaining() != 0 {
            return Err(DecodeError::TrailingBytes(r.remaining()));
        }

        let program = Self {
            format_version,
            abi_version,
            layout_hash,
            calendar,
            char_col_defaults,
            global_col_defaults,
            consts,
            code,
            functions,
            premises,
            targets,
            tiers,
            memo_tables: MemoInvalidationTables {
                premise_count: memo_premise_count,
                char_self_mask,
                char_player_mask,
                char_ref_mask,
                all_ref_mask,
                global_col_mask,
                global_all_mask,
                clock_min_mask,
                clock_hour_mask,
                clock_day_mask,
                room_dep_mask,
                room_watched_cols,
                action_mask,
                target_col_slot,
                target_col_is_row_index,
                room_col_slot,
                primary_int_key,
                mins_per_hour: memo_mins_per_hour,
                mins_per_day: memo_mins_per_day,
            },
        };
        program.validate()?;
        Ok(program)
    }

    /// Encode this `VmProgram` into the versioned little-endian `ERAR` binary format.
    pub fn to_bytes(&self) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(&PROGRAM_MAGIC);
        write_u32(&mut out, self.format_version);
        write_u32(&mut out, self.abi_version);
        write_u64(&mut out, self.layout_hash);

        write_i64(&mut out, self.calendar.mins_per_hour);
        write_i64(&mut out, self.calendar.hours_per_day);
        write_i64(&mut out, self.calendar.days_per_week);
        write_i64(&mut out, self.calendar.day_offset);

        write_i64_slice(&mut out, &self.char_col_defaults);
        write_i64_slice(&mut out, &self.global_col_defaults);

        write_i64_slice(&mut out, &self.consts.ints);
        write_f64_slice(&mut out, &self.consts.floats);
        write_u32(&mut out, self.consts.sets.len() as u32);
        for s in &self.consts.sets {
            write_i64_slice(&mut out, s);
        }
        write_u32(&mut out, self.consts.tables.len() as u32);
        for t in &self.consts.tables {
            write_i64_slice(&mut out, t);
        }

        write_u32(&mut out, self.code.len() as u32);
        for instr in &self.code {
            write_u64(&mut out, instr.bits());
        }

        write_u32(&mut out, self.functions.len() as u32);
        for f in &self.functions {
            write_u32(&mut out, f.id);
            write_string(&mut out, &f.name);
            out.push(f.arg_count);
            out.push(f.reg_count);
            out.push(f.dep_class as u8);
            out.push(f.is_py_fallback as u8);
            write_u32(&mut out, f.code_offset);
            write_u32(&mut out, f.code_len);
            write_u32(&mut out, f.py_fn_id);
        }

        write_u32(&mut out, self.premises.len() as u32);
        for p in &self.premises {
            write_u32(&mut out, p.prem_id);
            write_u32(&mut out, p.fn_id);
            write_u32(&mut out, p.py_fn_id);
            out.push(p.dep_class as u8);
        }

        write_u32(&mut out, self.targets.len() as u32);
        for t in &self.targets {
            write_u32(&mut out, t.target_id);
            write_i64(&mut out, t.outcome_id);
            write_u32(&mut out, t.sort_rank);
            write_mask(&mut out, &t.req_mask);
            write_u32_slice(&mut out, &t.premise_ids);
            write_f64(&mut out, t.base_weight);
            write_f64(&mut out, t.priority_threshold);
        }

        write_u32(&mut out, self.tiers.len() as u32);
        for tier in &self.tiers {
            write_u32(&mut out, tier.tier_id);
            write_u32_slice(&mut out, &tier.target_indices);
            write_f64(&mut out, tier.priority_threshold);
        }

        let m = &self.memo_tables;
        write_u32(&mut out, m.premise_count as u32);
        write_mask_slice(&mut out, &m.char_self_mask);
        write_mask_slice(&mut out, &m.char_player_mask);
        write_mask_slice(&mut out, &m.char_ref_mask);
        write_mask(&mut out, &m.all_ref_mask);
        write_mask_slice(&mut out, &m.global_col_mask);
        write_mask(&mut out, &m.global_all_mask);
        write_mask(&mut out, &m.clock_min_mask);
        write_mask(&mut out, &m.clock_hour_mask);
        write_mask(&mut out, &m.clock_day_mask);
        write_mask(&mut out, &m.room_dep_mask);
        write_u32_slice(&mut out, &m.room_watched_cols);
        write_mask(&mut out, &m.action_mask);
        write_opt_u32(&mut out, m.target_col_slot);
        out.push(m.target_col_is_row_index as u8);
        write_opt_u32(&mut out, m.room_col_slot);
        write_opt_i64(&mut out, m.primary_int_key);
        write_i64(&mut out, m.mins_per_hour);
        write_i64(&mut out, m.mins_per_day);

        out
    }
}

fn check_reg(index: usize, reg: u8) -> Result<(), DecodeError> {
    if (reg as usize) >= MAX_REGS {
        Err(DecodeError::InvalidRegister { index, reg })
    } else {
        Ok(())
    }
}

fn validate_instr_regs(index: usize, op: Opcode, instr: Instr) -> Result<(), DecodeError> {
    match op {
        Opcode::Nop | Opcode::Jmp | Opcode::Deopt => Ok(()),
        Opcode::Ldi | Opcode::Ldc | Opcode::Ldf64 | Opcode::LdGlobal | Opcode::LdClock
        | Opcode::RngRandom => check_reg(index, instr.dst()),
        Opcode::Jz | Opcode::Jnz | Opcode::Ret | Opcode::StGlobal | Opcode::DelChar => {
            check_reg(index, instr.a())
        }
        Opcode::Mov
        | Opcode::INeg
        | Opcode::IAbs
        | Opcode::INot
        | Opcode::IBool
        | Opcode::FxFromInt
        | Opcode::FxFloor
        | Opcode::FxToF64
        | Opcode::I2F
        | Opcode::F2ITrunc
        | Opcode::InConstSet
        | Opcode::LdChar
        | Opcode::LdRowOfCid
        | Opcode::LdCidOfRow
        | Opcode::LdHour
        | Opcode::LdMin
        | Opcode::LdDow
        | Opcode::LdConstTbl
        | Opcode::MemoProbe
        | Opcode::TargetKnownFalse
        | Opcode::ScanTier
        | Opcode::RngRandBelow => {
            check_reg(index, instr.dst())?;
            check_reg(index, instr.a())
        }
        Opcode::StChar => {
            check_reg(index, instr.a())?;
            check_reg(index, instr.b())
        }
        Opcode::CallRule | Opcode::CallPy => {
            check_reg(index, instr.dst())?;
            let base = instr.a() as usize;
            let argc = instr.b() as usize;
            if base + argc > MAX_REGS {
                return Err(DecodeError::InvalidRegister {
                    index,
                    reg: instr.a().saturating_add(instr.b()),
                });
            }
            Ok(())
        }
        Opcode::Emit => {
            let base = instr.a() as usize;
            let argc = instr.b() as usize;
            if base + argc > MAX_REGS {
                return Err(DecodeError::InvalidRegister {
                    index,
                    reg: instr.a().saturating_add(instr.b()),
                });
            }
            Ok(())
        }
        _ => {
            check_reg(index, instr.dst())?;
            check_reg(index, instr.a())?;
            check_reg(index, instr.b())
        }
    }
}

struct ByteReader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> ByteReader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn remaining(&self) -> usize {
        self.data.len().saturating_sub(self.pos)
    }

    fn read_bytes(&mut self, n: usize) -> Result<&'a [u8], DecodeError> {
        let end = self.pos.checked_add(n).ok_or(DecodeError::Truncated)?;
        if end > self.data.len() {
            return Err(DecodeError::Truncated);
        }
        let slice = &self.data[self.pos..end];
        self.pos = end;
        Ok(slice)
    }

    fn read_array<const N: usize>(&mut self) -> Result<[u8; N], DecodeError> {
        let slice = self.read_bytes(N)?;
        let mut arr = [0u8; N];
        arr.copy_from_slice(slice);
        Ok(arr)
    }

    fn read_u8(&mut self) -> Result<u8, DecodeError> {
        Ok(self.read_array::<1>()?[0])
    }

    fn read_u32(&mut self) -> Result<u32, DecodeError> {
        Ok(u32::from_le_bytes(self.read_array::<4>()?))
    }

    fn read_u64(&mut self) -> Result<u64, DecodeError> {
        Ok(u64::from_le_bytes(self.read_array::<8>()?))
    }

    fn read_i64(&mut self) -> Result<i64, DecodeError> {
        Ok(i64::from_le_bytes(self.read_array::<8>()?))
    }

    fn read_f64(&mut self) -> Result<f64, DecodeError> {
        Ok(f64::from_le_bytes(self.read_array::<8>()?))
    }

    fn read_count(&mut self, max: usize, label: &'static str) -> Result<usize, DecodeError> {
        let count = self.read_u32()? as usize;
        if count > max {
            return Err(DecodeError::LimitExceeded(label));
        }
        Ok(count)
    }

    fn read_string(&mut self) -> Result<String, DecodeError> {
        let len = self.read_count(MAX_STRING_BYTES, "string")?;
        let raw = self.read_bytes(len)?;
        std::str::from_utf8(raw)
            .map(ToOwned::to_owned)
            .map_err(|_| DecodeError::InvalidUtf8)
    }

    fn read_u32_vec(&mut self, max: usize) -> Result<Vec<u32>, DecodeError> {
        let count = self.read_count(max, "u32 vec")?;
        let byte_len = count.checked_mul(4).ok_or(DecodeError::Truncated)?;
        let raw = self.read_bytes(byte_len)?;
        let mut out = Vec::with_capacity(count);
        for chunk in raw.chunks_exact(4) {
            out.push(u32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]));
        }
        Ok(out)
    }

    fn read_i64_vec(&mut self, max: usize) -> Result<Vec<i64>, DecodeError> {
        let count = self.read_count(max, "i64 vec")?;
        let byte_len = count.checked_mul(8).ok_or(DecodeError::Truncated)?;
        let raw = self.read_bytes(byte_len)?;
        let mut out = Vec::with_capacity(count);
        for chunk in raw.chunks_exact(8) {
            out.push(i64::from_le_bytes([
                chunk[0], chunk[1], chunk[2], chunk[3], chunk[4], chunk[5], chunk[6], chunk[7],
            ]));
        }
        Ok(out)
    }

    fn read_f64_vec(&mut self, max: usize) -> Result<Vec<f64>, DecodeError> {
        let count = self.read_count(max, "f64 vec")?;
        let byte_len = count.checked_mul(8).ok_or(DecodeError::Truncated)?;
        let raw = self.read_bytes(byte_len)?;
        let mut out = Vec::with_capacity(count);
        for chunk in raw.chunks_exact(8) {
            out.push(f64::from_le_bytes([
                chunk[0], chunk[1], chunk[2], chunk[3], chunk[4], chunk[5], chunk[6], chunk[7],
            ]));
        }
        Ok(out)
    }

    fn read_mask(&mut self) -> Result<PremiseMask, DecodeError> {
        let mut mask = [0u64; MAX_MEMO_WORDS];
        for word in &mut mask {
            *word = self.read_u64()?;
        }
        Ok(mask)
    }

    fn read_mask_vec(&mut self, max: usize) -> Result<Vec<PremiseMask>, DecodeError> {
        let count = self.read_count(max, "mask vec")?;
        let byte_len = count
            .checked_mul(MAX_MEMO_WORDS * 8)
            .ok_or(DecodeError::Truncated)?;
        if byte_len > self.remaining() {
            return Err(DecodeError::Truncated);
        }
        let mut out = Vec::with_capacity(count);
        for _ in 0..count {
            out.push(self.read_mask()?);
        }
        Ok(out)
    }

    fn read_opt_u32(&mut self) -> Result<Option<u32>, DecodeError> {
        let present = self.read_u8()?;
        let val = self.read_u32()?;
        Ok(if present != 0 { Some(val) } else { None })
    }

    fn read_opt_i64(&mut self) -> Result<Option<i64>, DecodeError> {
        let present = self.read_u8()?;
        let val = self.read_i64()?;
        Ok(if present != 0 { Some(val) } else { None })
    }
}

fn write_u32(out: &mut Vec<u8>, v: u32) {
    out.extend_from_slice(&v.to_le_bytes());
}

fn write_u64(out: &mut Vec<u8>, v: u64) {
    out.extend_from_slice(&v.to_le_bytes());
}

fn write_i64(out: &mut Vec<u8>, v: i64) {
    out.extend_from_slice(&v.to_le_bytes());
}

fn write_f64(out: &mut Vec<u8>, v: f64) {
    out.extend_from_slice(&v.to_le_bytes());
}

fn write_string(out: &mut Vec<u8>, s: &str) {
    write_u32(out, s.len() as u32);
    out.extend_from_slice(s.as_bytes());
}

fn write_u32_slice(out: &mut Vec<u8>, slice: &[u32]) {
    write_u32(out, slice.len() as u32);
    for &v in slice {
        write_u32(out, v);
    }
}

fn write_i64_slice(out: &mut Vec<u8>, slice: &[i64]) {
    write_u32(out, slice.len() as u32);
    for &v in slice {
        write_i64(out, v);
    }
}

fn write_f64_slice(out: &mut Vec<u8>, slice: &[f64]) {
    write_u32(out, slice.len() as u32);
    for &v in slice {
        write_f64(out, v);
    }
}

fn write_mask(out: &mut Vec<u8>, mask: &PremiseMask) {
    for &w in mask {
        write_u64(out, w);
    }
}

fn write_mask_slice(out: &mut Vec<u8>, slice: &[PremiseMask]) {
    write_u32(out, slice.len() as u32);
    for m in slice {
        write_mask(out, m);
    }
}

fn write_opt_u32(out: &mut Vec<u8>, v: Option<u32>) {
    match v {
        Some(x) => {
            out.push(1);
            write_u32(out, x);
        }
        None => {
            out.push(0);
            write_u32(out, 0);
        }
    }
}

fn write_opt_i64(out: &mut Vec<u8>, v: Option<i64>) {
    match v {
        Some(x) => {
            out.push(1);
            write_i64(out, x);
        }
        None => {
            out.push(0);
            write_i64(out, 0);
        }
    }
}
