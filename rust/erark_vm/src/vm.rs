//! Register VM executing `erark_vm` bytecode over borrowed `WorldSlices`.
//!
//! Features:
//! - 64 x `i64` registers per call frame (`f64` stored bit-cast), max call depth 32.
//! - Zero-copy columnar reads with tri-state `COL_ABSENT` / `COL_INLINE` / `COL_SPILLED`.
//! - Rust-owned `Vec<ScalarUndo>` + `Vec<FeedEvent>` scratch buffers with O(writes) rollback on
//!   any trapping/deopt exit (`DeoptOverflow`, `DeoptSpill`, `DeoptTrap`, `StepFailed`).
//! - `HostCallback` trait for read-only `CALLPY` escapes and runtime function override routing.
//! - Built-in `MEMO_PROBE`, `TARGET_KNOWN_FALSE`, and weighted-bucket `SCAN_TIER` primitives.

use crate::abi::{
    EmittedEvent, FeedEvent, HostCallResult, ScalarUndo, WorldSlices, YieldReason, ABI_VERSION,
    COL_ABSENT, COL_INLINE, COL_SPILLED, LANE_CHAR_CELL, LANE_GLOBAL_CELL, SCOPE_CHARACTER,
    SCOPE_GLOBAL,
};
use crate::fixed::{
    f64_to_i64_trunc, fx_add, fx_cmp_fx, fx_cmp_int, fx_div, fx_floor, fx_from_int, fx_mul,
    fx_sub, fx_to_f64, i_abs, i_add, i_mul, i_neg, i_sub, py_floordiv, py_floormod,
};
use crate::isa::{CmpOp, Opcode};
use crate::memo::{DepClass, PremiseMemo};
use crate::mt19937::{Mt19937, Mt19937State};
use crate::program::{VmProgram, NO_COMPILED_FN, PROGRAM_FORMAT_VERSION};
use crate::stats::VmStats;

/// Register count per call frame.
pub const MAX_REGS: usize = 64;

/// Maximum nested `CALL_RULE` / compiled `MEMO_PROBE` frame depth.
pub const MAX_CALL_DEPTH: usize = 32;

/// Default instruction budget per top-level invocation (guards against infinite loops).
pub const DEFAULT_OP_LIMIT: u64 = 10_000_000;

/// Host escape interface invoked by `CALLPY`, uncompiled premises, and overridden functions.
pub trait HostCallback {
    /// Invoke a host-registered read-only callable with `args`.
    fn call_py(&mut self, py_fn_id: u32, args: &[i64]) -> HostCallResult;
}

/// Default no-op host that yields `YieldReason::ColdCallPy` on any escape.
#[derive(Debug, Default, Clone, Copy)]
pub struct NoopHost;

impl HostCallback for NoopHost {
    fn call_py(&mut self, _py_fn_id: u32, _args: &[i64]) -> HostCallResult {
        HostCallResult::Yield(YieldReason::ColdCallPy)
    }
}

/// Result of a top-level VM execution call.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EvalOutcome {
    pub reason: YieldReason,
    /// Return register value when `reason == YieldReason::Completed` (0 otherwise).
    pub value: i64,
    /// Number of bytecode instructions executed during this invocation.
    pub ops_executed: u64,
}

impl EvalOutcome {
    /// Interpret `self.value` as an IEEE-754 `f64` bit pattern.
    #[inline]
    pub fn value_as_f64(self) -> f64 {
        f64::from_bits(self.value as u64)
    }
}

/// Internal execution context bundled across frame, premise, and tier-scan helpers.
struct ExecCtx<'a, 'w> {
    program: &'a VmProgram,
    world: &'a mut WorldSlices<'w>,
    host: &'a mut dyn HostCallback,
    depth: usize,
    remaining_ops: u64,
}

/// Speculative execution checkpoint restored atomically on rollback-requiring exits.
struct RollbackMark {
    undo_mark: usize,
    feed_mark: usize,
    outbox_mark: usize,
    rng_state: Mt19937State,
}

/// Stateful domain-free VM runtime holding PRNG, premise memo, telemetry, and scratch buffers.
#[derive(Debug, Clone)]
pub struct VmEngine {
    pub rng: Mt19937,
    pub memo: PremiseMemo,
    pub stats: VmStats,
    pub outbox: Vec<EmittedEvent>,
    pub undo_log: Vec<ScalarUndo>,
    pub feed_log: Vec<FeedEvent>,
    pub op_limit: u64,
    /// Debug audit flag: on every memo hit, re-evaluate live and trap on any mismatch.
    pub audit_memo: bool,
    fn_override_mask: Vec<bool>,
}

impl Default for VmEngine {
    fn default() -> Self {
        Self::new(0)
    }
}

impl VmEngine {
    /// Create a new VM engine sized for `premise_count` memoized premises.
    pub fn new(premise_count: usize) -> Self {
        Self {
            rng: Mt19937::default(),
            memo: PremiseMemo::new(premise_count),
            stats: VmStats::default(),
            outbox: Vec::new(),
            undo_log: Vec::new(),
            feed_log: Vec::new(),
            op_limit: DEFAULT_OP_LIMIT,
            audit_memo: false,
            fn_override_mask: Vec::new(),
        }
    }

