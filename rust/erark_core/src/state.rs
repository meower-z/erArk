use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::sync::{Arc, OnceLock};

use rpds::HashTrieMapSync;

use crate::slot::Slot;
use crate::value::{FxBuildHasher, PersistentMap, PersistentMapMutation, Value, fx_hash_str};

/// Errors produced by persistent kernel state and transition operations.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StateError {
    InvalidDuration,
    InvalidActionState(String),
    CharacterNotFound(String),
    CharacterAlreadyExists(String),
    ClockChangedByMaintainer,
    InvalidWatchSpec(String),
    MaintainerError(String),
}

impl fmt::Display for StateError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StateError::InvalidDuration => write!(f, "duration must be non-negative"),
            StateError::InvalidActionState(msg) => write!(f, "{msg}"),
            StateError::CharacterNotFound(who) => write!(f, "{who} is not in the game"),
            StateError::CharacterAlreadyExists(who) => write!(f, "{who} is already in the game"),
            StateError::ClockChangedByMaintainer => write!(f, "on_commit hook changed the clock"),
            StateError::InvalidWatchSpec(msg) => write!(f, "{msg}"),
            StateError::MaintainerError(msg) => write!(f, "{msg}"),
        }
    }
}

impl std::error::Error for StateError {}

/// Action lifecycle status matching `Script/Kernel/state.py::ActionStatus`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ActionStatus {
    InProgress,
    Finished,
    Interrupted,
}

impl ActionStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::InProgress => "in_progress",
            Self::Finished => "finished",
            Self::Interrupted => "interrupted",
        }
    }

    pub fn parse(raw: &str) -> Result<Self, StateError> {
        match raw {
            "in_progress" => Ok(Self::InProgress),
            "finished" => Ok(Self::Finished),
            "interrupted" => Ok(Self::Interrupted),
            other => Err(StateError::InvalidActionState(format!(
                "unknown action status {other:?}"
            ))),
        }
    }
}

/// Immutable character action record with invariant validation.
#[derive(Clone, Debug, PartialEq)]
pub struct Action {
    pub who: Arc<str>,
    pub action_id: Arc<str>,
    pub action_data: Value,
    pub start: i64,
    pub duration: i64,
    pub status: ActionStatus,
    pub interrupted_at: Option<i64>,
    pub end_settled: bool,
}

impl Action {
    pub fn in_progress(
        who: impl Into<Arc<str>>,
        action_id: impl Into<Arc<str>>,
        action_data: Value,
        start: i64,
        duration: i64,
    ) -> Result<Self, StateError> {
        Self {
            who: who.into(),
            action_id: action_id.into(),
            action_data,
            start,
            duration,
            status: ActionStatus::InProgress,
            interrupted_at: None,
            end_settled: false,
        }
        .validated()
    }

    pub fn validated(self) -> Result<Self, StateError> {
        self.validate()?;
        Ok(self)
    }

    /// Validate time, status, interruption, and end-settlement invariants.
    pub fn validate(&self) -> Result<(), StateError> {
        if self.duration < 0 {
            return Err(StateError::InvalidDuration);
        }
        let end = self.start.checked_add(self.duration).ok_or_else(|| {
            StateError::InvalidActionState("start + duration overflows i64".to_string())
        })?;
        match self.status {
            ActionStatus::InProgress => {
                if self.interrupted_at.is_some() || self.end_settled {
                    return Err(StateError::InvalidActionState(
                        "in_progress action cannot have interrupted_at or end_settled".to_string(),
                    ));
                }
            }
            ActionStatus::Finished => {
                if self.interrupted_at.is_some() {
                    return Err(StateError::InvalidActionState(
                        "finished action cannot have interrupted_at".to_string(),
                    ));
                }
            }
            ActionStatus::Interrupted => {
                let Some(at) = self.interrupted_at else {
                    return Err(StateError::InvalidActionState(
                        "interrupted action requires int interrupted_at".to_string(),
                    ));
                };
                if at < self.start || at >= end {
                    return Err(StateError::InvalidActionState(
                        "interrupted_at must satisfy start <= interrupted_at < start + duration"
                            .to_string(),
                    ));
                }
            }
        }
        Ok(())
    }

    pub fn end_time(&self) -> i64 {
        if self.status == ActionStatus::Interrupted {
            if let Some(at) = self.interrupted_at {
                return at;
            }
        }
        self.start
            .checked_add(self.duration)
            .expect("validated action start + duration fits in i64")
    }

    pub fn elapsed(&self) -> i64 {
        self.end_time()
            .checked_sub(self.start)
            .expect("validated action elapsed fits in i64")
    }

    pub fn py_eq(&self, other: &Self) -> bool {
        self.who == other.who
            && self.action_id == other.action_id
            && self.start == other.start
            && self.duration == other.duration
            && self.status == other.status
            && self.interrupted_at == other.interrupted_at
            && self.end_settled == other.end_settled
            && self.action_data.py_eq(&other.action_data)
    }
}

/// Immutable character snapshot pairing current `Action` with persistent `data`.
#[derive(Clone, Debug, PartialEq)]
pub struct Character {
    pub action: Action,
    pub data: PersistentMap,
}

impl Character {
    pub fn new(action: Action, data: PersistentMap) -> Self {
        Self { action, data }
    }

    pub fn py_eq(&self, other: &Self) -> bool {
        self.action.py_eq(&other.action) && self.data.py_eq(&other.data)
    }
}

const SMALL_CHARS_MAX: usize = 16;
const BUCKETED_CHARS_BUCKETS: usize = 16;
const BUCKETED_CHARS_MAX: usize = 256;

#[derive(Clone, Debug)]
struct BucketedCharacters {
    buckets: [Arc<[(Arc<str>, Arc<Character>)]>; BUCKETED_CHARS_BUCKETS],
    len: usize,
}

#[derive(Clone, Debug)]
enum CharactersRepr {
    Small(Arc<[(Arc<str>, Arc<Character>)]>),
    Bucketed(Arc<BucketedCharacters>),
    Large(Arc<HashTrieMapSync<Arc<str>, Arc<Character>, FxBuildHasher>>),
}

enum TriIter<A, B, C> {
    A(A),
    B(B),
    C(C),
}

impl<A, B, C, T> Iterator for TriIter<A, B, C>
where
    A: Iterator<Item = T>,
    B: Iterator<Item = T>,
    C: Iterator<Item = T>,
{
    type Item = T;

    #[inline]
    fn next(&mut self) -> Option<T> {
        match self {
            Self::A(a) => a.next(),
            Self::B(b) => b.next(),
            Self::C(c) => c.next(),
        }
    }

    #[inline]
    fn size_hint(&self) -> (usize, Option<usize>) {
        match self {
            Self::A(a) => a.size_hint(),
            Self::B(b) => b.size_hint(),
            Self::C(c) => c.size_hint(),
        }
    }
}

