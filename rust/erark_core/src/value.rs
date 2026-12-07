use std::cmp::Ordering;
use std::fmt;
use std::hash::{Hash, Hasher};
use std::str::FromStr;
use std::sync::{Arc, OnceLock};

use num_bigint::BigInt;
use num_traits::ToPrimitive;
use rpds::HashTrieMapSync;

use crate::rational::{Rational, RationalError};

pub const FRAC_TAG: &str = "$frac";

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CodecError {
    ReservedFracObject,
    NonFiniteFloat,
    InvalidJson(String),
    InvalidRational(RationalError),
}

impl fmt::Display for CodecError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CodecError::ReservedFracObject => {
                write!(f, "single-key {{\"$frac\": <str>}} map reads back as a Fraction")
            }
            CodecError::NonFiniteFloat => write!(f, "non-finite float cannot be encoded as JSON"),
            CodecError::InvalidJson(msg) => write!(f, "invalid JSON: {msg}"),
            CodecError::InvalidRational(err) => write!(f, "invalid $frac value: {err}"),
        }
    }
}

impl std::error::Error for CodecError {}

/// Exact integer with an inline `i64` fast path and `BigInt` fallback.
///
/// Canonical invariant: `Big(b)` never fits in `i64`.
#[derive(Clone, Debug)]
pub enum IntVal {
    Small(i64),
    Big(BigInt),
}

impl IntVal {
    pub fn from_bigint(b: BigInt) -> Self {
        if let Some(n) = b.to_i64() {
            Self::Small(n)
        } else {
            Self::Big(b)
        }
    }

    pub fn to_bigint(&self) -> BigInt {
        match self {
            Self::Small(n) => BigInt::from(*n),
            Self::Big(b) => b.clone(),
        }
    }

    pub fn is_small(&self) -> bool {
        matches!(self, Self::Small(_))
    }
}

impl From<i64> for IntVal {
    fn from(v: i64) -> Self {
        Self::Small(v)
    }
}

impl From<i32> for IntVal {
    fn from(v: i32) -> Self {
        Self::Small(v as i64)
    }
}

impl From<i128> for IntVal {
    fn from(v: i128) -> Self {
        if let Ok(n) = i64::try_from(v) {
            Self::Small(n)
        } else {
            Self::Big(BigInt::from(v))
        }
    }
}

impl From<BigInt> for IntVal {
    fn from(v: BigInt) -> Self {
        Self::from_bigint(v)
    }
}

impl PartialEq for IntVal {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Small(a), Self::Small(b)) => a == b,
            (Self::Big(a), Self::Big(b)) => a == b,
            _ => false,
        }
    }
}

impl Eq for IntVal {}

impl Hash for IntVal {
    fn hash<H: Hasher>(&self, state: &mut H) {
        match self {
            Self::Small(n) => {
                0u8.hash(state);
                n.hash(state);
            }
            Self::Big(b) => {
                1u8.hash(state);
                b.hash(state);
            }
        }
    }
}

impl PartialOrd for IntVal {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for IntVal {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Self::Small(a), Self::Small(b)) => a.cmp(b),
            _ => self.to_bigint().cmp(&other.to_bigint()),
        }
    }
}

impl fmt::Display for IntVal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Small(n) => write!(f, "{n}"),
            Self::Big(b) => write!(f, "{b}"),
        }
    }
}

/// Structurally-shared immutable string-keyed persistent map.
///
/// Cloning is O(1) via `Arc`, updates structurally share unchanged trie nodes,
/// and all empty maps share a single global identity pointer.
#[derive(Clone, Debug)]
pub struct PersistentMap(Arc<HashTrieMapSync<Arc<str>, Value>>);

static EMPTY_MAP: OnceLock<PersistentMap> = OnceLock::new();

impl PersistentMap {
    pub fn empty() -> Self {
        EMPTY_MAP
            .get_or_init(|| Self(Arc::new(HashTrieMapSync::new_sync())))
            .clone()
    }

    pub fn from_entries<K, I>(entries: I) -> Self
    where
        K: Into<Arc<str>>,
        I: IntoIterator<Item = (K, Value)>,
    {
        let mut inner = HashTrieMapSync::new_sync();
        let mut count = 0usize;
        for (k, v) in entries {
            inner.insert_mut(k.into(), v);
            count += 1;
        }
        if count == 0 {
            Self::empty()
        } else {
            Self(Arc::new(inner))
        }
    }

