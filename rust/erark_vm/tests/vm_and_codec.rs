use std::cell::RefCell;
use std::rc::Rc;

use erark_vm::abi::{
    HostCallResult, ScalarUndo, WorldSlicesMut, WorldView, YieldReason, ABI_VERSION, COL_ABSENT,
    COL_INLINE, COL_SPILLED, I64_MISSING_KEY, LANE_CHAR_CELL, LANE_CHAR_STRUCT_PRESENT,
    LANE_GLOBAL_CELL, LANE_GLOBAL_STRUCT_PRESENT, NUM_SCALE, SCOPE_CHARACTER, STRUCT_ABSENT,
    STRUCT_PRESENT, STRUCT_RAW,
};
use erark_vm::isa::{CmpOp, Instr, Opcode};
use erark_vm::memo::{mask_set, DepClass, MemoInvalidationTables, EMPTY_MASK};
use erark_vm::mt19937::Mt19937;
use erark_vm::program::{
    CalendarConfig, ConstPool, DecodeError, FuncDesc, PremiseDesc, TargetDesc, TierDesc, VmProgram,
    NO_COMPILED_FN,
};
use erark_vm::vm::{
    noop_call_py, ReadOnlyWorldHost, SliceWorldHost, VmEngine, VmHost, MAX_CALL_DEPTH,
};

struct MiniWorld {
    capacity: usize,
    row_limit: usize,
    char_stride: usize,
    char_struct_count: usize,
    global_stride: usize,
    global_struct_count: usize,
    clock: i64,
    read_only: bool,
    roster_epoch: u64,
    feed_generation: u64,
    char_cells: Vec<i64>,
    char_col_present: Vec<u8>,
    char_struct_present: Vec<u8>,
    char_col_to_struct: Vec<i32>,
    global_cells: Vec<i64>,
    global_col_present: Vec<u8>,
    global_struct_present: Vec<u8>,
    global_col_to_struct: Vec<i32>,
    rank: Vec<i64>,
    row_int_keys: Vec<i64>,
    journal_feed: Vec<i64>,
}

impl MiniWorld {
    fn new(capacity: usize, char_stride: usize, global_stride: usize) -> Self {
        let mut rank = vec![-1; capacity];
        let mut row_int_keys = vec![I64_MISSING_KEY; capacity];
        for r in 0..capacity {
            rank[r] = r as i64;
            row_int_keys[r] = (r as i64) * 10;
        }
        Self {
            capacity,
            row_limit: capacity,
            char_stride,
            char_struct_count: 0,
            global_stride,
            global_struct_count: 0,
            clock: 1505, // day 1, hour 1, minute 5
            read_only: false,
            roster_epoch: 1,
            feed_generation: 1,
            char_cells: vec![0; capacity * char_stride],
            char_col_present: vec![COL_ABSENT; capacity * char_stride],
            char_struct_present: Vec::new(),
            char_col_to_struct: Vec::new(),
            global_cells: vec![0; global_stride],
            global_col_present: vec![COL_ABSENT; global_stride],
            global_struct_present: Vec::new(),
            global_col_to_struct: Vec::new(),
            rank,
            row_int_keys,
            journal_feed: Vec::new(),
        }
    }

    fn view(&self) -> WorldView<'_> {
        WorldView {
            abi_version: ABI_VERSION,
            layout_hash: 0xDEAD_BEEF_CAFE_0001,
            num_scale: NUM_SCALE,
            char_stride: self.char_stride,
            char_struct_count: self.char_struct_count,
            global_stride: self.global_stride,
            global_struct_count: self.global_struct_count,
            row_count: self.row_limit,
            row_limit: self.row_limit,
            capacity: self.capacity,
            clock: self.clock,
            sub: 0,
            epoch: 0,
            roster_epoch: self.roster_epoch,
            feed_generation: self.feed_generation,
            read_only: self.read_only,
            char_cells: &self.char_cells,
            char_col_present: &self.char_col_present,
            char_struct_present: &self.char_struct_present,
            char_col_to_struct: &self.char_col_to_struct,
            global_cells: &self.global_cells,
            global_col_present: &self.global_col_present,
            global_struct_present: &self.global_struct_present,
            global_col_to_struct: &self.global_col_to_struct,
            rank: &self.rank,
            row_int_keys: &self.row_int_keys,
            journal_feed: &self.journal_feed,
        }
    }

    fn host(&mut self) -> SliceWorldHost<'_> {
        self.host_with(noop_call_py)
    }

    fn host_with<F>(&mut self, on_call_py: F) -> SliceWorldHost<'_, F>
    where
        F: FnMut(u32, &[i64], &mut Mt19937) -> HostCallResult,
    {
        SliceWorldHost {
            abi_version: ABI_VERSION,
            layout_hash: 0xDEAD_BEEF_CAFE_0001,
            num_scale: NUM_SCALE,
            char_stride: self.char_stride,
            char_struct_count: self.char_struct_count,
            global_stride: self.global_stride,
            global_struct_count: self.global_struct_count,
            row_count: self.row_limit,
            row_limit: self.row_limit,
            capacity: self.capacity,
            clock: self.clock,
            sub: 0,
            epoch: 0,
            roster_epoch: self.roster_epoch,
            feed_generation: self.feed_generation,
            read_only: self.read_only,
            char_cells: &mut self.char_cells,
            char_col_present: &mut self.char_col_present,
            char_struct_present: &mut self.char_struct_present,
            char_col_to_struct: &self.char_col_to_struct,
            global_cells: &mut self.global_cells,
            global_col_present: &mut self.global_col_present,
            global_struct_present: &mut self.global_struct_present,
            global_col_to_struct: &self.global_col_to_struct,
            rank: &self.rank,
            row_int_keys: &self.row_int_keys,
            journal_feed: &self.journal_feed,
            on_call_py,
        }
    }
}

fn make_func(id: u32, name: &str, args: u8, regs: u8, offset: usize, len: usize) -> FuncDesc {
    FuncDesc {
        id,
        name: name.to_owned(),
        arg_count: args,
        reg_count: regs,
        code_offset: offset as u32,
        code_len: len as u32,
        dep_class: DepClass::SelfRow,
        is_py_fallback: false,
        py_fn_id: id,
    }
}

