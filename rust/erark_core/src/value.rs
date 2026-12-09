use std::cmp::Ordering;
use std::fmt;
use std::hash::{BuildHasher, Hash, Hasher};
use std::str::FromStr;
use std::sync::{Arc, OnceLock};

use num_bigint::BigInt;
use num_traits::ToPrimitive;
use rpds::HashTrieMapSync;

use crate::rational::{Rational, RationalError};

/// Fast deterministic FxHash hasher for internal string-keyed persistent maps.
#[derive(Clone, Default)]
pub struct FxHasher {
    hash: u64,
}

const FX_K: u64 = 0x517cc1b727220a95;

#[inline]
pub(crate) fn fx_hash_str(s: &str) -> u64 {
    let bytes = s.as_bytes();
    let mut hash: u64 = 0;
    let mut i = 0;
    while i + 8 <= bytes.len() {
        let word = u64::from_ne_bytes([
            bytes[i],
            bytes[i + 1],
            bytes[i + 2],
            bytes[i + 3],
            bytes[i + 4],
            bytes[i + 5],
            bytes[i + 6],
            bytes[i + 7],
        ]);
        hash = (hash.rotate_left(5) ^ word).wrapping_mul(FX_K);
        i += 8;
    }
    while i < bytes.len() {
        hash = (hash.rotate_left(5) ^ (bytes[i] as u64)).wrapping_mul(FX_K);
        i += 1;
    }
    hash
}

impl Hasher for FxHasher {
    #[inline]
    fn finish(&self) -> u64 {
        self.hash
    }

    #[inline]
    fn write(&mut self, bytes: &[u8]) {
        let mut h = self.hash;
        let mut i = 0;
        while i + 8 <= bytes.len() {
            let word = u64::from_ne_bytes([
                bytes[i],
                bytes[i + 1],
                bytes[i + 2],
                bytes[i + 3],
                bytes[i + 4],
                bytes[i + 5],
                bytes[i + 6],
                bytes[i + 7],
            ]);
            h = (h.rotate_left(5) ^ word).wrapping_mul(FX_K);
            i += 8;
        }
        while i < bytes.len() {
            h = (h.rotate_left(5) ^ (bytes[i] as u64)).wrapping_mul(FX_K);
            i += 1;
        }
        self.hash = h;
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub struct FxBuildHasher;

impl BuildHasher for FxBuildHasher {
    type Hasher = FxHasher;

    #[inline]
    fn build_hasher(&self) -> FxHasher {
        FxHasher { hash: 0 }
    }
}

pub(crate) enum EitherIter<A, B> {
    Left(A),
    Right(B),
}

impl<A, B, T> Iterator for EitherIter<A, B>
where
    A: Iterator<Item = T>,
    B: Iterator<Item = T>,
{
    type Item = T;

    #[inline]
    fn next(&mut self) -> Option<T> {
        match self {
            Self::Left(a) => a.next(),
            Self::Right(b) => b.next(),
        }
    }

    #[inline]
    fn size_hint(&self) -> (usize, Option<usize>) {
        match self {
            Self::Left(a) => a.size_hint(),
            Self::Right(b) => b.size_hint(),
        }
    }
}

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

const SMALL_MAP_MAX: usize = 24;

#[derive(Clone, Debug)]
enum PersistentMapRepr {
    Small(Arc<[(Arc<str>, Value)]>),
    Large(Arc<HashTrieMapSync<Arc<str>, Value, FxBuildHasher>>),
}

/// Structurally-shared immutable string-keyed persistent map.
///
/// Small maps (`len <= 24`, covering character/global/index/action payloads) use a single
/// contiguous sorted `Arc<[(Arc<str>, Value)]>` in L1 cache; larger maps seamlessly promote
/// to a structurally-shared `HashTrieMapSync` with `FxBuildHasher`.
/// Cloning is O(1) via `Arc`, and all empty maps share a single global identity pointer.
#[derive(Clone, Debug)]
pub struct PersistentMap(PersistentMapRepr);

static EMPTY_MAP: OnceLock<PersistentMap> = OnceLock::new();

#[inline]
fn small_find_index(slice: &[(Arc<str>, Value)], key: &str) -> Result<usize, usize> {
    slice.binary_search_by(|(k, _)| k.as_ref().cmp(key))
}

fn small_to_large(entries: &[(Arc<str>, Value)]) -> HashTrieMapSync<Arc<str>, Value, FxBuildHasher> {
    let mut trie = HashTrieMapSync::new_with_hasher_and_ptr_kind(FxBuildHasher);
    for (k, v) in entries {
        trie.insert_mut(k.clone(), v.clone());
    }
    trie
}

#[inline]
fn fast_same_value(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Null, Value::Null) => true,
        (Value::Bool(x), Value::Bool(y)) => x == y,
        (Value::Int(IntVal::Small(x)), Value::Int(IntVal::Small(y))) => x == y,
        (Value::Str(x), Value::Str(y)) => Arc::ptr_eq(x, y) || x == y,
        (Value::Map(x), Value::Map(y)) => x.ptr_eq(y),
        (Value::Seq(x), Value::Seq(y)) => Arc::ptr_eq(x, y),
        _ => false,
    }
}

