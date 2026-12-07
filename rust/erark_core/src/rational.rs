use std::cmp::Ordering;
use std::fmt;
use std::hash::{Hash, Hasher};
use std::ops::{Add, Div, Mul, Neg, Sub};
use std::str::FromStr;

use num_bigint::BigInt;
use num_integer::Integer;
use num_rational::BigRational;
use num_traits::{Signed, ToPrimitive, Zero};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RationalError {
    ZeroDenominator,
    InvalidFormat(String),
}

impl fmt::Display for RationalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RationalError::ZeroDenominator => write!(f, "rational denominator cannot be zero"),
            RationalError::InvalidFormat(s) => write!(f, "invalid rational string: {s:?}"),
        }
    }
}

impl std::error::Error for RationalError {}

/// Exact rational number with an inline `i64/i64` fast path and `BigRational` fallback.
///
/// Canonical invariants:
/// - `Small(n, d)` always has `d > 0` and `gcd(|n|, d) == 1`. If `n == 0`, then `d == 1`.
/// - `Big(r)` is only used when `r.numer()` or `r.denom()` does not fit in `i64`.
///   This guarantees `Small` and `Big` are strictly disjoint representations.
#[derive(Clone, Debug)]
pub enum Rational {
    Small(i64, i64),
    Big(BigRational),
}

fn gcd_u128(mut a: u128, mut b: u128) -> u128 {
    while b != 0 {
        let r = a % b;
        a = b;
        b = r;
    }
    a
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

    pub fn from_bigint(n: BigInt) -> Self {
        if let Some(small) = n.to_i64() {
            Self::Small(small, 1)
        } else {
            Self::Big(BigRational::from_integer(n))
        }
    }

    pub fn new(num: i64, den: i64) -> Result<Self, RationalError> {
        Self::from_i128_parts(num as i128, den as i128)
    }

    pub fn from_i128_parts(mut num: i128, mut den: i128) -> Result<Self, RationalError> {
        if den == 0 {
            return Err(RationalError::ZeroDenominator);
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
                    return Self::from_big_parts(BigInt::from(num), BigInt::from(den));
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

    pub fn from_big_parts(num: BigInt, den: BigInt) -> Result<Self, RationalError> {
        if den.is_zero() {
            return Err(RationalError::ZeroDenominator);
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

    pub fn to_big(&self) -> BigRational {
        match self {
            Self::Small(n, d) => BigRational::new_raw(BigInt::from(*n), BigInt::from(*d)),
            Self::Big(r) => r.clone(),
        }
    }

    pub fn is_zero(&self) -> bool {
        match self {
            Self::Small(n, _) => *n == 0,
            Self::Big(r) => r.is_zero(),
        }
    }

    pub fn is_integer(&self) -> bool {
        match self {
            Self::Small(_, d) => *d == 1,
            Self::Big(r) => r.is_integer(),
        }
    }

    pub fn is_small(&self) -> bool {
        matches!(self, Self::Small(_, _))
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

    pub fn checked_div(&self, rhs: &Self) -> Result<Self, RationalError> {
        if rhs.is_zero() {
            return Err(RationalError::ZeroDenominator);
        }
        match (self, rhs) {
            (Self::Small(n1, d1), Self::Small(n2, d2)) => {
                let num = (*n1 as i128).checked_mul(*d2 as i128);
                let den = (*d1 as i128).checked_mul(*n2 as i128);
                if let (Some(n), Some(d)) = (num, den) {
                    Self::from_i128_parts(n, d)
                } else {
                    Ok(Self::from_big(self.to_big() / rhs.to_big()))
                }
            }
            _ => Ok(Self::from_big(self.to_big() / rhs.to_big())),
        }
    }
}

impl PartialEq for Rational {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Small(n1, d1), Self::Small(n2, d2)) => n1 == n2 && d1 == d2,
            (Self::Big(a), Self::Big(b)) => a == b,
            _ => false,
        }
    }
}

impl Eq for Rational {}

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

impl PartialOrd for Rational {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Rational {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Self::Small(n1, d1), Self::Small(n2, d2)) => {
                let lhs = (*n1 as i128) * (*d2 as i128);
                let rhs = (*n2 as i128) * (*d1 as i128);
                lhs.cmp(&rhs)
            }
            _ => self.to_big().cmp(&other.to_big()),
        }
    }
}

impl Neg for Rational {
    type Output = Self;

    fn neg(self) -> Self::Output {
        -&self
    }
}

impl Neg for &Rational {
    type Output = Rational;

    fn neg(self) -> Self::Output {
        match self {
            Rational::Small(n, d) => {
                if let Some(neg) = n.checked_neg() {
                    Rational::Small(neg, *d)
                } else {
                    Rational::from_big(-self.to_big())
                }
            }
            Rational::Big(r) => Rational::from_big(-r),
        }
    }
}