#[test]
fn vm_arithmetic_fixed_float_control_world_and_rng_opcodes() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        calendar: CalendarConfig {
            mins_per_hour: 60,
            hours_per_day: 24,
            days_per_week: 7,
            day_offset: 0,
        },
        char_col_defaults: vec![77, 100],
        global_col_defaults: vec![55],
        consts: ConstPool {
            ints: vec![1_000_000_000_000, -7, 3],
            floats: vec![1.5, 2.5, 0.25],
            sets: vec![vec![10, 20, 30]],
            tables: vec![vec![100, 200, 300]],
        },
        ..VmProgram::default()
    };

    // fn 0: exercises constants, int, fixed-point, float, branches, const set/table, world reads, calendar, RNG, EMIT, CALLPY, CALL_RULE
    let fn0_code = vec![
        Instr::new(Opcode::Nop, 0, 0, 0, 0),
        Instr::new(Opcode::Ldi, 1, 0, 0, 10),         // r1 = 10
        Instr::new(Opcode::Ldc, 2, 0, 0, 1),          // r2 = -7
        Instr::new(Opcode::Ldc, 3, 0, 0, 2),          // r3 = 3
        Instr::new(Opcode::IFloorDiv, 4, 2, 3, 0),    // r4 = -7 // 3 = -3
        Instr::new(Opcode::IMod, 5, 2, 3, 0),         // r5 = -7 % 3 = 2
        Instr::new(Opcode::IAdd, 6, 4, 5, 0),         // r6 = -1
        Instr::new(Opcode::IAbs, 6, 6, 0, 0),         // r6 = 1
        Instr::new(Opcode::INeg, 7, 6, 0, 0),         // r7 = -1
        Instr::new(Opcode::IMin, 8, 7, 1, 0),         // r8 = -1
        Instr::new(Opcode::IMax, 9, 7, 1, 0),         // r9 = 10
        Instr::new(Opcode::ISub, 10, 9, 8, 0),        // r10 = 11
        Instr::new(Opcode::IMul, 10, 10, 3, 0),       // r10 = 33
        Instr::new(Opcode::IEq, 11, 10, 10, 0),       // 1
        Instr::new(Opcode::INe, 12, 10, 1, 0),        // 1
        Instr::new(Opcode::ILt, 13, 1, 10, 0),        // 1
        Instr::new(Opcode::ILe, 14, 1, 1, 0),         // 1
        Instr::new(Opcode::IGt, 15, 10, 1, 0),        // 1
        Instr::new(Opcode::IGe, 16, 10, 10, 0),       // 1
        Instr::new(Opcode::INot, 17, 16, 0, 0),       // 0
        Instr::new(Opcode::IBool, 18, 10, 0, 0),      // 1
        // Fixed-point: (2.5 * 4.0) / 2.0 = 5.0 -> floor = 5
        Instr::new(Opcode::Ldi, 19, 0, 0, 25_000),    // 2.5
        Instr::new(Opcode::Ldi, 20, 0, 0, 4),
        Instr::new(Opcode::FxFromInt, 20, 20, 0, 0),  // 4.0
        Instr::new(Opcode::FxMul, 21, 19, 20, 0),     // 10.0
        Instr::new(Opcode::Ldi, 22, 0, 0, 20_000),    // 2.0
        Instr::new(Opcode::FxDiv, 23, 21, 22, 0),     // 5.0
        Instr::new(Opcode::FxAdd, 23, 23, 19, 0),     // 7.5
        Instr::new(Opcode::FxSub, 23, 23, 19, 0),     // 5.0
        Instr::new(Opcode::FxCmpInt, 24, 23, 20, CmpOp::Gt as i32), // 5.0 > 4 => 0? wait r20=40000!
        Instr::new(Opcode::Ldi, 25, 0, 0, 5),
        Instr::new(Opcode::FxCmpInt, 24, 23, 25, CmpOp::Eq as i32), // 5.0 == 5 => 1
        Instr::new(Opcode::FxCmpFx, 25, 23, 21, CmpOp::Lt as i32),  // 5.0 < 10.0 => 1
        Instr::new(Opcode::FxFloor, 26, 23, 0, 0),                  // 5
        Instr::new(Opcode::FxToF64, 27, 23, 0, 0),                  // 5.0f64
        // Float ops: ((5.0 + 1.5) - 2.5) * 2.5 / 0.25 = 40.0
        Instr::new(Opcode::Ldf64, 28, 0, 0, 0),       // 1.5
        Instr::new(Opcode::Ldf64, 29, 0, 0, 1),       // 2.5
        Instr::new(Opcode::Ldf64, 30, 0, 0, 2),       // 0.25
        Instr::new(Opcode::FAdd, 31, 27, 28, 0),      // 6.5
        Instr::new(Opcode::FSub, 31, 31, 29, 0),      // 4.0
        Instr::new(Opcode::FMul, 31, 31, 29, 0),      // 10.0
        Instr::new(Opcode::FDiv, 31, 31, 30, 0),      // 40.0
        Instr::new(Opcode::FMax, 32, 31, 29, 0),      // 40.0
        Instr::new(Opcode::FLt, 33, 29, 32, 0),       // 1
        Instr::new(Opcode::FLe, 33, 32, 32, 0),       // 1
        Instr::new(Opcode::FGt, 33, 32, 29, 0),       // 1
        Instr::new(Opcode::FGe, 33, 32, 32, 0),       // 1
        Instr::new(Opcode::FEq, 33, 32, 31, 0),       // 1
        Instr::new(Opcode::F2ITrunc, 34, 32, 0, 0),   // 40
        Instr::new(Opcode::I2F, 35, 34, 0, 0),        // 40.0
        Instr::new(Opcode::F2ITrunc, 35, 35, 0, 0),   // 40
        // World reads + calendar + const set/table + key lookup
        Instr::new(Opcode::LdChar, 36, 0, 0, 0),      // row r0=0, col 0 absent -> default 77
        Instr::new(Opcode::LdGlobal, 37, 0, 0, 0),    // global 0 absent -> default 55
        Instr::new(Opcode::LdClock, 38, 0, 0, 0),     // 1505
        Instr::new(Opcode::LdHour, 39, 38, 0, 0),     // (1505 // 60) % 24 = 1
        Instr::new(Opcode::LdMin, 40, 38, 0, 0),      // 1505 % 60 = 5
        Instr::new(Opcode::LdDow, 41, 38, 0, 0),      // (1505 // 1440) % 7 = 1
        Instr::new(Opcode::Ldi, 42, 0, 0, 20),
        Instr::new(Opcode::LdRowOfCid, 43, 42, 0, 0), // cid 20 -> row 2
        Instr::new(Opcode::LdCidOfRow, 44, 43, 0, 0), // row 2 -> cid 20
        Instr::new(Opcode::InConstSet, 45, 44, 0, 0), // 20 in {10,20,30} -> 1
        Instr::new(Opcode::LdConstTbl, 46, 43, 0, 0), // tbl[2] -> 300
        // Control flow + CALL_RULE + EMIT + CALLPY + RNG
        Instr::new(Opcode::Jz, 0, 45, 0, 1),          // not taken
        Instr::new(Opcode::Jnz, 0, 45, 0, 1),         // skips next instruction
        Instr::new(Opcode::Deopt, 0, 0, 0, YieldReason::DeoptTrap as i32), // skipped!
        Instr::new(Opcode::Mov, 50, 46, 0, 0),        // arg0 = 300
        Instr::new(Opcode::CallRule, 47, 50, 1, 1),   // fn 1(300) -> 301
        Instr::new(Opcode::Emit, 0, 47, 1, 99),       // emit sink 99 with [301]
        Instr::new(Opcode::CallPy, 48, 47, 1, 7),     // host fn 7(301) -> 602
        Instr::new(Opcode::RngRandom, 51, 0, 0, 0),
        Instr::new(Opcode::Ldi, 52, 0, 0, 10),
        Instr::new(Opcode::RngRandBelow, 53, 52, 0, 0),
        Instr::new(Opcode::Ldi, 54, 0, 0, 5),
        Instr::new(Opcode::RngRandInt, 55, 54, 52, 0),
        // RngChoicesIdx over r28..r31 (3 float weights)
        Instr::new(Opcode::Ldi, 56, 0, 0, 3),
        Instr::new(Opcode::RngChoicesIdx, 57, 28, 56, 0),
        // Sum key results into r60: 33 + 5 + 40 + 77 + 55 + 1 + 5 + 1 + 300 + 301 + 602 = 1420
        Instr::new(Opcode::IAdd, 60, 10, 26, 0),      // 38
        Instr::new(Opcode::IAdd, 60, 60, 35, 0),      // 78
        Instr::new(Opcode::IAdd, 60, 60, 36, 0),      // 155
        Instr::new(Opcode::IAdd, 60, 60, 37, 0),      // 210
        Instr::new(Opcode::IAdd, 60, 60, 39, 0),      // 211
        Instr::new(Opcode::IAdd, 60, 60, 40, 0),      // 216
        Instr::new(Opcode::IAdd, 60, 60, 41, 0),      // 217
        Instr::new(Opcode::IAdd, 60, 60, 46, 0),      // 517
        Instr::new(Opcode::IAdd, 60, 60, 47, 0),      // 818
        Instr::new(Opcode::IAdd, 60, 60, 48, 0),      // 1420
        Instr::new(Opcode::Jmp, 0, 0, 0, 1),          // skips next
        Instr::new(Opcode::Ldi, 60, 0, 0, -999),      // skipped
        Instr::new(Opcode::Ret, 0, 60, 0, 0),
    ];

    // fn 1(x): return x + 1
    let fn1_code = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 1),
        Instr::new(Opcode::IAdd, 2, 0, 1, 0),
        Instr::new(Opcode::Ret, 0, 2, 0, 0),
    ];

    let fn0_len = fn0_code.len();
    let fn1_offset = fn0_len;
    let fn1_len = fn1_code.len();
    prog.code.extend(fn0_code);
    prog.code.extend(fn1_code);
    prog.functions.push(make_func(0, "main", 1, 64, 0, fn0_len));
    prog.functions
        .push(make_func(1, "inc", 1, 4, fn1_offset, fn1_len));

    // Verify binary round-trip preserves exact execution!
    let encoded = prog.to_bytes();
    let decoded = VmProgram::from_bytes(&encoded).expect("round-trip decode");
    assert_eq!(decoded, prog);

    let mut world = MiniWorld::new(4, 2, 1);
    let mut engine = VmEngine::for_program(&decoded, 101);
    let mut calls: Vec<(u32, Vec<i64>)> = Vec::new();
    let outcome = {
        let mut host = world.host_with(|fn_id, args, _rng| {
            calls.push((fn_id, args.to_vec()));
            assert_eq!(fn_id, 7);
            HostCallResult::Int(args[0] * 2)
        });
        engine.exec_func(&decoded, &mut host, 0, &[0])
    };
    assert_eq!(outcome.reason, YieldReason::Completed);
    assert_eq!(outcome.value, 1420);
    assert!(outcome.ops_executed > 70);
    assert_eq!(engine.outbox.len(), 1);
    assert_eq!(engine.outbox[0].sink_id, 99);
    assert_eq!(engine.outbox[0].args, vec![301]);
    assert_eq!(calls, vec![(7, vec![301])]);
    assert_eq!(engine.stats.host_calls, 1);
    assert_eq!(engine.stats.emits, 1);
}

#[test]
fn vm_writes_and_full_rollback_on_trap_or_spill() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![10, 20],
        global_col_defaults: vec![30],
        ..VmProgram::default()
    };

    // fn 0: mutates char(0,0), global(0), deletes char(0,1), emits event, then divides by zero!
    let fn0_code = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 999),
        Instr::new(Opcode::StChar, 0, 0, 1, 0),
        Instr::new(Opcode::StGlobal, 0, 1, 0, 0),
        Instr::new(Opcode::DelChar, 0, 0, 0, 1),
        Instr::new(Opcode::Emit, 0, 1, 1, 42),
        Instr::new(Opcode::Ldi, 2, 0, 0, 0),
        Instr::new(Opcode::IFloorDiv, 3, 1, 2, 0), // trap!
        Instr::new(Opcode::Ret, 0, 3, 0, 0),
    ];
    // fn 1: reads spilled cell char(0, 0) -> DeoptSpill
    let fn1_code = vec![
        Instr::new(Opcode::LdChar, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 2: infinite recursion -> hits MAX_CALL_DEPTH -> DeoptTrap
    let fn2_code = vec![
        Instr::new(Opcode::CallRule, 1, 0, 1, 2),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];

    let o0 = 0;
    let o1 = fn0_code.len();
    let o2 = o1 + fn1_code.len();
    prog.code.extend(fn0_code);
    prog.code.extend(fn1_code);
    prog.code.extend(fn2_code);
    prog.functions.push(make_func(0, "trap_write", 1, 8, o0, o1));
    prog.functions
        .push(make_func(1, "read_spill", 1, 4, o1, o2 - o1));
    prog.functions
        .push(make_func(2, "recurse", 1, 4, o2, prog.code.len() - o2));

    let mut world = MiniWorld::new(2, 2, 1);
    world.char_cells[0] = 111;
    world.char_col_present[0] = COL_INLINE;
    world.char_cells[1] = 222;
    world.char_col_present[1] = COL_INLINE;
    world.global_cells[0] = 333;
    world.global_col_present[0] = COL_INLINE;

    let mut engine = VmEngine::for_program(&prog, 1);

    // 1. Trapping write rolls back every mutation, undo/feed scratch, and outbox
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[0]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
    }
    assert_eq!(world.char_cells[0], 111);
    assert_eq!(world.char_col_present[0], COL_INLINE);
    assert_eq!(world.char_cells[1], 222);
    assert_eq!(world.char_col_present[1], COL_INLINE);
    assert_eq!(world.global_cells[0], 333);
    assert_eq!(world.global_col_present[0], COL_INLINE);
    assert!(engine.undo_log.is_empty());
    assert!(engine.feed_log.is_empty());
    assert!(engine.outbox.is_empty());
    assert_eq!(engine.stats.rollbacks, 1);

    // 2. Read-only mode forbids StChar
    world.read_only = true;
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[0]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
    }
    world.read_only = false;

    // 3. Spilled cell triggers DeoptSpill cleanly
    world.char_col_present[0] = COL_SPILLED;
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 1, &[0]);
        assert_eq!(out.reason, YieldReason::DeoptSpill);
    }
    assert_eq!(engine.stats.yield_count(YieldReason::DeoptSpill), 1);

    // 4. Recursion past MAX_CALL_DEPTH traps cleanly
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 2, &[0]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
        assert!(out.ops_executed <= MAX_CALL_DEPTH as u64 + 1);
    }
}