    pub fn from_trie(inner: HashTrieMapSync<Arc<str>, Value>) -> Self {
        if inner.is_empty() {
            Self::empty()
        } else {
            Self(Arc::new(inner))
        }
    }

    pub fn as_trie(&self) -> &HashTrieMapSync<Arc<str>, Value> {
        &self.0
    }

    pub fn identity_id(&self) -> usize {
        Arc::as_ptr(&self.0) as usize
    }

    pub fn ptr_eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
    }

    pub fn len(&self) -> usize {
        self.0.size()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub fn contains_key(&self, key: &str) -> bool {
        self.0.contains_key(key)
    }

    pub fn get(&self, key: &str) -> Option<&Value> {
        self.0.get(key)
    }

    pub fn insert(&self, key: impl Into<Arc<str>>, value: Value) -> Self {
        Self(Arc::new(self.0.insert(key.into(), value)))
    }

    pub fn remove(&self, key: &str) -> Self {
        if !self.0.contains_key(key) {
            return self.clone();
        }
        let next = self.0.remove(key);
        if next.is_empty() {
            Self::empty()
        } else {
            Self(Arc::new(next))
        }
    }

    pub fn iter(&self) -> impl Iterator<Item = (&Arc<str>, &Value)> {
        self.0.iter()
    }

    pub fn keys(&self) -> impl Iterator<Item = &Arc<str>> {
        self.0.keys()
    }

    pub fn sorted_entries(&self) -> Vec<(&Arc<str>, &Value)> {
        let mut entries: Vec<(&Arc<str>, &Value)> = self.0.iter().collect();
        entries.sort_unstable_by(|(a, _), (b, _)| a.as_ref().cmp(b.as_ref()));
        entries
    }

    pub fn is_frac_object(&self) -> bool {
        self.len() == 1 && matches!(self.get(FRAC_TAG), Some(Value::Str(_)))
    }

    /// Create a transient builder sharing unchanged trie nodes with `self`.
    pub fn mutate(&self) -> PersistentMapMutation {
        PersistentMapMutation {
            base: self.clone(),
            mut_trie: None,
        }
    }

    /// Python-semantic equality (`1 == 1.0 == Fraction(1, 1) == True`, `NaN != NaN`).
    pub fn py_eq(&self, other: &Self) -> bool {
        if self.ptr_eq(other) {
            return true;
        }
        if self.len() != other.len() {
            return false;
        }
        self.iter()
            .all(|(k, v)| other.get(k.as_ref()).is_some_and(|ov| v.py_eq(ov)))
    }
}

/// Transient mutation builder for `PersistentMap`.
///
/// Unmodified builders return the exact `base` `Arc` on `finish()`.
#[derive(Clone, Debug)]
pub struct PersistentMapMutation {
    base: PersistentMap,
    mut_trie: Option<HashTrieMapSync<Arc<str>, Value>>,
}

impl PersistentMapMutation {
    pub fn len(&self) -> usize {
        match &self.mut_trie {
            Some(m) => m.size(),
            None => self.base.len(),
        }
    }

    pub fn is_empty(&self) -> bool {
        match &self.mut_trie {
            Some(m) => m.is_empty(),
            None => self.base.is_empty(),
        }
    }

    pub fn contains_key(&self, key: &str) -> bool {
        match &self.mut_trie {
            Some(m) => m.contains_key(key),
            None => self.base.contains_key(key),
        }
    }

    pub fn get(&self, key: &str) -> Option<&Value> {
        match &self.mut_trie {
            Some(m) => m.get(key),
            None => self.base.get(key),
        }
    }

    pub fn set(&mut self, key: impl Into<Arc<str>>, value: Value) {
        let m = self
            .mut_trie
            .get_or_insert_with(|| self.base.as_trie().clone());
        m.insert_mut(key.into(), value);
    }

    pub fn remove(&mut self, key: &str) -> Option<Value> {
        if !self.contains_key(key) {
            return None;
        }
        let m = self
            .mut_trie
            .get_or_insert_with(|| self.base.as_trie().clone());
        let old = m.get(key).cloned();
        m.remove_mut(key);
        old
    }