#[inline]
fn char_bucket_idx(who: &str) -> usize {
    (fx_hash_str(who) as usize) & (BUCKETED_CHARS_BUCKETS - 1)
}

#[inline]
fn char_slice_find(slice: &[(Arc<str>, Arc<Character>)], who: &str) -> Result<usize, usize> {
    slice.binary_search_by(|(k, _)| k.as_ref().cmp(who))
}

fn empty_char_slice() -> Arc<[(Arc<str>, Arc<Character>)]> {
    static EMPTY_SLICE: OnceLock<Arc<[(Arc<str>, Arc<Character>)]>> = OnceLock::new();
    EMPTY_SLICE.get_or_init(|| Arc::from([])).clone()
}

fn slice_to_bucketed(entries: &[(Arc<str>, Arc<Character>)]) -> BucketedCharacters {
    let mut vecs: [Vec<(Arc<str>, Arc<Character>)>; BUCKETED_CHARS_BUCKETS] =
        std::array::from_fn(|_| Vec::new());
    for (k, v) in entries {
        let bi = char_bucket_idx(k.as_ref());
        let b = &mut vecs[bi];
        match char_slice_find(b, k.as_ref()) {
            Ok(idx) => b[idx].1 = v.clone(),
            Err(pos) => b.insert(pos, (k.clone(), v.clone())),
        }
    }
    let len: usize = vecs.iter().map(Vec::len).sum();
    let empty = empty_char_slice();
    let buckets = std::array::from_fn(|i| {
        if vecs[i].is_empty() {
            empty.clone()
        } else {
            Arc::from(std::mem::take(&mut vecs[i]))
        }
    });
    BucketedCharacters { buckets, len }
}

fn bucketed_to_large(
    b: &BucketedCharacters,
) -> HashTrieMapSync<Arc<str>, Arc<Character>, FxBuildHasher> {
    let mut trie = HashTrieMapSync::new_with_hasher_and_ptr_kind(FxBuildHasher);
    for bucket in &b.buckets {
        for (k, v) in bucket.iter() {
            trie.insert_mut(k.clone(), v.clone());
        }
    }
    trie
}

/// Structurally-shared persistent roster mapping character keys to `Arc<Character>`.
///
/// Uses a sorted flat `Arc` slice for tiny rosters (`<= 16`), a 16-bucket structurally-shared
/// persistent table for typical rosters (`17..=256`, cloning only 1 bucket of ~4 entries per
/// single-character write), and promotes seamlessly to `HashTrieMapSync` with `FxBuildHasher`
/// for larger worlds.
#[derive(Clone, Debug)]
pub struct Characters(CharactersRepr);

static EMPTY_CHARACTERS: OnceLock<Characters> = OnceLock::new();

impl Characters {
    #[inline]
    pub fn empty() -> Self {
        EMPTY_CHARACTERS
            .get_or_init(|| Self(CharactersRepr::Small(empty_char_slice())))
            .clone()
    }

    pub fn from_entries<K, I>(entries: I) -> Self
    where
        K: Into<Arc<str>>,
        I: IntoIterator<Item = (K, Arc<Character>)>,
    {
        let iter = entries.into_iter();
        let (low, _) = iter.size_hint();
        if low > BUCKETED_CHARS_MAX {
            let mut trie = HashTrieMapSync::new_with_hasher_and_ptr_kind(FxBuildHasher);
            let mut count = 0usize;
            for (k, v) in iter {
                trie.insert_mut(k.into(), v);
                count += 1;
            }
            return if count == 0 {
                Self::empty()
            } else {
                Self(CharactersRepr::Large(Arc::new(trie)))
            };
        }
        let mut collected: Vec<(Arc<str>, Arc<Character>)> = Vec::with_capacity(low);
        for (k, v) in iter {
            collected.push((k.into(), v));
        }
        if collected.is_empty() {
            return Self::empty();
        }
        if collected.len() <= SMALL_CHARS_MAX {
            let mut vec: Vec<(Arc<str>, Arc<Character>)> = Vec::with_capacity(collected.len());
            for (k, v) in collected {
                match char_slice_find(&vec, k.as_ref()) {
                    Ok(idx) => vec[idx].1 = v,
                    Err(pos) => vec.insert(pos, (k, v)),
                }
            }
            return Self(CharactersRepr::Small(Arc::from(vec)));
        }
        if collected.len() <= BUCKETED_CHARS_MAX {
            let mut vecs: [Vec<(Arc<str>, Arc<Character>)>; BUCKETED_CHARS_BUCKETS] =
                std::array::from_fn(|_| Vec::new());
            for (k, v) in collected {
                let bi = char_bucket_idx(k.as_ref());
                let b = &mut vecs[bi];
                match char_slice_find(b, k.as_ref()) {
                    Ok(idx) => b[idx].1 = v,
                    Err(pos) => b.insert(pos, (k, v)),
                }
            }
            let len: usize = vecs.iter().map(Vec::len).sum();
            let empty = empty_char_slice();
            let buckets = std::array::from_fn(|i| {
                if vecs[i].is_empty() {
                    empty.clone()
                } else {
                    Arc::from(std::mem::take(&mut vecs[i]))
                }
            });
            return Self(CharactersRepr::Bucketed(Arc::new(BucketedCharacters {
                buckets,
                len,
            })));
        }
        let mut trie = HashTrieMapSync::new_with_hasher_and_ptr_kind(FxBuildHasher);
        for (k, v) in collected {
            trie.insert_mut(k, v);
        }
        Self(CharactersRepr::Large(Arc::new(trie)))
    }

    #[inline]
    pub fn identity_id(&self) -> usize {
        match &self.0 {
            CharactersRepr::Small(a) => Arc::as_ptr(a) as *const () as usize,
            CharactersRepr::Bucketed(a) => Arc::as_ptr(a) as usize,
            CharactersRepr::Large(a) => Arc::as_ptr(a) as usize,
        }
    }

    #[inline]
    pub fn ptr_eq(&self, other: &Self) -> bool {
        match (&self.0, &other.0) {
            (CharactersRepr::Small(a), CharactersRepr::Small(b)) => Arc::ptr_eq(a, b),
            (CharactersRepr::Bucketed(a), CharactersRepr::Bucketed(b)) => Arc::ptr_eq(a, b),
            (CharactersRepr::Large(a), CharactersRepr::Large(b)) => Arc::ptr_eq(a, b),
            _ => false,
        }
    }

    #[inline]
    pub fn get(&self, who: &str) -> Option<&Arc<Character>> {
        match &self.0 {
            CharactersRepr::Small(a) => match char_slice_find(a, who) {
                Ok(idx) => Some(&a[idx].1),
                Err(_) => None,
            },
            CharactersRepr::Bucketed(b) => {
                let bucket = &b.buckets[char_bucket_idx(who)];
                for (k, v) in bucket.iter() {
                    if k.as_ref() == who {
                        return Some(v);
                    }
                }
                None
            }
            CharactersRepr::Large(a) => a.get(who),
        }
    }

