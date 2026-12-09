use std::cmp::Ordering;
use std::collections::HashMap;
use std::fmt;
use std::hash::{Hash, Hasher};
use std::ops::{Add, Mul, Neg, Sub};

pub use num_bigint::BigInt;
pub use num_rational::BigRational;
use num_traits::{Signed, ToPrimitive, Zero};

pub const MAX_EXPR_DEPTH: usize = 64;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ExprError {
    MaxDepthExceeded { max: usize },
    EmptyVariadic(&'static str),
    DivisionByZero,
    InvalidBounds,
    ZeroDenominator,
    MissingAttr(String),
    MissingCallback(String),
    TypeError(String),
    ExternalError(String),
}

impl fmt::Display for ExprError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ExprError::MaxDepthExceeded { max } => {
                write!(f, "expression depth exceeds maximum limit {max}")
            }
            ExprError::EmptyVariadic(op) => {
                write!(f, "variadic expression {op:?} requires at least one operand")
            }
            ExprError::DivisionByZero => write!(f, "division by zero in formula expression"),
            ExprError::InvalidBounds => write!(f, "clamp lower bound exceeds upper bound"),
            ExprError::ZeroDenominator => write!(f, "rational denominator cannot be zero"),
            ExprError::MissingAttr(name) => write!(f, "missing attribute {name:?}"),
            ExprError::MissingCallback(name) => write!(f, "missing callback {name:?}"),
            ExprError::TypeError(msg) => write!(f, "{msg}"),
            ExprError::ExternalError(msg) => write!(f, "{msg}"),
        }
    }
}

impl std::error::Error for ExprError {}

fn gcd_u128(mut a: u128, mut b: u128) -> u128 {
    while b != 0 {
        let r = a % b;
        a = b;
        b = r;
    }
    a
}

/// Exact rational number with inline `i64/i64` fast path and `BigRational` fallback.
/// Invariant: `Small(n, d)` always has `d > 0`, `gcd(|n|, d) == 1`, and if `n == 0` then `d == 1`.
#[derive(Clone, Debug)]
pub enum Rational {
    Small(i64, i64),
    Big(BigRational),
}

impl Rational {
    pub fn zero() -> Self {
        Self::Small(0, 1)
    }

    pub fn one() -> Self {
        Self::Small(1, 1)
    }

    pub fn from_i64(n: i64) -> Self {
        Self::Small(n, 1)
    }

    pub fn from_i128_parts(mut num: i128, mut den: i128) -> Result<Self, ExprError> {
        if den == 0 {
            return Err(ExprError::ZeroDenominator);
        }
        if num == 0 {
            return Ok(Self::Small(0, 1));
        }
        if den < 0 {
            match (num.checked_neg(), den.checked_neg()) {
                (Some(nn), Some(nd)) => {
                    num = nn;
                    den = nd;
                }
                _ => {
                    return Ok(Self::from_big(BigRational::new(
                        BigInt::from(num),
                        BigInt::from(den),
                    )));
                }
            }
        }
        let g = gcd_u128(num.unsigned_abs(), den.unsigned_abs()) as i128;
        num /= g;
        den /= g;
        if let (Ok(n), Ok(d)) = (i64::try_from(num), i64::try_from(den)) {
            Ok(Self::Small(n, d))
        } else {
            Ok(Self::Big(BigRational::new_raw(
                BigInt::from(num),
                BigInt::from(den),
            )))
        }
    }

    pub fn from_bigint(n: BigInt) -> Self {
        if let Some(small) = n.to_i64() {
            Self::Small(small, 1)
        } else {
            Self::Big(BigRational::from_integer(n))
        }
    }

    pub fn from_ratio(num: BigInt, den: BigInt) -> Result<Self, ExprError> {
        if den.is_zero() {
            return Err(ExprError::ZeroDenominator);
        }
        if let (Some(n), Some(d)) = (num.to_i128(), den.to_i128()) {
            return Self::from_i128_parts(n, d);
        }
        Ok(Self::from_big(BigRational::new(num, den)))
    }

    pub fn from_big(r: BigRational) -> Self {
        if let (Some(n), Some(d)) = (r.numer().to_i64(), r.denom().to_i64()) {
            Self::Small(n, d)
        } else {
            Self::Big(r)
        }
    }

    pub fn to_small_pair(&self) -> Option<(i64, i64)> {
        match self {
            Self::Small(n, d) => Some((*n, *d)),
            Self::Big(_) => None,
        }
    }

    pub fn is_integer(&self) -> bool {
        match self {
            Self::Small(_, d) => *d == 1,
            Self::Big(r) => *r.denom() == BigInt::from(1),
        }
    }

    pub fn numer_bigint(&self) -> BigInt {
        match self {
            Self::Small(n, _) => BigInt::from(*n),
            Self::Big(r) => r.numer().clone(),
        }
    }

    pub fn denom_bigint(&self) -> BigInt {
        match self {
            Self::Small(_, d) => BigInt::from(*d),
            Self::Big(r) => r.denom().clone(),
        }
    }

    pub fn is_zero(&self) -> bool {
        match self {
            Self::Small(n, _) => *n == 0,
            Self::Big(r) => r.is_zero(),
        }
    }

    pub fn abs(&self) -> Self {
        match self {
            Self::Small(n, d) => match n.checked_abs() {
                Some(an) => Self::Small(an, *d),
                None => Self::from_big(self.to_big_rational().abs()),
            },
            Self::Big(r) => Self::from_big(r.abs()),
        }
    }

    pub fn checked_div(&self, rhs: &Self) -> Result<Self, ExprError> {
        if rhs.is_zero() {
            return Err(ExprError::DivisionByZero);
        }
        if let (Self::Small(a, b), Self::Small(c, d)) = (self, rhs) {
            if let (Some(num), Some(den)) = (
                (*a as i128).checked_mul(*d as i128),
                (*b as i128).checked_mul(*c as i128),
            ) {
                return Self::from_i128_parts(num, den);
            }
        }
        Ok(Self::from_big(self.to_big_rational() / rhs.to_big_rational()))
    }

    pub fn to_big_rational(&self) -> BigRational {
        match self {
            Self::Small(n, d) => BigRational::new_raw(BigInt::from(*n), BigInt::from(*d)),
            Self::Big(r) => r.clone(),
        }
    }

    pub fn into_inner(self) -> BigRational {
        match self {
            Self::Small(n, d) => BigRational::new_raw(BigInt::from(n), BigInt::from(d)),
            Self::Big(r) => r,
        }
    }

    pub fn floor_int_small(&self) -> Option<i64> {
        let Self::Small(n, d) = self else {
            return None;
        };
        if *d == 1 {
            return Some(*n);
        }
        let n128 = *n as i128;
        let d128 = *d as i128;
        let q = n128.div_euclid(d128);
        i64::try_from(q).ok()
    }

    pub fn floor_int(&self) -> BigInt {
        if let Some(q) = self.floor_int_small() {
            return BigInt::from(q);
        }
        self.to_big_rational().floor().to_integer()
    }

    pub fn trunc_int_small(&self) -> Option<i64> {
        let Self::Small(n, d) = self else {
            return None;
        };
        if *d == 1 {
            return Some(*n);
        }
        i64::try_from((*n as i128) / (*d as i128)).ok()
    }