#[test]
fn vm_scan_tier_memo_known_false_overrides_and_rng_parity() {
    let mut tables = MemoInvalidationTables {
        premise_count: 4,
        char_self_mask: vec![EMPTY_MASK; 2],
        ..MemoInvalidationTables::default()
    };
    mask_set(&mut tables.char_self_mask[0], 0);
    mask_set(&mut tables.char_self_mask[1], 1);

    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![0, 0],
        consts: ConstPool {
            floats: vec![0.0, 2.0, 5.0, 150.0],
            ..ConstPool::default()
        },
        memo_tables: tables,
        ..VmProgram::default()
    };

    // fn 0 (prem 0): if char(row, col 0) != 0 -> return 2.0 else 0.0
    let fn0 = vec![
        Instr::new(Opcode::LdChar, 1, 0, 0, 0),
        Instr::new(Opcode::Jz, 0, 1, 0, 2),
        Instr::new(Opcode::Ldf64, 2, 0, 0, 1), // 2.0
        Instr::new(Opcode::Ret, 0, 2, 0, 0),
        Instr::new(Opcode::Ldf64, 2, 0, 0, 0), // 0.0
        Instr::new(Opcode::Ret, 0, 2, 0, 0),
    ];
    // fn 1 (prem 1): if char(row, col 1) == 2 -> 150.0, elif col 1 == 1 -> 5.0, else 0.0
    let fn1 = vec![
        Instr::new(Opcode::LdChar, 1, 0, 0, 1),
        Instr::new(Opcode::Ldi, 2, 0, 0, 2),
        Instr::new(Opcode::IEq, 3, 1, 2, 0),
        Instr::new(Opcode::Jz, 0, 3, 0, 2),
        Instr::new(Opcode::Ldf64, 4, 0, 0, 3), // 150.0
        Instr::new(Opcode::Ret, 0, 4, 0, 0),
        Instr::new(Opcode::Jz, 0, 1, 0, 2),
        Instr::new(Opcode::Ldf64, 4, 0, 0, 2), // 5.0
        Instr::new(Opcode::Ret, 0, 4, 0, 0),
        Instr::new(Opcode::Ldf64, 4, 0, 0, 0), // 0.0
        Instr::new(Opcode::Ret, 0, 4, 0, 0),
    ];
    // fn 2: wrapper calling ScanTier(row=r0, tier=0, first_only=0)
    let fn2 = vec![
        Instr::new(Opcode::ScanTier, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 3: wrapper calling TargetKnownFalse(row=r0, target=0)
    let fn3 = vec![
        Instr::new(Opcode::TargetKnownFalse, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];

    let o0 = 0;
    let o1 = fn0.len();
    let o2 = o1 + fn1.len();
    let o3 = o2 + fn2.len();
    prog.code.extend(fn0);
    prog.code.extend(fn1);
    prog.code.extend(fn2);
    prog.code.extend(fn3);
    prog.functions.push(make_func(0, "p0", 1, 8, o0, o1));
    prog.functions.push(make_func(1, "p1", 1, 8, o1, o2 - o1));
    prog.functions.push(make_func(2, "scan", 1, 4, o2, o3 - o2));
    prog.functions
        .push(make_func(3, "kf", 1, 4, o3, prog.code.len() - o3));

    prog.premises = vec![
        PremiseDesc {
            prem_id: 0,
            fn_id: 0,
            py_fn_id: 100,
            dep_class: DepClass::SelfRow,
        },
        PremiseDesc {
            prem_id: 1,
            fn_id: 1,
            py_fn_id: 101,
            dep_class: DepClass::SelfRow,
        },
        PremiseDesc {
            prem_id: 2,
            fn_id: NO_COMPILED_FN,
            py_fn_id: 102,
            dep_class: DepClass::Uncacheable,
        },
    ];

    let mut mask_p0 = EMPTY_MASK;
    mask_set(&mut mask_p0, 0);
    let mut mask_p0_p1 = EMPTY_MASK;
    mask_set(&mut mask_p0_p1, 0);
    mask_set(&mut mask_p0_p1, 1);

    prog.targets = vec![
        // target 0: requires prem 0 & prem 1 -> outcome 1001, sort_rank 2
        TargetDesc {
            target_id: 0,
            outcome_id: 1001,
            sort_rank: 2,
            req_mask: mask_p0_p1,
            premise_ids: vec![0, 1],
            base_weight: 1.0,
            priority_threshold: 0.0,
        },
        // target 1: requires prem 0 & prem 1 -> outcome 1002, sort_rank 1 (tied weight bucket!)
        TargetDesc {
            target_id: 1,
            outcome_id: 1002,
            sort_rank: 1,
            req_mask: mask_p0_p1,
            premise_ids: vec![0, 1],
            base_weight: 1.0,
            priority_threshold: 0.0,
        },
        // target 2: requires prem 0 only -> outcome 1003, sort_rank 0 (weight 2.0)
        TargetDesc {
            target_id: 2,
            outcome_id: 1003,
            sort_rank: 0,
            req_mask: mask_p0,
            premise_ids: vec![0],
            base_weight: 1.0,
            priority_threshold: 0.0,
        },
    ];
    prog.tiers = vec![TierDesc {
        tier_id: 0,
        target_indices: vec![0, 1, 2],
        priority_threshold: 100.0, // supplied by program data, not hardcoded in VM
    }];

    let mut world = MiniWorld::new(2, 2, 0);
    // Start with col 0 = 0 (prem 0 false) -> all 3 targets fail!
    let mut engine = VmEngine::for_program(&prog, 101);
    let host_cb = |py_id: u32, _args: &[i64], _rng: &mut Mt19937| {
        if py_id == 100 {
            HostCallResult::Float(10.0)
        } else {
            HostCallResult::Float(3.0)
        }
    };

    {
        let mut host = world.host_with(host_cb);
        let res = engine.exec_func(&prog, &mut host, 2, &[0]);
        assert_eq!(res.reason, YieldReason::Completed);
        assert_eq!(res.value, -1); // no target matched
        // Target 0 evaluated prem 0 (false); Targets 1 & 2 were skipped via known_false!
        assert_eq!(engine.stats.known_false_skips, 2);

        let kf = engine.exec_func(&prog, &mut host, 3, &[0]);
        assert_eq!(kf.value, 1);
    }

    // Now set col 0 = 1, col 1 = 1 via feed -> invalidates prem 0 & 1.
    // Targets 0 & 1 both get weight 2.0 + 5.0 = 7.0 (bucket 0: sorted [1002, 1001]);
    // Target 2 gets weight 2.0 (bucket 1: [1003]).
    world.char_cells[0] = 1;
    world.char_col_present[0] = COL_INLINE;
    world.char_cells[1] = 1;
    world.char_col_present[1] = COL_INLINE;
    world
        .journal_feed
        .extend_from_slice(&[SCOPE_CHARACTER, 0, 0, SCOPE_CHARACTER, 0, 1]);

    // Mirror exact RNG sequence independently to prove bit-exact bucket+tie-break parity
    let mut ref_rng = engine.rng.clone();
    let expected_bucket = ref_rng.choices_index(&[7.0, 2.0]).unwrap();
    let expected_outcome = if expected_bucket == 0 {
        let idx = ref_rng.randbelow(2).unwrap() as usize;
        [1002i64, 1001][idx]
    } else {
        let _ = ref_rng.randbelow(1).unwrap();
        1003
    };

    {
        let mut host = world.host_with(host_cb);
        let res = engine.exec_func(&prog, &mut host, 2, &[0]);
        assert_eq!(res.reason, YieldReason::Completed);
        assert_eq!(res.value, expected_outcome);
    }
    // RNG state must match reference RNG identically!
    assert_eq!(engine.rng.getstate(), ref_rng.getstate());

    // Priority threshold (>= 100.0): set col 1 = 2 -> target 0 weight = 2 + 150 = 152 >= 100
    // Must return target 0 (1001) immediately without consuming RNG!
    world.char_cells[1] = 2;
    world.journal_feed.extend_from_slice(&[SCOPE_CHARACTER, 0, 1]);
    let rng_before = engine.rng.getstate();
    {
        let mut host = world.host_with(host_cb);
        let res = engine.exec_func(&prog, &mut host, 2, &[0]);
        assert_eq!(res.value, 1001);
    }
    assert_eq!(engine.rng.getstate(), rng_before);

    // first_only = true returns first passing target immediately without consuming RNG
    world.char_cells[1] = 1;
    world.journal_feed.extend_from_slice(&[SCOPE_CHARACTER, 0, 1]);
    let rng_before2 = engine.rng.getstate();
    {
        let mut host = world.host_with(host_cb);
        let res = engine
            .eval_scan_tier(&prog, &mut host, 0, 0, true)
            .unwrap();
        assert_eq!(res, 1001);
    }
    assert_eq!(engine.rng.getstate(), rng_before2);

    // Mod override routes prem 0 through VmHost::call_py (returning 10.0) & records ModPatched
    engine.set_fn_override(0, true);
    {
        let mut host = world.host_with(host_cb);
        let w = engine.eval_premise(&prog, &mut host, 0, 0).unwrap();
        assert_eq!(w, 10.0);
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ModPatched), 1);

    // Cold uncompiled premise (prem 2) routes via VmHost::call_py and records ColdCallPy
    {
        let mut host = world.host_with(host_cb);
        let w = engine.eval_premise(&prog, &mut host, 0, 2).unwrap();
        assert_eq!(w, 3.0);
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ColdCallPy), 1);

    // Memo audit mode catches undetected mutation if feed was omitted
    engine.set_fn_override(0, false);
    engine.audit_memo = true;
    {
        let mut host = world.host_with(host_cb);
        // Prime memo with col 0 = 1 -> 2.0
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 0), Ok(2.0));
        // Second call hits memo and passes audit
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 0), Ok(2.0));
    }
    // Mutate col 0 WITHOUT recording feed event -> audit mode MUST catch mismatch!
    world.char_cells[0] = 0;
    {
        let mut host = world.host_with(host_cb);
        assert_eq!(
            engine.eval_premise(&prog, &mut host, 0, 0),
            Err(YieldReason::DeoptTrap)
        );
    }
}