    pub fn insert(&self, who: impl Into<Arc<str>>, character: Arc<Character>) -> Self {
        let who: Arc<str> = who.into();
        match &self.0 {
            CharactersRepr::Small(a) => match char_slice_find(a, who.as_ref()) {
                Ok(idx) => {
                    if Arc::ptr_eq(&a[idx].1, &character) {
                        return self.clone();
                    }
                    let mut vec = a.to_vec();
                    vec[idx].1 = character;
                    Self(CharactersRepr::Small(Arc::from(vec)))
                }
                Err(pos) => {
                    if a.len() < SMALL_CHARS_MAX {
                        let mut vec = Vec::with_capacity(a.len() + 1);
                        vec.extend_from_slice(&a[..pos]);
                        vec.push((who, character));
                        vec.extend_from_slice(&a[pos..]);
                        Self(CharactersRepr::Small(Arc::from(vec)))
                    } else {
                        let mut b = slice_to_bucketed(a);
                        let bi = char_bucket_idx(who.as_ref());
                        let mut bv = b.buckets[bi].to_vec();
                        match char_slice_find(&bv, who.as_ref()) {
                            Ok(idx) => bv[idx].1 = character,
                            Err(p) => {
                                bv.insert(p, (who, character));
                                b.len += 1;
                            }
                        }
                        b.buckets[bi] = Arc::from(bv);
                        Self(CharactersRepr::Bucketed(Arc::new(b)))
                    }
                }
            },
            CharactersRepr::Bucketed(b) => {
                let bi = char_bucket_idx(who.as_ref());
                let old_bucket = &b.buckets[bi];
                match char_slice_find(old_bucket, who.as_ref()) {
                    Ok(idx) => {
                        if Arc::ptr_eq(&old_bucket[idx].1, &character) {
                            return self.clone();
                        }
                        let mut new_b = (**b).clone();
                        let mut bv = old_bucket.to_vec();
                        bv[idx].1 = character;
                        new_b.buckets[bi] = Arc::from(bv);
                        Self(CharactersRepr::Bucketed(Arc::new(new_b)))
                    }
                    Err(pos) => {
                        if b.len < BUCKETED_CHARS_MAX {
                            let mut new_b = (**b).clone();
                            let mut bv = Vec::with_capacity(old_bucket.len() + 1);
                            bv.extend_from_slice(&old_bucket[..pos]);
                            bv.push((who, character));
                            bv.extend_from_slice(&old_bucket[pos..]);
                            new_b.buckets[bi] = Arc::from(bv);
                            new_b.len += 1;
                            Self(CharactersRepr::Bucketed(Arc::new(new_b)))
                        } else {
                            let mut trie = bucketed_to_large(b);
                            trie.insert_mut(who, character);
                            Self(CharactersRepr::Large(Arc::new(trie)))
                        }
                    }
                }
            }
            CharactersRepr::Large(a) => {
                Self(CharactersRepr::Large(Arc::new(a.insert(who, character))))
            }
        }
    }

    pub fn remove(&self, who: &str) -> Self {
        match &self.0 {
            CharactersRepr::Small(a) => match char_slice_find(a, who) {
                Err(_) => self.clone(),
                Ok(idx) => {
                    if a.len() == 1 {
                        return Self::empty();
                    }
                    let mut vec = Vec::with_capacity(a.len() - 1);
                    vec.extend_from_slice(&a[..idx]);
                    vec.extend_from_slice(&a[idx + 1..]);
                    Self(CharactersRepr::Small(Arc::from(vec)))
                }
            },
            CharactersRepr::Bucketed(b) => {
                let bi = char_bucket_idx(who);
                let old_bucket = &b.buckets[bi];
                match char_slice_find(old_bucket, who) {
                    Err(_) => self.clone(),
                    Ok(idx) => {
                        if b.len == 1 {
                            return Self::empty();
                        }
                        let mut new_b = (**b).clone();
                        if old_bucket.len() == 1 {
                            new_b.buckets[bi] = empty_char_slice();
                        } else {
                            let mut bv = Vec::with_capacity(old_bucket.len() - 1);
                            bv.extend_from_slice(&old_bucket[..idx]);
                            bv.extend_from_slice(&old_bucket[idx + 1..]);
                            new_b.buckets[bi] = Arc::from(bv);
                        }
                        new_b.len -= 1;
                        Self(CharactersRepr::Bucketed(Arc::new(new_b)))
                    }
                }
            }
            CharactersRepr::Large(a) => {
                if !a.contains_key(who) {
                    return self.clone();
                }
                let next = a.remove(who);
                if next.is_empty() {
                    Self::empty()
                } else {
                    Self(CharactersRepr::Large(Arc::new(next)))
                }
            }
        }
    }

    #[inline]
    pub fn contains_key(&self, who: &str) -> bool {
        self.get(who).is_some()
    }