    pub fn finish(self) -> PersistentMap {
        match self.mut_trie {
            None => self.base,
            Some(m) => PersistentMap::from_trie(m),
        }
    }
}

impl Default for PersistentMap {
    fn default() -> Self {
        Self::empty()
    }
}

impl PartialEq for PersistentMap {
    fn eq(&self, other: &Self) -> bool {
        if self.ptr_eq(other) {
            return true;
        }
        if self.len() != other.len() {
            return false;
        }
        self.iter()
            .all(|(k, v)| other.get(k.as_ref()).is_some_and(|ov| ov == v))
    }
}

/// Immutable, structurally-shared persistent value tree.
#[derive(Clone, Debug)]
pub enum Value {
    Null,
    Bool(bool),
    Int(IntVal),
    Float(f64),
    Rational(Rational),
    Str(Arc<str>),
    Seq(Arc<[Value]>),
    Map(PersistentMap),
}

impl PartialEq for Value {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Null, Self::Null) => true,
            (Self::Bool(a), Self::Bool(b)) => a == b,
            (Self::Int(a), Self::Int(b)) => a == b,
            (Self::Float(a), Self::Float(b)) => a == b,
            (Self::Rational(a), Self::Rational(b)) => a == b,
            (Self::Str(a), Self::Str(b)) => a == b,
            (Self::Seq(a), Self::Seq(b)) => Arc::ptr_eq(a, b) || a.as_ref() == b.as_ref(),
            (Self::Map(a), Self::Map(b)) => a == b,
            _ => false,
        }
    }
}

/// Decompose a finite non-zero `f64` into exact `(-1)^neg * odd_mantissa * 2^shift`.
fn decompose_finite_nonzero_f64(f: f64) -> (bool, u64, i32) {
    let bits = f.to_bits();
    let neg = (bits >> 63) != 0;
    let exp_bits = ((bits >> 52) & 0x7ff) as i32;
    let frac_bits = bits & 0x000f_ffff_ffff_ffff;
    let (mantissa, exp) = if exp_bits == 0 {
        (frac_bits, -1074)
    } else {
        ((1u64 << 52) | frac_bits, exp_bits - 1075)
    };
    let tz = mantissa.trailing_zeros() as i32;
    (neg, mantissa >> tz, exp + tz)
}

fn float_eq_int(f: f64, i: &IntVal) -> bool {
    if !f.is_finite() {
        return false;
    }
    if f == 0.0 {
        return matches!(i, IntVal::Small(0));
    }
    let (neg, odd, shift) = decompose_finite_nonzero_f64(f);
    if shift < 0 {
        return false;
    }
    if shift < 64 {
        let shifted = (odd as u128) << (shift as u32);
        let signed = if neg {
            -(shifted as i128)
        } else {
            shifted as i128
        };
        if let Ok(small) = i64::try_from(signed) {
            return matches!(i, IntVal::Small(n) if *n == small);
        }
        return matches!(i, IntVal::Big(b) if *b == BigInt::from(signed));
    }
    let mut mag = BigInt::from(odd) << (shift as usize);
    if neg {
        mag = -mag;
    }
    matches!(i, IntVal::Big(b) if *b == mag)
}

fn rational_eq_int(r: &Rational, i: &IntVal) -> bool {
    match (r, i) {
        (Rational::Small(n, 1), IntVal::Small(iv)) => n == iv,
        (Rational::Big(br), IntVal::Big(ib)) => br.is_integer() && br.numer() == ib,
        _ => false,
    }
}