    /// Create a new VM engine sized for `program` and seeded with `seed`.
    pub fn for_program(program: &VmProgram, seed: i128) -> Self {
        let mut engine = Self::new(program.memo_tables.premise_count);
        engine.rng.seed_int(seed);
        engine.fn_override_mask.resize(program.functions.len(), false);
        engine
    }

    /// Mark or clear runtime monkeypatch override status for compiled function `fn_id`.
    ///
    /// Overridden functions bypass compiled bytecode and memo caching, routing through
    /// `HostCallback::call_py` and counting `YieldReason::ModPatched`.
    pub fn set_fn_override(&mut self, fn_id: u32, overridden: bool) {
        let idx = fn_id as usize;
        if idx >= self.fn_override_mask.len() {
            self.fn_override_mask.resize(idx + 1, false);
        }
        self.fn_override_mask[idx] = overridden;
    }

    /// Check whether `fn_id` is currently overridden by a runtime patch/mod.
    #[inline]
    pub fn is_fn_overridden(&self, fn_id: u32) -> bool {
        self.fn_override_mask
            .get(fn_id as usize)
            .copied()
            .unwrap_or(false)
    }

    /// Clear all buffered outbox, undo, and feed scratch records.
    pub fn clear_scratch(&mut self) {
        self.outbox.clear();
        self.undo_log.clear();
        self.feed_log.clear();
    }

    fn checkpoint(&self) -> RollbackMark {
        RollbackMark {
            undo_mark: self.undo_log.len(),
            feed_mark: self.feed_log.len(),
            outbox_mark: self.outbox.len(),
            rng_state: self.rng.getstate(),
        }
    }

    /// Execute compiled function `fn_id` with `args` over borrowed `world`.
    ///
    /// If execution traps or deoptimizes (`reason.requires_rollback()`), all writes, PRNG draws,
    /// scratch logs, and memo dynamic edges performed during this invocation are rolled back
    /// before returning.
    pub fn exec_func(
        &mut self,
        program: &VmProgram,
        world: &mut WorldSlices<'_>,
        host: &mut dyn HostCallback,
        fn_id: u32,
        args: &[i64],
    ) -> EvalOutcome {
        let ops_before = self.stats.ops_executed;
        if let Err(reason) = validate_entry(program, world) {
            self.stats.record_yield(reason);
            return EvalOutcome {
                reason,
                value: 0,
                ops_executed: 0,
            };
        }

        self.memo
            .sync_with_world(world, &program.memo_tables, &program.char_col_defaults);

        let mark = self.checkpoint();
        let res = {
            let mut ctx = ExecCtx {
                program,
                world,
                host,
                depth: 0,
                remaining_ops: self.op_limit,
            };
            self.exec_frame(&mut ctx, fn_id, args)
        };
        let ops_executed = self.stats.ops_executed - ops_before;

        match res {
            Ok(value) => {
                self.stats.record_yield(YieldReason::Completed);
                EvalOutcome {
                    reason: YieldReason::Completed,
                    value,
                    ops_executed,
                }
            }
            Err(reason) => {
                if reason.requires_rollback() {
                    self.rollback_to(program, world, mark);
                }
                self.stats.record_yield(reason);
                EvalOutcome {
                    reason,
                    value: 0,
                    ops_executed,
                }
            }
        }
    }

    /// Evaluate a single premise for `row` using the 4-class memo and compiled/host fallback.
    pub fn eval_premise(
        &mut self,
        program: &VmProgram,
        world: &mut WorldSlices<'_>,
        host: &mut dyn HostCallback,
        row: usize,
        prem_id: u32,
    ) -> Result<f64, YieldReason> {
        if let Err(reason) = validate_entry(program, world) {
            self.stats.record_yield(reason);
            return Err(reason);
        }
        self.memo
            .sync_with_world(world, &program.memo_tables, &program.char_col_defaults);
        let mark = self.checkpoint();
        let res = {
            let mut ctx = ExecCtx {
                program,
                world,
                host,
                depth: 0,
                remaining_ops: self.op_limit,
            };
            self.probe_premise(&mut ctx, row, prem_id)
        };
        if let Err(reason) = res {
            if reason.requires_rollback() {
                self.rollback_to(program, world, mark);
            }
            self.stats.record_yield(reason);
        }
        res
    }

    /// Execute a weighted-bucket tier scan directly from the host bridge.
    pub fn eval_scan_tier(
        &mut self,
        program: &VmProgram,
        world: &mut WorldSlices<'_>,
        host: &mut dyn HostCallback,
        row: usize,
        tier_idx: u32,
        first_only: bool,
    ) -> Result<i64, YieldReason> {
        if let Err(reason) = validate_entry(program, world) {
            self.stats.record_yield(reason);
            return Err(reason);
        }
        self.memo
            .sync_with_world(world, &program.memo_tables, &program.char_col_defaults);
        let mark = self.checkpoint();
        let res = {
            let mut ctx = ExecCtx {
                program,
                world,
                host,
                depth: 0,
                remaining_ops: self.op_limit,
            };
            self.scan_tier(&mut ctx, row, tier_idx, first_only)
        };
        if let Err(reason) = res {
            if reason.requires_rollback() {
                self.rollback_to(program, world, mark);
            }
            self.stats.record_yield(reason);
        }
        res
    }