    #[inline]
    pub fn len(&self) -> usize {
        match &self.0 {
            CharactersRepr::Small(a) => a.len(),
            CharactersRepr::Bucketed(b) => b.len,
            CharactersRepr::Large(a) => a.size(),
        }
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn iter(&self) -> impl Iterator<Item = (&Arc<str>, &Arc<Character>)> {
        match &self.0 {
            CharactersRepr::Small(a) => TriIter::A(a.iter().map(|(k, v)| (k, v))),
            CharactersRepr::Bucketed(b) => TriIter::B(
                b.buckets
                    .iter()
                    .flat_map(|bucket| bucket.iter().map(|(k, v)| (k, v))),
            ),
            CharactersRepr::Large(a) => TriIter::C(a.iter()),
        }
    }

    pub fn keys(&self) -> impl Iterator<Item = &Arc<str>> {
        match &self.0 {
            CharactersRepr::Small(a) => TriIter::A(a.iter().map(|(k, _)| k)),
            CharactersRepr::Bucketed(b) => TriIter::B(
                b.buckets
                    .iter()
                    .flat_map(|bucket| bucket.iter().map(|(k, _)| k)),
            ),
            CharactersRepr::Large(a) => TriIter::C(a.keys()),
        }
    }

    pub fn sorted_entries(&self) -> Vec<(&Arc<str>, &Arc<Character>)> {
        match &self.0 {
            CharactersRepr::Small(a) => a.iter().map(|(k, v)| (k, v)).collect(),
            _ => {
                let mut entries: Vec<(&Arc<str>, &Arc<Character>)> = self.iter().collect();
                entries.sort_unstable_by(|(a, _), (b, _)| a.as_ref().cmp(b.as_ref()));
                entries
            }
        }
    }

    #[inline]
    pub fn mutate(&self) -> CharactersMutation {
        CharactersMutation {
            base: self.clone(),
            mut_state: CharactersMutState::Unmodified,
        }
    }

    pub fn py_eq(&self, other: &Self) -> bool {
        if self.ptr_eq(other) {
            return true;
        }
        if self.len() != other.len() {
            return false;
        }
        self.iter().all(|(who, ch)| {
            other
                .get(who.as_ref())
                .is_some_and(|och| Arc::ptr_eq(ch, och) || ch.py_eq(och))
        })
    }
}

#[derive(Clone, Debug)]
enum CharactersMutState {
    Unmodified,
    Small(Vec<(Arc<str>, Arc<Character>)>),
    Bucketed {
        base: Arc<BucketedCharacters>,
        dirty: [Option<Vec<(Arc<str>, Arc<Character>)>>; BUCKETED_CHARS_BUCKETS],
        len: usize,
    },
    Large(HashTrieMapSync<Arc<str>, Arc<Character>, FxBuildHasher>),
}

/// Transient builder for batch-updating a `Characters` map before freezing it back to `Characters`.
#[derive(Clone, Debug)]
pub struct CharactersMutation {
    base: Characters,
    mut_state: CharactersMutState,
}

impl CharactersMutation {
    #[inline]
    pub fn len(&self) -> usize {
        match &self.mut_state {
            CharactersMutState::Unmodified => self.base.len(),
            CharactersMutState::Small(v) => v.len(),
            CharactersMutState::Bucketed { len, .. } => *len,
            CharactersMutState::Large(m) => m.size(),
        }
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    #[inline]
    pub fn contains_key(&self, who: &str) -> bool {
        self.get(who).is_some()
    }

    #[inline]
    pub fn get(&self, who: &str) -> Option<&Arc<Character>> {
        match &self.mut_state {
            CharactersMutState::Unmodified => self.base.get(who),
            CharactersMutState::Small(v) => match char_slice_find(v, who) {
                Ok(idx) => Some(&v[idx].1),
                Err(_) => None,
            },
            CharactersMutState::Bucketed { base, dirty, .. } => {
                let bi = char_bucket_idx(who);
                let slice: &[(Arc<str>, Arc<Character>)] = match &dirty[bi] {
                    Some(v) => v.as_slice(),
                    None => base.buckets[bi].as_ref(),
                };
                for (k, v) in slice {
                    if k.as_ref() == who {
                        return Some(v);
                    }
                }
                None
            }
            CharactersMutState::Large(m) => m.get(who),
        }
    }

    fn ensure_mutable(&mut self) {
        if matches!(self.mut_state, CharactersMutState::Unmodified) {
            self.mut_state = match &self.base.0 {
                CharactersRepr::Small(a) => CharactersMutState::Small(a.to_vec()),
                CharactersRepr::Bucketed(b) => CharactersMutState::Bucketed {
                    base: b.clone(),
                    dirty: std::array::from_fn(|_| None),
                    len: b.len,
                },
                CharactersRepr::Large(a) => CharactersMutState::Large((**a).clone()),
            };
        }
    }

    pub fn set(&mut self, who: Arc<str>, character: Arc<Character>) {
        self.ensure_mutable();
        match &mut self.mut_state {
            CharactersMutState::Small(v) => match char_slice_find(v, who.as_ref()) {
                Ok(idx) => v[idx].1 = character,
                Err(pos) => {
                    if v.len() < SMALL_CHARS_MAX {
                        v.insert(pos, (who, character));
                    } else {
                        let b = Arc::new(slice_to_bucketed(v));
                        let len = b.len;
                        self.mut_state = CharactersMutState::Bucketed {
                            base: b,
                            dirty: std::array::from_fn(|_| None),
                            len,
                        };
                        self.set(who, character);
                    }
                }
            },
            CharactersMutState::Bucketed { base, dirty, len } => {
                let bi = char_bucket_idx(who.as_ref());
                let bucket = dirty[bi].get_or_insert_with(|| base.buckets[bi].to_vec());
                match char_slice_find(bucket, who.as_ref()) {
                    Ok(idx) => bucket[idx].1 = character,
                    Err(pos) => {
                        if *len < BUCKETED_CHARS_MAX {
                            bucket.insert(pos, (who, character));
                            *len += 1;
                        } else {
                            let mut trie = HashTrieMapSync::new_with_hasher_and_ptr_kind(FxBuildHasher);
                            for i in 0..BUCKETED_CHARS_BUCKETS {
                                let slice: &[(Arc<str>, Arc<Character>)] = match &dirty[i] {
                                    Some(v) => v.as_slice(),
                                    None => base.buckets[i].as_ref(),
                                };
                                for (k, v) in slice {
                                    trie.insert_mut(k.clone(), v.clone());
                                }
                            }
                            trie.insert_mut(who, character);
                            self.mut_state = CharactersMutState::Large(trie);
                        }
                    }
                }
            }
            CharactersMutState::Large(m) => {
                m.insert_mut(who, character);
            }
            CharactersMutState::Unmodified => unreachable!(),
        }
    }

    pub fn remove(&mut self, who: &str) -> Option<Arc<Character>> {
        if !self.contains_key(who) {
            return None;
        }
        self.ensure_mutable();
        match &mut self.mut_state {
            CharactersMutState::Small(v) => match char_slice_find(v, who) {
                Ok(idx) => Some(v.remove(idx).1),
                Err(_) => None,
            },
            CharactersMutState::Bucketed { base, dirty, len } => {
                let bi = char_bucket_idx(who);
                let bucket = dirty[bi].get_or_insert_with(|| base.buckets[bi].to_vec());
                match char_slice_find(bucket, who) {
                    Ok(idx) => {
                        *len -= 1;
                        Some(bucket.remove(idx).1)
                    }
                    Err(_) => None,
                }
            }
            CharactersMutState::Large(m) => {
                let existing = m.get(who).cloned();
                if existing.is_some() {
                    m.remove_mut(who);
                }
                existing
            }
            CharactersMutState::Unmodified => unreachable!(),
        }
    }

    pub fn finish(self) -> Characters {
        match self.mut_state {
            CharactersMutState::Unmodified => self.base,
            CharactersMutState::Small(v) => {
                if v.is_empty() {
                    Characters::empty()
                } else {
                    Characters(CharactersRepr::Small(Arc::from(v)))
                }
            }
            CharactersMutState::Bucketed { base, mut dirty, len } => {
                if len == 0 {
                    return Characters::empty();
                }
                let empty = empty_char_slice();
                let buckets = std::array::from_fn(|i| match dirty[i].take() {
                    Some(v) if v.is_empty() => empty.clone(),
                    Some(v) => Arc::from(v),
                    None => base.buckets[i].clone(),
                });
                Characters(CharactersRepr::Bucketed(Arc::new(BucketedCharacters {
                    buckets,
                    len,
                })))
            }
            CharactersMutState::Large(m) => {
                if m.is_empty() {
                    Characters::empty()
                } else {
                    Characters(CharactersRepr::Large(Arc::new(m)))
                }
            }
        }
    }
}

impl Default for Characters {
    fn default() -> Self {
        Self::empty()
    }
}

impl PartialEq for Characters {
    fn eq(&self, other: &Self) -> bool {
        if self.ptr_eq(other) {
            return true;
        }
        if self.len() != other.len() {
            return false;
        }
        self.iter().all(|(k, v)| {
            other
                .get(k.as_ref())
                .is_some_and(|ov| Arc::ptr_eq(v, ov) || v == ov)
        })
    }
}

/// Operation for one-level persistent map updates (`with_map_updates` / `with_index_updates`).
#[derive(Clone, Debug, PartialEq)]
pub enum MapUpdateOp {
    Set(Value),
    Delete,
}

/// Apply one-level subkey updates onto a base `PersistentMap` with O(k log M) structural sharing.
///
/// Returns `(updated_map, touched_subkeys, changed)`. When `was_map` is true and no subkeys were
/// modified (e.g., deleting only missing keys), the exact `base` map identity is preserved.
pub fn apply_map_updates_with_base(
    base: &PersistentMap,
    was_map: bool,
    updates: &[(Arc<str>, MapUpdateOp)],
) -> (PersistentMap, Vec<Arc<str>>, bool) {
    if updates.is_empty() {
        return (base.clone(), Vec::new(), false);
    }
    let mut map_mut: Option<PersistentMapMutation> = None;
    let mut touched: Vec<Arc<str>> = Vec::with_capacity(updates.len());
    for (sub, op) in updates {
        match op {
            MapUpdateOp::Delete => {
                let present = match &map_mut {
                    Some(m) => m.contains_key(sub.as_ref()),
                    None => base.contains_key(sub.as_ref()),
                };
                if present {
                    let m = map_mut.get_or_insert_with(|| base.mutate());
                    m.remove(sub.as_ref());
                    touched.push(sub.clone());
                }
            }
            MapUpdateOp::Set(val) => {
                let m = map_mut.get_or_insert_with(|| base.mutate());
                m.set(sub.clone(), val.clone());
                touched.push(sub.clone());
            }
        }
    }
    if was_map && map_mut.is_none() {
        return (base.clone(), Vec::new(), false);
    }
    let updated = match map_mut {
        None => base.clone(),
        Some(m) => m.finish(),
    };
    (updated, touched, true)
}

/// Apply one-level subkey updates onto a `Value`, normalizing non-maps to an empty map first.
pub fn apply_map_updates(
    current: &Value,
    updates: &[(Arc<str>, MapUpdateOp)],
) -> (PersistentMap, Vec<Arc<str>>, bool) {
    match current {
        Value::Map(base) => apply_map_updates_with_base(base, true, updates),
        _ => apply_map_updates_with_base(&PersistentMap::empty(), false, updates),
    }
}

/// Immutable game state snapshot: clock, persistent characters, global data, and derived index.
///
/// `PartialEq` ignores `index`, matching `GameState.index = field(default=EMPTY_DATA, compare=False)`.
#[derive(Clone, Debug)]
pub struct GameState {
    pub clock: i64,
    pub characters: Characters,
    pub data: PersistentMap,
    pub index: PersistentMap,
}

impl PartialEq for GameState {
    fn eq(&self, other: &Self) -> bool {
        self.clock == other.clock && self.characters == other.characters && self.data == other.data
    }
}

impl GameState {
    pub fn py_eq(&self, other: &Self) -> bool {
        self.clock == other.clock
            && self.characters.py_eq(&other.characters)
            && self.data.py_eq(&other.data)
    }