fn float_eq_rational(f: f64, r: &Rational) -> bool {
    if !f.is_finite() {
        return false;
    }
    if f == 0.0 {
        return r.is_zero();
    }
    let (neg, odd, shift) = decompose_finite_nonzero_f64(f);
    if shift >= 0 {
        if !r.is_integer() {
            return false;
        }
        if shift < 64 {
            let shifted = (odd as u128) << (shift as u32);
            let signed = if neg {
                -(shifted as i128)
            } else {
                shifted as i128
            };
            if let Ok(small) = i64::try_from(signed) {
                return matches!(r, Rational::Small(n, 1) if *n == small);
            }
            return matches!(r, Rational::Big(br) if br.numer() == &BigInt::from(signed));
        }
        let mut mag = BigInt::from(odd) << (shift as usize);
        if neg {
            mag = -mag;
        }
        return matches!(r, Rational::Big(br) if br.numer() == &mag);
    }
    let den_pow = (-shift) as u32;
    let signed_odd = if neg { -(odd as i64) } else { odd as i64 };
    match r {
        Rational::Small(n, d) => den_pow < 63 && *d == (1i64 << den_pow) && *n == signed_odd,
        Rational::Big(br) => {
            if den_pow < 63 {
                return false;
            }
            let expected_den = BigInt::from(1u8) << (den_pow as usize);
            let expected_num = BigInt::from(signed_odd);
            br.denom() == &expected_den && br.numer() == &expected_num
        }
    }
}

impl Value {
    /// Python-semantic equality (`1 == 1.0 == Fraction(1, 1) == True`, `NaN != NaN`, `-0.0 == 0.0`).
    pub fn py_eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Null, Self::Null) => true,
            (Self::Str(a), Self::Str(b)) => a == b,
            (Self::Bool(a), Self::Bool(b)) => a == b,
            (Self::Bool(b), Self::Int(i)) | (Self::Int(i), Self::Bool(b)) => {
                matches!(i, IntVal::Small(n) if *n == i64::from(*b))
            }
            (Self::Bool(b), Self::Float(f)) | (Self::Float(f), Self::Bool(b)) => {
                *f == if *b { 1.0 } else { 0.0 }
            }
            (Self::Bool(b), Self::Rational(r)) | (Self::Rational(r), Self::Bool(b)) => {
                matches!(r, Rational::Small(n, 1) if *n == i64::from(*b))
            }
            (Self::Int(a), Self::Int(b)) => a == b,
            (Self::Int(i), Self::Float(f)) | (Self::Float(f), Self::Int(i)) => float_eq_int(*f, i),
            (Self::Int(i), Self::Rational(r)) | (Self::Rational(r), Self::Int(i)) => {
                rational_eq_int(r, i)
            }
            (Self::Float(a), Self::Float(b)) => a == b,
            (Self::Float(f), Self::Rational(r)) | (Self::Rational(r), Self::Float(f)) => {
                float_eq_rational(*f, r)
            }
            (Self::Rational(a), Self::Rational(b)) => a == b,
            (Self::Seq(a), Self::Seq(b)) => {
                Arc::ptr_eq(a, b)
                    || (a.len() == b.len() && a.iter().zip(b.iter()).all(|(x, y)| x.py_eq(y)))
            }
            (Self::Map(a), Self::Map(b)) => a.py_eq(b),
            _ => false,
        }
    }
}

impl From<bool> for Value {
    fn from(v: bool) -> Self {
        Self::Bool(v)
    }
}

impl From<i64> for Value {
    fn from(v: i64) -> Self {
        Self::Int(IntVal::Small(v))
    }
}

impl From<i32> for Value {
    fn from(v: i32) -> Self {
        Self::Int(IntVal::Small(v as i64))
    }
}

impl From<BigInt> for Value {
    fn from(v: BigInt) -> Self {
        Self::Int(IntVal::from_bigint(v))
    }
}

impl From<f64> for Value {
    fn from(v: f64) -> Self {
        Self::Float(v)
    }
}

impl From<Rational> for Value {
    fn from(v: Rational) -> Self {
        Self::Rational(v)
    }
}

impl From<&str> for Value {
    fn from(v: &str) -> Self {
        Self::Str(Arc::from(v))
    }
}

impl From<String> for Value {
    fn from(v: String) -> Self {
        Self::Str(Arc::from(v))
    }
}

impl From<Arc<str>> for Value {
    fn from(v: Arc<str>) -> Self {
        Self::Str(v)
    }
}

impl From<Vec<Value>> for Value {
    fn from(v: Vec<Value>) -> Self {
        Self::Seq(v.into())
    }
}

impl From<PersistentMap> for Value {
    fn from(v: PersistentMap) -> Self {
        Self::Map(v)
    }
}