#[test]
fn program_from_bytes_rejects_malformed_without_panicking() {
    let mut prog = VmProgram::default();
    prog.code.push(Instr::new(Opcode::Ret, 0, 0, 0, 0));
    prog.functions.push(make_func(0, "ok", 0, 1, 0, 1));
    let valid = prog.to_bytes();
    assert_eq!(VmProgram::from_bytes(&valid), Ok(prog));

    // Every strict prefix must return Err(Truncated) with zero panics
    for cut in 0..valid.len() {
        let res = VmProgram::from_bytes(&valid[..cut]);
        assert!(res.is_err(), "truncated length {cut} must fail");
    }

    // Trailing garbage byte
    let mut trailing = valid.clone();
    trailing.push(0xAA);
    assert_eq!(
        VmProgram::from_bytes(&trailing),
        Err(DecodeError::TrailingBytes(1))
    );

    // Bad magic
    let mut bad_magic = valid.clone();
    bad_magic[0] = b'X';
    assert!(matches!(
        VmProgram::from_bytes(&bad_magic),
        Err(DecodeError::BadMagic(_))
    ));

    // Unsupported format version
    let mut bad_ver = valid.clone();
    bad_ver[4..8].copy_from_slice(&99u32.to_le_bytes());
    assert_eq!(
        VmProgram::from_bytes(&bad_ver),
        Err(DecodeError::UnsupportedVersion(99))
    );

    // Unsupported ABI version
    let mut bad_abi = valid.clone();
    bad_abi[8..12].copy_from_slice(&7u32.to_le_bytes());
    assert_eq!(
        VmProgram::from_bytes(&bad_abi),
        Err(DecodeError::UnsupportedAbiVersion(7))
    );

    // Malicious huge section count (must fail LimitExceeded, never OOM)
    let mut huge = valid.clone();
    // Offset of char_col_defaults count: 4(magic)+4(ver)+4(abi)+8(hash)+32(cal) = 52
    huge[52..56].copy_from_slice(&u32::MAX.to_le_bytes());
    assert!(matches!(
        VmProgram::from_bytes(&huge),
        Err(DecodeError::LimitExceeded(_))
    ));

    // Invalid opcode in code stream
    let mut bad_op_prog = VmProgram::default();
    bad_op_prog.code.push(Instr::from_raw(0xFE, 0, 0, 0, 0));
    assert!(matches!(
        VmProgram::from_bytes(&bad_op_prog.to_bytes()),
        Err(DecodeError::InvalidOpcode { index: 0, raw: 0xFE })
    ));

    // Out-of-range register >= 64
    let mut bad_reg_prog = VmProgram::default();
    bad_reg_prog
        .code
        .push(Instr::new(Opcode::Ldi, 64, 0, 0, 1));
    assert!(matches!(
        VmProgram::from_bytes(&bad_reg_prog.to_bytes()),
        Err(DecodeError::InvalidRegister { index: 0, reg: 64 })
    ));
}

#[test]
fn py_fallback_premise_converts_int_result_as_f64_not_raw_bits() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        memo_tables: MemoInvalidationTables {
            premise_count: 2,
            ..MemoInvalidationTables::default()
        },
        ..VmProgram::default()
    };
    prog.functions.push(FuncDesc {
        id: 0,
        name: "py_fallback_prem".to_owned(),
        arg_count: 1,
        reg_count: 1,
        code_offset: 0,
        code_len: 0,
        dep_class: DepClass::Uncacheable,
        is_py_fallback: true,
        py_fn_id: 77,
    });
    prog.premises.push(PremiseDesc {
        prem_id: 0,
        fn_id: 0,
        py_fn_id: 77,
        dep_class: DepClass::Uncacheable,
    });

    let mut world = MiniWorld::new(2, 1, 0);
    let mut engine = VmEngine::for_program(&prog, 1);
    let mut host = world.host_with(|fn_id, args, _rng| {
        assert_eq!(fn_id, 77);
        assert_eq!(args, &[0]);
        HostCallResult::Int(1)
    });

    let w = engine
        .eval_premise(&prog, &mut host, 0, 0)
        .expect("py_fallback premise should succeed");
    assert_eq!(w, 1.0);
    assert_eq!(engine.stats.yield_count(YieldReason::ColdCallPy), 1);
}

#[test]
fn truncated_headers_with_large_section_counts_fail_without_huge_prealloc() {
    let base = VmProgram::default().to_bytes();
    // Base header layout before sections:
    // magic(4) + ver(4) + abi(4) + layout_hash(8) + calendar(32) = 52
    // char_col_defaults len(4) = 56
    // global_col_defaults len(4) = 60
    // consts.ints len(4) = 64
    // consts.floats len(4) = 68
    // consts.sets len(4) = 72
    // consts.tables len(4) = 76
    // code len(4) = 80
    // functions len(4) = 84
    // premises len(4) = 88
    // targets len(4) = 92
    // tiers len(4) = 96
    let section_offsets = [68usize, 72, 76, 80, 84, 88, 92];
    for &off in &section_offsets {
        let mut buf = base[..off + 4].to_vec();
        // Set count to 1_000_000 (within MAX_SECTION_ITEMS) with 0 remaining bytes.
        buf[off..off + 4].copy_from_slice(&1_000_000u32.to_le_bytes());
        assert_eq!(
            VmProgram::from_bytes(&buf),
            Err(DecodeError::Truncated),
            "truncated header at offset {off} must return Truncated"
        );
    }
}

#[test]
fn host_yield_counts_recorded_exactly_once_for_cold_and_mod_patched() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        memo_tables: MemoInvalidationTables {
            premise_count: 4,
            ..MemoInvalidationTables::default()
        },
        ..VmProgram::default()
    };
    // fn 0: compiled function calling CallPy
    let fn0 = vec![
        Instr::new(Opcode::CallPy, 1, 0, 1, 10),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 1: is_py_fallback
    // fn 2: compiled normal function (to be overridden with ModPatched)
    let fn2 = vec![Instr::new(Opcode::Ret, 0, 0, 0, 0)];
    prog.code.extend(fn0.iter().copied());
    prog.code.extend(fn2.iter().copied());
    prog.functions.push(make_func(0, "callpy", 1, 4, 0, fn0.len()));
    prog.functions.push(FuncDesc {
        id: 1,
        name: "py_fb".to_owned(),
        arg_count: 1,
        reg_count: 1,
        code_offset: 0,
        code_len: 0,
        dep_class: DepClass::Uncacheable,
        is_py_fallback: true,
        py_fn_id: 11,
    });
    prog.functions
        .push(make_func(2, "normal", 1, 2, fn0.len(), fn2.len()));
    prog.premises = vec![
        PremiseDesc {
            prem_id: 0,
            fn_id: NO_COMPILED_FN,
            py_fn_id: 12,
            dep_class: DepClass::Uncacheable,
        },
        PremiseDesc {
            prem_id: 1,
            fn_id: 2,
            py_fn_id: 13,
            dep_class: DepClass::Uncacheable,
        },
    ];

    let mut world = MiniWorld::new(2, 1, 0);

    // 1. Opcode::CallPy with noop_call_py -> exact 1 ColdCallPy
    let mut engine = VmEngine::for_program(&prog, 1);
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[0]);
        assert_eq!(out.reason, YieldReason::ColdCallPy);
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ColdCallPy), 1);

    // 2. is_py_fallback function via exec_func with noop_call_py -> exact 1 ColdCallPy
    engine.stats.reset();
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 1, &[0]);
        assert_eq!(out.reason, YieldReason::ColdCallPy);
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ColdCallPy), 1);

    // 3. NO_COMPILED_FN premise with noop_call_py -> exact 1 ColdCallPy
    engine.stats.reset();
    {
        let mut host = world.host();
        assert_eq!(
            engine.eval_premise(&prog, &mut host, 0, 0),
            Err(YieldReason::ColdCallPy)
        );
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ColdCallPy), 1);

    // 4. Overridden function / premise yielding ModPatched -> exact 1 ModPatched
    engine.set_fn_override(2, true);
    engine.stats.reset();
    {
        let mut host = world.host_with(|_, _, _| HostCallResult::Yield(YieldReason::ModPatched));
        let out = engine.exec_func(&prog, &mut host, 2, &[0]);
        assert_eq!(out.reason, YieldReason::ModPatched);
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ModPatched), 1);

    engine.stats.reset();
    {
        let mut host = world.host_with(|_, _, _| HostCallResult::Yield(YieldReason::ModPatched));
        assert_eq!(
            engine.eval_premise(&prog, &mut host, 0, 1),
            Err(YieldReason::ModPatched)
        );
    }
    assert_eq!(engine.stats.yield_count(YieldReason::ModPatched), 1);
}