    pub fn new(
        clock: i64,
        characters: Characters,
        data: PersistentMap,
        index: PersistentMap,
    ) -> Self {
        Self {
            clock,
            characters,
            data,
            index,
        }
    }

    pub fn empty(clock: i64) -> Self {
        Self {
            clock,
            characters: Characters::empty(),
            data: PersistentMap::empty(),
            index: PersistentMap::empty(),
        }
    }

    pub fn value(&self, who: Option<&str>, key: &str) -> Result<Option<&Value>, StateError> {
        match who {
            None => Ok(self.data.get(key)),
            Some(w) => {
                let character = self
                    .characters
                    .get(w)
                    .ok_or_else(|| StateError::CharacterNotFound(w.to_string()))?;
                Ok(character.data.get(key))
            }
        }
    }

    pub fn index_value(&self, key: &str) -> Option<&Value> {
        self.index.get(key)
    }

    pub fn with_value(
        &self,
        who: Option<&str>,
        key: impl Into<Arc<str>>,
        new: Value,
    ) -> Result<Self, StateError> {
        match who {
            None => Ok(Self {
                clock: self.clock,
                characters: self.characters.clone(),
                data: self.data.insert(key, new),
                index: self.index.clone(),
            }),
            Some(w) => {
                let doer = self
                    .characters
                    .get(w)
                    .ok_or_else(|| StateError::CharacterNotFound(w.to_string()))?;
                let updated_char = Arc::new(Character {
                    action: doer.action.clone(),
                    data: doer.data.insert(key, new),
                });
                Ok(Self {
                    clock: self.clock,
                    characters: self.characters.insert(Arc::<str>::from(w), updated_char),
                    data: self.data.clone(),
                    index: self.index.clone(),
                })
            }
        }
    }

    pub fn with_index(&self, key: impl Into<Arc<str>>, new: Value) -> Self {
        Self {
            clock: self.clock,
            characters: self.characters.clone(),
            data: self.data.clone(),
            index: self.index.insert(key, new),
        }
    }

    pub fn with_action(&self, who: &str, act: Action) -> Result<Self, StateError> {
        act.validate()?;
        let doer = self
            .characters
            .get(who)
            .ok_or_else(|| StateError::CharacterNotFound(who.to_string()))?;
        let updated_char = Arc::new(Character {
            action: act,
            data: doer.data.clone(),
        });
        Ok(Self {
            clock: self.clock,
            characters: self.characters.insert(Arc::<str>::from(who), updated_char),
            data: self.data.clone(),
            index: self.index.clone(),
        })
    }

    pub fn with_data<K, I>(&self, updates: I) -> Self
    where
        K: Into<Arc<str>>,
        I: IntoIterator<Item = (K, Value)>,
    {
        let mut iter = updates.into_iter().peekable();
        if iter.peek().is_none() {
            return self.clone();
        }
        let mut data_mut = self.data.mutate();
        for (k, v) in iter {
            data_mut.set(k.into(), v);
        }
        Self {
            clock: self.clock,
            characters: self.characters.clone(),
            data: data_mut.finish(),
            index: self.index.clone(),
        }
    }

    pub fn with_map_updates(
        &self,
        who: Option<&str>,
        key: impl Into<Arc<str>>,
        updates: &[(Arc<str>, MapUpdateOp)],
    ) -> Result<Self, StateError> {
        if updates.is_empty() {
            return Ok(self.clone());
        }
        let key_arc: Arc<str> = key.into();
        let current = self
            .value(who, key_arc.as_ref())?
            .cloned()
            .unwrap_or(Value::Null);
        let (updated_map, _, changed) = apply_map_updates(&current, updates);
        if !changed {
            return Ok(self.clone());
        }
        self.with_value(who, key_arc, Value::Map(updated_map))
    }