impl Add for &Rational {
    type Output = Rational;

    fn add(self, rhs: Self) -> Self::Output {
        match (self, rhs) {
            (Rational::Small(n1, d1), Rational::Small(n2, d2)) => {
                let a = (*n1 as i128) * (*d2 as i128);
                let b = (*n2 as i128) * (*d1 as i128);
                let den = (*d1 as i128) * (*d2 as i128);
                if let Some(num) = a.checked_add(b) {
                    Rational::from_i128_parts(num, den).expect("non-zero denominator")
                } else {
                    Rational::from_big(self.to_big() + rhs.to_big())
                }
            }
            _ => Rational::from_big(self.to_big() + rhs.to_big()),
        }
    }
}

impl Add for Rational {
    type Output = Self;

    fn add(self, rhs: Self) -> Self::Output {
        &self + &rhs
    }
}

impl Sub for &Rational {
    type Output = Rational;

    fn sub(self, rhs: Self) -> Self::Output {
        match (self, rhs) {
            (Rational::Small(n1, d1), Rational::Small(n2, d2)) => {
                let a = (*n1 as i128) * (*d2 as i128);
                let b = (*n2 as i128) * (*d1 as i128);
                let den = (*d1 as i128) * (*d2 as i128);
                if let Some(num) = a.checked_sub(b) {
                    Rational::from_i128_parts(num, den).expect("non-zero denominator")
                } else {
                    Rational::from_big(self.to_big() - rhs.to_big())
                }
            }
            _ => Rational::from_big(self.to_big() - rhs.to_big()),
        }
    }
}

impl Sub for Rational {
    type Output = Self;

    fn sub(self, rhs: Self) -> Self::Output {
        &self - &rhs
    }
}

impl Mul for &Rational {
    type Output = Rational;

    fn mul(self, rhs: Self) -> Self::Output {
        match (self, rhs) {
            (Rational::Small(n1, d1), Rational::Small(n2, d2)) => {
                let num = (*n1 as i128) * (*n2 as i128);
                let den = (*d1 as i128) * (*d2 as i128);
                Rational::from_i128_parts(num, den).expect("non-zero denominator")
            }
            _ => Rational::from_big(self.to_big() * rhs.to_big()),
        }
    }
}

impl Mul for Rational {
    type Output = Self;

    fn mul(self, rhs: Self) -> Self::Output {
        &self * &rhs
    }
}

impl Div for &Rational {
    type Output = Rational;

    fn div(self, rhs: Self) -> Self::Output {
        self.checked_div(rhs)
            .expect("division by zero rational")
    }
}

impl Div for Rational {
    type Output = Self;

    fn div(self, rhs: Self) -> Self::Output {
        &self / &rhs
    }
}

impl fmt::Display for Rational {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Small(n, 1) => write!(f, "{n}"),
            Self::Small(n, d) => write!(f, "{n}/{d}"),
            Self::Big(r) => {
                if r.is_integer() {
                    write!(f, "{}", r.numer())
                } else {
                    write!(f, "{}/{}", r.numer(), r.denom())
                }
            }
        }
    }
}

fn parse_signed_digits(raw: &str, full: &str) -> Result<Result<i64, BigInt>, RationalError> {
    if raw.is_empty() {
        return Err(RationalError::InvalidFormat(full.to_string()));
    }
    let digits = raw
        .strip_prefix('+')
        .or_else(|| raw.strip_prefix('-'))
        .unwrap_or(raw);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Err(RationalError::InvalidFormat(full.to_string()));
    }
    if let Ok(n) = raw.parse::<i64>() {
        Ok(Ok(n))
    } else {
        let big = BigInt::from_str(raw)
            .map_err(|_| RationalError::InvalidFormat(full.to_string()))?;
        Ok(Err(big))
    }
}

impl FromStr for Rational {
    type Err = RationalError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        let trimmed = s.trim();
        if trimmed.is_empty() {
            return Err(RationalError::InvalidFormat(s.to_string()));
        }
        if let Some((num_s, den_s)) = trimmed.split_once('/') {
            if den_s.contains('/') {
                return Err(RationalError::InvalidFormat(s.to_string()));
            }
            let num_part = parse_signed_digits(num_s.trim(), s)?;
            let den_part = parse_signed_digits(den_s.trim(), s)?;
            match (num_part, den_part) {
                (Ok(n), Ok(d)) => Self::new(n, d),
                (Ok(n), Err(d)) => Self::from_big_parts(BigInt::from(n), d),
                (Err(n), Ok(d)) => Self::from_big_parts(n, BigInt::from(d)),
                (Err(n), Err(d)) => Self::from_big_parts(n, d),
            }
        } else {
            match parse_signed_digits(trimmed, s)? {
                Ok(n) => Ok(Self::Small(n, 1)),
                Err(big) => Ok(Self::from_bigint(big)),
            }
        }
    }
}