#[test]
fn scan_tier_empty_premise_target_does_not_short_circuit_first_only_or_threshold() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        consts: ConstPool {
            floats: vec![5.0, 150.0],
            ..ConstPool::default()
        },
        memo_tables: MemoInvalidationTables {
            premise_count: 2,
            ..MemoInvalidationTables::default()
        },
        ..VmProgram::default()
    };

    // fn 0: returns 5.0
    let fn0 = vec![
        Instr::new(Opcode::Ldf64, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 1: returns 150.0 (above threshold 100.0)
    let fn1 = vec![
        Instr::new(Opcode::Ldf64, 1, 0, 0, 1),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    let o1 = fn0.len();
    prog.code.extend(fn0);
    prog.code.extend(fn1);
    prog.functions.push(make_func(0, "w5", 1, 2, 0, o1));
    prog.functions
        .push(make_func(1, "w150", 1, 2, o1, prog.code.len() - o1));

    prog.premises = vec![
        PremiseDesc {
            prem_id: 0,
            fn_id: 0,
            py_fn_id: 0,
            dep_class: DepClass::SelfRow,
        },
        PremiseDesc {
            prem_id: 1,
            fn_id: 1,
            py_fn_id: 1,
            dep_class: DepClass::SelfRow,
        },
    ];

    prog.targets = vec![
        // target 0: empty premise_ids, base_weight = 200.0 (even >= threshold 100.0!)
        TargetDesc {
            target_id: 0,
            outcome_id: 9001,
            sort_rank: 0,
            req_mask: EMPTY_MASK,
            premise_ids: Vec::new(),
            base_weight: 200.0,
            priority_threshold: 0.0,
        },
        // target 1: premise 0 -> weight 5.0
        TargetDesc {
            target_id: 1,
            outcome_id: 9002,
            sort_rank: 1,
            req_mask: EMPTY_MASK,
            premise_ids: vec![0],
            base_weight: 1.0,
            priority_threshold: 0.0,
        },
        // target 2: premise 1 -> weight 150.0 >= threshold 100.0
        TargetDesc {
            target_id: 2,
            outcome_id: 9003,
            sort_rank: 2,
            req_mask: EMPTY_MASK,
            premise_ids: vec![1],
            base_weight: 1.0,
            priority_threshold: 0.0,
        },
    ];
    prog.tiers = vec![
        // tier 0: [empty(9001), prem5(9002)] -> first_only must skip empty and return 9002
        TierDesc {
            tier_id: 0,
            target_indices: vec![0, 1],
            priority_threshold: 100.0,
        },
        // tier 1: [empty_w200(9001), prem150(9003)] -> priority_threshold must not trigger on empty, must trigger on 9003
        TierDesc {
            tier_id: 1,
            target_indices: vec![0, 2],
            priority_threshold: 100.0,
        },
    ];

    let mut world = MiniWorld::new(2, 1, 0);
    let mut engine = VmEngine::for_program(&prog, 42);

    {
        let mut host = world.host();
        let res_first = engine
            .eval_scan_tier(&prog, &mut host, 0, 0, true)
            .unwrap();
        assert_eq!(res_first, 9002);

        let res_thresh = engine
            .eval_scan_tier(&prog, &mut host, 0, 1, false)
            .unwrap();
        assert_eq!(res_thresh, 9003);
    }
}

#[test]
fn rollback_rebuilds_memo_pair_and_room_edges_after_speculative_writes() {
    // Columns: 0=ref_col, 1=target_col (key), 2=room_col, 3=room_watched_col
    let mut tables = MemoInvalidationTables {
        premise_count: 4,
        char_ref_mask: vec![EMPTY_MASK; 4],
        room_watched_cols: vec![3],
        target_col_slot: Some(1),
        target_col_is_row_index: false,
        room_col_slot: Some(2),
        mins_per_hour: 60,
        mins_per_day: 1440,
        ..MemoInvalidationTables::default()
    };
    mask_set(&mut tables.char_ref_mask[0], 0);
    mask_set(&mut tables.all_ref_mask, 0);
    mask_set(&mut tables.room_dep_mask, 1);

    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![0, -1, -1, 0],
        memo_tables: tables,
        ..VmProgram::default()
    };

    // fn 0: speculatively rewrites row 0's target_col to key 20 (row 2) and room_col to 99, then traps!
    let fn0 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 20),
        Instr::new(Opcode::StChar, 0, 0, 1, 1), // row 0 target_col = key 20 (row 2)
        Instr::new(Opcode::Ldi, 2, 0, 0, 99),
        Instr::new(Opcode::StChar, 0, 0, 2, 2), // row 0 room_col = 99
        Instr::new(Opcode::Deopt, 0, 0, 0, YieldReason::DeoptTrap as i32),
    ];
    // fn 1 (prem 0, PAIR): reads target row's col 0 -> returns as f64
    let fn1 = vec![
        Instr::new(Opcode::LdChar, 1, 0, 0, 1),    // target key
        Instr::new(Opcode::LdRowOfCid, 2, 1, 0, 0),
        Instr::new(Opcode::LdChar, 3, 2, 0, 0),    // target's col 0
        Instr::new(Opcode::I2F, 4, 3, 0, 0),
        Instr::new(Opcode::Ret, 0, 4, 0, 0),
    ];
    // fn 2 (prem 1, ROOM): reads row 1's col 3 (co-located in room 10) -> returns as f64
    let fn2 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 1),
        Instr::new(Opcode::LdChar, 2, 1, 0, 3),
        Instr::new(Opcode::I2F, 3, 2, 0, 0),
        Instr::new(Opcode::Ret, 0, 3, 0, 0),
    ];
    let o1 = fn0.len();
    let o2 = o1 + fn1.len();
    prog.code.extend(fn0);
    prog.code.extend(fn1);
    prog.code.extend(fn2);
    prog.functions.push(make_func(0, "spec_trap", 1, 4, 0, o1));
    prog.functions
        .push(make_func(1, "pair_prem", 1, 8, o1, o2 - o1));
    prog.functions
        .push(make_func(2, "room_prem", 1, 8, o2, prog.code.len() - o2));
    prog.premises = vec![
        PremiseDesc {
            prem_id: 0,
            fn_id: 1,
            py_fn_id: 0,
            dep_class: DepClass::Pair,
        },
        PremiseDesc {
            prem_id: 1,
            fn_id: 2,
            py_fn_id: 1,
            dep_class: DepClass::Room,
        },
    ];

    // Row 0 (key 0) initially targets row 1 (key 10) and shares room 10 with row 1.
    let mut world = MiniWorld::new(3, 4, 0);
    let set_inline = |w: &mut MiniWorld, row: usize, slot: usize, val: i64| {
        let flat = row * w.char_stride + slot;
        w.char_cells[flat] = val;
        w.char_col_present[flat] = COL_INLINE;
    };
    set_inline(&mut world, 0, 1, 10); // row 0 targets key 10 (row 1)
    set_inline(&mut world, 0, 2, 10); // row 0 in room 10
    set_inline(&mut world, 1, 2, 10); // row 1 in room 10
    set_inline(&mut world, 1, 0, 5);  // row 1 ref_col = 5
    set_inline(&mut world, 1, 3, 7);  // row 1 room_watched_col = 7

    let mut engine = VmEngine::for_program(&prog, 1);

    // Sync initial edges and execute speculative writes + rollback.
    {
        let mut host = world.host();
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 0), Ok(5.0));
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(7.0));

        let out = engine.exec_func(&prog, &mut host, 0, &[0]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);

        // Cache premises again against the restored world state.
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 0), Ok(5.0));
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(7.0));
    }

    // Now host mutates row 1's ref_col (slot 0) and room_watched_col (slot 3) with feed events.
    // Because rollback rebuilt targeted_by[1] and room_members[10], row 0 MUST be invalidated!
    set_inline(&mut world, 1, 0, 12);
    set_inline(&mut world, 1, 3, 19);
    world
        .journal_feed
        .extend_from_slice(&[SCOPE_CHARACTER, 1, 0, SCOPE_CHARACTER, 1, 3]);

    {
        let mut host = world.host();
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 0), Ok(12.0));
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(19.0));
    }
}

#[test]
fn rollback_restores_rng_state_after_speculative_draws() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        ..VmProgram::default()
    };
    // fn 0: draws from PRNG several times, then traps
    let fn0 = vec![
        Instr::new(Opcode::RngRandom, 1, 0, 0, 0),
        Instr::new(Opcode::Ldi, 2, 0, 0, 100),
        Instr::new(Opcode::RngRandBelow, 3, 2, 0, 0),
        Instr::new(Opcode::Ldi, 4, 0, 0, 1),
        Instr::new(Opcode::RngRandInt, 5, 4, 2, 0),
        Instr::new(Opcode::Deopt, 0, 0, 0, YieldReason::DeoptTrap as i32),
    ];
    prog.functions.push(make_func(0, "rng_trap", 0, 8, 0, fn0.len()));
    prog.code.extend(fn0);

    let mut world = MiniWorld::new(2, 1, 0);
    let mut engine = VmEngine::for_program(&prog, 12345);

    let rng_before = engine.rng.getstate();
    let expected_next = {
        let mut clone = engine.rng.clone();
        clone.random()
    };

    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
    }

    assert_eq!(engine.rng.getstate(), rng_before);
    assert_eq!(engine.rng.random(), expected_next);
}

#[test]
fn deopt_rejects_completed_and_out_of_range_immediates_without_truncation() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![0],
        ..VmProgram::default()
    };
    // fn 0: writes char(0,0)=777, then executes Deopt(0) -> must trap and roll back!
    let fn0 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 777),
        Instr::new(Opcode::StChar, 0, 0, 1, 0),
        Instr::with_u32(Opcode::Deopt, 0, 0, 0, 0),
    ];
    // fn 1: writes char(0,0)=888, then executes Deopt(0x100) -> must NOT truncate to 0!
    let fn1 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 888),
        Instr::new(Opcode::StChar, 0, 0, 1, 0),
        Instr::with_u32(Opcode::Deopt, 0, 0, 0, 0x100),
    ];
    let o1 = fn0.len();
    prog.code.extend(fn0);
    prog.code.extend(fn1);
    prog.functions.push(make_func(0, "deopt0", 1, 4, 0, o1));
    prog.functions
        .push(make_func(1, "deopt256", 1, 4, o1, prog.code.len() - o1));

    let mut world = MiniWorld::new(2, 1, 0);
    world.char_cells[0] = 55;
    world.char_col_present[0] = COL_INLINE;
    let mut engine = VmEngine::for_program(&prog, 1);

    {
        let mut host = world.host();
        let out0 = engine.exec_func(&prog, &mut host, 0, &[0]);
        assert_eq!(out0.reason, YieldReason::DeoptTrap);
    }
    assert_eq!(world.char_cells[0], 55);

    {
        let mut host = world.host();
        let out1 = engine.exec_func(&prog, &mut host, 1, &[0]);
        assert_eq!(out1.reason, YieldReason::DeoptTrap);
    }
    assert_eq!(world.char_cells[0], 55);
}