    pub fn with_index_updates(
        &self,
        key: impl Into<Arc<str>>,
        updates: &[(Arc<str>, MapUpdateOp)],
    ) -> Self {
        if updates.is_empty() {
            return self.clone();
        }
        let key_arc: Arc<str> = key.into();
        let current = self
            .index_value(key_arc.as_ref())
            .cloned()
            .unwrap_or(Value::Null);
        let (updated_map, _, changed) = apply_map_updates(&current, updates);
        if !changed {
            return self.clone();
        }
        self.with_index(key_arc, Value::Map(updated_map))
    }

    pub fn with_clock(&self, clock: i64) -> Self {
        Self {
            clock,
            characters: self.characters.clone(),
            data: self.data.clone(),
            index: self.index.clone(),
        }
    }
}

/// Result returned by `StateBatch::finish_tracked`.
#[derive(Clone, Debug)]
pub struct BatchCommit {
    pub state: GameState,
    pub changed_slots: Vec<Slot>,
    pub roster_touched: BTreeSet<Arc<str>>,
    pub data_only: bool,
}

/// Transient single-step batch builder over `GameState`.
///
/// Collects mutations onto persistent tries and commits them in a single pass in `finish()`,
/// returning `base` untouched when `!dirty()` while tracking written `Slot`s, `roster_touched`,
/// and `data_only`.
#[derive(Clone, Debug)]
pub struct StateBatch {
    base: GameState,
    chars_mut: Option<CharactersMutation>,
    data_mut: Option<PersistentMapMutation>,
    char_data_muts: BTreeMap<Arc<str>, PersistentMapMutation>,
    char_actions: BTreeMap<Arc<str>, Action>,
    changed_slots: Vec<Slot>,
    roster_touched: BTreeSet<Arc<str>>,
}

impl StateBatch {
    pub fn new(base: GameState) -> Self {
        Self {
            base,
            chars_mut: None,
            data_mut: None,
            char_data_muts: BTreeMap::new(),
            char_actions: BTreeMap::new(),
            changed_slots: Vec::new(),
            roster_touched: BTreeSet::new(),
        }
    }

    pub fn dirty(&self) -> bool {
        self.chars_mut.is_some()
            || self.data_mut.is_some()
            || !self.char_data_muts.is_empty()
            || !self.char_actions.is_empty()
    }

    pub fn data_only(&self) -> bool {
        self.chars_mut.is_none()
            && self.char_actions.is_empty()
            && !self.char_data_muts.is_empty()
    }

    pub fn changed_slots(&self) -> &[Slot] {
        &self.changed_slots
    }

    pub fn roster_touched(&self) -> &BTreeSet<Arc<str>> {
        &self.roster_touched
    }

    fn base_character(&self, who: &str) -> Result<&Arc<Character>, StateError> {
        let found = match &self.chars_mut {
            Some(m) => m.get(who),
            None => self.base.characters.get(who),
        };
        found.ok_or_else(|| StateError::CharacterNotFound(who.to_string()))
    }

    fn contains_character(&self, who: &str) -> bool {
        match &self.chars_mut {
            Some(m) => m.contains_key(who),
            None => self.base.characters.contains_key(who),
        }
    }

    pub fn action_of(&self, who: &str) -> Result<&Action, StateError> {
        if let Some(act) = self.char_actions.get(who) {
            return Ok(act);
        }
        Ok(&self.base_character(who)?.action)
    }

    pub fn value(&self, who: Option<&str>, key: &str) -> Result<Option<&Value>, StateError> {
        match who {
            None => match &self.data_mut {
                Some(m) => Ok(m.get(key)),
                None => Ok(self.base.data.get(key)),
            },
            Some(w) => {
                if let Some(cm) = self.char_data_muts.get(w) {
                    return Ok(cm.get(key));
                }
                Ok(self.base_character(w)?.data.get(key))
            }
        }
    }

    pub fn set_value(
        &mut self,
        who: Option<&str>,
        key: impl Into<Arc<str>>,
        new: Value,
    ) -> Result<(), StateError> {
        let key_arc: Arc<str> = key.into();
        match who {
            None => {
                let m = self.data_mut.get_or_insert_with(|| self.base.data.mutate());
                m.set(key_arc.clone(), new);
                self.changed_slots.push(Slot::Global(key_arc));
            }
            Some(w) => {
                let who_arc: Arc<str> = Arc::from(w);
                if !self.char_data_muts.contains_key(w) {
                    let pm_mut = self.base_character(w)?.data.mutate();
                    self.char_data_muts.insert(who_arc.clone(), pm_mut);
                }
                self.char_data_muts
                    .get_mut(w)
                    .expect("inserted above")
                    .set(key_arc.clone(), new);
                self.changed_slots.push(Slot::Char(who_arc, key_arc));
            }
        }
        Ok(())
    }

    pub fn update_map(
        &mut self,
        who: Option<&str>,
        key: impl Into<Arc<str>>,
        updates: &[(Arc<str>, MapUpdateOp)],
    ) -> Result<bool, StateError> {
        if updates.is_empty() {
            return Ok(false);
        }
        let key_arc: Arc<str> = key.into();
        let current = self
            .value(who, key_arc.as_ref())?
            .cloned()
            .unwrap_or(Value::Null);
        let was_map = matches!(current, Value::Map(_));
        let (updated_map, subkeys, changed) = apply_map_updates(&current, updates);
        if !changed {
            return Ok(false);
        }
        match who {
            None => {
                let m = self.data_mut.get_or_insert_with(|| self.base.data.mutate());
                m.set(key_arc.clone(), Value::Map(updated_map));
                if was_map {
                    for sub in subkeys {
                        self.changed_slots
                            .push(Slot::GlobalSub(key_arc.clone(), sub));
                    }
                } else {
                    self.changed_slots.push(Slot::Global(key_arc));
                }
            }
            Some(w) => {
                let who_arc: Arc<str> = Arc::from(w);
                if !self.char_data_muts.contains_key(w) {
                    let pm_mut = self.base_character(w)?.data.mutate();
                    self.char_data_muts.insert(who_arc.clone(), pm_mut);
                }
                self.char_data_muts
                    .get_mut(w)
                    .expect("inserted above")
                    .set(key_arc.clone(), Value::Map(updated_map));
                self.changed_slots.push(Slot::Char(who_arc, key_arc));
            }
        }
        Ok(true)
    }

    pub fn set_action(&mut self, who: &str, act: Action) -> Result<(), StateError> {
        act.validate()?;
        self.base_character(who)?;
        let who_arc: Arc<str> = Arc::from(who);
        self.char_actions.insert(who_arc.clone(), act);
        self.changed_slots.push(Slot::CharAction(who_arc));
        Ok(())
    }

