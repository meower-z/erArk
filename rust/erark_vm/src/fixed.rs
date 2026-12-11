//! Checked `i64` Python floor-division/modulo and `i128`-backed fixed-point (`SCALE = 10_000`) math.
//!
//! All overflowing operations return `Err(YieldReason::DeoptOverflow)` and all divide-by-zero
//! operations return `Err(YieldReason::DeoptTrap)` with zero silent wraparound.

use std::cmp::Ordering;

use crate::abi::{YieldReason, NUM_SCALE};

/// Fixed-point scale constant (`10_000`, 4 fractional decimal places).
pub const SCALE: i64 = NUM_SCALE;

/// Checked `i64` addition.
#[inline]
pub fn i_add(a: i64, b: i64) -> Result<i64, YieldReason> {
    a.checked_add(b).ok_or(YieldReason::DeoptOverflow)
}

/// Checked `i64` subtraction.
#[inline]
pub fn i_sub(a: i64, b: i64) -> Result<i64, YieldReason> {
    a.checked_sub(b).ok_or(YieldReason::DeoptOverflow)
}

/// Checked `i64` multiplication.
#[inline]
pub fn i_mul(a: i64, b: i64) -> Result<i64, YieldReason> {
    a.checked_mul(b).ok_or(YieldReason::DeoptOverflow)
}

/// Checked `i64` unary negation (`i64::MIN` traps with `DeoptOverflow`).
#[inline]
pub fn i_neg(a: i64) -> Result<i64, YieldReason> {
    a.checked_neg().ok_or(YieldReason::DeoptOverflow)
}

/// Checked `i64` absolute value (`i64::MIN` traps with `DeoptOverflow`).
#[inline]
pub fn i_abs(a: i64) -> Result<i64, YieldReason> {
    a.checked_abs().ok_or(YieldReason::DeoptOverflow)
}

/// Checked Python floor division (`a // b`): rounds toward negative infinity.
///
/// Unlike Rust's `div_euclid`, Python's `//` ensures `(a // b) * b + (a % b) == a`
/// where the remainder has the same sign as `b` (or is zero).
#[inline]
pub fn py_floordiv(a: i64, b: i64) -> Result<i64, YieldReason> {
    if b == 0 {
        return Err(YieldReason::DeoptTrap);
    }
    if a == i64::MIN && b == -1 {
        return Err(YieldReason::DeoptOverflow);
    }
    let q = a / b;
    let r = a % b;
    if r != 0 && (r < 0) != (b < 0) {
        q.checked_sub(1).ok_or(YieldReason::DeoptOverflow)
    } else {
        Ok(q)
    }
}

/// Checked Python floor modulo (`a % b`): remainder has the sign of `b` (or is zero).
///
/// Matches Python for all `i64` pairs, including `(i64::MIN, -1) -> Ok(0)`.
#[inline]
pub fn py_floormod(a: i64, b: i64) -> Result<i64, YieldReason> {
    if b == 0 {
        return Err(YieldReason::DeoptTrap);
    }
    if a == i64::MIN && b == -1 {
        return Ok(0);
    }
    let r = a % b;
    if r != 0 && (r < 0) != (b < 0) {
        Ok(r + b)
    } else {
        Ok(r)
    }
}

/// Convert raw integer `v` to fixed-point (`v * 10_000`), checking `i64` bounds.
#[inline]
pub fn fx_from_int(v: i64) -> Result<i64, YieldReason> {
    v.checked_mul(SCALE).ok_or(YieldReason::DeoptOverflow)
}

/// Floor a fixed-point value to an integer (`floor(v / 10_000)`).
#[inline]
pub fn fx_floor(v: i64) -> Result<i64, YieldReason> {
    // Since SCALE > 0, Euclidean division equals Python floor division and cannot overflow.
    Ok(v.div_euclid(SCALE))
}

/// Checked fixed-point addition.
#[inline]
pub fn fx_add(a: i64, b: i64) -> Result<i64, YieldReason> {
    a.checked_add(b).ok_or(YieldReason::DeoptOverflow)
}

/// Checked fixed-point subtraction.
#[inline]
pub fn fx_sub(a: i64, b: i64) -> Result<i64, YieldReason> {
    a.checked_sub(b).ok_or(YieldReason::DeoptOverflow)
}

/// Python floor division on `i128` (`num // den`), rounding toward negative infinity.
///
/// Caller must ensure `den != 0` and `(num, den) != (i128::MIN, -1)`.
#[inline]
fn floor_div_i128(num: i128, den: i128) -> i128 {
    let q = num / den;
    let r = num % den;
    if r != 0 && (r < 0) != (den < 0) {
        q - 1
    } else {
        q
    }
}

/// Checked fixed-point multiplication via `i128` using floor division toward `-inf`:
/// `(a as i128 * b as i128).div_euclid(10_000)` (matching `Script/Core/num.py::mul_fp`).
#[inline]
pub fn fx_mul(a: i64, b: i64) -> Result<i64, YieldReason> {
    let prod = (a as i128) * (b as i128);
    // Since SCALE > 0, Euclidean division equals Python floor division toward -inf.
    let scaled = prod.div_euclid(SCALE as i128);
    i64::try_from(scaled).map_err(|_| YieldReason::DeoptOverflow)
}

/// Checked fixed-point division via `i128` using Python floor division toward `-inf`:
/// `(a as i128 * 10_000) // (b as i128)`.
#[inline]
pub fn fx_div(a: i64, b: i64) -> Result<i64, YieldReason> {
    if b == 0 {
        return Err(YieldReason::DeoptTrap);
    }
    let num = (a as i128) * (SCALE as i128);
    let quot = floor_div_i128(num, b as i128);
    i64::try_from(quot).map_err(|_| YieldReason::DeoptOverflow)
}

/// Convert a fixed-point `i64` to IEEE-754 `f64` (`v / 10_000.0`).
#[inline]
pub fn fx_to_f64(v: i64) -> f64 {
    (v as f64) / (SCALE as f64)
}

/// Exact comparison between a fixed-point value `fx` and an unscaled integer `int_val`
/// using `i128` (never overflows even at `i64::MIN` / `i64::MAX`).
#[inline]
pub fn fx_cmp_int(fx: i64, int_val: i64) -> Ordering {
    let lhs = fx as i128;
    let rhs = (int_val as i128) * (SCALE as i128);
    lhs.cmp(&rhs)
}

/// Exact comparison between two fixed-point values.
#[inline]
pub fn fx_cmp_fx(a: i64, b: i64) -> Ordering {
    a.cmp(&b)
}

/// Truncating `f64 -> i64` matching Python `int(x)` with finiteness and range checks.
#[inline]
pub fn f64_to_i64_trunc(v: f64) -> Result<i64, YieldReason> {
    if !v.is_finite() {
        return Err(YieldReason::DeoptOverflow);
    }
    let t = v.trunc();
    // `i64::MIN` is exactly `-2^63`; `i64::MAX` is `2^63 - 1`, whose next float is `2^63` (`9223372036854775808.0`).
    if t < -9223372036854775808.0 || t >= 9223372036854775808.0 {
        return Err(YieldReason::DeoptOverflow);
    }
    Ok(t as i64)
}