    fn rollback_to(
        &mut self,
        program: &VmProgram,
        world: &mut WorldSlices<'_>,
        mark: RollbackMark,
    ) {
        let had_writes = self.undo_log.len() > mark.undo_mark;
        while self.undo_log.len() > mark.undo_mark {
            if let Some(rec) = self.undo_log.pop() {
                let flat = rec.flat_index as usize;
                let old_present = rec.old_present as u8;
                match rec.lane_tag {
                    LANE_CHAR_CELL => {
                        if flat < world.char_cells.len() && flat < world.char_col_present.len() {
                            world.char_cells[flat] = rec.old_cell;
                            world.char_col_present[flat] = old_present;
                        }
                    }
                    LANE_GLOBAL_CELL => {
                        if flat < world.global_cells.len() && flat < world.global_col_present.len()
                        {
                            world.global_cells[flat] = rec.old_cell;
                            world.global_col_present[flat] = old_present;
                        }
                    }
                    _ => {}
                }
            }
        }
        self.feed_log.truncate(mark.feed_mark);
        self.outbox.truncate(mark.outbox_mark);
        let _ = self.rng.setstate(mark.rng_state);
        if had_writes {
            self.memo.invalidate_all();
            self.memo.rebuild_dynamic_edges(
                world,
                &program.memo_tables,
                &program.char_col_defaults,
            );
        }
        self.stats.rollbacks += 1;
    }