    pub fn add_character(
        &mut self,
        who: impl Into<Arc<str>>,
        act: Action,
        data: PersistentMap,
    ) -> Result<(), StateError> {
        act.validate()?;
        let who_arc: Arc<str> = who.into();
        if self.contains_character(who_arc.as_ref()) {
            return Err(StateError::CharacterAlreadyExists(who_arc.to_string()));
        }
        let m = self
            .chars_mut
            .get_or_insert_with(|| self.base.characters.mutate());
        m.set(who_arc.clone(), Arc::new(Character { action: act, data }));
        self.roster_touched.insert(who_arc);
        Ok(())
    }

    pub fn remove_character(&mut self, who: &str) -> Result<(), StateError> {
        self.base_character(who)?;
        let who_arc: Arc<str> = Arc::from(who);
        let m = self
            .chars_mut
            .get_or_insert_with(|| self.base.characters.mutate());
        m.remove(who);
        self.char_data_muts.remove(who);
        self.char_actions.remove(who);
        self.roster_touched.insert(who_arc);
        Ok(())
    }

    /// Commit pending writes and return `(GameState, changed_slots, roster_touched, data_only)`.
    pub fn finish_tracked(mut self) -> BatchCommit {
        if !self.dirty() {
            return BatchCommit {
                state: self.base,
                changed_slots: self.changed_slots,
                roster_touched: self.roster_touched,
                data_only: false,
            };
        }
        let data_only = self.data_only();
        let touched: BTreeSet<Arc<str>> = self
            .char_data_muts
            .keys()
            .chain(self.char_actions.keys())
            .cloned()
            .collect();
        if !touched.is_empty() {
            let chars_mut = self
                .chars_mut
                .get_or_insert_with(|| self.base.characters.mutate());
            for who in touched {
                let cur = chars_mut
                    .get(who.as_ref())
                    .expect("touched character must exist")
                    .clone();
                let act = self
                    .char_actions
                    .remove(who.as_ref())
                    .unwrap_or_else(|| cur.action.clone());
                let data = self
                    .char_data_muts
                    .remove(who.as_ref())
                    .map(PersistentMapMutation::finish)
                    .unwrap_or_else(|| cur.data.clone());
                chars_mut.set(who, Arc::new(Character { action: act, data }));
            }
        }
        let characters = match self.chars_mut {
            None => self.base.characters,
            Some(m) => m.finish(),
        };
        let data = match self.data_mut {
            None => self.base.data,
            Some(m) => m.finish(),
        };
        BatchCommit {
            state: GameState {
                clock: self.base.clock,
                characters,
                data,
                index: self.base.index,
            },
            changed_slots: self.changed_slots,
            roster_touched: self.roster_touched,
            data_only,
        }
    }

