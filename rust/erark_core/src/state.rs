use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::sync::{Arc, OnceLock};

use rpds::HashTrieMapSync;

use crate::slot::Slot;
use crate::value::{PersistentMap, Value};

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

/// Structurally-shared persistent roster mapping character keys to `Arc<Character>`.
#[derive(Clone, Debug)]
pub struct Characters(Arc<HashTrieMapSync<Arc<str>, Arc<Character>>>);

static EMPTY_CHARACTERS: OnceLock<Characters> = OnceLock::new();

impl Characters {
    pub fn empty() -> Self {
        EMPTY_CHARACTERS
            .get_or_init(|| Self(Arc::new(HashTrieMapSync::new_sync())))
            .clone()
    }

    pub fn from_entries<K, I>(entries: I) -> Self
    where
        K: Into<Arc<str>>,
        I: IntoIterator<Item = (K, Arc<Character>)>,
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

    pub(crate) fn from_trie(inner: HashTrieMapSync<Arc<str>, Arc<Character>>) -> Self {
        if inner.is_empty() {
            Self::empty()
        } else {
            Self(Arc::new(inner))
        }
    }

    pub(crate) fn as_trie(&self) -> &HashTrieMapSync<Arc<str>, Arc<Character>> {
        &self.0
    }

    pub fn identity_id(&self) -> usize {
        Arc::as_ptr(&self.0) as usize
    }

    pub fn ptr_eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
    }

    pub fn get(&self, who: &str) -> Option<&Arc<Character>> {
        self.0.get(who)
    }

    pub fn insert(&self, who: impl Into<Arc<str>>, character: Arc<Character>) -> Self {
        Self(Arc::new(self.0.insert(who.into(), character)))
    }

    pub fn remove(&self, who: &str) -> Self {
        if !self.0.contains_key(who) {
            return self.clone();
        }
        let next = self.0.remove(who);
        if next.is_empty() {
            Self::empty()
        } else {
            Self(Arc::new(next))
        }
    }

    pub fn contains_key(&self, who: &str) -> bool {
        self.0.contains_key(who)
    }

    pub fn len(&self) -> usize {
        self.0.size()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub fn iter(&self) -> impl Iterator<Item = (&Arc<str>, &Arc<Character>)> {
        self.0.iter()
    }

    pub fn keys(&self) -> impl Iterator<Item = &Arc<str>> {
        self.0.keys()
    }

    pub fn sorted_entries(&self) -> Vec<(&Arc<str>, &Arc<Character>)> {
        let mut entries: Vec<(&Arc<str>, &Arc<Character>)> = self.0.iter().collect();
        entries.sort_unstable_by(|(a, _), (b, _)| a.as_ref().cmp(b.as_ref()));
        entries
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
    let mut mut_trie: Option<HashTrieMapSync<Arc<str>, Value>> = None;
    let mut touched: Vec<Arc<str>> = Vec::with_capacity(updates.len());
    for (sub, op) in updates {
        match op {
            MapUpdateOp::Delete => {
                let present = match &mut_trie {
                    Some(m) => m.contains_key(sub.as_ref()),
                    None => base.contains_key(sub.as_ref()),
                };
                if present {
                    let m = mut_trie.get_or_insert_with(|| base.as_trie().clone());
                    m.remove_mut(sub.as_ref());
                    touched.push(sub.clone());
                }
            }
            MapUpdateOp::Set(val) => {
                let m = mut_trie.get_or_insert_with(|| base.as_trie().clone());
                m.insert_mut(sub.clone(), val.clone());
                touched.push(sub.clone());
            }
        }
    }
    if was_map && mut_trie.is_none() {
        return (base.clone(), Vec::new(), false);
    }
    let updated = match mut_trie {
        None => base.clone(),
        Some(m) => PersistentMap::from_trie(m),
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
        let mut trie = self.data.as_trie().clone();
        for (k, v) in iter {
            trie.insert_mut(k.into(), v);
        }
        Self {
            clock: self.clock,
            characters: self.characters.clone(),
            data: PersistentMap::from_trie(trie),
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
    chars_mut: Option<HashTrieMapSync<Arc<str>, Arc<Character>>>,
    data_mut: Option<HashTrieMapSync<Arc<str>, Value>>,
    char_data_muts: BTreeMap<Arc<str>, HashTrieMapSync<Arc<str>, Value>>,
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
                let m = self
                    .data_mut
                    .get_or_insert_with(|| self.base.data.as_trie().clone());
                m.insert_mut(key_arc.clone(), new);
                self.changed_slots.push(Slot::Global(key_arc));
            }
            Some(w) => {
                let who_arc: Arc<str> = Arc::from(w);
                if !self.char_data_muts.contains_key(w) {
                    let trie = self.base_character(w)?.data.as_trie().clone();
                    self.char_data_muts.insert(who_arc.clone(), trie);
                }
                self.char_data_muts
                    .get_mut(w)
                    .expect("inserted above")
                    .insert_mut(key_arc.clone(), new);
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
                let m = self
                    .data_mut
                    .get_or_insert_with(|| self.base.data.as_trie().clone());
                m.insert_mut(key_arc.clone(), Value::Map(updated_map));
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
                    let trie = self.base_character(w)?.data.as_trie().clone();
                    self.char_data_muts.insert(who_arc.clone(), trie);
                }
                self.char_data_muts
                    .get_mut(w)
                    .expect("inserted above")
                    .insert_mut(key_arc.clone(), Value::Map(updated_map));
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
            .get_or_insert_with(|| self.base.characters.as_trie().clone());
        m.insert_mut(who_arc.clone(), Arc::new(Character { action: act, data }));
        self.roster_touched.insert(who_arc);
        Ok(())
    }

    pub fn remove_character(&mut self, who: &str) -> Result<(), StateError> {
        self.base_character(who)?;
        let who_arc: Arc<str> = Arc::from(who);
        let m = self
            .chars_mut
            .get_or_insert_with(|| self.base.characters.as_trie().clone());
        m.remove_mut(who);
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
                .get_or_insert_with(|| self.base.characters.as_trie().clone());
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
                    .map(PersistentMap::from_trie)
                    .unwrap_or_else(|| cur.data.clone());
                chars_mut.insert_mut(who, Arc::new(Character { action: act, data }));
            }
        }
        let characters = match self.chars_mut {
            None => self.base.characters,
            Some(m) => Characters::from_trie(m),
        };
        let data = match self.data_mut {
            None => self.base.data,
            Some(m) => PersistentMap::from_trie(m),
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
}