impl PersistentMap {
    #[inline]
    pub fn empty() -> Self {
        EMPTY_MAP
            .get_or_init(|| Self(PersistentMapRepr::Small(Arc::from([]))))
            .clone()
    }

    pub fn from_entries<K, I>(entries: I) -> Self
    where
        K: Into<Arc<str>>,
        I: IntoIterator<Item = (K, Value)>,
    {
        let mut iter = entries.into_iter();
        let (low, _) = iter.size_hint();
        if low > SMALL_MAP_MAX {
            let mut trie = HashTrieMapSync::new_with_hasher_and_ptr_kind(FxBuildHasher);
            let mut count = 0usize;
            for (k, v) in iter {
                trie.insert_mut(k.into(), v);
                count += 1;
            }
            if count == 0 {
                return Self::empty();
            }
            return Self(PersistentMapRepr::Large(Arc::new(trie)));
        }
        let mut vec: Vec<(Arc<str>, Value)> = Vec::with_capacity(low.min(SMALL_MAP_MAX));
        for (k, v) in &mut iter {
            let key: Arc<str> = k.into();
            match small_find_index(&vec, key.as_ref()) {
                Ok(idx) => vec[idx].1 = v,
                Err(pos) => {
                    if vec.len() == SMALL_MAP_MAX {
                        let mut trie = small_to_large(&vec);
                        trie.insert_mut(key, v);
                        for (rk, rv) in iter {
                            trie.insert_mut(rk.into(), rv);
                        }
                        return Self(PersistentMapRepr::Large(Arc::new(trie)));
                    }
                    vec.insert(pos, (key, v));
                }
            }
        }
        if vec.is_empty() {
            Self::empty()
        } else {
            Self(PersistentMapRepr::Small(Arc::from(vec)))
        }
    }

    #[inline]
    pub fn identity_id(&self) -> usize {
        match &self.0 {
            PersistentMapRepr::Small(a) => Arc::as_ptr(a) as *const () as usize,
            PersistentMapRepr::Large(a) => Arc::as_ptr(a) as usize,
        }
    }

    #[inline]
    pub fn ptr_eq(&self, other: &Self) -> bool {
        match (&self.0, &other.0) {
            (PersistentMapRepr::Small(a), PersistentMapRepr::Small(b)) => Arc::ptr_eq(a, b),
            (PersistentMapRepr::Large(a), PersistentMapRepr::Large(b)) => Arc::ptr_eq(a, b),
            _ => false,
        }
    }

    #[inline]
    pub fn len(&self) -> usize {
        match &self.0 {
            PersistentMapRepr::Small(a) => a.len(),
            PersistentMapRepr::Large(a) => a.size(),
        }
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        match &self.0 {
            PersistentMapRepr::Small(a) => a.is_empty(),
            PersistentMapRepr::Large(a) => a.is_empty(),
        }
    }

    #[inline]
    pub fn contains_key(&self, key: &str) -> bool {
        match &self.0 {
            PersistentMapRepr::Small(a) => small_find_index(a, key).is_ok(),
            PersistentMapRepr::Large(a) => a.contains_key(key),
        }
    }

    #[inline]
    pub fn get(&self, key: &str) -> Option<&Value> {
        match &self.0 {
            PersistentMapRepr::Small(a) => match small_find_index(a, key) {
                Ok(idx) => Some(&a[idx].1),
                Err(_) => None,
            },
            PersistentMapRepr::Large(a) => a.get(key),
        }
    }