/// Normalize helper exposed for internal consistency assertions.
#[allow(dead_code)]
pub(crate) fn normalize_big_parts(num: BigInt, den: BigInt) -> Result<(BigInt, BigInt), RationalError> {
    if den.is_zero() {
        return Err(RationalError::ZeroDenominator);
    }
    if num.is_zero() {
        return Ok((BigInt::zero(), BigInt::from(1)));
    }
    let (mut n, mut d) = if den.is_negative() {
        (-num, -den)
    } else {
        (num, den)
    };
    let g = n.gcd(&d);
    n /= &g;
    d /= &g;
    Ok((n, d))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::hash_map::DefaultHasher;

    fn hash_of(r: &Rational) -> u64 {
        let mut h = DefaultHasher::new();
        r.hash(&mut h);
        h.finish()
    }

    #[test]
    fn small_normalization_and_display() {
        assert_eq!(Rational::new(6, 9).unwrap().to_string(), "2/3");
        assert_eq!(Rational::new(6, -3).unwrap().to_string(), "-2");
        assert_eq!(Rational::new(-6, -3).unwrap().to_string(), "2");
        assert_eq!(Rational::new(0, -99).unwrap().to_string(), "0");
        assert_eq!(Rational::new(1, 0), Err(RationalError::ZeroDenominator));
    }

    #[test]
    fn i64_min_negation_and_overflow_promotion() {
        let min_int = Rational::new(i64::MIN, 1).unwrap();
        assert!(min_int.is_small());
        assert_eq!(min_int.to_string(), i64::MIN.to_string());

        let pos_big = -min_int.clone();
        assert!(!pos_big.is_small());
        assert_eq!(pos_big.to_string(), "9223372036854775808");

        let back_to_small = -pos_big.clone();
        assert!(back_to_small.is_small());
        assert_eq!(back_to_small, min_int);
        assert_eq!(hash_of(&back_to_small), hash_of(&min_int));

        let min_den = Rational::new(1, i64::MIN).unwrap();
        assert!(!min_den.is_small());
        assert_eq!(min_den.to_string(), "-1/9223372036854775808");

        let reduced_min_den = Rational::new(2, i64::MIN).unwrap();
        assert!(reduced_min_den.is_small());
        assert_eq!(reduced_min_den.to_string(), "-1/4611686018427387904");
    }

    #[test]
    fn big_arithmetic_normalizes_back_to_small() {
        let big_a: Rational = "1000000000000000000000000000000/3".parse().unwrap();
        let big_b: Rational = "999999999999999999999999999999/3".parse().unwrap();
        assert!(!big_a.is_small());
        let diff = &big_a - &big_b;
        assert!(diff.is_small());
        assert_eq!(diff, Rational::new(1, 3).unwrap());
        assert_eq!(hash_of(&diff), hash_of(&Rational::new(1, 3).unwrap()));
    }

    #[test]
    fn arithmetic_and_ordering_across_small_and_big() {
        let half = Rational::new(1, 2).unwrap();
        let third = Rational::new(1, 3).unwrap();
        assert_eq!(&half + &third, Rational::new(5, 6).unwrap());
        assert_eq!(&half - &third, Rational::new(1, 6).unwrap());
        assert_eq!(&half * &third, Rational::new(1, 6).unwrap());
        assert_eq!(&half / &third, Rational::new(3, 2).unwrap());
        assert!(third < half);

        let huge = -Rational::from_i64(i64::MIN);
        assert!(half < huge);
        assert!(huge > half);
        assert_eq!(half.checked_div(&Rational::zero()), Err(RationalError::ZeroDenominator));

        let max_frac = Rational::new(i64::MAX, 1).unwrap();
        let doubled = &max_frac + &max_frac;
        assert!(!doubled.is_small());
        assert_eq!(&doubled - &max_frac, max_frac);
    }

    #[test]
    fn from_str_edge_cases() {
        assert_eq!("  -42  ".parse::<Rational>().unwrap(), Rational::from_i64(-42));
        assert_eq!("+6/-9".parse::<Rational>().unwrap(), Rational::new(-2, 3).unwrap());
        assert_eq!(
            "123456789012345678901234567890/2".parse::<Rational>().unwrap().to_string(),
            "61728394506172839450617283945"
        );
        assert!("".parse::<Rational>().is_err());
        assert!("1/0".parse::<Rational>().is_err());
        assert!("1/2/3".parse::<Rational>().is_err());
        assert!("1.5".parse::<Rational>().is_err());
        assert!("abc".parse::<Rational>().is_err());
    }
}