    fn exec_frame(
        &mut self,
        ctx: &mut ExecCtx<'_, '_>,
        fn_id: u32,
        args: &[i64],
    ) -> Result<i64, YieldReason> {
        if ctx.depth >= MAX_CALL_DEPTH {
            return Err(YieldReason::DeoptTrap);
        }
        let func = ctx
            .program
            .functions
            .get(fn_id as usize)
            .ok_or(YieldReason::DeoptTrap)?;

        if self.is_fn_overridden(fn_id) {
            return self.invoke_host_raw(ctx.host, func.py_fn_id, args, YieldReason::ModPatched);
        }
        if func.is_py_fallback {
            return self.invoke_host_raw(ctx.host, func.py_fn_id, args, YieldReason::ColdCallPy);
        }
        if args.len() != func.arg_count as usize || args.len() > MAX_REGS {
            return Err(YieldReason::DeoptTrap);
        }

        self.stats.rule_calls += 1;

        let start = func.code_offset as usize;
        let len = func.code_len as usize;
        let end = start.checked_add(len).ok_or(YieldReason::DeoptTrap)?;
        if end > ctx.program.code.len() {
            return Err(YieldReason::DeoptTrap);
        }
        let code = &ctx.program.code[start..end];

        let mut regs = [0i64; MAX_REGS];
        regs[..args.len()].copy_from_slice(args);
        let mut pc: usize = 0;

        while pc < code.len() {
            if ctx.remaining_ops == 0 {
                return Err(YieldReason::DeoptTrap);
            }
            ctx.remaining_ops -= 1;
            self.stats.ops_executed += 1;

            let instr = code[pc];
            pc += 1;

            let op = instr.opcode().ok_or(YieldReason::DeoptTrap)?;
            let dst = instr.dst() as usize;
            let a = instr.a() as usize;
            let b = instr.b() as usize;

            match op {
                Opcode::Nop => {}
                Opcode::Ldi => {
                    reg_set(&mut regs, dst, instr.imm() as i64)?;
                }
                Opcode::Ldc => {
                    let v = *ctx
                        .program
                        .consts
                        .ints
                        .get(instr.imm_u32() as usize)
                        .ok_or(YieldReason::DeoptTrap)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::Mov => {
                    let va = reg_get(&regs, a)?;
                    reg_set(&mut regs, dst, va)?;
                }
                Opcode::Ldf64 => {
                    let v = *ctx
                        .program
                        .consts
                        .floats
                        .get(instr.imm_u32() as usize)
                        .ok_or(YieldReason::DeoptTrap)?;
                    reg_set(&mut regs, dst, v.to_bits() as i64)?;
                }

                // --- Integer ---
                Opcode::IAdd => {
                    let v = i_add(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::ISub => {
                    let v = i_sub(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IMul => {
                    let v = i_mul(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IFloorDiv => {
                    let v = py_floordiv(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IMod => {
                    let v = py_floormod(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::INeg => {
                    let v = i_neg(reg_get(&regs, a)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IAbs => {
                    let v = i_abs(reg_get(&regs, a)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IMin => {
                    let v = reg_get(&regs, a)?.min(reg_get(&regs, b)?);
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IMax => {
                    let v = reg_get(&regs, a)?.max(reg_get(&regs, b)?);
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IEq => {
                    let v = (reg_get(&regs, a)? == reg_get(&regs, b)?) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::INe => {
                    let v = (reg_get(&regs, a)? != reg_get(&regs, b)?) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::ILt => {
                    let v = (reg_get(&regs, a)? < reg_get(&regs, b)?) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::ILe => {
                    let v = (reg_get(&regs, a)? <= reg_get(&regs, b)?) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IGt => {
                    let v = (reg_get(&regs, a)? > reg_get(&regs, b)?) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IGe => {
                    let v = (reg_get(&regs, a)? >= reg_get(&regs, b)?) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::INot => {
                    let v = (reg_get(&regs, a)? == 0) as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::IBool => {
                    let v = (reg_get(&regs, a)? != 0) as i64;
                    reg_set(&mut regs, dst, v)?;
                }

                // --- Fixed-Point ---
                Opcode::FxFromInt => {
                    let v = fx_from_int(reg_get(&regs, a)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxFloor => {
                    let v = fx_floor(reg_get(&regs, a)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxAdd => {
                    let v = fx_add(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxSub => {
                    let v = fx_sub(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxMul => {
                    let v = fx_mul(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxDiv => {
                    let v = fx_div(reg_get(&regs, a)?, reg_get(&regs, b)?)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxToF64 => {
                    let v = fx_to_f64(reg_get(&regs, a)?).to_bits() as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxCmpInt => {
                    let cmp = CmpOp::from_i32(instr.imm()).ok_or(YieldReason::DeoptTrap)?;
                    let v = cmp.eval(fx_cmp_int(reg_get(&regs, a)?, reg_get(&regs, b)?));
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FxCmpFx => {
                    let cmp = CmpOp::from_i32(instr.imm()).ok_or(YieldReason::DeoptTrap)?;
                    let v = cmp.eval(fx_cmp_fx(reg_get(&regs, a)?, reg_get(&regs, b)?));
                    reg_set(&mut regs, dst, v)?;
                }

                // --- Float ---
                Opcode::FAdd => {
                    let r = f64::from_bits(reg_get(&regs, a)? as u64)
                        + f64::from_bits(reg_get(&regs, b)? as u64);
                    reg_set(&mut regs, dst, r.to_bits() as i64)?;
                }
                Opcode::FSub => {
                    let r = f64::from_bits(reg_get(&regs, a)? as u64)
                        - f64::from_bits(reg_get(&regs, b)? as u64);
                    reg_set(&mut regs, dst, r.to_bits() as i64)?;
                }
                Opcode::FMul => {
                    let r = f64::from_bits(reg_get(&regs, a)? as u64)
                        * f64::from_bits(reg_get(&regs, b)? as u64);
                    reg_set(&mut regs, dst, r.to_bits() as i64)?;
                }
                Opcode::FDiv => {
                    let denom = f64::from_bits(reg_get(&regs, b)? as u64);
                    if denom == 0.0 {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let r = f64::from_bits(reg_get(&regs, a)? as u64) / denom;
                    reg_set(&mut regs, dst, r.to_bits() as i64)?;
                }
                Opcode::FMax => {
                    let fa = f64::from_bits(reg_get(&regs, a)? as u64);
                    let fb = f64::from_bits(reg_get(&regs, b)? as u64);
                    // Python max(a, b): returns a unless b > a.
                    let r = if fb > fa { fb } else { fa };
                    reg_set(&mut regs, dst, r.to_bits() as i64)?;
                }
                Opcode::FLt => {
                    let v = (f64::from_bits(reg_get(&regs, a)? as u64)
                        < f64::from_bits(reg_get(&regs, b)? as u64))
                        as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FLe => {
                    let v = (f64::from_bits(reg_get(&regs, a)? as u64)
                        <= f64::from_bits(reg_get(&regs, b)? as u64))
                        as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FGt => {
                    let v = (f64::from_bits(reg_get(&regs, a)? as u64)
                        > f64::from_bits(reg_get(&regs, b)? as u64))
                        as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FGe => {
                    let v = (f64::from_bits(reg_get(&regs, a)? as u64)
                        >= f64::from_bits(reg_get(&regs, b)? as u64))
                        as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::FEq => {
                    let v = (f64::from_bits(reg_get(&regs, a)? as u64)
                        == f64::from_bits(reg_get(&regs, b)? as u64))
                        as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::I2F => {
                    let v = (reg_get(&regs, a)? as f64).to_bits() as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::F2ITrunc => {
                    let v = f64_to_i64_trunc(f64::from_bits(reg_get(&regs, a)? as u64))?;
                    reg_set(&mut regs, dst, v)?;
                }

                // --- Control Flow ---
                Opcode::Jmp => {
                    pc = apply_branch(pc, instr.imm(), code.len())?;
                }
                Opcode::Jz => {
                    if reg_get(&regs, a)? == 0 {
                        pc = apply_branch(pc, instr.imm(), code.len())?;
                    }
                }
                Opcode::Jnz => {
                    if reg_get(&regs, a)? != 0 {
                        pc = apply_branch(pc, instr.imm(), code.len())?;
                    }
                }
                Opcode::InConstSet => {
                    let set = ctx
                        .program
                        .consts
                        .sets
                        .get(instr.imm_u32() as usize)
                        .ok_or(YieldReason::DeoptTrap)?;
                    let v = set.binary_search(&reg_get(&regs, a)?).is_ok() as i64;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::CallRule => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let callee_id = instr.imm_u32();
                    let arg_end = a.checked_add(b).ok_or(YieldReason::DeoptTrap)?;
                    if arg_end > MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let call_args = &regs[a..arg_end];
                    ctx.depth += 1;
                    let res = self.exec_frame(ctx, callee_id, call_args);
                    ctx.depth -= 1;
                    regs[dst] = res?;
                }
                Opcode::Ret => {
                    return reg_get(&regs, a);
                }

                // --- World Reads ---
                Opcode::LdChar => {
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let slot = instr.imm_u32() as usize;
                    let flat = ctx.world.char_flat(row, slot)?;
                    let v = match ctx.world.char_col_present[flat] {
                        COL_ABSENT => *ctx
                            .program
                            .char_col_defaults
                            .get(slot)
                            .ok_or(YieldReason::DeoptTrap)?,
                        COL_INLINE => ctx.world.char_cells[flat],
                        COL_SPILLED => return Err(YieldReason::DeoptSpill),
                        _ => return Err(YieldReason::DeoptTrap),
                    };
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::LdGlobal => {
                    let slot = instr.imm_u32() as usize;
                    let flat = ctx.world.global_flat(slot)?;
                    let v = match ctx.world.global_col_present[flat] {
                        COL_ABSENT => *ctx
                            .program
                            .global_col_defaults
                            .get(slot)
                            .ok_or(YieldReason::DeoptTrap)?,
                        COL_INLINE => ctx.world.global_cells[flat],
                        COL_SPILLED => return Err(YieldReason::DeoptSpill),
                        _ => return Err(YieldReason::DeoptTrap),
                    };
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::LdRowOfCid => {
                    let v = self
                        .memo
                        .row_of_int_key(reg_get(&regs, a)?)
                        .map(|r| r as i64)
                        .unwrap_or(-1);
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::LdCidOfRow => {
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    if !ctx.world.is_row_active(row) {
                        return Err(YieldReason::DeoptTrap);
                    }
                    reg_set(&mut regs, dst, ctx.world.row_int_keys[row])?;
                }
                Opcode::LdClock => {
                    reg_set(&mut regs, dst, ctx.world.clock)?;
                }
                Opcode::LdHour => {
                    let cal = &ctx.program.calendar;
                    let total_hours = py_floordiv(reg_get(&regs, a)?, cal.mins_per_hour)?;
                    reg_set(&mut regs, dst, py_floormod(total_hours, cal.hours_per_day)?)?;
                }
                Opcode::LdMin => {
                    let v = py_floormod(reg_get(&regs, a)?, ctx.program.calendar.mins_per_hour)?;
                    reg_set(&mut regs, dst, v)?;
                }
                Opcode::LdDow => {
                    let cal = &ctx.program.calendar;
                    let mpd = cal.mins_per_day().ok_or(YieldReason::DeoptOverflow)?;
                    let days = py_floordiv(reg_get(&regs, a)?, mpd)?;
                    let shifted = i_add(days, cal.day_offset)?;
                    reg_set(&mut regs, dst, py_floormod(shifted, cal.days_per_week)?)?;
                }
                Opcode::LdConstTbl => {
                    let tbl = ctx
                        .program
                        .consts
                        .tables
                        .get(instr.imm_u32() as usize)
                        .ok_or(YieldReason::DeoptTrap)?;
                    let idx =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let v = *tbl.get(idx).ok_or(YieldReason::DeoptTrap)?;
                    reg_set(&mut regs, dst, v)?;
                }

                // --- World Writes ---
                Opcode::StChar => {
                    if ctx.world.read_only {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let val = reg_get(&regs, b)?;
                    let slot = instr.imm_u32() as usize;
                    let flat = ctx.world.char_flat(row, slot)?;
                    if ctx.world.char_col_present[flat] == COL_SPILLED {
                        return Err(YieldReason::DeoptSpill);
                    }
                    self.undo_log.push(ScalarUndo {
                        lane_tag: LANE_CHAR_CELL,
                        flat_index: flat as i64,
                        old_cell: ctx.world.char_cells[flat],
                        old_present: ctx.world.char_col_present[flat] as i64,
                    });
                    ctx.world.char_cells[flat] = val;
                    ctx.world.char_col_present[flat] = COL_INLINE;
                    let ev = FeedEvent {
                        scope_code: SCOPE_CHARACTER,
                        row_id: row as i64,
                        slot_id: slot as i64,
                    };
                    self.feed_log.push(ev);
                    self.memo.apply_local_feed_event(
                        ev,
                        ctx.world,
                        &ctx.program.memo_tables,
                        &ctx.program.char_col_defaults,
                    );
                }
                Opcode::StGlobal => {
                    if ctx.world.read_only {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let val = reg_get(&regs, a)?;
                    let slot = instr.imm_u32() as usize;
                    let flat = ctx.world.global_flat(slot)?;
                    if ctx.world.global_col_present[flat] == COL_SPILLED {
                        return Err(YieldReason::DeoptSpill);
                    }
                    self.undo_log.push(ScalarUndo {
                        lane_tag: LANE_GLOBAL_CELL,
                        flat_index: flat as i64,
                        old_cell: ctx.world.global_cells[flat],
                        old_present: ctx.world.global_col_present[flat] as i64,
                    });
                    ctx.world.global_cells[flat] = val;
                    ctx.world.global_col_present[flat] = COL_INLINE;
                    let ev = FeedEvent {
                        scope_code: SCOPE_GLOBAL,
                        row_id: 0,
                        slot_id: slot as i64,
                    };
                    self.feed_log.push(ev);
                    self.memo.apply_local_feed_event(
                        ev,
                        ctx.world,
                        &ctx.program.memo_tables,
                        &ctx.program.char_col_defaults,
                    );
                }
                Opcode::DelChar => {
                    if ctx.world.read_only {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let slot = instr.imm_u32() as usize;
                    let flat = ctx.world.char_flat(row, slot)?;
                    if ctx.world.char_col_present[flat] == COL_SPILLED {
                        return Err(YieldReason::DeoptSpill);
                    }
                    self.undo_log.push(ScalarUndo {
                        lane_tag: LANE_CHAR_CELL,
                        flat_index: flat as i64,
                        old_cell: ctx.world.char_cells[flat],
                        old_present: ctx.world.char_col_present[flat] as i64,
                    });
                    ctx.world.char_cells[flat] = 0;
                    ctx.world.char_col_present[flat] = COL_ABSENT;
                    let ev = FeedEvent {
                        scope_code: SCOPE_CHARACTER,
                        row_id: row as i64,
                        slot_id: slot as i64,
                    };
                    self.feed_log.push(ev);
                    self.memo.apply_local_feed_event(
                        ev,
                        ctx.world,
                        &ctx.program.memo_tables,
                        &ctx.program.char_col_defaults,
                    );
                }

                // --- Memo & Tier Cascade ---
                Opcode::MemoProbe => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let prem_id = instr.imm_u32();
                    ctx.depth += 1;
                    let res = self.probe_premise(ctx, row, prem_id);
                    ctx.depth -= 1;
                    regs[dst] = res?.to_bits() as i64;
                }
                Opcode::TargetKnownFalse => {
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    if !ctx.world.is_row_active(row) {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let target = ctx
                        .program
                        .targets
                        .get(instr.imm_u32() as usize)
                        .ok_or(YieldReason::DeoptTrap)?;
                    reg_set(
                        &mut regs,
                        dst,
                        self.memo.is_target_known_false(row, &target.req_mask) as i64,
                    )?;
                }
                Opcode::ScanTier => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let row =
                        usize::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let tier_idx = instr.imm_u32();
                    let first_only = b != 0;
                    ctx.depth += 1;
                    let res = self.scan_tier(ctx, row, tier_idx, first_only);
                    ctx.depth -= 1;
                    regs[dst] = res?;
                }

                // --- RNG ---
                Opcode::RngRandom => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    regs[dst] = self.rng.random().to_bits() as i64;
                }
                Opcode::RngRandBelow => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let n = u64::try_from(reg_get(&regs, a)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let r = self.rng.randbelow(n)?;
                    regs[dst] = i64::try_from(r).map_err(|_| YieldReason::DeoptOverflow)?;
                }
                Opcode::RngRandInt => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let lo = reg_get(&regs, a)?;
                    let hi = reg_get(&regs, b)?;
                    regs[dst] = self.rng.randint(lo, hi)?;
                }
                Opcode::RngChoicesIdx => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let count =
                        usize::try_from(reg_get(&regs, b)?).map_err(|_| YieldReason::DeoptTrap)?;
                    let end_reg = a.checked_add(count).ok_or(YieldReason::DeoptTrap)?;
                    if count == 0 || end_reg > MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let mut weights = [0.0f64; MAX_REGS];
                    for (i, &bits) in regs[a..end_reg].iter().enumerate() {
                        weights[i] = f64::from_bits(bits as u64);
                    }
                    let idx = self.rng.choices_index(&weights[..count])?;
                    regs[dst] = idx as i64;
                }

                // --- Escapes & Sinks ---
                Opcode::CallPy => {
                    if dst >= MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    let arg_end = a.checked_add(b).ok_or(YieldReason::DeoptTrap)?;
                    if arg_end > MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    regs[dst] = self.invoke_host_raw(
                        ctx.host,
                        instr.imm_u32(),
                        &regs[a..arg_end],
                        YieldReason::ColdCallPy,
                    )?;
                }
                Opcode::Emit => {
                    let arg_end = a.checked_add(b).ok_or(YieldReason::DeoptTrap)?;
                    if arg_end > MAX_REGS {
                        return Err(YieldReason::DeoptTrap);
                    }
                    self.outbox.push(EmittedEvent {
                        sink_id: instr.imm_u32(),
                        args: regs[a..arg_end].to_vec(),
                    });
                    self.stats.emits += 1;
                }
                Opcode::Deopt => {
                    let reason = match YieldReason::from_u32(instr.imm_u32()) {
                        Some(r) if r != YieldReason::Completed => r,
                        _ => YieldReason::DeoptTrap,
                    };
                    return Err(reason);
                }
            }
        }

        // Falling off the end of a function without `Ret` is a bytecode error.
        Err(YieldReason::DeoptTrap)
    }

    fn invoke_host_raw(
        &mut self,
        host: &mut dyn HostCallback,
        py_fn_id: u32,
        args: &[i64],
        escape_reason: YieldReason,
    ) -> Result<i64, YieldReason> {
        self.stats.host_calls += 1;
        match host.call_py(py_fn_id, args) {
            HostCallResult::Int(v) => {
                self.stats.record_yield(escape_reason);
                Ok(v)
            }
            HostCallResult::Float(f) => {
                self.stats.record_yield(escape_reason);
                Ok(f.to_bits() as i64)
            }
            HostCallResult::Yield(reason) => Err(reason),
        }
    }

    fn invoke_host_f64(
        &mut self,
        host: &mut dyn HostCallback,
        py_fn_id: u32,
        args: &[i64],
        escape_reason: YieldReason,
    ) -> Result<f64, YieldReason> {
        self.stats.host_calls += 1;
        match host.call_py(py_fn_id, args) {
            HostCallResult::Float(f) => {
                self.stats.record_yield(escape_reason);
                Ok(f)
            }
            HostCallResult::Int(v) => {
                self.stats.record_yield(escape_reason);
                Ok(v as f64)
            }
            HostCallResult::Yield(reason) => Err(reason),
        }
    }

    fn probe_premise(
        &mut self,
        ctx: &mut ExecCtx<'_, '_>,
        row: usize,
        prem_id: u32,
    ) -> Result<f64, YieldReason> {
        if !ctx.world.is_row_active(row) {
            return Err(YieldReason::DeoptTrap);
        }
        let prem = ctx
            .program
            .premises
            .get(prem_id as usize)
            .ok_or(YieldReason::DeoptTrap)?;
        let overridden = prem.fn_id != NO_COMPILED_FN && self.is_fn_overridden(prem.fn_id);
        let cacheable = !overridden
            && prem.dep_class != DepClass::Uncacheable
            && (prem.prem_id as usize) < self.memo.premise_count();

        if cacheable {
            if let Some(cached) = self.memo.probe(row, prem.prem_id as usize) {
                self.stats.memo_hits += 1;
                if self.audit_memo {
                    let live =
                        self.eval_premise_uncached(ctx, row, prem.fn_id, prem.py_fn_id, false)?;
                    let live_clamped = if live > 0.0 { live } else { 0.0 };
                    if live_clamped.to_bits() != cached.to_bits() {
                        return Err(YieldReason::DeoptTrap);
                    }
                }
                return Ok(cached);
            }
        }

        self.stats.memo_misses += 1;
        let raw = self.eval_premise_uncached(ctx, row, prem.fn_id, prem.py_fn_id, overridden)?;
        let clamped = if raw > 0.0 { raw } else { 0.0 };
        self.memo
            .store(row, prem.prem_id as usize, clamped, cacheable);
        Ok(clamped)
    }

    fn eval_premise_uncached(
        &mut self,
        ctx: &mut ExecCtx<'_, '_>,
        row: usize,
        fn_id: u32,
        py_fn_id: u32,
        overridden: bool,
    ) -> Result<f64, YieldReason> {
        if overridden {
            return self.invoke_host_f64(
                ctx.host,
                py_fn_id,
                &[row as i64],
                YieldReason::ModPatched,
            );
        }
        if fn_id == NO_COMPILED_FN {
            return self.invoke_host_f64(
                ctx.host,
                py_fn_id,
                &[row as i64],
                YieldReason::ColdCallPy,
            );
        }
        let func = ctx
            .program
            .functions
            .get(fn_id as usize)
            .ok_or(YieldReason::DeoptTrap)?;
        if func.is_py_fallback {
            return self.invoke_host_f64(
                ctx.host,
                func.py_fn_id,
                &[row as i64],
                YieldReason::ColdCallPy,
            );
        }
        let bits = self.exec_frame(ctx, fn_id, &[row as i64])?;
        Ok(f64::from_bits(bits as u64))
    }

    /// Domain-free weighted-bucket tier scan matching `search_target`:
    /// - Rejects any target in O(1) via 4-word `known_false` bitmask.
    /// - Adds targets with empty `premise_ids` to the `base_weight` bucket and continues without
    ///   triggering `first_only` or `priority_threshold` early return.
    /// - Sums clamped premise weights (`max(w, 0.0)`), short-circuiting on `<= 0.0`.
    /// - Immediately returns `outcome_id` on `first_only` or when `weight >= threshold`.
    /// - Groups passing targets into insertion-ordered weight buckets, selects a bucket via
    ///   `rng.choices_index(&bucket_weights)`, sorts bucket entries by `sort_rank`, and selects
    ///   within the bucket via `rng.randbelow(bucket.len())`.
    /// - Returns `-1` when no target in the tier passes.
    fn scan_tier(
        &mut self,
        ctx: &mut ExecCtx<'_, '_>,
        row: usize,
        tier_idx: u32,
        first_only: bool,
    ) -> Result<i64, YieldReason> {
        if !ctx.world.is_row_active(row) {
            return Err(YieldReason::DeoptTrap);
        }
        self.stats.tier_scans += 1;

        let tier = ctx
            .program
            .tiers
            .get(tier_idx as usize)
            .ok_or(YieldReason::DeoptTrap)?;

        // Insertion-ordered weight buckets: `(weight, Vec<(sort_rank, outcome_id)>)`.
        let mut buckets: Vec<(f64, Vec<(u32, i64)>)> = Vec::new();

        for &tidx in &tier.target_indices {
            let target = ctx
                .program
                .targets
                .get(tidx as usize)
                .ok_or(YieldReason::DeoptTrap)?;

            if self.memo.is_target_known_false(row, &target.req_mask) {
                self.stats.known_false_skips += 1;
                continue;
            }

            if target.premise_ids.is_empty() {
                if target.base_weight > 0.0 && target.base_weight.is_finite() {
                    insert_bucket(
                        &mut buckets,
                        target.base_weight,
                        target.sort_rank,
                        target.outcome_id,
                    );
                }
                continue;
            }

            let mut sum = 0.0f64;
            let mut passed = true;
            for &pid in &target.premise_ids {
                let pw = self.probe_premise(ctx, row, pid)?;
                if pw > 0.0 && pw.is_finite() {
                    sum += pw;
                } else {
                    passed = false;
                    break;
                }
            }
            if !passed || !(sum > 0.0 && sum.is_finite()) {
                continue;
            }

            if first_only {
                return Ok(target.outcome_id);
            }

            let threshold = if target.priority_threshold > 0.0 {
                target.priority_threshold
            } else {
                tier.priority_threshold
            };
            if threshold > 0.0 && sum >= threshold {
                return Ok(target.outcome_id);
            }

            insert_bucket(&mut buckets, sum, target.sort_rank, target.outcome_id);
        }

        if buckets.is_empty() {
            return Ok(-1);
        }

        let bucket_weights: Vec<f64> = buckets.iter().map(|(w, _)| *w).collect();
        let chosen_bucket_idx = self.rng.choices_index(&bucket_weights)?;
        let entries = &mut buckets[chosen_bucket_idx].1;
        entries.sort_unstable_by_key(|&(rank, _)| rank);
        let chosen_entry_idx = self.rng.randbelow(entries.len() as u64)? as usize;
        Ok(entries[chosen_entry_idx].1)
    }
}

#[inline]
fn validate_entry(program: &VmProgram, world: &WorldSlices<'_>) -> Result<(), YieldReason> {
    world.validate(program.layout_hash)?;
    if program.format_version != PROGRAM_FORMAT_VERSION
        || program.abi_version != ABI_VERSION
        || program.calendar.mins_per_hour <= 0
        || program.calendar.hours_per_day <= 0
        || program.calendar.days_per_week <= 0
        || program.calendar.mins_per_day().is_none()
        || program.memo_tables.mins_per_hour <= 0
        || program.memo_tables.mins_per_day <= 0
    {
        return Err(YieldReason::DeoptTrap);
    }
    Ok(())
}

#[inline]
fn reg_get(regs: &[i64; MAX_REGS], idx: usize) -> Result<i64, YieldReason> {
    regs.get(idx).copied().ok_or(YieldReason::DeoptTrap)
}

#[inline]
fn reg_set(regs: &mut [i64; MAX_REGS], idx: usize, val: i64) -> Result<(), YieldReason> {
    let slot = regs.get_mut(idx).ok_or(YieldReason::DeoptTrap)?;
    *slot = val;
    Ok(())
}

#[inline]
fn insert_bucket(
    buckets: &mut Vec<(f64, Vec<(u32, i64)>)>,
    weight: f64,
    sort_rank: u32,
    outcome_id: i64,
) {
    let w_bits = weight.to_bits();
    if let Some((_, entries)) = buckets.iter_mut().find(|(w, _)| w.to_bits() == w_bits) {
        entries.push((sort_rank, outcome_id));
    } else {
        buckets.push((weight, vec![(sort_rank, outcome_id)]));
    }
}

#[inline]
fn apply_branch(pc: usize, rel: i32, code_len: usize) -> Result<usize, YieldReason> {
    let target = (pc as isize)
        .checked_add(rel as isize)
        .ok_or(YieldReason::DeoptTrap)?;
    if target < 0 || (target as usize) > code_len {
        return Err(YieldReason::DeoptTrap);
    }
    Ok(target as usize)
}