    pub fn insert(&self, key: impl Into<Arc<str>>, value: Value) -> Self {
        let key: Arc<str> = key.into();
        match &self.0 {
            PersistentMapRepr::Small(a) => match small_find_index(a, key.as_ref()) {
                Ok(idx) => {
                    if fast_same_value(&a[idx].1, &value) {
                        return self.clone();
                    }
                    let mut vec = a.to_vec();
                    vec[idx].1 = value;
                    Self(PersistentMapRepr::Small(Arc::from(vec)))
                }
                Err(pos) => {
                    if a.len() < SMALL_MAP_MAX {
                        let mut vec = Vec::with_capacity(a.len() + 1);
                        vec.extend_from_slice(&a[..pos]);
                        vec.push((key, value));
                        vec.extend_from_slice(&a[pos..]);
                        Self(PersistentMapRepr::Small(Arc::from(vec)))
                    } else {
                        let mut trie = small_to_large(a);
                        trie.insert_mut(key, value);
                        Self(PersistentMapRepr::Large(Arc::new(trie)))
                    }
                }
            },
            PersistentMapRepr::Large(a) => {
                if a.get(key.as_ref())
                    .is_some_and(|existing| fast_same_value(existing, &value))
                {
                    return self.clone();
                }
                Self(PersistentMapRepr::Large(Arc::new(a.insert(key, value))))
            }
        }
    }

    pub fn remove(&self, key: &str) -> Self {
        match &self.0 {
            PersistentMapRepr::Small(a) => match small_find_index(a, key) {
                Err(_) => self.clone(),
                Ok(idx) => {
                    if a.len() == 1 {
                        return Self::empty();
                    }
                    let mut vec = Vec::with_capacity(a.len() - 1);
                    vec.extend_from_slice(&a[..idx]);
                    vec.extend_from_slice(&a[idx + 1..]);
                    Self(PersistentMapRepr::Small(Arc::from(vec)))
                }
            },
            PersistentMapRepr::Large(a) => {
                if !a.contains_key(key) {
                    return self.clone();
                }
                let next = a.remove(key);
                if next.is_empty() {
                    Self::empty()
                } else {
                    Self(PersistentMapRepr::Large(Arc::new(next)))
                }
            }
        }
    }

    pub fn iter(&self) -> impl Iterator<Item = (&Arc<str>, &Value)> {
        match &self.0 {
            PersistentMapRepr::Small(a) => EitherIter::Left(a.iter().map(|(k, v)| (k, v))),
            PersistentMapRepr::Large(a) => EitherIter::Right(a.iter()),
        }
    }

    pub fn keys(&self) -> impl Iterator<Item = &Arc<str>> {
        match &self.0 {
            PersistentMapRepr::Small(a) => EitherIter::Left(a.iter().map(|(k, _)| k)),
            PersistentMapRepr::Large(a) => EitherIter::Right(a.keys()),
        }
    }

    pub fn sorted_entries(&self) -> Vec<(&Arc<str>, &Value)> {
        match &self.0 {
            PersistentMapRepr::Small(a) => a.iter().map(|(k, v)| (k, v)).collect(),
            PersistentMapRepr::Large(a) => {
                let mut entries: Vec<(&Arc<str>, &Value)> = a.iter().collect();
                entries.sort_unstable_by(|(a, _), (b, _)| a.as_ref().cmp(b.as_ref()));
                entries
            }
        }
    }

    pub fn is_frac_object(&self) -> bool {
        self.len() == 1 && matches!(self.get(FRAC_TAG), Some(Value::Str(_)))
    }