#[test]
fn unvalidated_in_memory_program_out_of_bounds_reg_and_zero_calendar_trap_without_panic() {
    let mut world = MiniWorld::new(2, 1, 0);

    // 1. Out-of-bounds register byte >= 64 in hand-built VmProgram returns DeoptTrap
    let mut bad_reg_prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        ..VmProgram::default()
    };
    bad_reg_prog
        .code
        .push(Instr::new(Opcode::Ldi, 64, 0, 0, 1));
    bad_reg_prog
        .code
        .push(Instr::new(Opcode::Ret, 0, 64, 0, 0));
    bad_reg_prog
        .functions
        .push(make_func(0, "oob_reg", 0, 1, 0, 2));

    let mut engine = VmEngine::for_program(&bad_reg_prog, 1);
    {
        let mut host = world.host();
        let out = engine.exec_func(&bad_reg_prog, &mut host, 0, &[]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
    }

    // 2. Zero calendar divisor rejected at entry of exec_func, eval_premise, and eval_scan_tier
    let mut zero_cal_prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        calendar: CalendarConfig {
            mins_per_hour: 0,
            hours_per_day: 24,
            days_per_week: 7,
            day_offset: 0,
        },
        ..VmProgram::default()
    };
    zero_cal_prog.code.push(Instr::new(Opcode::Ret, 0, 0, 0, 0));
    zero_cal_prog
        .functions
        .push(make_func(0, "ok", 1, 1, 0, 1));
    zero_cal_prog.premises.push(PremiseDesc {
        prem_id: 0,
        fn_id: 0,
        py_fn_id: 0,
        dep_class: DepClass::SelfRow,
    });
    zero_cal_prog.tiers.push(TierDesc {
        tier_id: 0,
        target_indices: Vec::new(),
        priority_threshold: 0.0,
    });

    {
        let mut host = world.host();
        assert_eq!(
            engine.exec_func(&zero_cal_prog, &mut host, 0, &[0]).reason,
            YieldReason::DeoptTrap
        );
        assert_eq!(
            engine.eval_premise(&zero_cal_prog, &mut host, 0, 0),
            Err(YieldReason::DeoptTrap)
        );
        assert_eq!(
            engine.eval_scan_tier(&zero_cal_prog, &mut host, 0, 0, false),
            Err(YieldReason::DeoptTrap)
        );
    }
}

#[test]
fn inactive_rows_rejected_by_reads_writes_cid_probe_and_scan_tier() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![10],
        consts: ConstPool {
            floats: vec![1.0],
            ..ConstPool::default()
        },
        memo_tables: MemoInvalidationTables {
            premise_count: 1,
            ..MemoInvalidationTables::default()
        },
        ..VmProgram::default()
    };

    // fn 0: LdChar(row=r0, slot=0)
    let fn0 = vec![
        Instr::new(Opcode::LdChar, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 1: StChar(row=r0, slot=0, val=99)
    let fn1 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 99),
        Instr::new(Opcode::StChar, 0, 0, 1, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 2: DelChar(row=r0, slot=0)
    let fn2 = vec![
        Instr::new(Opcode::DelChar, 0, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 0, 0, 0),
    ];
    // fn 3: LdCidOfRow(row=r0)
    let fn3 = vec![
        Instr::new(Opcode::LdCidOfRow, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 4: premise returning 1.0
    let fn4 = vec![
        Instr::new(Opcode::Ldf64, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 5: TargetKnownFalse(row=r0, target=0)
    let fn5 = vec![
        Instr::new(Opcode::TargetKnownFalse, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];

    let mut off = 0;
    for (id, (name, code)) in [
        ("ld_char", fn0),
        ("st_char", fn1),
        ("del_char", fn2),
        ("ld_cid", fn3),
        ("prem0", fn4),
        ("tkf", fn5),
    ]
    .into_iter()
    .enumerate()
    {
        let len = code.len();
        prog.code.extend(code);
        prog.functions
            .push(make_func(id as u32, name, 1, 4, off, len));
        off += len;
    }
    prog.premises.push(PremiseDesc {
        prem_id: 0,
        fn_id: 4,
        py_fn_id: 0,
        dep_class: DepClass::SelfRow,
    });
    prog.targets.push(TargetDesc {
        target_id: 0,
        outcome_id: 100,
        sort_rank: 0,
        req_mask: EMPTY_MASK,
        premise_ids: vec![0],
        base_weight: 1.0,
        priority_threshold: 0.0,
    });
    prog.tiers.push(TierDesc {
        tier_id: 0,
        target_indices: vec![0],
        priority_threshold: 0.0,
    });

    let mut world = MiniWorld::new(3, 1, 0);
    // Mark row 1 inactive/freed (`rank[1] == -1`).
    world.rank[1] = -1;
    world.row_int_keys[1] = I64_MISSING_KEY;
    world.char_cells[1] = 0;
    world.char_col_present[1] = COL_ABSENT;

    let mut engine = VmEngine::for_program(&prog, 1);

    {
        let mut host = world.host();
        // Active row 0 succeeds
        assert_eq!(
            engine.exec_func(&prog, &mut host, 0, &[0]).reason,
            YieldReason::Completed
        );
        // Inactive row 1 fails with DeoptTrap on LdChar, StChar, DelChar, LdCidOfRow, TargetKnownFalse
        for fn_id in [0u32, 1, 2, 3, 5] {
            let out = engine.exec_func(&prog, &mut host, fn_id, &[1]);
            assert_eq!(
                out.reason,
                YieldReason::DeoptTrap,
                "fn_id {fn_id} must reject inactive row 1"
            );
        }
        assert_eq!(
            engine.eval_premise(&prog, &mut host, 1, 0),
            Err(YieldReason::DeoptTrap)
        );
        assert_eq!(
            engine.eval_scan_tier(&prog, &mut host, 1, 0, false),
            Err(YieldReason::DeoptTrap)
        );
    }
    // Verify freed row 1 stayed completely untouched
    assert_eq!(world.char_cells[1], 0);
    assert_eq!(world.char_col_present[1], COL_ABSENT);
}

#[test]
fn st_char_and_st_global_update_struct_present_and_rollback_restores_zero() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![0, 0, 0],
        global_col_defaults: vec![0, 0],
        ..VmProgram::default()
    };

    // fn 0: StChar(row=r0, slot=1 [struct 0], val=42), StGlobal(slot=1 [struct 0], val=99), Ret 1
    let fn0 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 42),
        Instr::new(Opcode::StChar, 0, 0, 1, 1),
        Instr::new(Opcode::Ldi, 2, 0, 0, 99),
        Instr::new(Opcode::StGlobal, 0, 2, 0, 1),
        Instr::new(Opcode::Ldi, 3, 0, 0, 1),
        Instr::new(Opcode::Ret, 0, 3, 0, 0),
    ];
    // fn 1: writes struct columns char(r0, slot 1 -> struct 0), char(r0, slot 2 -> struct 1),
    // global(slot 1 -> struct 0), then traps -> must roll back struct_present cleanly!
    let fn1 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 77),
        Instr::new(Opcode::StChar, 0, 0, 1, 1),
        Instr::new(Opcode::StChar, 0, 0, 1, 2),
        Instr::new(Opcode::StGlobal, 0, 1, 0, 1),
        Instr::new(Opcode::Deopt, 0, 0, 0, YieldReason::DeoptTrap as i32),
    ];
    // fn 2: writes non-struct columns char(r0, slot 0) and global(slot 0)
    let fn2 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 55),
        Instr::new(Opcode::StChar, 0, 0, 1, 0),
        Instr::new(Opcode::StGlobal, 0, 1, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];

    let o1 = fn0.len();
    let o2 = o1 + fn1.len();
    prog.code.extend(fn0);
    prog.code.extend(fn1);
    prog.code.extend(fn2);
    prog.functions.push(make_func(0, "st_ok", 1, 4, 0, o1));
    prog.functions
        .push(make_func(1, "st_trap", 1, 4, o1, o2 - o1));
    prog.functions
        .push(make_func(2, "st_non_struct", 1, 4, o2, prog.code.len() - o2));

    let mut world = MiniWorld::new(2, 3, 2);
    world.char_struct_count = 2;
    world.char_struct_present = vec![STRUCT_ABSENT; 2 * 2];
    world.char_col_to_struct = vec![-1, 0, 1];
    world.global_struct_count = 1;
    world.global_struct_present = vec![STRUCT_ABSENT; 1];
    world.global_col_to_struct = vec![-1, 0];

    let mut engine = VmEngine::for_program(&prog, 1);

    // 1. Non-struct writes leave struct_present untouched (all 0)
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 2, &[1]);
        assert_eq!(out.reason, YieldReason::Completed);
    }
    assert!(world.char_struct_present.iter().all(|&b| b == STRUCT_ABSENT));
    assert_eq!(world.global_struct_present, vec![STRUCT_ABSENT]);
    engine.clear_scratch();

    // 2. Struct-column writes flip struct_present 0 -> 1 and push exact undo records
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[1]);
        assert_eq!(out.reason, YieldReason::Completed);
    }
    // Row 1 struct 0 -> flat index 1 * 2 + 0 = 2
    assert_eq!(world.char_struct_present[2], STRUCT_PRESENT);
    assert_eq!(world.char_struct_present[3], STRUCT_ABSENT);
    assert_eq!(world.global_struct_present[0], STRUCT_PRESENT);
    assert_eq!(engine.undo_log.len(), 4);
    assert_eq!(engine.undo_log[0].lane_tag, LANE_CHAR_STRUCT_PRESENT);
    assert_eq!(engine.undo_log[0].flat_index, 2);
    assert_eq!(engine.undo_log[0].old_cell, STRUCT_ABSENT as i64);
    assert_eq!(engine.undo_log[0].old_present, 0);
    assert_eq!(engine.undo_log[1].lane_tag, LANE_CHAR_CELL);
    assert_eq!(engine.undo_log[2].lane_tag, LANE_GLOBAL_STRUCT_PRESENT);
    assert_eq!(engine.undo_log[2].flat_index, 0);
    assert_eq!(engine.undo_log[2].old_cell, STRUCT_ABSENT as i64);
    assert_eq!(engine.undo_log[2].old_present, 0);
    assert_eq!(engine.undo_log[3].lane_tag, LANE_GLOBAL_CELL);

    // Second write when already STRUCT_PRESENT does NOT emit duplicate struct_present undo
    engine.clear_scratch();
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[1]);
        assert_eq!(out.reason, YieldReason::Completed);
    }
    assert_eq!(engine.undo_log.len(), 2);
    assert_eq!(engine.undo_log[0].lane_tag, LANE_CHAR_CELL);
    assert_eq!(engine.undo_log[1].lane_tag, LANE_GLOBAL_CELL);

    // 3. Deopt rollback restores 0 -> 1 transitions back to 0 while keeping pre-existing 1 intact
    engine.clear_scratch();
    world.global_struct_present[0] = STRUCT_ABSENT;
    world.char_struct_present[0] = STRUCT_PRESENT; // row 0 struct 0 starts present
    world.char_struct_present[1] = STRUCT_ABSENT; // row 0 struct 1 starts absent
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 1, &[0]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
    }
    assert_eq!(world.char_struct_present[0], STRUCT_PRESENT);
    assert_eq!(world.char_struct_present[1], STRUCT_ABSENT);
    assert_eq!(world.global_struct_present[0], STRUCT_ABSENT);
    assert!(engine.undo_log.is_empty());

    // 4. Host-side STRUCT_RAW tag (2) deopts with DeoptSpill without mutating cells;
    //    corrupt tag (3) traps with DeoptTrap.
    world.char_struct_present[2] = STRUCT_RAW;
    world.char_cells[1 * 3 + 1] = 123;
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[1]);
        assert_eq!(out.reason, YieldReason::DeoptSpill);
    }
    assert_eq!(world.char_cells[1 * 3 + 1], 123);
    assert_eq!(world.char_struct_present[2], STRUCT_RAW);

    world.char_struct_present[2] = STRUCT_ABSENT;
    world.global_struct_present[0] = STRUCT_RAW;
    world.global_cells[1] = 321;
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[1]);
        assert_eq!(out.reason, YieldReason::DeoptSpill);
    }
    assert_eq!(world.char_struct_present[2], STRUCT_ABSENT);
    assert_eq!(world.char_cells[1 * 3 + 1], 123);
    assert_eq!(world.global_cells[1], 321);
    assert_eq!(world.global_struct_present[0], STRUCT_RAW);
    world.global_struct_present[0] = STRUCT_ABSENT;

    world.char_struct_present[2] = 3;
    {
        let mut host = world.host();
        let out = engine.exec_func(&prog, &mut host, 0, &[1]);
        assert_eq!(out.reason, YieldReason::DeoptTrap);
    }
    assert_eq!(world.char_cells[1 * 3 + 1], 123);
    world.char_struct_present[2] = STRUCT_ABSENT;

    // 5. Invalid col_to_struct length or out-of-range struct index fails validate()
    world.char_col_to_struct = vec![-1, 2, 0]; // 2 >= char_struct_count (2)
    assert_eq!(world.view().validate(prog.layout_hash), Err(YieldReason::DeoptTrap));
    world.char_col_to_struct = vec![-2, 0, 1]; // -2 invalid
    assert_eq!(world.view().validate(prog.layout_hash), Err(YieldReason::DeoptTrap));
    world.char_col_to_struct = vec![]; // empty disallowed when char_struct_count > 0
    assert_eq!(world.view().validate(prog.layout_hash), Err(YieldReason::DeoptTrap));
}