    pub fn trunc_int(&self) -> BigInt {
        if let Some(q) = self.trunc_int_small() {
            return BigInt::from(q);
        }
        self.to_big_rational().trunc().to_integer()
    }

    pub fn round_half_to_even_small(&self) -> Option<i64> {
        let Self::Small(n, d) = self else {
            return None;
        };
        if *d == 1 {
            return Some(*n);
        }
        let n128 = *n as i128;
        let d128 = *d as i128;
        let q = n128.div_euclid(d128);
        let r = n128.rem_euclid(d128);
        let two_r = r * 2;
        let rounded = match two_r.cmp(&d128) {
            Ordering::Less => q,
            Ordering::Greater => q + 1,
            Ordering::Equal => {
                if q & 1 == 0 {
                    q
                } else {
                    q + 1
                }
            }
        };
        i64::try_from(rounded).ok()
    }

    pub fn round_half_to_even(&self) -> BigInt {
        if let Some(q) = self.round_half_to_even_small() {
            return BigInt::from(q);
        }
        let big = self.to_big_rational();
        let floor_rat = big.floor();
        let floor = floor_rat.to_integer();
        let frac = &big - &floor_rat;
        let half = BigRational::new(BigInt::from(1), BigInt::from(2));
        match frac.cmp(&half) {
            Ordering::Less => floor,
            Ordering::Greater => floor + BigInt::from(1),
            Ordering::Equal => {
                if (&floor % BigInt::from(2)).is_zero() {
                    floor
                } else {
                    floor + BigInt::from(1)
                }
            }
        }
    }
}

impl PartialEq for Rational {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Small(a, b), Self::Small(c, d)) => a == c && b == d,
            (Self::Big(a), Self::Big(b)) => a == b,
            _ => false,
        }
    }
}

impl Eq for Rational {}

impl PartialOrd for Rational {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Rational {
    fn cmp(&self, other: &Self) -> Ordering {
        if let (Self::Small(a, b), Self::Small(c, d)) = (self, other) {
            if b == d {
                return a.cmp(c);
            }
            let lhs = (*a as i128) * (*d as i128);
            let rhs = (*c as i128) * (*b as i128);
            return lhs.cmp(&rhs);
        }
        self.to_big_rational().cmp(&other.to_big_rational())
    }
}

impl Hash for Rational {
    fn hash<H: Hasher>(&self, state: &mut H) {
        match self {
            Self::Small(n, d) => {
                0u8.hash(state);
                n.hash(state);
                d.hash(state);
            }
            Self::Big(r) => {
                1u8.hash(state);
                r.hash(state);
            }
        }
    }
}

impl From<BigRational> for Rational {
    fn from(value: BigRational) -> Self {
        Self::from_big(value)
    }
}

impl Neg for Rational {
    type Output = Self;

    fn neg(self) -> Self::Output {
        match self {
            Self::Small(n, d) => match n.checked_neg() {
                Some(nn) => Self::Small(nn, d),
                None => Self::from_big(-self.to_big_rational()),
            },
            Self::Big(r) => Self::from_big(-r),
        }
    }
}

impl Neg for &Rational {
    type Output = Rational;

    fn neg(self) -> Self::Output {
        match self {
            Rational::Small(n, d) => match n.checked_neg() {
                Some(nn) => Rational::Small(nn, *d),
                None => Rational::from_big(-self.to_big_rational()),
            },
            Rational::Big(r) => Rational::from_big(-r),
        }
    }
}

impl Add<&Rational> for &Rational {
    type Output = Rational;

    fn add(self, rhs: &Rational) -> Self::Output {
        if let (Rational::Small(a, b), Rational::Small(c, d)) = (self, rhs) {
            if *b == 1 && *d == 1 {
                if let Some(s) = a.checked_add(*c) {
                    return Rational::Small(s, 1);
                }
            }
            let a128 = *a as i128;
            let b128 = *b as i128;
            let c128 = *c as i128;
            let d128 = *d as i128;
            if let (Some(ad), Some(cb), Some(bd)) = (
                a128.checked_mul(d128),
                c128.checked_mul(b128),
                b128.checked_mul(d128),
            ) {
                if let Some(num) = ad.checked_add(cb) {
                    if let Ok(r) = Rational::from_i128_parts(num, bd) {
                        return r;
                    }
                }
            }
        }
        Rational::from_big(self.to_big_rational() + rhs.to_big_rational())
    }
}

impl Add for Rational {
    type Output = Self;

    fn add(self, rhs: Self) -> Self::Output {
        &self + &rhs
    }
}

impl Sub<&Rational> for &Rational {
    type Output = Rational;

    fn sub(self, rhs: &Rational) -> Self::Output {
        if let (Rational::Small(a, b), Rational::Small(c, d)) = (self, rhs) {
            if *b == 1 && *d == 1 {
                if let Some(s) = a.checked_sub(*c) {
                    return Rational::Small(s, 1);
                }
            }
            let a128 = *a as i128;
            let b128 = *b as i128;
            let c128 = *c as i128;
            let d128 = *d as i128;
            if let (Some(ad), Some(cb), Some(bd)) = (
                a128.checked_mul(d128),
                c128.checked_mul(b128),
                b128.checked_mul(d128),
            ) {
                if let Some(num) = ad.checked_sub(cb) {
                    if let Ok(r) = Rational::from_i128_parts(num, bd) {
                        return r;
                    }
                }
            }
        }
        Rational::from_big(self.to_big_rational() - rhs.to_big_rational())
    }
}

impl Sub for Rational {
    type Output = Self;

    fn sub(self, rhs: Self) -> Self::Output {
        &self - &rhs
    }
}

impl Mul<&Rational> for &Rational {
    type Output = Rational;

    fn mul(self, rhs: &Rational) -> Self::Output {
        if let (Rational::Small(a, b), Rational::Small(c, d)) = (self, rhs) {
            if *b == 1 && *d == 1 {
                if let Some(p) = a.checked_mul(*c) {
                    return Rational::Small(p, 1);
                }
            }
            if let (Some(num), Some(den)) = (
                (*a as i128).checked_mul(*c as i128),
                (*b as i128).checked_mul(*d as i128),
            ) {
                if let Ok(r) = Rational::from_i128_parts(num, den) {
                    return r;
                }
            }
        }
        Rational::from_big(self.to_big_rational() * rhs.to_big_rational())
    }
}

impl Mul for Rational {
    type Output = Self;

    fn mul(self, rhs: Self) -> Self::Output {
        &self * &rhs
    }
}

impl fmt::Display for Rational {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Small(n, 1) => write!(f, "{n}"),
            Self::Small(n, d) => write!(f, "{n}/{d}"),
            Self::Big(r) => write!(f, "{r}"),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum ScalarValue {
    Null,
    Bool(bool),
    Int(BigInt),
    Str(String),
}

impl ScalarValue {
    pub fn from_i64(n: i64) -> Self {
        Self::Int(BigInt::from(n))
    }