    /// Commit pending writes and return the resulting immutable `GameState`.
    pub fn finish(self) -> GameState {
        self.finish_tracked().state
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn idle_action(who: &str, start: i64, duration: i64) -> Action {
        Action::in_progress(who, "idle", Value::Null, start, duration).unwrap()
    }

    #[test]
    fn action_invariants_and_timing() {
        let active = idle_action("0", 10, 30);
        assert_eq!(active.end_time(), 40);
        assert_eq!(active.elapsed(), 30);

        let interrupted = Action {
            who: Arc::from("0"),
            action_id: Arc::from("walk"),
            action_data: Value::Null,
            start: 10,
            duration: 30,
            status: ActionStatus::Interrupted,
            interrupted_at: Some(25),
            end_settled: false,
        }
        .validated()
        .unwrap();
        assert_eq!(interrupted.end_time(), 25);
        assert_eq!(interrupted.elapsed(), 15);

        let finished = Action {
            who: Arc::from("0"),
            action_id: Arc::from("walk"),
            action_data: Value::Null,
            start: 10,
            duration: 0,
            status: ActionStatus::Finished,
            interrupted_at: None,
            end_settled: true,
        }
        .validated()
        .unwrap();
        assert_eq!(finished.end_time(), 10);
        assert_eq!(finished.elapsed(), 0);

        assert_eq!(
            Action::in_progress("0", "x", Value::Null, 0, -1),
            Err(StateError::InvalidDuration)
        );
        assert!(matches!(
            Action::in_progress("0", "x", Value::Null, i64::MAX, 1),
            Err(StateError::InvalidActionState(_))
        ));
        assert!(matches!(
            Action {
                who: Arc::from("0"),
                action_id: Arc::from("x"),
                action_data: Value::Null,
                start: 0,
                duration: 10,
                status: ActionStatus::InProgress,
                interrupted_at: Some(5),
                end_settled: false,
            }
            .validated(),
            Err(StateError::InvalidActionState(_))
        ));
        assert!(matches!(
            Action {
                who: Arc::from("0"),
                action_id: Arc::from("x"),
                action_data: Value::Null,
                start: 0,
                duration: 10,
                status: ActionStatus::InProgress,
                interrupted_at: None,
                end_settled: true,
            }
            .validated(),
            Err(StateError::InvalidActionState(_))
        ));
        assert!(matches!(
            Action {
                who: Arc::from("0"),
                action_id: Arc::from("x"),
                action_data: Value::Null,
                start: 0,
                duration: 10,
                status: ActionStatus::Finished,
                interrupted_at: Some(5),
                end_settled: false,
            }
            .validated(),
            Err(StateError::InvalidActionState(_))
        ));
        assert!(matches!(
            Action {
                who: Arc::from("0"),
                action_id: Arc::from("x"),
                action_data: Value::Null,
                start: 0,
                duration: 10,
                status: ActionStatus::Interrupted,
                interrupted_at: None,
                end_settled: false,
            }
            .validated(),
            Err(StateError::InvalidActionState(_))
        ));
        assert!(matches!(
            Action {
                who: Arc::from("0"),
                action_id: Arc::from("x"),
                action_data: Value::Null,
                start: 10,
                duration: 10,
                status: ActionStatus::Interrupted,
                interrupted_at: Some(9),
                end_settled: false,
            }
            .validated(),
            Err(StateError::InvalidActionState(_))
        ));
        assert!(matches!(
            Action {
                who: Arc::from("0"),
                action_id: Arc::from("x"),
                action_data: Value::Null,
                start: 10,
                duration: 10,
                status: ActionStatus::Interrupted,
                interrupted_at: Some(20),
                end_settled: false,
            }
            .validated(),
            Err(StateError::InvalidActionState(_))
        ));
    }

    #[test]
    fn characters_singleton_and_equality_ignores_index() {
        let c1 = Characters::empty();
        let c2 = Characters::default();
        assert!(c1.ptr_eq(&c2));
        assert_eq!(c1.identity_id(), c2.identity_id());

        let ch = Arc::new(Character::new(idle_action("0", 0, 5), PersistentMap::empty()));
        let populated = c1.insert("0", ch);
        assert_eq!(populated.len(), 1);
        let emptied = populated.remove("0");
        assert!(emptied.ptr_eq(&c1));

        let g1 = GameState::new(5, populated.clone(), PersistentMap::empty(), PersistentMap::empty());
        let g2 = g1.with_index("by_room", Value::from(1i64));
        assert_eq!(g1, g2);
        assert_eq!(g2.index_value("by_room"), Some(&Value::from(1i64)));
        assert_ne!(g1, g1.with_clock(6));
    }

    #[test]
    fn apply_map_updates_preserves_identity_on_noop_and_shares_structure() {
        let base = PersistentMap::empty()
            .insert("keep", Value::from(1i64))
            .insert("drop", Value::from(2i64));
        let (same, touched, changed) = apply_map_updates(
            &Value::Map(base.clone()),
            &[(Arc::from("missing"), MapUpdateOp::Delete)],
        );
        assert!(!changed);
        assert!(touched.is_empty());
        assert!(same.ptr_eq(&base));

        let (updated, touched, changed) = apply_map_updates(
            &Value::Map(base.clone()),
            &[
                (Arc::from("drop"), MapUpdateOp::Delete),
                (Arc::from("add"), MapUpdateOp::Set(Value::from(3i64))),
            ],
        );
        assert!(changed);
        assert_eq!(touched, vec![Arc::from("drop"), Arc::from("add")]);
        assert_eq!(updated.get("keep"), Some(&Value::from(1i64)));
        assert_eq!(updated.get("drop"), None);
        assert_eq!(updated.get("add"), Some(&Value::from(3i64)));

        // Non-map input with missing delete still normalizes to EMPTY_DATA and reports changed=true.
        let (norm, touched, changed) = apply_map_updates(
            &Value::Null,
            &[(Arc::from("missing"), MapUpdateOp::Delete)],
        );
        assert!(changed);
        assert!(touched.is_empty());
        assert!(norm.ptr_eq(&PersistentMap::empty()));
    }

    #[test]
    fn state_batch_clean_finish_and_tracked_commits() {
        let ch0 = Arc::new(Character::new(
            idle_action("0", 0, 10),
            PersistentMap::empty().insert("hp", Value::from(100i64)),
        ));
        let ch1 = Arc::new(Character::new(
            idle_action("1", 0, 10),
            PersistentMap::empty().insert("hp", Value::from(50i64)),
        ));
        let base = GameState::new(
            0,
            Characters::from_entries([("0", ch0.clone()), ("1", ch1.clone())]),
            PersistentMap::empty().insert(
                "rooms",
                Value::Map(PersistentMap::empty().insert("a", Value::from(1i64))),
            ),
            PersistentMap::empty(),
        );

        // Clean batch returns base untouched.
        let clean = StateBatch::new(base.clone());
        assert!(!clean.dirty());
        let clean_out = clean.finish_tracked();
        assert!(clean_out.state.characters.ptr_eq(&base.characters));
        assert!(clean_out.state.data.ptr_eq(&base.data));
        assert!(!clean_out.data_only);

        // Data-only character batch preserves untouched character Arcs.
        let mut batch = StateBatch::new(base.clone());
        batch.set_value(Some("0"), "hp", Value::from(80i64)).unwrap();
        assert!(batch.dirty());
        assert!(batch.data_only());
        assert_eq!(batch.value(Some("0"), "hp").unwrap(), Some(&Value::from(80i64)));
        let committed = batch.finish_tracked();
        assert!(committed.data_only);
        assert_eq!(committed.changed_slots, vec![Slot::char_key("0", "hp")]);
        assert!(Arc::ptr_eq(
            committed.state.characters.get("1").unwrap(),
            base.characters.get("1").unwrap()
        ));

        // Global map update tracks fine-grained GlobalSub slots + roster add/remove.
        let mut batch2 = StateBatch::new(committed.state);
        assert!(
            batch2
                .update_map(
                    None,
                    "rooms",
                    &[(Arc::from("b"), MapUpdateOp::Set(Value::from(2i64)))]
                )
                .unwrap()
        );
        batch2
            .add_character("2", idle_action("2", 0, 5), PersistentMap::empty())
            .unwrap();
        batch2.remove_character("1").unwrap();
        let res = batch2.finish_tracked();
        assert!(!res.data_only);
        assert!(res.changed_slots.contains(&Slot::global_sub("rooms", "b")));
        assert!(res.roster_touched.contains("2"));
        assert!(res.roster_touched.contains("1"));
        assert!(res.state.characters.contains_key("2"));
        assert!(!res.state.characters.contains_key("1"));
    }

    #[test]
    fn hybrid_characters_small_bucketed_large_tiers_and_structural_sharing() {
        let make_ch = |id: &str, hp: i64| {
            Arc::new(Character::new(
                idle_action(id, 0, 10),
                PersistentMap::empty().insert("hp", Value::from(hp)),
            ))
        };

        // Small tier (<= 16).
        let mut chars = Characters::empty();
        for i in 0..16i64 {
            let id = format!("c{i:03}");
            chars = chars.insert(id.clone(), make_ch(&id, i));
        }
        assert_eq!(chars.len(), 16);
        let unchanged_small = chars.insert("c003", chars.get("c003").unwrap().clone());
        assert!(unchanged_small.ptr_eq(&chars));

        // Promote Small -> Bucketed (17..=256).
        for i in 16..64i64 {
            let id = format!("c{i:03}");
            chars = chars.insert(id.clone(), make_ch(&id, i));
        }
        assert_eq!(chars.len(), 64);
        let unchanged_bucketed = chars.insert("c042", chars.get("c042").unwrap().clone());
        assert!(unchanged_bucketed.ptr_eq(&chars));

        let sorted = chars.sorted_entries();
        assert_eq!(sorted.len(), 64);
        for (idx, (k, ch)) in sorted.iter().enumerate() {
            assert_eq!(k.as_ref(), format!("c{idx:03}"));
            assert_eq!(ch.data.get("hp"), Some(&Value::from(idx as i64)));
        }

        // Batch mutation across Bucketed -> Large (> 256).
        let mut cm = chars.mutate();
        for i in 64..270i64 {
            let id = format!("c{i:03}");
            cm.set(Arc::from(id.as_str()), make_ch(&id, i));
        }
        let large = cm.finish();
        assert_eq!(large.len(), 270);
        assert_eq!(
            large.get("c269").unwrap().data.get("hp"),
            Some(&Value::from(269i64))
        );

        // Removing down to 64 matches Bucketed equality.
        let mut cm2 = large.mutate();
        for i in 64..270i64 {
            let id = format!("c{i:03}");
            cm2.remove(&id);
        }
        let back_to_64 = cm2.finish();
        assert_eq!(back_to_64.len(), 64);
        assert_eq!(back_to_64, chars);
    }
}
