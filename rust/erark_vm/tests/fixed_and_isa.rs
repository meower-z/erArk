use std::cmp::Ordering;

use erark_vm::abi::{
    is_valid_struct_present, YieldReason, LANE_CHAR_CELL, LANE_CHAR_STRUCT_PRESENT, LANE_CLOCK,
    LANE_GLOBAL_CELL, LANE_GLOBAL_STRUCT_PRESENT, LANE_SUB, SCOPE_ACTION, SCOPE_CHARACTER,
    SCOPE_CLOCK, SCOPE_GLOBAL, SCOPE_ROSTER, STRUCT_ABSENT, STRUCT_PRESENT,
};
use erark_vm::fixed::{
    f64_to_i64_trunc, fx_add, fx_cmp_fx, fx_cmp_int, fx_div, fx_floor, fx_from_int, fx_mul,
    fx_sub, fx_to_f64, i_abs, i_add, i_mul, i_neg, i_sub, py_floordiv, py_floormod, SCALE,
};
use erark_vm::isa::{CmpOp, Instr, Opcode};

#[test]
fn instr_pack_unpack_roundtrip() {
    let cases = [
        (Opcode::Nop, 0u8, 0u8, 0u8, 0i32),
        (Opcode::Ldi, 63, 12, 34, -1),
        (Opcode::Jmp, 0, 0, 0, i32::MIN),
        (Opcode::CallRule, 7, 10, 4, i32::MAX),
        (Opcode::ScanTier, 62, 5, 1, 123_456),
        (Opcode::Deopt, 0, 0, 0, YieldReason::DeoptOverflow as i32),
    ];
    for (op, dst, a, b, imm) in cases {
        let instr = Instr::new(op, dst, a, b, imm);
        assert_eq!(instr.opcode(), Some(op));
        assert_eq!(instr.op_raw(), op as u8);
        assert_eq!(instr.dst(), dst);
        assert_eq!(instr.a(), a);
        assert_eq!(instr.b(), b);
        assert_eq!(instr.imm(), imm);
        assert_eq!(instr.imm_u32(), imm as u32);
    }
    assert_eq!(Instr::from_raw(0xFF, 0, 0, 0, 0).opcode(), None);
}

#[test]
fn python_floor_div_and_mod_all_signs_and_edges() {
    // Exact Python 3.12 (a // b, a % b) pairs
    let pairs: &[(i64, i64, i64, i64)] = &[
        (7, 3, 2, 1),
        (7, -3, -3, -2),
        (-7, 3, -3, 2),
        (-7, -3, 2, -1),
        (6, 3, 2, 0),
        (6, -3, -2, 0),
        (-6, 3, -2, 0),
        (-6, -3, 2, 0),
        (0, 5, 0, 0),
        (0, -5, 0, 0),
        (-1, 60, -1, 59),
        (-60, 60, -1, 0),
        (-61, 60, -2, 59),
        (i64::MIN, 3, -3_074_457_345_618_258_603, 1),
        (i64::MIN, -3, 3_074_457_345_618_258_602, -2),
        (i64::MAX, -3, -3_074_457_345_618_258_603, -2),
        (i64::MIN, i64::MAX, -2, i64::MAX - 1),
        (i64::MAX, i64::MIN, -1, -1),
    ];

    for &(a, b, exp_q, exp_r) in pairs {
        let q = py_floordiv(a, b).expect("valid floor div");
        let r = py_floormod(a, b).expect("valid floor mod");
        assert_eq!(q, exp_q, "py_floordiv({a}, {b})");
        assert_eq!(r, exp_r, "py_floormod({a}, {b})");
        assert_eq!((q as i128) * (b as i128) + (r as i128), a as i128);
        if r != 0 {
            assert_eq!(r < 0, b < 0, "remainder sign must match divisor for ({a}, {b})");
        }
    }

    assert_eq!(py_floordiv(10, 0), Err(YieldReason::DeoptTrap));
    assert_eq!(py_floormod(10, 0), Err(YieldReason::DeoptTrap));
    assert_eq!(py_floordiv(i64::MIN, -1), Err(YieldReason::DeoptOverflow));
    assert_eq!(py_floormod(i64::MIN, -1), Ok(0));
}

#[test]
fn checked_i64_overflows() {
    assert_eq!(i_add(i64::MAX, 1), Err(YieldReason::DeoptOverflow));
    assert_eq!(i_sub(i64::MIN, 1), Err(YieldReason::DeoptOverflow));
    assert_eq!(i_mul(i64::MAX, 2), Err(YieldReason::DeoptOverflow));
    assert_eq!(i_neg(i64::MIN), Err(YieldReason::DeoptOverflow));
    assert_eq!(i_abs(i64::MIN), Err(YieldReason::DeoptOverflow));
    assert_eq!(i_abs(-42), Ok(42));
}