fn write_json_value(value: &Value, out: &mut String) -> Result<(), CodecError> {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Int(IntVal::Small(n)) => out.push_str(&n.to_string()),
        Value::Int(IntVal::Big(b)) => out.push_str(&b.to_string()),
        Value::Float(f) => {
            if !f.is_finite() {
                return Err(CodecError::NonFiniteFloat);
            }
            let encoded = serde_json::to_string(f)
                .map_err(|e| CodecError::InvalidJson(e.to_string()))?;
            out.push_str(&encoded);
        }
        Value::Rational(r) => {
            out.push_str("{\"$frac\":");
            let frac_str = serde_json::to_string(&r.to_string())
                .map_err(|e| CodecError::InvalidJson(e.to_string()))?;
            out.push_str(&frac_str);
            out.push('}');
        }
        Value::Str(s) => {
            let encoded = serde_json::to_string(s.as_ref())
                .map_err(|e| CodecError::InvalidJson(e.to_string()))?;
            out.push_str(&encoded);
        }
        Value::Seq(items) => {
            out.push('[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                write_json_value(item, out)?;
            }
            out.push(']');
        }
        Value::Map(map) => {
            if map.is_frac_object() {
                return Err(CodecError::ReservedFracObject);
            }
            out.push('{');
            for (idx, (k, v)) in map.sorted_entries().into_iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                let encoded_key = serde_json::to_string(k.as_ref())
                    .map_err(|e| CodecError::InvalidJson(e.to_string()))?;
                out.push_str(&encoded_key);
                out.push(':');
                write_json_value(v, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

/// Canonical strict-RFC-8259 JSON + `$frac` encoder (finite floats only; rejects `NaN`/`Infinity`).
pub fn encode_json(value: &Value) -> Result<String, CodecError> {
    let mut out = String::new();
    write_json_value(value, &mut out)?;
    Ok(out)
}

fn convert_serde_json(raw: serde_json::Value, tagged: bool) -> Result<Value, CodecError> {
    match raw {
        serde_json::Value::Null => Ok(Value::Null),
        serde_json::Value::Bool(b) => Ok(Value::Bool(b)),
        serde_json::Value::Number(num) => {
            let token = num.as_str();
            if token.contains('.') || token.contains('e') || token.contains('E') {
                let f = token
                    .parse::<f64>()
                    .map_err(|e| CodecError::InvalidJson(e.to_string()))?;
                if !f.is_finite() {
                    return Err(CodecError::NonFiniteFloat);
                }
                Ok(Value::Float(f))
            } else if let Ok(i) = token.parse::<i64>() {
                Ok(Value::Int(IntVal::Small(i)))
            } else {
                let big = BigInt::from_str(token)
                    .map_err(|e| CodecError::InvalidJson(e.to_string()))?;
                Ok(Value::Int(IntVal::from_bigint(big)))
            }
        }
        serde_json::Value::String(s) => Ok(Value::Str(Arc::from(s))),
        serde_json::Value::Array(items) => {
            let mut vec = Vec::with_capacity(items.len());
            for item in items {
                vec.push(convert_serde_json(item, tagged)?);
            }
            Ok(Value::Seq(vec.into()))
        }
        serde_json::Value::Object(obj) => {
            if tagged && obj.len() == 1 {
                if let Some(serde_json::Value::String(raw_frac)) = obj.get(FRAC_TAG) {
                    let r = Rational::from_str(raw_frac).map_err(CodecError::InvalidRational)?;
                    return Ok(Value::Rational(r));
                }
            }
            if obj.is_empty() {
                return Ok(Value::Map(PersistentMap::empty()));
            }
            let mut entries = Vec::with_capacity(obj.len());
            for (k, v) in obj {
                entries.push((Arc::<str>::from(k), convert_serde_json(v, tagged)?));
            }
            Ok(Value::Map(PersistentMap::from_entries(entries)))
        }
    }
}

/// Canonical JSON + `$frac` decoder matching `Script/Modules/save_load/kernel_values.py`.
pub fn decode_json(raw: &str, tagged: bool) -> Result<Value, CodecError> {
    let parsed: serde_json::Value =
        serde_json::from_str(raw).map_err(|e| CodecError::InvalidJson(e.to_string()))?;
    convert_serde_json(parsed, tagged)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_map_shares_singleton_identity() {
        let a = PersistentMap::empty();
        let b = PersistentMap::default();
        let c = PersistentMap::from_entries(Vec::<(&str, Value)>::new());
        assert!(a.ptr_eq(&b));
        assert!(a.ptr_eq(&c));
        assert_eq!(a.identity_id(), b.identity_id());
        assert_eq!(a.identity_id(), c.identity_id());

        let m = a.insert("x", Value::from(1i64));
        assert!(!a.ptr_eq(&m));
        let back = m.remove("x");
        assert!(back.ptr_eq(&a));
        assert_eq!(back.identity_id(), a.identity_id());
    }

    #[test]
    fn persistent_map_structural_sharing_and_immutability() {
        let nested = PersistentMap::empty().insert("inner", Value::from(42i64));
        let base = PersistentMap::empty()
            .insert("nested", Value::Map(nested.clone()))
            .insert("counter", Value::from(1i64));
        let updated = base.insert("counter", Value::from(2i64));

        assert!(!base.ptr_eq(&updated));
        assert_eq!(base.get("counter"), Some(&Value::from(1i64)));
        assert_eq!(updated.get("counter"), Some(&Value::from(2i64)));

        // Unchanged nested PersistentMap preserves exact Arc identity across updates.
        let (Some(Value::Map(n1)), Some(Value::Map(n2))) =
            (base.get("nested"), updated.get("nested"))
        else {
            panic!("nested map missing");
        };
        assert!(n1.ptr_eq(n2));
        assert!(n1.ptr_eq(&nested));

        // Removing a missing key preserves exact root identity.
        let same = updated.remove("does_not_exist");
        assert!(same.ptr_eq(&updated));
    }

    #[test]
    fn frac_json_codec_round_trip_and_rejection() {
        let huge_int = BigInt::from_str("999999999999999999999999999999999999").unwrap();
        let big_frac: Rational = "1000000000000000000000001/7".parse().unwrap();
        let root = PersistentMap::empty()
            .insert("null", Value::Null)
            .insert("bool", Value::Bool(true))
            .insert("int", Value::from(1i64))
            .insert("bigint", Value::from(huge_int.clone()))
            .insert("float", Value::Float(1.0))
            .insert("frac_small", Value::Rational(Rational::new(-3, 4).unwrap()))
            .insert("frac_int", Value::Rational(Rational::new(5, 1).unwrap()))
            .insert("frac_big", Value::Rational(big_frac.clone()))
            .insert("empty_map", Value::Map(PersistentMap::empty()))
            .insert(
                "seq",
                Value::from(vec![
                    Value::from("hello"),
                    Value::Rational(Rational::new(1, 3).unwrap()),
                ]),
            );

        let encoded = encode_json(&Value::Map(root.clone())).unwrap();
        assert!(encoded.contains("\"$frac\":\"-3/4\""));
        assert!(encoded.contains("\"$frac\":\"5\""));
        assert!(encoded.contains("\"$frac\":\"1000000000000000000000001/7\""));

        let decoded = decode_json(&encoded, true).unwrap();
        assert_eq!(decoded, Value::Map(root));

        // Empty map decoded from JSON shares the empty singleton identity.
        if let Value::Map(ref dm) = decoded {
            if let Some(Value::Map(em)) = dm.get("empty_map") {
                assert!(em.ptr_eq(&PersistentMap::empty()));
            } else {
                panic!("empty_map missing");
            }
        }

        // Single-key {"$frac": "<str>"} map must be rejected on encode.
        let bad = PersistentMap::empty().insert("$frac", Value::from("1/2"));
        assert_eq!(encode_json(&Value::Map(bad.clone())), Err(CodecError::ReservedFracObject));

        // Multi-key map containing "$frac" is NOT a frac tag and encodes fine.
        let multi = bad.insert("extra", Value::from(1i64));
        let multi_json = encode_json(&Value::Map(multi.clone())).unwrap();
        assert_eq!(decode_json(&multi_json, true).unwrap(), Value::Map(multi));

        // tagged == false keeps {"$frac": "1/2"} as a plain PersistentMap.
        let raw_frac_obj = decode_json("{\"$frac\":\"1/2\"}", false).unwrap();
        assert_eq!(
            raw_frac_obj,
            Value::Map(PersistentMap::empty().insert("$frac", Value::from("1/2")))
        );

        // Non-finite floats are rejected.
        assert_eq!(encode_json(&Value::Float(f64::NAN)), Err(CodecError::NonFiniteFloat));
        assert_eq!(encode_json(&Value::Float(f64::INFINITY)), Err(CodecError::NonFiniteFloat));
    }

    #[test]
    fn exact_value_type_distinction() {
        assert_ne!(Value::Bool(true), Value::from(1i64));
        assert_ne!(Value::from(1i64), Value::Float(1.0));
        assert_ne!(Value::from(1i64), Value::Rational(Rational::one()));
        assert_ne!(Value::Float(1.0), Value::Rational(Rational::one()));
    }

    #[test]
    fn py_eq_matches_python_semantics() {
        let v_true = Value::Bool(true);
        let v_false = Value::Bool(false);
        let v_one = Value::from(1i64);
        let v_zero = Value::from(0i64);
        let v_f1 = Value::Float(1.0);
        let v_f0 = Value::Float(0.0);
        let v_neg0 = Value::Float(-0.0);
        let v_r1 = Value::Rational(Rational::one());
        let v_r0 = Value::Rational(Rational::zero());

        assert!(v_true.py_eq(&v_one));
        assert!(v_one.py_eq(&v_f1));
        assert!(v_f1.py_eq(&v_r1));
        assert!(v_true.py_eq(&v_r1));
        assert!(v_true.py_eq(&v_f1));
        assert!(v_false.py_eq(&v_zero));
        assert!(v_zero.py_eq(&v_neg0));
        assert!(v_f0.py_eq(&v_neg0));
        assert!(v_neg0.py_eq(&v_r0));
        assert!(v_false.py_eq(&v_r0));

        assert!(!Value::Float(f64::NAN).py_eq(&Value::Float(f64::NAN)));
        assert!(Value::Float(f64::INFINITY).py_eq(&Value::Float(f64::INFINITY)));
        assert!(!Value::Float(f64::INFINITY).py_eq(&Value::from(1i64)));
        assert!(!Value::Float(f64::INFINITY).py_eq(&Value::Rational(Rational::one())));

        assert!(Value::Float(0.5).py_eq(&Value::Rational(Rational::new(1, 2).unwrap())));
        assert!(Value::Float(-0.75).py_eq(&Value::Rational(Rational::new(-3, 4).unwrap())));
        assert!(!Value::Float(1.0 / 3.0).py_eq(&Value::Rational(Rational::new(1, 3).unwrap())));

        // Precision boundaries around 2^53 and i64::MAX / i64::MIN.
        let pow53 = 1i64 << 53;
        assert!(Value::from(pow53).py_eq(&Value::Float(pow53 as f64)));
        assert!(!Value::from(pow53 + 1).py_eq(&Value::Float(pow53 as f64)));
        assert!(Value::from(i64::MIN).py_eq(&Value::Float(i64::MIN as f64)));
        assert!(!Value::from(i64::MAX).py_eq(&Value::Float(i64::MAX as f64)));
        assert!(Value::from(BigInt::from(1u8) << 63).py_eq(&Value::Float(i64::MAX as f64)));
        assert!(Value::from(BigInt::from(1u8) << 100).py_eq(&Value::Float(2.0f64.powi(100))));
        assert!(
            Value::Rational(Rational::from_bigint(BigInt::from(1u8) << 100))
                .py_eq(&Value::Float(2.0f64.powi(100)))
        );

        // Subnormal f64 exact rational equality: 2^-1074.
        let min_sub = f64::from_bits(1);
        let sub_rat = Rational::from_big_parts(BigInt::from(1u8), BigInt::from(1u8) << 1074).unwrap();
        assert!(Value::Float(min_sub).py_eq(&Value::Rational(sub_rat)));

        // Recursive containers.
        let m1 = PersistentMap::empty()
            .insert("a", Value::from(1i64))
            .insert("b", Value::from(vec![Value::Rational(Rational::new(1, 2).unwrap())]));
        let m2 = PersistentMap::empty()
            .insert("a", Value::Float(1.0))
            .insert("b", Value::from(vec![Value::Float(0.5)]));
        assert!(m1.py_eq(&m2));
        assert_ne!(m1, m2);
    }
}