    pub fn py_eq(&self, other: &Self) -> bool {
        match (self, other) {
            (ScalarValue::Null, ScalarValue::Null) => true,
            (ScalarValue::Bool(a), ScalarValue::Bool(b)) => a == b,
            (ScalarValue::Int(a), ScalarValue::Int(b)) => a == b,
            (ScalarValue::Bool(b), ScalarValue::Int(i))
            | (ScalarValue::Int(i), ScalarValue::Bool(b)) => {
                let b_int = if *b { 1u8 } else { 0u8 };
                *i == BigInt::from(b_int)
            }
            (ScalarValue::Str(a), ScalarValue::Str(b)) => a == b,
            _ => false,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum CmpOp {
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

impl CmpOp {
    pub fn as_str(&self) -> &'static str {
        match self {
            CmpOp::Eq => "eq",
            CmpOp::Ne => "ne",
            CmpOp::Lt => "lt",
            CmpOp::Le => "le",
            CmpOp::Gt => "gt",
            CmpOp::Ge => "ge",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw {
            "eq" | "==" => Some(CmpOp::Eq),
            "ne" | "!=" => Some(CmpOp::Ne),
            "lt" | "<" => Some(CmpOp::Lt),
            "le" | "<=" => Some(CmpOp::Le),
            "gt" | ">" => Some(CmpOp::Gt),
            "ge" | ">=" => Some(CmpOp::Ge),
            _ => None,
        }
    }

    pub fn apply(&self, lhs: &Rational, rhs: &Rational) -> bool {
        match self {
            CmpOp::Eq => lhs == rhs,
            CmpOp::Ne => lhs != rhs,
            CmpOp::Lt => lhs < rhs,
            CmpOp::Le => lhs <= rhs,
            CmpOp::Gt => lhs > rhs,
            CmpOp::Ge => lhs >= rhs,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FormulaExpr {
    Const(Rational),
    Attr(String),
    Callback(String),
    Neg(Box<FormulaExpr>),
    Abs(Box<FormulaExpr>),
    Floor(Box<FormulaExpr>),
    Trunc(Box<FormulaExpr>),
    Jitter {
        base: Box<FormulaExpr>,
        low: i64,
        high: i64,
        salt: String,
    },
    MapAttr {
        root_attr: String,
        path: Vec<String>,
        default: Rational,
    },
    Add(Vec<FormulaExpr>),
    Sub(Box<FormulaExpr>, Box<FormulaExpr>),
    Mul(Vec<FormulaExpr>),
    Div(Box<FormulaExpr>, Box<FormulaExpr>),
    Min(Vec<FormulaExpr>),
    Max(Vec<FormulaExpr>),
    Clamp {
        value: Box<FormulaExpr>,
        lo: Box<FormulaExpr>,
        hi: Box<FormulaExpr>,
    },
    IfElse {
        cond: Box<BoolExpr>,
        then_expr: Box<FormulaExpr>,
        else_expr: Box<FormulaExpr>,
    },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum BoolExpr {
    Const(bool),
    Not(Box<BoolExpr>),
    And(Vec<BoolExpr>),
    Or(Vec<BoolExpr>),
    Cmp {
        op: CmpOp,
        lhs: Box<FormulaExpr>,
        rhs: Box<FormulaExpr>,
    },
    AttrEq {
        attr: String,
        value: ScalarValue,
    },
    AttrIn {
        attr: String,
        values: Vec<ScalarValue>,
    },
    AttrContains {
        attr: String,
        value: ScalarValue,
    },
    MapEq {
        root_attr: String,
        path: Vec<String>,
        value: ScalarValue,
    },
    MapIn {
        root_attr: String,
        path: Vec<String>,
        values: Vec<ScalarValue>,
    },
    MapPresent {
        root_attr: String,
        path: Vec<String>,
    },
    MapHasAttrKey {
        root_attr: String,
        key_attr: String,
    },
    Callback(String),
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum ExtractedCondition {
    AttrEq { attr: String, value: ScalarValue },
    AttrContains { attr: String, value: ScalarValue },
    Pred(String),
}

#[inline]
fn fnv1a_64(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xCBF2_9CE4_8422_2325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01B3);
    }
    h
}

#[inline]
fn splitmix64(x: u64) -> u64 {
    let mut z = x.wrapping_add(0x9e37_79b9_7f4a_7c15);
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}

/// Deterministic unbiased integer draw in `[low, high]` keyed by `(clock, start, end, who, salt)`.
pub fn deterministic_jitter_factor(
    clock: i64,
    start: i64,
    end: i64,
    who: &str,
    salt: &str,
    low: i64,
    high: i64,
) -> i64 {
    debug_assert!(low <= high);
    let mut s = splitmix64(clock as u64);
    s = splitmix64(s ^ (start as u64));
    s = splitmix64(s ^ (end as u64));
    s = splitmix64(s ^ fnv1a_64(who.as_bytes()));
    s = splitmix64(s ^ fnv1a_64(salt.as_bytes()));
    let span128 = (high as i128) - (low as i128) + 1;
    if span128 == 1 {
        low
    } else if let Ok(span) = u64::try_from(span128) {
        let threshold = 0u64.wrapping_sub(span) % span;
        while s < threshold {
            s = splitmix64(s);
        }
        ((low as i128) + ((s % span) as i128)) as i64
    } else {
        s as i64
    }
}

pub trait ExprContext {
    fn get_scalar_attr(&self, attr: &str) -> Result<Option<ScalarValue>, ExprError>;
    fn get_rational_attr(&self, attr: &str) -> Result<Rational, ExprError>;
    fn attr_eq_str(&self, _attr: &str, _expected: &str) -> Result<Option<bool>, ExprError> {
        Ok(None)
    }
    fn attr_eq_non_scalar(&self, _attr: &str, _value: &ScalarValue) -> Result<bool, ExprError> {
        Ok(false)
    }
    fn attr_contains(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError>;
    fn eval_bool_callback(&self, name: &str) -> Result<bool, ExprError>;
    fn eval_formula_callback(&self, name: &str) -> Result<Rational, ExprError>;
    fn jitter_context(&self) -> (i64, i64, i64, &str) {
        (0, 0, 0, "")
    }
    fn get_map_rational(
        &self,
        _root_attr: &str,
        _path: &[String],
    ) -> Result<Option<Rational>, ExprError> {
        Ok(None)
    }
    fn get_map_attr(
        &self,
        _root_attr: &str,
        _path: &[String],
    ) -> Result<Option<ScalarValue>, ExprError> {
        Ok(Some(ScalarValue::Null))
    }
    fn has_map_present(&self, _root_attr: &str, _path: &[String]) -> Result<bool, ExprError> {
        Ok(false)
    }
    fn map_has_attr_key(&self, _root_attr: &str, _key_attr: &str) -> Result<bool, ExprError> {
        Ok(false)
    }
}

#[derive(Clone, Debug, Default)]
pub struct EvalCache {
    pub scalar_attrs: HashMap<String, Option<ScalarValue>>,
    pub rational_attrs: HashMap<String, Rational>,
    pub bool_callbacks: HashMap<String, bool>,
    pub formula_callbacks: HashMap<String, Rational>,
}

impl EvalCache {
    pub fn new() -> Self {
        Self::default()
    }
}

impl FormulaExpr {
    pub fn validate(&self) -> Result<(), ExprError> {
        self.validate_depth(1)
    }

    fn validate_depth(&self, depth: usize) -> Result<(), ExprError> {
        if depth > MAX_EXPR_DEPTH {
            return Err(ExprError::MaxDepthExceeded {
                max: MAX_EXPR_DEPTH,
            });
        }
        match self {
            FormulaExpr::Const(_) | FormulaExpr::Attr(_) | FormulaExpr::Callback(_) => Ok(()),
            FormulaExpr::MapAttr { path, .. } => {
                if path.is_empty() {
                    return Err(ExprError::EmptyVariadic("map_attr"));
                }
                Ok(())
            }
            FormulaExpr::Neg(inner)
            | FormulaExpr::Abs(inner)
            | FormulaExpr::Floor(inner)
            | FormulaExpr::Trunc(inner) => inner.validate_depth(depth + 1),
            FormulaExpr::Jitter {
                base, low, high, ..
            } => {
                if low > high {
                    return Err(ExprError::InvalidBounds);
                }
                base.validate_depth(depth + 1)
            }
            FormulaExpr::Add(items) | FormulaExpr::Mul(items) => {
                for item in items {
                    item.validate_depth(depth + 1)?;
                }
                Ok(())
            }
            FormulaExpr::Sub(lhs, rhs) | FormulaExpr::Div(lhs, rhs) => {
                lhs.validate_depth(depth + 1)?;
                rhs.validate_depth(depth + 1)
            }
            FormulaExpr::Min(items) => {
                if items.is_empty() {
                    return Err(ExprError::EmptyVariadic("min"));
                }
                for item in items {
                    item.validate_depth(depth + 1)?;
                }
                Ok(())
            }
            FormulaExpr::Max(items) => {
                if items.is_empty() {
                    return Err(ExprError::EmptyVariadic("max"));
                }
                for item in items {
                    item.validate_depth(depth + 1)?;
                }
                Ok(())
            }
            FormulaExpr::Clamp { value, lo, hi } => {
                value.validate_depth(depth + 1)?;
                lo.validate_depth(depth + 1)?;
                hi.validate_depth(depth + 1)
            }
            FormulaExpr::IfElse {
                cond,
                then_expr,
                else_expr,
            } => {
                cond.validate_depth(depth + 1)?;
                then_expr.validate_depth(depth + 1)?;
                else_expr.validate_depth(depth + 1)
            }
        }
    }

    pub fn eval(&self, ctx: &dyn ExprContext) -> Result<Rational, ExprError> {
        let mut cache = EvalCache::new();
        self.eval_cached(ctx, &mut cache)
    }

    pub fn eval_cached(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<Rational, ExprError> {
        self.validate()?;
        self.eval_unchecked(ctx, cache)
    }

    pub fn eval_validated(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<Rational, ExprError> {
        self.eval_unchecked(ctx, cache)
    }

    pub fn eval_validated_uncached(&self, ctx: &dyn ExprContext) -> Result<Rational, ExprError> {
        match self {
            FormulaExpr::Const(r) => Ok(r.clone()),
            FormulaExpr::Attr(name) => ctx.get_rational_attr(name),
            FormulaExpr::Callback(name) => ctx.eval_formula_callback(name),
            FormulaExpr::Neg(inner) => Ok(-inner.eval_validated_uncached(ctx)?),
            FormulaExpr::Abs(inner) => Ok(inner.eval_validated_uncached(ctx)?.abs()),
            FormulaExpr::Floor(inner) => {
                let v = inner.eval_validated_uncached(ctx)?;
                Ok(match v.floor_int_small() {
                    Some(n) => Rational::from_i64(n),
                    None => Rational::from_bigint(v.floor_int()),
                })
            }
            FormulaExpr::Trunc(inner) => {
                let v = inner.eval_validated_uncached(ctx)?;
                Ok(match v.trunc_int_small() {
                    Some(n) => Rational::from_i64(n),
                    None => Rational::from_bigint(v.trunc_int()),
                })
            }
            FormulaExpr::Jitter {
                base,
                low,
                high,
                salt,
            } => {
                if low > high {
                    return Err(ExprError::InvalidBounds);
                }
                let base_val = base.eval_validated_uncached(ctx)?;
                let (clock, start, end, who) = ctx.jitter_context();
                let k = deterministic_jitter_factor(clock, start, end, who, salt, *low, *high);
                let factor = Rational::from_i128_parts(k as i128, 100)?;
                Ok(base_val * factor)
            }
            FormulaExpr::MapAttr {
                root_attr,
                path,
                default,
            } => Ok(ctx
                .get_map_rational(root_attr, path)?
                .unwrap_or_else(|| default.clone())),
            FormulaExpr::Add(items) => {
                let mut acc = Rational::zero();
                for item in items {
                    acc = acc + item.eval_validated_uncached(ctx)?;
                }
                Ok(acc)
            }
            FormulaExpr::Sub(lhs, rhs) => {
                Ok(lhs.eval_validated_uncached(ctx)? - rhs.eval_validated_uncached(ctx)?)
            }
            FormulaExpr::Mul(items) => {
                let mut acc = Rational::one();
                for item in items {
                    acc = acc * item.eval_validated_uncached(ctx)?;
                }
                Ok(acc)
            }
            FormulaExpr::Div(lhs, rhs) => {
                let a = lhs.eval_validated_uncached(ctx)?;
                let b = rhs.eval_validated_uncached(ctx)?;
                a.checked_div(&b)
            }
            FormulaExpr::Min(items) => {
                let mut iter = items.iter();
                let Some(first) = iter.next() else {
                    return Err(ExprError::EmptyVariadic("min"));
                };
                let mut best = first.eval_validated_uncached(ctx)?;
                for item in iter {
                    let c = item.eval_validated_uncached(ctx)?;
                    if c < best {
                        best = c;
                    }
                }
                Ok(best)
            }
            FormulaExpr::Max(items) => {
                let mut iter = items.iter();
                let Some(first) = iter.next() else {
                    return Err(ExprError::EmptyVariadic("max"));
                };
                let mut best = first.eval_validated_uncached(ctx)?;
                for item in iter {
                    let c = item.eval_validated_uncached(ctx)?;
                    if c > best {
                        best = c;
                    }
                }
                Ok(best)
            }
            FormulaExpr::Clamp { value, lo, hi } => {
                let v = value.eval_validated_uncached(ctx)?;
                let l = lo.eval_validated_uncached(ctx)?;
                let h = hi.eval_validated_uncached(ctx)?;
                if l > h {
                    return Err(ExprError::InvalidBounds);
                }
                if v < l {
                    Ok(l)
                } else if v > h {
                    Ok(h)
                } else {
                    Ok(v)
                }
            }
            FormulaExpr::IfElse {
                cond,
                then_expr,
                else_expr,
            } => {
                if cond.eval_validated_uncached(ctx)? {
                    then_expr.eval_validated_uncached(ctx)
                } else {
                    else_expr.eval_validated_uncached(ctx)
                }
            }
        }
    }

    pub fn has_callbacks(&self) -> bool {
        match self {
            FormulaExpr::Callback(_) => true,
            FormulaExpr::Const(_) | FormulaExpr::Attr(_) | FormulaExpr::MapAttr { .. } => false,
            FormulaExpr::Neg(inner)
            | FormulaExpr::Abs(inner)
            | FormulaExpr::Floor(inner)
            | FormulaExpr::Trunc(inner) => inner.has_callbacks(),
            FormulaExpr::Jitter { base, .. } => base.has_callbacks(),
            FormulaExpr::Add(items)
            | FormulaExpr::Mul(items)
            | FormulaExpr::Min(items)
            | FormulaExpr::Max(items) => items.iter().any(FormulaExpr::has_callbacks),
            FormulaExpr::Sub(lhs, rhs) | FormulaExpr::Div(lhs, rhs) => {
                lhs.has_callbacks() || rhs.has_callbacks()
            }
            FormulaExpr::Clamp { value, lo, hi } => {
                value.has_callbacks() || lo.has_callbacks() || hi.has_callbacks()
            }
            FormulaExpr::IfElse {
                cond,
                then_expr,
                else_expr,
            } => cond.has_callbacks() || then_expr.has_callbacks() || else_expr.has_callbacks(),
        }
    }

    fn eval_unchecked(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<Rational, ExprError> {
        match self {
            FormulaExpr::Const(r) => Ok(r.clone()),
            FormulaExpr::Attr(name) => {
                if let Some(cached) = cache.rational_attrs.get(name) {
                    return Ok(cached.clone());
                }
                let val = ctx.get_rational_attr(name)?;
                cache.rational_attrs.insert(name.clone(), val.clone());
                Ok(val)
            }
            FormulaExpr::Callback(name) => {
                if let Some(cached) = cache.formula_callbacks.get(name) {
                    return Ok(cached.clone());
                }
                let val = ctx.eval_formula_callback(name)?;
                cache.formula_callbacks.insert(name.clone(), val.clone());
                Ok(val)
            }
            FormulaExpr::Neg(inner) => Ok(-inner.eval_unchecked(ctx, cache)?),
            FormulaExpr::Abs(inner) => Ok(inner.eval_unchecked(ctx, cache)?.abs()),
            FormulaExpr::Floor(inner) => {
                let v = inner.eval_unchecked(ctx, cache)?;
                Ok(match v.floor_int_small() {
                    Some(n) => Rational::from_i64(n),
                    None => Rational::from_bigint(v.floor_int()),
                })
            }
            FormulaExpr::Trunc(inner) => {
                let v = inner.eval_unchecked(ctx, cache)?;
                Ok(match v.trunc_int_small() {
                    Some(n) => Rational::from_i64(n),
                    None => Rational::from_bigint(v.trunc_int()),
                })
            }
            FormulaExpr::Jitter {
                base,
                low,
                high,
                salt,
            } => {
                if low > high {
                    return Err(ExprError::InvalidBounds);
                }
                let base_val = base.eval_unchecked(ctx, cache)?;
                let (clock, start, end, who) = ctx.jitter_context();
                let k = deterministic_jitter_factor(clock, start, end, who, salt, *low, *high);
                let factor = Rational::from_i128_parts(k as i128, 100)?;
                Ok(base_val * factor)
            }
            FormulaExpr::MapAttr {
                root_attr,
                path,
                default,
            } => Ok(ctx
                .get_map_rational(root_attr, path)?
                .unwrap_or_else(|| default.clone())),
            FormulaExpr::Add(items) => {
                let mut acc = Rational::zero();
                for item in items {
                    let val = item.eval_unchecked(ctx, cache)?;
                    acc = acc + val;
                }
                Ok(acc)
            }
            FormulaExpr::Sub(lhs, rhs) => {
                let a = lhs.eval_unchecked(ctx, cache)?;
                let b = rhs.eval_unchecked(ctx, cache)?;
                Ok(a - b)
            }
            FormulaExpr::Mul(items) => {
                let mut acc = Rational::one();
                for item in items {
                    let val = item.eval_unchecked(ctx, cache)?;
                    acc = acc * val;
                }
                Ok(acc)
            }
            FormulaExpr::Div(lhs, rhs) => {
                let a = lhs.eval_unchecked(ctx, cache)?;
                let b = rhs.eval_unchecked(ctx, cache)?;
                a.checked_div(&b)
            }
            FormulaExpr::Min(items) => {
                let mut iter = items.iter();
                let Some(first) = iter.next() else {
                    return Err(ExprError::EmptyVariadic("min"));
                };
                let mut best = first.eval_unchecked(ctx, cache)?;
                for item in iter {
                    let candidate = item.eval_unchecked(ctx, cache)?;
                    if candidate < best {
                        best = candidate;
                    }
                }
                Ok(best)
            }
            FormulaExpr::Max(items) => {
                let mut iter = items.iter();
                let Some(first) = iter.next() else {
                    return Err(ExprError::EmptyVariadic("max"));
                };
                let mut best = first.eval_unchecked(ctx, cache)?;
                for item in iter {
                    let candidate = item.eval_unchecked(ctx, cache)?;
                    if candidate > best {
                        best = candidate;
                    }
                }
                Ok(best)
            }
            FormulaExpr::Clamp { value, lo, hi } => {
                let v = value.eval_unchecked(ctx, cache)?;
                let l = lo.eval_unchecked(ctx, cache)?;
                let h = hi.eval_unchecked(ctx, cache)?;
                if l > h {
                    return Err(ExprError::InvalidBounds);
                }
                if v < l {
                    Ok(l)
                } else if v > h {
                    Ok(h)
                } else {
                    Ok(v)
                }
            }
            FormulaExpr::IfElse {
                cond,
                then_expr,
                else_expr,
            } => {
                if cond.eval_unchecked(ctx, cache)? {
                    then_expr.eval_unchecked(ctx, cache)
                } else {
                    else_expr.eval_unchecked(ctx, cache)
                }
            }
        }
    }
}

impl BoolExpr {
    pub fn validate(&self) -> Result<(), ExprError> {
        self.validate_depth(1)
    }

    fn validate_depth(&self, depth: usize) -> Result<(), ExprError> {
        if depth > MAX_EXPR_DEPTH {
            return Err(ExprError::MaxDepthExceeded {
                max: MAX_EXPR_DEPTH,
            });
        }
        match self {
            BoolExpr::Const(_)
            | BoolExpr::AttrEq { .. }
            | BoolExpr::AttrIn { .. }
            | BoolExpr::AttrContains { .. }
            | BoolExpr::MapHasAttrKey { .. }
            | BoolExpr::Callback(_) => Ok(()),
            BoolExpr::MapEq { path, .. }
            | BoolExpr::MapIn { path, .. }
            | BoolExpr::MapPresent { path, .. } => {
                if path.is_empty() {
                    return Err(ExprError::EmptyVariadic("map_path"));
                }
                Ok(())
            }
            BoolExpr::Not(inner) => inner.validate_depth(depth + 1),
            BoolExpr::And(items) | BoolExpr::Or(items) => {
                for item in items {
                    item.validate_depth(depth + 1)?;
                }
                Ok(())
            }
            BoolExpr::Cmp { lhs, rhs, .. } => {
                lhs.validate_depth(depth + 1)?;
                rhs.validate_depth(depth + 1)
            }
        }
    }

    pub fn eval(&self, ctx: &dyn ExprContext) -> Result<bool, ExprError> {
        let mut cache = EvalCache::new();
        self.eval_cached(ctx, &mut cache)
    }

    pub fn eval_cached(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<bool, ExprError> {
        self.validate()?;
        self.eval_unchecked(ctx, cache)
    }

    pub fn eval_validated(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<bool, ExprError> {
        self.eval_unchecked(ctx, cache)
    }

    pub fn eval_validated_uncached(&self, ctx: &dyn ExprContext) -> Result<bool, ExprError> {
        match self {
            BoolExpr::Const(b) => Ok(*b),
            BoolExpr::Not(inner) => Ok(!inner.eval_validated_uncached(ctx)?),
            BoolExpr::And(items) => {
                for item in items {
                    if !item.eval_validated_uncached(ctx)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            BoolExpr::Or(items) => {
                for item in items {
                    if item.eval_validated_uncached(ctx)? {
                        return Ok(true);
                    }
                }
                Ok(false)
            }
            BoolExpr::Cmp { op, lhs, rhs } => {
                let a = lhs.eval_validated_uncached(ctx)?;
                let b = rhs.eval_validated_uncached(ctx)?;
                Ok(op.apply(&a, &b))
            }
            BoolExpr::AttrEq { attr, value } => {
                if let ScalarValue::Str(expected) = value {
                    if let Some(hit) = ctx.attr_eq_str(attr, expected)? {
                        return Ok(hit);
                    }
                }
                match ctx.get_scalar_attr(attr)? {
                    Some(a) => Ok(a.py_eq(value)),
                    None => ctx.attr_eq_non_scalar(attr, value),
                }
            }
            BoolExpr::AttrIn { attr, values } => match ctx.get_scalar_attr(attr)? {
                Some(a) => Ok(values.iter().any(|v| a.py_eq(v))),
                None => {
                    for v in values {
                        if ctx.attr_eq_non_scalar(attr, v)? {
                            return Ok(true);
                        }
                    }
                    Ok(false)
                }
            },
            BoolExpr::AttrContains { attr, value } => ctx.attr_contains(attr, value),
            BoolExpr::MapEq {
                root_attr,
                path,
                value,
            } => match ctx.get_map_attr(root_attr, path)? {
                Some(a) => Ok(a.py_eq(value)),
                None => Ok(false),
            },
            BoolExpr::MapIn {
                root_attr,
                path,
                values,
            } => match ctx.get_map_attr(root_attr, path)? {
                Some(a) => Ok(values.iter().any(|v| a.py_eq(v))),
                None => Ok(false),
            },
            BoolExpr::MapPresent { root_attr, path } => ctx.has_map_present(root_attr, path),
            BoolExpr::MapHasAttrKey {
                root_attr,
                key_attr,
            } => ctx.map_has_attr_key(root_attr, key_attr),
            BoolExpr::Callback(name) => ctx.eval_bool_callback(name),
        }
    }

    pub fn has_callbacks(&self) -> bool {
        match self {
            BoolExpr::Callback(_) => true,
            BoolExpr::Const(_)
            | BoolExpr::AttrEq { .. }
            | BoolExpr::AttrIn { .. }
            | BoolExpr::AttrContains { .. }
            | BoolExpr::MapEq { .. }
            | BoolExpr::MapIn { .. }
            | BoolExpr::MapPresent { .. }
            | BoolExpr::MapHasAttrKey { .. } => false,
            BoolExpr::Not(inner) => inner.has_callbacks(),
            BoolExpr::And(items) | BoolExpr::Or(items) => items.iter().any(BoolExpr::has_callbacks),
            BoolExpr::Cmp { lhs, rhs, .. } => lhs.has_callbacks() || rhs.has_callbacks(),
        }
    }

    fn eval_unchecked(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<bool, ExprError> {
        match self {
            BoolExpr::Const(b) => Ok(*b),
            BoolExpr::Not(inner) => Ok(!inner.eval_unchecked(ctx, cache)?),
            BoolExpr::And(items) => {
                for item in items {
                    if !item.eval_unchecked(ctx, cache)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            BoolExpr::Or(items) => {
                for item in items {
                    if item.eval_unchecked(ctx, cache)? {
                        return Ok(true);
                    }
                }
                Ok(false)
            }
            BoolExpr::Cmp { op, lhs, rhs } => {
                let a = lhs.eval_unchecked(ctx, cache)?;
                let b = rhs.eval_unchecked(ctx, cache)?;
                Ok(op.apply(&a, &b))
            }
            BoolExpr::AttrEq { attr, value } => {
                let actual = get_cached_scalar(ctx, cache, attr)?;
                match actual {
                    Some(a) => Ok(a.py_eq(value)),
                    None => ctx.attr_eq_non_scalar(attr, value),
                }
            }
            BoolExpr::AttrIn { attr, values } => {
                let actual = get_cached_scalar(ctx, cache, attr)?;
                match actual {
                    Some(a) => Ok(values.iter().any(|v| a.py_eq(v))),
                    None => {
                        for v in values {
                            if ctx.attr_eq_non_scalar(attr, v)? {
                                return Ok(true);
                            }
                        }
                        Ok(false)
                    }
                }
            }
            BoolExpr::AttrContains { attr, value } => ctx.attr_contains(attr, value),
            BoolExpr::MapEq {
                root_attr,
                path,
                value,
            } => match ctx.get_map_attr(root_attr, path)? {
                Some(a) => Ok(a.py_eq(value)),
                None => Ok(false),
            },
            BoolExpr::MapIn {
                root_attr,
                path,
                values,
            } => match ctx.get_map_attr(root_attr, path)? {
                Some(a) => Ok(values.iter().any(|v| a.py_eq(v))),
                None => Ok(false),
            },
            BoolExpr::MapPresent { root_attr, path } => ctx.has_map_present(root_attr, path),
            BoolExpr::MapHasAttrKey {
                root_attr,
                key_attr,
            } => ctx.map_has_attr_key(root_attr, key_attr),
            BoolExpr::Callback(name) => {
                if let Some(&cached) = cache.bool_callbacks.get(name) {
                    return Ok(cached);
                }
                let res = ctx.eval_bool_callback(name)?;
                cache.bool_callbacks.insert(name.clone(), res);
                Ok(res)
            }
        }
    }

    pub fn extract_conditions(&self) -> (Vec<ExtractedCondition>, Option<BoolExpr>) {
        let mut terms: Vec<&BoolExpr> = Vec::new();
        flatten_and(self, &mut terms);

        let mut conditions: Vec<ExtractedCondition> = Vec::new();
        let mut residual: Vec<BoolExpr> = Vec::new();

        for term in terms {
            match term {
                BoolExpr::Const(false) => {
                    return (Vec::new(), Some(BoolExpr::Const(false)));
                }
                BoolExpr::Const(true) => {}
                BoolExpr::AttrEq { attr, value } => {
                    push_unique_condition(
                        &mut conditions,
                        ExtractedCondition::AttrEq {
                            attr: attr.clone(),
                            value: value.clone(),
                        },
                    );
                }
                BoolExpr::AttrContains { attr, value } => {
                    push_unique_condition(
                        &mut conditions,
                        ExtractedCondition::AttrContains {
                            attr: attr.clone(),
                            value: value.clone(),
                        },
                    );
                }
                BoolExpr::AttrIn { attr, values } if values.len() == 1 => {
                    push_unique_condition(
                        &mut conditions,
                        ExtractedCondition::AttrEq {
                            attr: attr.clone(),
                            value: values[0].clone(),
                        },
                    );
                }
                BoolExpr::Callback(name) => {
                    push_unique_condition(&mut conditions, ExtractedCondition::Pred(name.clone()));
                }
                other => residual.push(other.clone()),
            }
        }

        let residual_expr = match residual.len() {
            0 => None,
            1 => residual.into_iter().next(),
            _ => Some(BoolExpr::And(residual)),
        };

        (conditions, residual_expr)
    }
}

fn flatten_and<'a>(expr: &'a BoolExpr, out: &mut Vec<&'a BoolExpr>) {
    match expr {
        BoolExpr::And(items) => {
            for item in items {
                flatten_and(item, out);
            }
        }
        other => out.push(other),
    }
}

fn push_unique_condition(conditions: &mut Vec<ExtractedCondition>, cond: ExtractedCondition) {
    if !conditions.contains(&cond) {
        conditions.push(cond);
    }
}

fn get_cached_scalar<'a>(
    ctx: &dyn ExprContext,
    cache: &'a mut EvalCache,
    attr: &str,
) -> Result<&'a Option<ScalarValue>, ExprError> {
    if !cache.scalar_attrs.contains_key(attr) {
        let val = ctx.get_scalar_attr(attr)?;
        cache.scalar_attrs.insert(attr.to_string(), val);
    }
    Ok(cache.scalar_attrs.get(attr).expect("inserted above"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    struct TestExprCtx {
        scalars: HashMap<String, Option<ScalarValue>>,
        rationals: HashMap<String, Rational>,
        containers: HashMap<String, Vec<ScalarValue>>,
        bool_cbs: HashMap<String, bool>,
        formula_cbs: HashMap<String, Rational>,
        calls: RefCell<Vec<String>>,
    }

    impl TestExprCtx {
        fn new() -> Self {
            Self {
                scalars: HashMap::new(),
                rationals: HashMap::new(),
                containers: HashMap::new(),
                bool_cbs: HashMap::new(),
                formula_cbs: HashMap::new(),
                calls: RefCell::new(Vec::new()),
            }
        }
    }

    impl ExprContext for TestExprCtx {
        fn get_scalar_attr(&self, attr: &str) -> Result<Option<ScalarValue>, ExprError> {
            self.calls.borrow_mut().push(format!("scalar:{attr}"));
            self.scalars
                .get(attr)
                .cloned()
                .ok_or_else(|| ExprError::MissingAttr(attr.to_string()))
        }

        fn get_rational_attr(&self, attr: &str) -> Result<Rational, ExprError> {
            self.calls.borrow_mut().push(format!("rational:{attr}"));
            self.rationals
                .get(attr)
                .cloned()
                .ok_or_else(|| ExprError::MissingAttr(attr.to_string()))
        }

        fn attr_contains(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
            self.calls.borrow_mut().push(format!("contains:{attr}"));
            let box_vals = self
                .containers
                .get(attr)
                .ok_or_else(|| ExprError::MissingAttr(attr.to_string()))?;
            Ok(box_vals.iter().any(|v| v.py_eq(value)))
        }

        fn eval_bool_callback(&self, name: &str) -> Result<bool, ExprError> {
            self.calls.borrow_mut().push(format!("bool:{name}"));
            self.bool_cbs
                .get(name)
                .copied()
                .ok_or_else(|| ExprError::MissingCallback(name.to_string()))
        }

        fn eval_formula_callback(&self, name: &str) -> Result<Rational, ExprError> {
            self.calls.borrow_mut().push(format!("formula:{name}"));
            self.formula_cbs
                .get(name)
                .cloned()
                .ok_or_else(|| ExprError::MissingCallback(name.to_string()))
        }
    }

    #[test]
    fn rational_exact_arithmetic_and_zero_den() {
        assert_eq!(
            Rational::from_ratio(BigInt::from(1), BigInt::from(0)),
            Err(ExprError::ZeroDenominator)
        );
        let a = Rational::from_ratio(BigInt::from(1), BigInt::from(3)).unwrap();
        let b = Rational::from_ratio(BigInt::from(1), BigInt::from(6)).unwrap();
        let sum = a.clone() + b.clone();
        assert_eq!(
            sum,
            Rational::from_ratio(BigInt::from(1), BigInt::from(2)).unwrap()
        );
        assert_eq!(
            a.checked_div(&Rational::zero()),
            Err(ExprError::DivisionByZero)
        );
    }

    #[test]
    fn scalar_py_eq_semantics() {
        assert!(ScalarValue::Null.py_eq(&ScalarValue::Null));
        assert!(!ScalarValue::Null.py_eq(&ScalarValue::Bool(false)));
        assert!(!ScalarValue::Null.py_eq(&ScalarValue::from_i64(0)));
        assert!(ScalarValue::Bool(false).py_eq(&ScalarValue::from_i64(0)));
        assert!(ScalarValue::Bool(true).py_eq(&ScalarValue::from_i64(1)));
        assert!(!ScalarValue::Bool(true).py_eq(&ScalarValue::from_i64(2)));
        assert!(!ScalarValue::Str("1".to_string()).py_eq(&ScalarValue::from_i64(1)));
        assert!(ScalarValue::Str("a".to_string()).py_eq(&ScalarValue::Str("a".to_string())));
    }

    #[test]
    fn formula_operations_and_short_circuit_if_else() {
        let mut ctx = TestExprCtx::new();
        ctx.rationals.insert("x".to_string(), Rational::from_i64(10));
        ctx.rationals.insert(
            "y".to_string(),
            Rational::from_ratio(BigInt::from(3), BigInt::from(2)).unwrap(),
        );
        ctx.formula_cbs
            .insert("bonus".to_string(), Rational::from_i64(5));
        ctx.bool_cbs.insert("use_then".to_string(), true);

        let expr = FormulaExpr::Clamp {
            value: Box::new(FormulaExpr::IfElse {
                cond: Box::new(BoolExpr::Callback("use_then".to_string())),
                then_expr: Box::new(FormulaExpr::Add(vec![
                    FormulaExpr::Attr("x".to_string()),
                    FormulaExpr::Mul(vec![
                        FormulaExpr::Attr("y".to_string()),
                        FormulaExpr::Const(Rational::from_i64(2)),
                    ]),
                    FormulaExpr::Callback("bonus".to_string()),
                    FormulaExpr::Callback("bonus".to_string()),
                ])),
                else_expr: Box::new(FormulaExpr::Div(
                    Box::new(FormulaExpr::Const(Rational::from_i64(1))),
                    Box::new(FormulaExpr::Const(Rational::zero())),
                )),
            }),
            lo: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            hi: Box::new(FormulaExpr::Const(Rational::from_i64(20))),
        };

        let res = expr.eval(&ctx).unwrap();
        assert_eq!(res, Rational::from_i64(20));
        assert_eq!(
            ctx.calls
                .borrow()
                .iter()
                .filter(|c| c.as_str() == "formula:bonus")
                .count(),
            1
        );

        let bad_clamp = FormulaExpr::Clamp {
            value: Box::new(FormulaExpr::Const(Rational::from_i64(5))),
            lo: Box::new(FormulaExpr::Const(Rational::from_i64(10))),
            hi: Box::new(FormulaExpr::Const(Rational::from_i64(2))),
        };
        assert_eq!(bad_clamp.eval(&ctx), Err(ExprError::InvalidBounds));

        let neg_abs = FormulaExpr::Abs(Box::new(FormulaExpr::Neg(Box::new(
            FormulaExpr::Sub(
                Box::new(FormulaExpr::Const(Rational::from_i64(9))),
                Box::new(FormulaExpr::Const(Rational::from_i64(2))),
            ),
        ))));
        assert_eq!(neg_abs.eval(&ctx).unwrap(), Rational::from_i64(7));

        let min_max = FormulaExpr::Min(vec![
            FormulaExpr::Max(vec![
                FormulaExpr::Const(Rational::from_i64(1)),
                FormulaExpr::Const(Rational::from_i64(4)),
            ]),
            FormulaExpr::Const(Rational::from_i64(3)),
        ]);
        assert_eq!(min_max.eval(&ctx).unwrap(), Rational::from_i64(3));
    }

    #[test]
    fn bool_short_circuit_and_memoization() {
        let mut ctx = TestExprCtx::new();
        ctx.bool_cbs.insert("a".to_string(), false);
        ctx.bool_cbs.insert("b".to_string(), true);

        let and_expr = BoolExpr::And(vec![
            BoolExpr::Callback("a".to_string()),
            BoolExpr::Callback("never_called".to_string()),
        ]);
        assert!(!and_expr.eval(&ctx).unwrap());
        assert_eq!(*ctx.calls.borrow(), vec!["bool:a".to_string()]);

        ctx.calls.borrow_mut().clear();
        let or_expr = BoolExpr::Or(vec![
            BoolExpr::Callback("b".to_string()),
            BoolExpr::Callback("never_called".to_string()),
        ]);
        assert!(or_expr.eval(&ctx).unwrap());
        assert_eq!(*ctx.calls.borrow(), vec!["bool:b".to_string()]);
    }

    #[test]
    fn depth_and_empty_variadic_validation() {
        assert_eq!(
            FormulaExpr::Min(vec![]).validate(),
            Err(ExprError::EmptyVariadic("min"))
        );
        assert_eq!(
            FormulaExpr::Max(vec![]).validate(),
            Err(ExprError::EmptyVariadic("max"))
        );

        let mut expr = BoolExpr::Const(true);
        for _ in 0..(MAX_EXPR_DEPTH - 1) {
            expr = BoolExpr::Not(Box::new(expr));
        }
        assert!(expr.validate().is_ok());

        let too_deep = BoolExpr::Not(Box::new(expr));
        assert_eq!(
            too_deep.validate(),
            Err(ExprError::MaxDepthExceeded {
                max: MAX_EXPR_DEPTH
            })
        );
    }

    #[test]
    fn extract_conditions_flattens_and_simplifies() {
        let cmp = BoolExpr::Cmp {
            op: CmpOp::Ge,
            lhs: Box::new(FormulaExpr::Attr("score".to_string())),
            rhs: Box::new(FormulaExpr::Const(Rational::from_i64(10))),
        };
        let multi_in = BoolExpr::AttrIn {
            attr: "phase".to_string(),
            values: vec![ScalarValue::from_i64(1), ScalarValue::from_i64(2)],
        };
        let expr = BoolExpr::And(vec![
            BoolExpr::Const(true),
            BoolExpr::AttrEq {
                attr: "zone".to_string(),
                value: ScalarValue::Str("A".to_string()),
            },
            BoolExpr::And(vec![
                BoolExpr::AttrContains {
                    attr: "tags".to_string(),
                    value: ScalarValue::Str("vip".to_string()),
                },
                BoolExpr::AttrIn {
                    attr: "rank".to_string(),
                    values: vec![ScalarValue::from_i64(3)],
                },
                BoolExpr::Callback("ready".to_string()),
                cmp.clone(),
            ]),
            multi_in.clone(),
        ]);

        let (conditions, residual) = expr.extract_conditions();
        assert_eq!(
            conditions,
            vec![
                ExtractedCondition::AttrEq {
                    attr: "zone".to_string(),
                    value: ScalarValue::Str("A".to_string()),
                },
                ExtractedCondition::AttrContains {
                    attr: "tags".to_string(),
                    value: ScalarValue::Str("vip".to_string()),
                },
                ExtractedCondition::AttrEq {
                    attr: "rank".to_string(),
                    value: ScalarValue::from_i64(3),
                },
                ExtractedCondition::Pred("ready".to_string()),
            ]
        );
        assert_eq!(residual, Some(BoolExpr::And(vec![cmp, multi_in])));

        let false_expr = BoolExpr::And(vec![
            BoolExpr::AttrEq {
                attr: "zone".to_string(),
                value: ScalarValue::Str("A".to_string()),
            },
            BoolExpr::And(vec![BoolExpr::Const(false)]),
        ]);
        assert_eq!(
            false_expr.extract_conditions(),
            (vec![], Some(BoolExpr::Const(false)))
        );

        let true_only = BoolExpr::And(vec![BoolExpr::Const(true)]);
        assert_eq!(true_only.extract_conditions(), (vec![], None));
    }

    #[test]
    fn rational_from_i128_min_negative_denom_no_recursion() {
        let r1 = Rational::from_i128_parts(1, i128::MIN).expect("1 / i128::MIN");
        assert_eq!(r1.numer_bigint(), BigInt::from(-1));
        assert_eq!(r1.denom_bigint(), -BigInt::from(i128::MIN));

        let r2 = Rational::from_i128_parts(i128::MIN, -1).expect("i128::MIN / -1");
        assert_eq!(r2.numer_bigint(), -BigInt::from(i128::MIN));
        assert_eq!(r2.denom_bigint(), BigInt::from(1));

        let r3 = Rational::from_i128_parts(i128::MIN, i128::MIN).expect("i128::MIN / i128::MIN");
        assert_eq!(r3, Rational::from_i64(1));
    }

    #[test]
    fn floor_trunc_and_jitter_semantics() {
        let ctx = TestExprCtx::new();
        let neg_frac = FormulaExpr::Const(Rational::from_i128_parts(-5, 2).unwrap());
        let pos_frac = FormulaExpr::Const(Rational::from_i128_parts(7, 2).unwrap());
        assert_eq!(
            FormulaExpr::Floor(Box::new(neg_frac.clone())).eval(&ctx).unwrap(),
            Rational::from_i64(-3)
        );
        assert_eq!(
            FormulaExpr::Trunc(Box::new(neg_frac)).eval(&ctx).unwrap(),
            Rational::from_i64(-2)
        );
        assert_eq!(
            FormulaExpr::Floor(Box::new(pos_frac.clone())).eval(&ctx).unwrap(),
            Rational::from_i64(3)
        );
        assert_eq!(
            FormulaExpr::Trunc(Box::new(pos_frac)).eval(&ctx).unwrap(),
            Rational::from_i64(3)
        );

        // low == high
        assert_eq!(
            deterministic_jitter_factor(100, 95, 100, "1", "urine", 100, 100),
            100
        );
        // invalid bounds
        let bad = FormulaExpr::Jitter {
            base: Box::new(FormulaExpr::Const(Rational::one())),
            low: 120,
            high: 80,
            salt: "s".to_string(),
        };
        assert_eq!(bad.validate(), Err(ExprError::InvalidBounds));

        // clock == end must NOT cancel out to identical draws across different clock values
        let mut distinct = std::collections::HashSet::new();
        for t in 1000..1200 {
            let k = deterministic_jitter_factor(t, t - 5, t, "1", "urine", 80, 120);
            assert!((80..=120).contains(&k));
            distinct.insert(k);
        }
        assert!(distinct.len() >= 25, "expected varied draws, got {}", distinct.len());
    }
}