#[test]
fn fixed_point_ops_and_overflow_traps() {
    assert_eq!(fx_from_int(12), Ok(120_000));
    assert_eq!(fx_from_int(-5), Ok(-50_000));
    assert_eq!(fx_from_int(i64::MAX), Err(YieldReason::DeoptOverflow));
    assert_eq!(fx_from_int(i64::MIN), Err(YieldReason::DeoptOverflow));

    assert_eq!(fx_floor(19_999), Ok(1));
    assert_eq!(fx_floor(20_000), Ok(2));
    assert_eq!(fx_floor(0), Ok(0));
    assert_eq!(fx_floor(-1), Ok(-1));
    assert_eq!(fx_floor(-10_000), Ok(-1));
    assert_eq!(fx_floor(-10_001), Ok(-2));

    assert_eq!(fx_add(15_000, 25_000), Ok(40_000));
    assert_eq!(fx_add(i64::MAX, 1), Err(YieldReason::DeoptOverflow));
    assert_eq!(fx_sub(15_000, 25_000), Ok(-10_000));
    assert_eq!(fx_sub(i64::MIN, 1), Err(YieldReason::DeoptOverflow));

    // 2.5 * 4.2 = 10.5
    assert_eq!(fx_mul(25_000, 42_000), Ok(105_000));
    // Negative floor-division parity with Script/Core/num.py::mul_fp (`(a * b) // SCALE`)
    assert_eq!(fx_mul(-1, 1), Ok(-1));
    assert_eq!(fx_mul(1, -1), Ok(-1));
    assert_eq!(fx_mul(-1, -1), Ok(0));
    assert_eq!(fx_mul(-10_000, 1), Ok(-1));
    assert_eq!(fx_mul(-10_001, 1), Ok(-2));
    assert_eq!(fx_mul(-10_000, -1), Ok(1));
    // Large intermediate product fitting in i128 and narrowing cleanly back to i64
    let large = 10_000_000_000_000i64; // 1e9 in fixed-point
    assert_eq!(fx_mul(large, 2 * SCALE), Ok(2 * large));
    // Overflow after scaling
    assert_eq!(fx_mul(i64::MAX, 2 * SCALE), Err(YieldReason::DeoptOverflow));

    // 10.5 / 2.5 = 4.2
    assert_eq!(fx_div(105_000, 25_000), Ok(42_000));
    // Negative floor-division semantics (`(a * SCALE) // b` toward -inf)
    assert_eq!(fx_div(-1, 3), Ok(-3_334));
    assert_eq!(fx_div(1, -3), Ok(-3_334));
    assert_eq!(fx_div(-1, -3), Ok(3_333));
    assert_eq!(fx_div(-1, 20_000), Ok(-1));
    assert_eq!(fx_div(1, -20_000), Ok(-1));
    assert_eq!(fx_div(-10_000, 10_000), Ok(-10_000));
    assert_eq!(fx_div(i64::MIN, SCALE), Ok(i64::MIN));
    assert_eq!(fx_div(10_000, 0), Err(YieldReason::DeoptTrap));
    assert_eq!(fx_div(i64::MAX, 1), Err(YieldReason::DeoptOverflow));
    assert_eq!(fx_div(i64::MIN, -SCALE), Err(YieldReason::DeoptOverflow));

    assert_eq!(fx_to_f64(12_500), 1.25);
    assert_eq!(fx_to_f64(-5_000), -0.5);

    assert_eq!(fx_cmp_int(30_000, 3), Ordering::Equal);
    assert_eq!(fx_cmp_int(29_999, 3), Ordering::Less);
    assert_eq!(fx_cmp_int(30_001, 3), Ordering::Greater);
    // Extreme int values never overflow in i128 comparison
    assert_eq!(fx_cmp_int(i64::MAX, i64::MAX), Ordering::Less);
    assert_eq!(fx_cmp_int(i64::MIN, i64::MIN), Ordering::Greater);
    assert_eq!(fx_cmp_fx(-10, 10), Ordering::Less);

    assert_eq!(CmpOp::Lt.eval(Ordering::Less), 1);
    assert_eq!(CmpOp::Lt.eval(Ordering::Equal), 0);
    assert_eq!(CmpOp::Ord.eval(Ordering::Less), -1);
    assert_eq!(CmpOp::Ord.eval(Ordering::Equal), 0);
    assert_eq!(CmpOp::Ord.eval(Ordering::Greater), 1);

    assert_eq!(f64_to_i64_trunc(3.9), Ok(3));
    assert_eq!(f64_to_i64_trunc(-3.9), Ok(-3));
    assert_eq!(f64_to_i64_trunc(f64::NAN), Err(YieldReason::DeoptOverflow));
    assert_eq!(f64_to_i64_trunc(f64::INFINITY), Err(YieldReason::DeoptOverflow));
    assert_eq!(
        f64_to_i64_trunc(9223372036854775808.0),
        Err(YieldReason::DeoptOverflow)
    );
}

#[test]
fn journal_abi_constants_match_python_journal_contract() {
    assert_eq!(SCOPE_GLOBAL, 0);
    assert_eq!(SCOPE_CHARACTER, 1);
    assert_eq!(SCOPE_ROSTER, 2);
    assert_eq!(SCOPE_ACTION, 3);
    assert_eq!(SCOPE_CLOCK, 4);

    assert_eq!(LANE_CHAR_CELL, 1);
    assert_eq!(LANE_GLOBAL_CELL, 2);
    assert_eq!(LANE_CHAR_STRUCT_PRESENT, 3);
    assert_eq!(LANE_GLOBAL_STRUCT_PRESENT, 4);
    assert_eq!(LANE_CLOCK, 5);
    assert_eq!(LANE_SUB, 6);

    assert_eq!(STRUCT_ABSENT, 0);
    assert_eq!(STRUCT_PRESENT, 1);
    assert!(is_valid_struct_present(STRUCT_ABSENT));
    assert!(is_valid_struct_present(STRUCT_PRESENT));
    assert!(!is_valid_struct_present(2));
}