    /// Create a transient builder sharing unchanged state with `self`.
    #[inline]
    pub fn mutate(&self) -> PersistentMapMutation {
        PersistentMapMutation {
            base: self.clone(),
            mut_state: PersistentMapMutState::Unmodified,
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
        if let (PersistentMapRepr::Small(a), PersistentMapRepr::Small(b)) = (&self.0, &other.0) {
            return a
                .iter()
                .zip(b.iter())
                .all(|((ka, va), (kb, vb))| ka.as_ref() == kb.as_ref() && va.py_eq(vb));
        }
        self.iter()
            .all(|(k, v)| other.get(k.as_ref()).is_some_and(|ov| v.py_eq(ov)))
    }
}

#[derive(Clone, Debug)]
enum PersistentMapMutState {
    Unmodified,
    Small(Vec<(Arc<str>, Value)>),
    Large(HashTrieMapSync<Arc<str>, Value, FxBuildHasher>),
}

/// Transient mutation builder for `PersistentMap`.
///
/// Unmodified builders return the exact `base` `Arc` on `finish()`.
#[derive(Clone, Debug)]
pub struct PersistentMapMutation {
    base: PersistentMap,
    mut_state: PersistentMapMutState,
}

impl PersistentMapMutation {
    #[inline]
    pub fn len(&self) -> usize {
        match &self.mut_state {
            PersistentMapMutState::Unmodified => self.base.len(),
            PersistentMapMutState::Small(v) => v.len(),
            PersistentMapMutState::Large(m) => m.size(),
        }
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        match &self.mut_state {
            PersistentMapMutState::Unmodified => self.base.is_empty(),
            PersistentMapMutState::Small(v) => v.is_empty(),
            PersistentMapMutState::Large(m) => m.is_empty(),
        }
    }

    #[inline]
    pub fn contains_key(&self, key: &str) -> bool {
        match &self.mut_state {
            PersistentMapMutState::Unmodified => self.base.contains_key(key),
            PersistentMapMutState::Small(v) => small_find_index(v, key).is_ok(),
            PersistentMapMutState::Large(m) => m.contains_key(key),
        }
    }

    #[inline]
    pub fn get(&self, key: &str) -> Option<&Value> {
        match &self.mut_state {
            PersistentMapMutState::Unmodified => self.base.get(key),
            PersistentMapMutState::Small(v) => match small_find_index(v, key) {
                Ok(idx) => Some(&v[idx].1),
                Err(_) => None,
            },
            PersistentMapMutState::Large(m) => m.get(key),
        }
    }

    fn ensure_mutable(&mut self) {
        if matches!(self.mut_state, PersistentMapMutState::Unmodified) {
            self.mut_state = match &self.base.0 {
                PersistentMapRepr::Small(a) => PersistentMapMutState::Small(a.to_vec()),
                PersistentMapRepr::Large(a) => PersistentMapMutState::Large((**a).clone()),
            };
        }
    }

    #[inline]
    pub fn compare_and_set(
        &mut self,
        key: &Arc<str>,
        expected_old: &Value,
        value: Value,
    ) -> bool {
        match &mut self.mut_state {
            PersistentMapMutState::Unmodified => match &self.base.0 {
                PersistentMapRepr::Small(a) => match small_find_index(a, key.as_ref()) {
                    Ok(idx) => {
                        if !a[idx].1.py_eq(expected_old) {
                            return false;
                        }
                        let mut v = a.to_vec();
                        v[idx].1 = value;
                        self.mut_state = PersistentMapMutState::Small(v);
                        true
                    }
                    Err(pos) => {
                        if !matches!(expected_old, Value::Null) {
                            return false;
                        }
                        if a.len() < SMALL_MAP_MAX {
                            let mut v = Vec::with_capacity(a.len() + 1);
                            v.extend_from_slice(&a[..pos]);
                            v.push((key.clone(), value));
                            v.extend_from_slice(&a[pos..]);
                            self.mut_state = PersistentMapMutState::Small(v);
                        } else {
                            let mut trie = small_to_large(a);
                            trie.insert_mut(key.clone(), value);
                            self.mut_state = PersistentMapMutState::Large(trie);
                        }
                        true
                    }
                },
                PersistentMapRepr::Large(a) => {
                    let matches = match a.get(key.as_ref()) {
                        Some(cur) => cur.py_eq(expected_old),
                        None => matches!(expected_old, Value::Null),
                    };
                    if !matches {
                        return false;
                    }
                    let mut trie = (**a).clone();
                    trie.insert_mut(key.clone(), value);
                    self.mut_state = PersistentMapMutState::Large(trie);
                    true
                }
            },
            PersistentMapMutState::Small(v) => match small_find_index(v, key.as_ref()) {
                Ok(idx) => {
                    if !v[idx].1.py_eq(expected_old) {
                        return false;
                    }
                    v[idx].1 = value;
                    true
                }
                Err(pos) => {
                    if !matches!(expected_old, Value::Null) {
                        return false;
                    }
                    if v.len() < SMALL_MAP_MAX {
                        v.insert(pos, (key.clone(), value));
                    } else {
                        let mut trie = small_to_large(v);
                        trie.insert_mut(key.clone(), value);
                        self.mut_state = PersistentMapMutState::Large(trie);
                    }
                    true
                }
            },
            PersistentMapMutState::Large(m) => {
                let matches = match m.get(key.as_ref()) {
                    Some(cur) => cur.py_eq(expected_old),
                    None => matches!(expected_old, Value::Null),
                };
                if !matches {
                    return false;
                }
                m.insert_mut(key.clone(), value);
                true
            }
        }
    }