#[test]
fn set_fn_override_invalidates_known_false_and_transitive_call_rule_bypass() {
    let mut tables = MemoInvalidationTables {
        premise_count: 4,
        char_self_mask: vec![EMPTY_MASK; 1],
        ..MemoInvalidationTables::default()
    };
    mask_set(&mut tables.char_self_mask[0], 0);
    mask_set(&mut tables.char_self_mask[0], 1);

    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![0],
        consts: ConstPool {
            floats: vec![0.0, 2.0],
            ..ConstPool::default()
        },
        memo_tables: tables,
        ..VmProgram::default()
    };

    // fn 0 (prem 0): returns 0.0 (always falsy when compiled)
    let fn0 = vec![
        Instr::new(Opcode::Ldf64, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 1 (helper): returns integer 3 when compiled
    let fn1 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 3),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 2 (prem 1): calls helper fn 1 via CallRule, converts result to f64, returns it
    let fn2 = vec![
        Instr::new(Opcode::CallRule, 1, 0, 1, 1),
        Instr::new(Opcode::I2F, 2, 1, 0, 0),
        Instr::new(Opcode::Ret, 0, 2, 0, 0),
    ];
    // fn 3: wrapper for TargetKnownFalse(row=r0, target=0)
    let fn3 = vec![
        Instr::new(Opcode::TargetKnownFalse, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];

    let mut off = 0;
    for (id, (name, code, py_id)) in [
        ("prem0", fn0, 200u32),
        ("helper", fn1, 201u32),
        ("prem1_calls_helper", fn2, 202u32),
        ("tkf", fn3, 203u32),
    ]
    .into_iter()
    .enumerate()
    {
        let len = code.len();
        prog.code.extend(code);
        let mut f = make_func(id as u32, name, 1, 4, off, len);
        f.py_fn_id = py_id;
        prog.functions.push(f);
        off += len;
    }

    prog.premises = vec![
        PremiseDesc {
            prem_id: 0,
            fn_id: 0,
            py_fn_id: 200,
            dep_class: DepClass::SelfRow,
        },
        PremiseDesc {
            prem_id: 1,
            fn_id: 2,
            py_fn_id: 202,
            dep_class: DepClass::SelfRow,
        },
    ];

    let mut req0 = EMPTY_MASK;
    mask_set(&mut req0, 0);
    prog.targets = vec![TargetDesc {
        target_id: 0,
        outcome_id: 500,
        sort_rank: 0,
        req_mask: req0,
        premise_ids: vec![0],
        base_weight: 1.0,
        priority_threshold: 0.0,
    }];
    prog.tiers = vec![TierDesc {
        tier_id: 0,
        target_indices: vec![0],
        priority_threshold: 0.0,
    }];

    let mut world = MiniWorld::new(2, 1, 0);
    let mut engine = VmEngine::for_program(&prog, 1);

    // --- Part (a): caching prem 0 as falsy, then set_fn_override(0, true) invalidates known_false ---
    {
        let mut host = world.host();
        // Scan tier caches prem 0 as falsy -> returns -1 and marks target 0 known_false.
        assert_eq!(engine.eval_scan_tier(&prog, &mut host, 0, 0, false), Ok(-1));
        assert_eq!(engine.exec_func(&prog, &mut host, 3, &[0]).value, 1);
    }

    // Override prem 0 (fn 0) -> must clear known_false so scan_tier & TargetKnownFalse do NOT prune!
    engine.set_fn_override(0, true);
    {
        let mut host = world.host_with(|py_id, _args, _rng| {
            assert_eq!(py_id, 200);
            HostCallResult::Float(7.5)
        });
        assert_eq!(engine.exec_func(&prog, &mut host, 3, &[0]).value, 0);
        assert_eq!(engine.eval_scan_tier(&prog, &mut host, 0, 0, false), Ok(500));
    }
    // Overridden result must not be cached in memo.
    assert_eq!(engine.memo.probe(0, 0), None);

    // clear_fn_overrides restores compiled behavior and invalidates memo.
    engine.clear_fn_overrides();
    {
        let mut host = world.host();
        assert_eq!(engine.eval_scan_tier(&prog, &mut host, 0, 0, false), Ok(-1));
        assert_eq!(engine.exec_func(&prog, &mut host, 3, &[0]).value, 1);
    }

    // --- Part (b): overriding helper fn 1 called by compiled premise prem 1 via CallRule ---
    // First cache prem 1's compiled value (3.0).
    {
        let mut host = world.host();
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(3.0));
        assert_eq!(engine.memo.probe(0, 1), Some(3.0));
    }

    // Override helper fn 1 -> invalidates prem 1 cache, returns overridden value, and NEVER caches it!
    engine.set_fn_override(1, true);
    assert_eq!(engine.memo.probe(0, 1), None);

    let override_val = Rc::new(RefCell::new(11i64));
    let helper_calls = Rc::new(RefCell::new(0u32));
    {
        let ov = Rc::clone(&override_val);
        let hc = Rc::clone(&helper_calls);
        let mut host = world.host_with(move |py_id, _args, _rng| {
            assert_eq!(py_id, 201);
            *hc.borrow_mut() += 1;
            HostCallResult::Int(*ov.borrow())
        });
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(11.0));
        assert_eq!(engine.memo.probe(0, 1), None);

        // Update host return value; second call MUST invoke helper again (not return stale 11.0)!
        *override_val.borrow_mut() = 19;
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(19.0));
        assert_eq!(engine.memo.probe(0, 1), None);
    }
    assert_eq!(*helper_calls.borrow(), 2);

    // Clearing overrides restores compiled execution and caching.
    engine.clear_fn_overrides();
    {
        let mut host = world.host();
        assert_eq!(engine.eval_premise(&prog, &mut host, 0, 1), Ok(3.0));
        assert_eq!(engine.memo.probe(0, 1), Some(3.0));
    }
}

