//! Standalone, domain-free register VM, fixed-point arithmetic, bit-identical
//! CPython 3.12 MT19937 PRNG, and 4-class incremental premise memo.

#![forbid(unsafe_code)]

pub mod abi;
pub mod fixed;
pub mod isa;
pub mod memo;
pub mod mt19937;
pub mod program;
pub mod stats;
pub mod vm;

pub use abi::{
    is_valid_struct_present, EmittedEvent, FeedEvent, HostCallResult, ScalarUndo, WorldSlicesMut,
    WorldView, YieldReason, ABI_VERSION, COL_ABSENT, COL_INLINE, COL_SPILLED, I64_MISSING_KEY,
    LANE_CHAR_CELL, LANE_CHAR_STRUCT_PRESENT, LANE_CLOCK, LANE_GLOBAL_CELL,
    LANE_GLOBAL_STRUCT_PRESENT, LANE_SUB, NUM_SCALE, SCOPE_ACTION, SCOPE_CHARACTER, SCOPE_CLOCK,
    SCOPE_GLOBAL, SCOPE_ROSTER, STRUCT_ABSENT, STRUCT_PRESENT,
};
pub use isa::{CmpOp, Instr, Opcode};
pub use memo::{DepClass, MemoInvalidationTables, PremiseMask, PremiseMemo, MAX_MEMO_PREMISES};
pub use mt19937::{Mt19937, Mt19937State};
pub use program::{
    CalendarConfig, ConstPool, DecodeError, FuncDesc, PremiseDesc, TargetDesc, TierDesc, VmProgram,
    PROGRAM_FORMAT_VERSION, PROGRAM_MAGIC,
};
pub use stats::VmStats;
pub use vm::{
    noop_call_py, EvalOutcome, ReadOnlyWorldHost, SliceWorldHost, VmEngine, VmHost, MAX_CALL_DEPTH,
    MAX_REGS,
};