    #[inline]
    pub fn set(&mut self, key: impl Into<Arc<str>>, value: Value) {
        self.ensure_mutable();
        let key: Arc<str> = key.into();
        match &mut self.mut_state {
            PersistentMapMutState::Small(v) => match small_find_index(v, key.as_ref()) {
                Ok(idx) => v[idx].1 = value,
                Err(pos) => {
                    if v.len() < SMALL_MAP_MAX {
                        v.insert(pos, (key, value));
                    } else {
                        let mut trie = small_to_large(v);
                        trie.insert_mut(key, value);
                        self.mut_state = PersistentMapMutState::Large(trie);
                    }
                }
            },
            PersistentMapMutState::Large(m) => {
                m.insert_mut(key, value);
            }
            PersistentMapMutState::Unmodified => unreachable!(),
        }
    }

    pub fn remove(&mut self, key: &str) -> Option<Value> {
        if !self.contains_key(key) {
            return None;
        }
        self.ensure_mutable();
        match &mut self.mut_state {
            PersistentMapMutState::Small(v) => match small_find_index(v, key) {
                Ok(idx) => Some(v.remove(idx).1),
                Err(_) => None,
            },
            PersistentMapMutState::Large(m) => {
                let old = m.get(key).cloned();
                m.remove_mut(key);
                old
            }
            PersistentMapMutState::Unmodified => unreachable!(),
        }
    }

    #[inline]
    pub fn finish(self) -> PersistentMap {
        match self.mut_state {
            PersistentMapMutState::Unmodified => self.base,
            PersistentMapMutState::Small(v) => {
                if v.is_empty() {
                    PersistentMap::empty()
                } else {
                    PersistentMap(PersistentMapRepr::Small(Arc::from(v)))
                }
            }
            PersistentMapMutState::Large(m) => {
                if m.is_empty() {
                    PersistentMap::empty()
                } else {
                    PersistentMap(PersistentMapRepr::Large(Arc::new(m)))
                }
            }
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
        if let (PersistentMapRepr::Small(a), PersistentMapRepr::Small(b)) = (&self.0, &other.0) {
            return a.as_ref() == b.as_ref();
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

    #[test]
    fn hybrid_persistent_map_small_to_large_promotion_and_compare_and_set() {
        let mut m = PersistentMap::empty();
        for i in 0..24i64 {
            let k = format!("k{i:02}");
            m = m.insert(k, Value::from(i));
        }
        assert_eq!(m.len(), 24);
        let same_small = m.insert("k05", Value::from(5i64));
        assert!(same_small.ptr_eq(&m));

        // Promote to Large at 25th entry.
        let large = m.insert("k24", Value::from(24i64));
        assert_eq!(large.len(), 25);
        for i in 0..25i64 {
            let k = format!("k{i:02}");
            assert_eq!(large.get(&k), Some(&Value::from(i)));
        }
        let same_large = large.insert("k10", Value::from(10i64));
        assert!(same_large.ptr_eq(&large));

        // Removing back down preserves exact equality with Small variant built directly.
        let shrunk = large.remove("k24");
        assert_eq!(shrunk.len(), 24);
        assert_eq!(shrunk, m);
        assert!(shrunk.py_eq(&m));

        // Mutation batch: compare_and_set + promotion across threshold.
        let mut mutator = m.mutate();
        assert!(!mutator.compare_and_set(&Arc::from("k00"), &Value::from(99i64), Value::from(100i64)));
        assert!(mutator.compare_and_set(&Arc::from("k00"), &Value::from(0i64), Value::from(100i64)));
        assert!(mutator.compare_and_set(&Arc::from("missing"), &Value::Null, Value::from(25i64)));
        let promoted = mutator.finish();
        assert_eq!(promoted.len(), 25);
        assert_eq!(promoted.get("k00"), Some(&Value::from(100i64)));
        assert_eq!(promoted.get("missing"), Some(&Value::from(25i64)));
    }
}