#[test]
fn read_only_world_host_and_call_py_rng_and_revalidation() {
    let mut tables = MemoInvalidationTables {
        premise_count: 2,
        char_self_mask: vec![EMPTY_MASK; 1],
        ..MemoInvalidationTables::default()
    };
    mask_set(&mut tables.char_self_mask[0], 0);

    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![10],
        memo_tables: tables,
        ..VmProgram::default()
    };

    // fn 0: reads char(r0, 0), returns it
    let fn0 = vec![
        Instr::new(Opcode::LdChar, 1, 0, 0, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 1: writes char(r0, 0) = 99
    let fn1 = vec![
        Instr::new(Opcode::Ldi, 1, 0, 0, 99),
        Instr::new(Opcode::StChar, 0, 0, 1, 0),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 2: calls py_fn 50 (which draws RNG and optionally mutates/corrupts world), then traps if r1 == 1
    let fn2 = vec![
        Instr::new(Opcode::CallPy, 2, 0, 1, 50),
        Instr::new(Opcode::Jz, 0, 1, 0, 1),
        Instr::new(Opcode::Deopt, 0, 0, 0, YieldReason::DeoptTrap as i32),
        Instr::new(Opcode::Ret, 0, 2, 0, 0),
    ];

    let mut off = 0;
    for (id, (name, args, code)) in [
        ("ld", 1u8, fn0),
        ("st", 1u8, fn1),
        ("callpy_rng", 2u8, fn2),
    ]
    .into_iter()
    .enumerate()
    {
        let len = code.len();
        prog.code.extend(code);
        prog.functions
            .push(make_func(id as u32, name, args, 4, off, len));
        off += len;
    }

    // 1. ReadOnlyWorldHost with purely immutable WorldView runs reads and rejects writes
    let world = MiniWorld::new(2, 1, 0);
    let mut engine = VmEngine::for_program(&prog, 77);
    {
        let mut ro_host = ReadOnlyWorldHost {
            view: world.view(),
            on_call_py: noop_call_py,
        };
        let out = engine.exec_func(&prog, &mut ro_host, 0, &[0]);
        assert_eq!(out.reason, YieldReason::Completed);
        assert_eq!(out.value, 10);

        let write_out = engine.exec_func(&prog, &mut ro_host, 1, &[0]);
        assert_eq!(write_out.reason, YieldReason::DeoptTrap);
    }

    // 2. Custom VmHost proves call_py receives &mut Mt19937, rollback restores call_py RNG draws,
    //    and corrupting buffers inside call_py traps via post-call_py WorldView::validate().
    struct DynamicHost {
        world: MiniWorld,
        corrupt_on_call: bool,
    }

    impl VmHost for DynamicHost {
        fn world_view(&self) -> WorldView<'_> {
            self.world.view()
        }

        fn world_slices_mut(&mut self) -> Option<WorldSlicesMut<'_>> {
            if self.world.read_only {
                return None;
            }
            Some(WorldSlicesMut {
                char_cells: &mut self.world.char_cells,
                char_col_present: &mut self.world.char_col_present,
                char_struct_present: &mut self.world.char_struct_present,
                global_cells: &mut self.world.global_cells,
                global_col_present: &mut self.world.global_col_present,
                global_struct_present: &mut self.world.global_struct_present,
            })
        }

        fn call_py(&mut self, py_fn_id: u32, _args: &[i64], rng: &mut Mt19937) -> HostCallResult {
            assert_eq!(py_fn_id, 50);
            if self.corrupt_on_call {
                // Corrupt buffer length invariant during callback.
                self.world.char_cells.pop();
            }
            let drawn = rng.randbelow(1000).unwrap() as i64;
            HostCallResult::Int(drawn)
        }
    }

    let mut dyn_host = DynamicHost {
        world: MiniWorld::new(2, 1, 0),
        corrupt_on_call: false,
    };
    let rng_before = engine.rng.getstate();
    let expected_draw = {
        let mut clone = engine.rng.clone();
        clone.randbelow(1000).unwrap() as i64
    };

    // Calling with trap flag = 1 rolls back the RNG draw performed inside call_py!
    let trap_out = engine.exec_func(&prog, &mut dyn_host, 2, &[0, 1]);
    assert_eq!(trap_out.reason, YieldReason::DeoptTrap);
    assert_eq!(engine.rng.getstate(), rng_before);

    // Calling with trap flag = 0 completes with exact expected RNG draw.
    let ok_out = engine.exec_func(&prog, &mut dyn_host, 2, &[0, 0]);
    assert_eq!(ok_out.reason, YieldReason::Completed);
    assert_eq!(ok_out.value, expected_draw);

    // Corrupting world buffer length inside call_py traps cleanly on post-call_py re-validation.
    dyn_host.corrupt_on_call = true;
    let corrupt_out = engine.exec_func(&prog, &mut dyn_host, 2, &[0, 0]);
    assert_eq!(corrupt_out.reason, YieldReason::DeoptTrap);
}

#[test]
fn call_py_rejects_host_world_mutations_without_clobbering_writes() {
    let mut prog = VmProgram {
        layout_hash: 0xDEAD_BEEF_CAFE_0001,
        char_col_defaults: vec![0, 0],
        ..VmProgram::default()
    };

    // fn 0: CallPy(50, [r0]), Ret result
    let fn0 = vec![
        Instr::new(Opcode::CallPy, 1, 0, 1, 50),
        Instr::new(Opcode::Ret, 0, 1, 0, 0),
    ];
    // fn 1: StChar(r0, slot 0, 10), CallPy(50, [r0]), if r1 != 0 trap, Ret result
    let fn1 = vec![
        Instr::new(Opcode::Ldi, 2, 0, 0, 10),
        Instr::new(Opcode::StChar, 0, 0, 2, 0),
        Instr::new(Opcode::CallPy, 3, 0, 1, 50),
        Instr::new(Opcode::Jz, 0, 1, 0, 1),
        Instr::new(Opcode::Deopt, 0, 0, 0, YieldReason::DeoptTrap as i32),
        Instr::new(Opcode::Ret, 0, 3, 0, 0),
    ];

    let o1 = fn0.len();
    prog.code.extend(fn0);
    prog.code.extend(fn1);
    prog.functions.push(make_func(0, "ro_callpy", 1, 4, 0, o1));
    prog.functions
        .push(make_func(1, "rw_callpy", 2, 4, o1, prog.code.len() - o1));

    struct MutatingHost {
        world: MiniWorld,
        mutate_in_call: bool,
    }

    impl VmHost for MutatingHost {
        fn world_view(&self) -> WorldView<'_> {
            self.world.view()
        }

        fn world_slices_mut(&mut self) -> Option<WorldSlicesMut<'_>> {
            Some(WorldSlicesMut {
                char_cells: &mut self.world.char_cells,
                char_col_present: &mut self.world.char_col_present,
                char_struct_present: &mut self.world.char_struct_present,
                global_cells: &mut self.world.global_cells,
                global_col_present: &mut self.world.global_col_present,
                global_struct_present: &mut self.world.global_struct_present,
            })
        }

        fn call_py(&mut self, _py_fn_id: u32, _args: &[i64], rng: &mut Mt19937) -> HostCallResult {
            let drawn = rng.randbelow(100).unwrap() as i64;
            if self.mutate_in_call {
                self.world.char_cells[0] = 20;
                self.world.char_col_present[0] = COL_INLINE;
                self.world.char_cells[1] = 30;
                self.world.char_col_present[1] = COL_INLINE;
                self.world.journal_feed.extend_from_slice(&[SCOPE_CHARACTER, 0, 0]);
            }
            HostCallResult::Int(drawn)
        }
    }

    // 1. No prior VM writes + host mutates world during call_py -> DeoptTrap (rolls back RNG)
    let mut engine = VmEngine::for_program(&prog, 9);
    let mut host = MutatingHost {
        world: MiniWorld::new(2, 2, 0),
        mutate_in_call: true,
    };
    let rng_before = engine.rng.getstate();
    let out_ro = engine.exec_func(&prog, &mut host, 0, &[0]);
    assert_eq!(out_ro.reason, YieldReason::DeoptTrap);
    assert_eq!(engine.rng.getstate(), rng_before);

    // 2. Prior VM write + host mutates world during call_py -> StructuralMutation,
    //    must NOT run rollback_to and overwrite host's write (20) with stale VM old value (0).
    let mut engine = VmEngine::for_program(&prog, 9);
    let mut host = MutatingHost {
        world: MiniWorld::new(2, 2, 0),
        mutate_in_call: true,
    };
    let out_rw = engine.exec_func(&prog, &mut host, 1, &[0, 0]);
    assert_eq!(out_rw.reason, YieldReason::StructuralMutation);
    assert_eq!(host.world.char_cells[0], 20);
    assert_eq!(host.world.char_cells[1], 30);

    // 3. Prior VM write + read-only call_py + later trap -> cleanly rolls back both write & RNG.
    let mut engine = VmEngine::for_program(&prog, 9);
    let mut host = MutatingHost {
        world: MiniWorld::new(2, 2, 0),
        mutate_in_call: false,
    };
    let rng_before = engine.rng.getstate();
    let out_trap = engine.exec_func(&prog, &mut host, 1, &[0, 1]);
    assert_eq!(out_trap.reason, YieldReason::DeoptTrap);
    assert_eq!(host.world.char_cells[0], 0);
    assert_eq!(host.world.char_col_present[0], COL_ABSENT);
    assert_eq!(engine.rng.getstate(), rng_before);

    // 4. Verify ScalarUndo layout for struct_present matches Journal._scalar (old_cell holds tag).
    let rec_c = ScalarUndo {
        lane_tag: LANE_CHAR_STRUCT_PRESENT,
        flat_index: 0,
        old_cell: STRUCT_PRESENT as i64,
        old_present: 0,
    };
    assert_eq!(rec_c.to_words(), [LANE_CHAR_STRUCT_PRESENT, 0, 1, 0]);
    let rec_g = ScalarUndo {
        lane_tag: LANE_GLOBAL_STRUCT_PRESENT,
        flat_index: 0,
        old_cell: STRUCT_PRESENT as i64,
        old_present: 0,
    };
    assert_eq!(rec_g.to_words(), [LANE_GLOBAL_STRUCT_PRESENT, 0, 1, 0]);
}
