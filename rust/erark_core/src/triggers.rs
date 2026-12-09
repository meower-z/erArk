use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::fmt;
use std::str::FromStr;
use std::sync::Arc;

use num_bigint::BigInt;

use crate::slot::Slot;
use crate::value::{FxBuildHasher, IntVal};

type FxMap<K, V> = HashMap<K, V, FxBuildHasher>;
type FxSet<T> = HashSet<T, FxBuildHasher>;

/// Scope of a kernel event trigger.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum TriggerEventScope {
    Global,
    PerProtagonist,
}

/// Protagonist tie-break ordering strategy for per-protagonist events.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum OrderMode {
    Global,
    Lex,
    Int,
    External,
}

/// Sort key stored in candidate heap entries, matching Python tuple sort ordering.
///
/// Python `bool` values (`False == 0`, `True == 1`) normalize into `SortKey::Int`.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum SortKey {
    Global,
    Int(IntVal),
    Str(Arc<str>),
    Tuple(Vec<SortKey>),
}

impl SortKey {
    /// Returns true if two sort keys have Python-compatible comparison types
    /// (same scalar kind, or tuples whose corresponding prefix elements are compatible).
    pub fn is_compatible(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Global, Self::Global) => true,
            (Self::Int(_), Self::Int(_)) => true,
            (Self::Str(_), Self::Str(_)) => true,
            (Self::Tuple(a), Self::Tuple(b)) => a
                .iter()
                .zip(b.iter())
                .all(|(x, y)| x.is_compatible(y)),
            _ => false,
        }
    }
}

/// Configuration for a single active event entry inside `TriggerTrackerCore`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EventConfig {
    pub scope: TriggerEventScope,
    pub order_mode: OrderMode,
    pub priority: IntVal,
}

/// Identifier of an individual trigger check `(event_idx, who)`.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct CheckId {
    pub event_idx: usize,
    pub who: Option<Arc<str>>,
}

impl CheckId {
    pub fn global(event_idx: usize) -> Self {
        Self {
            event_idx,
            who: None,
        }
    }

    pub fn per_protagonist(event_idx: usize, who: impl Into<Arc<str>>) -> Self {
        Self {
            event_idx,
            who: Some(who.into()),
        }
    }
}

/// Errors returned by `TriggerTrackerCore` operations.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TriggerError {
    InvalidEventIndex(usize),
    InvalidIntOrderKey(String),
    UnsupportedIntOrderKey(String),
    IncompatibleSortKey { event_idx: usize },
    MissingExternalSortKey { event_idx: usize, who: String },
}

impl fmt::Display for TriggerError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            TriggerError::InvalidEventIndex(idx) => {
                write!(f, "event index {idx} out of range")
            }
            TriggerError::InvalidIntOrderKey(who) => {
                write!(f, "invalid literal for int() with base 10: {who:?}")
            }
            TriggerError::UnsupportedIntOrderKey(who) => {
                write!(f, "non-ASCII int order key requires host fallback: {who:?}")
            }
            TriggerError::IncompatibleSortKey { event_idx } => {
                write!(f, "incompatible external sort key types for event {event_idx}")
            }
            TriggerError::MissingExternalSortKey { event_idx, who } => {
                write!(
                    f,
                    "missing external sort key for event {event_idx} character {who:?}"
                )
            }
        }
    }
}

impl std::error::Error for TriggerError {}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
struct HeapEntry {
    priority: Reverse<IntVal>,
    event_idx: usize,
    who_is_some: bool,
    sort_key: SortKey,
    who_str: Arc<str>,
    version: u64,
}

fn is_valid_python_ascii_int(s: &str) -> bool {
    let bytes = s.as_bytes();
    let body = match bytes.first() {
        Some(b'+' | b'-') => &bytes[1..],
        _ => bytes,
    };
    if body.is_empty() || body[0] == b'_' || body[body.len() - 1] == b'_' {
        return false;
    }
    let mut prev_underscore = false;
    for &b in body {
        if b == b'_' {
            if prev_underscore {
                return false;
            }
            prev_underscore = true;
        } else if b.is_ascii_digit() {
            prev_underscore = false;
        } else {
            return false;
        }
    }
    true
}

fn parse_int_sort_key(who: &str) -> Result<SortKey, TriggerError> {
    let trimmed = who.trim();
    if !trimmed.is_ascii() {
        return Err(TriggerError::UnsupportedIntOrderKey(who.to_string()));
    }
    if let Ok(small) = trimmed.parse::<i64>() {
        return Ok(SortKey::Int(IntVal::Small(small)));
    }
    if !is_valid_python_ascii_int(trimmed) {
        return Err(TriggerError::InvalidIntOrderKey(who.to_string()));
    }
    let clean: String = trimmed.chars().filter(|&c| c != '_').collect();
    if let Ok(small) = clean.parse::<i64>() {
        return Ok(SortKey::Int(IntVal::Small(small)));
    }
    if let Ok(big) = BigInt::from_str(&clean) {
        return Ok(SortKey::Int(IntVal::from_bigint(big)));
    }
    Err(TriggerError::InvalidIntOrderKey(who.to_string()))
}

/// Pure-Rust three-table lazy read-tracked event trigger engine.
///
/// Mirrors `Script/Kernel/triggers.py::TriggerTracker`:
/// 1. `deps`: `CheckId -> HashSet<Slot>` (last read slots per check)
/// 2. `subs`: `Slot -> HashSet<CheckId>` (reverse subscription index with sub-slot groups)
/// 3. `candidates` + `heap`: unified priority queue with lazy versioning and compaction
#[derive(Clone, Debug, Default)]
pub struct TriggerTrackerCore {
    deps: FxMap<CheckId, FxSet<Slot>>,
    subs: FxMap<Slot, FxSet<CheckId>>,
    sub_slots: FxMap<Arc<str>, FxSet<Slot>>,
    index_sub_slots: FxMap<Arc<str>, FxSet<Slot>>,
    char_key_subs: FxMap<Arc<str>, usize>,
    char_all_subs: usize,
    candidates: FxMap<CheckId, u64>,
    heap: BinaryHeap<Reverse<HeapEntry>>,
    always: FxSet<CheckId>,
    configs: Vec<EventConfig>,
    per_protagonist: Vec<usize>,
    external_keys: FxMap<(usize, Arc<str>), SortKey>,
    seq: u64,
    empty_str: Arc<str>,
}

impl TriggerTrackerCore {
    pub fn new() -> Self {
        Self {
            empty_str: Arc::from(""),
            ..Self::default()
        }
    }

    pub fn invalidate(&mut self) {
        self.deps.clear();
        self.subs.clear();
        self.sub_slots.clear();
        self.index_sub_slots.clear();
        self.char_key_subs.clear();
        self.char_all_subs = 0;
        self.candidates.clear();
        self.heap.clear();
        self.always.clear();
        self.configs.clear();
        self.per_protagonist.clear();
        self.external_keys.clear();
        self.seq = 0;
    }

    pub fn candidate_count(&self) -> usize {
        self.candidates.len()
    }

    pub fn has_char_all_subs(&self) -> bool {
        self.char_all_subs > 0
    }

    pub fn is_char_key_watched(&self, key: &str) -> bool {
        self.char_key_subs.contains_key(key)
    }

    pub fn heap_len(&self) -> usize {
        self.heap.len()
    }

    pub fn deps(&self) -> &FxMap<CheckId, FxSet<Slot>> {
        &self.deps
    }

    pub fn subs(&self) -> &FxMap<Slot, FxSet<CheckId>> {
        &self.subs
    }

    pub fn sub_slots(&self) -> &FxMap<Arc<str>, FxSet<Slot>> {
        &self.sub_slots
    }

    pub fn index_sub_slots(&self) -> &FxMap<Arc<str>, FxSet<Slot>> {
        &self.index_sub_slots
    }

    pub fn always_checks(&self) -> &FxSet<CheckId> {
        &self.always
    }

    pub fn candidates(&self) -> &FxMap<CheckId, u64> {
        &self.candidates
    }

    pub fn set_external_sort_key(
        &mut self,
        event_idx: usize,
        who: impl Into<Arc<str>>,
        key: SortKey,
    ) -> Result<(), TriggerError> {
        let who_arc: Arc<str> = who.into();
        for ((idx, existing_who), existing_key) in &self.external_keys {
            if *idx == event_idx && existing_who != &who_arc && !existing_key.is_compatible(&key) {
                return Err(TriggerError::IncompatibleSortKey { event_idx });
            }
        }
        self.external_keys.insert((event_idx, who_arc), key);
        Ok(())
    }

    fn resolve_sort_key(&self, event_idx: usize, who: Option<&Arc<str>>) -> Result<SortKey, TriggerError> {
        let Some(who_arc) = who else {
            return Ok(SortKey::Global);
        };
        let cfg = self
            .configs
            .get(event_idx)
            .ok_or(TriggerError::InvalidEventIndex(event_idx))?;
        match cfg.order_mode {
            OrderMode::Global => Ok(SortKey::Global),
            OrderMode::Lex => Ok(SortKey::Str(who_arc.clone())),
            OrderMode::Int => parse_int_sort_key(who_arc.as_ref()),
            OrderMode::External => self
                .external_keys
                .get(&(event_idx, who_arc.clone()))
                .cloned()
                .ok_or_else(|| TriggerError::MissingExternalSortKey {
                    event_idx,
                    who: who_arc.to_string(),
                }),
        }
    }

    /// Rebuild all tables from explicit event configurations and current roster.
    pub fn rebuild_configured<W, I>(
        &mut self,
        configs: Vec<EventConfig>,
        whos: I,
        external_keys: HashMap<(usize, Arc<str>), SortKey>,
    ) -> Result<(), TriggerError>
    where
        W: Into<Arc<str>>,
        I: IntoIterator<Item = W>,
    {
        self.invalidate();
        let roster: Vec<Arc<str>> = whos.into_iter().map(Into::into).collect();
        self.per_protagonist = configs
            .iter()
            .enumerate()
            .filter_map(|(idx, cfg)| {
                if cfg.scope == TriggerEventScope::PerProtagonist {
                    Some(idx)
                } else {
                    None
                }
            })
            .collect();
        self.configs = configs;
        let mut sample_keys: HashMap<usize, &SortKey> = HashMap::new();
        for ((idx, _), key) in &external_keys {
            if let Some(sample) = sample_keys.get(idx) {
                if !sample.is_compatible(key) {
                    return Err(TriggerError::IncompatibleSortKey { event_idx: *idx });
                }
            } else {
                sample_keys.insert(*idx, key);
            }
        }
        self.external_keys = external_keys.into_iter().collect();

        let mut heap_vec: Vec<Reverse<HeapEntry>> = Vec::new();
        self.seq = 1;
        for (idx, cfg) in self.configs.iter().enumerate() {
            let prio = Reverse(cfg.priority.clone());
            match cfg.scope {
                TriggerEventScope::Global => {
                    let cid = CheckId::global(idx);
                    self.candidates.insert(cid, 1);
                    heap_vec.push(Reverse(HeapEntry {
                        priority: prio,
                        event_idx: idx,
                        who_is_some: false,
                        sort_key: SortKey::Global,
                        who_str: self.empty_str.clone(),
                        version: 1,
                    }));
                }
                TriggerEventScope::PerProtagonist => {
                    for who in &roster {
                        let sk = self.resolve_sort_key(idx, Some(who))?;
                        let cid = CheckId::per_protagonist(idx, who.clone());
                        self.candidates.insert(cid, 1);
                        heap_vec.push(Reverse(HeapEntry {
                            priority: prio.clone(),
                            event_idx: idx,
                            who_is_some: true,
                            sort_key: sk,
                            who_str: who.clone(),
                            version: 1,
                        }));
                    }
                }
            }
        }
        self.heap = BinaryHeap::from(heap_vec);
        Ok(())
    }

    /// Convenience rebuild taking `event_count`, global indices, per-protagonist indices (lex order), and roster.
    pub fn rebuild<W, I>(
        &mut self,
        event_count: usize,
        global_events: &[usize],
        char_events: &[usize],
        whos: I,
    ) -> Result<(), TriggerError>
    where
        W: Into<Arc<str>>,
        I: IntoIterator<Item = W>,
    {
        let mut configs = vec![
            EventConfig {
                scope: TriggerEventScope::Global,
                order_mode: OrderMode::Global,
                priority: IntVal::Small(0),
            };
            event_count
        ];
        for &idx in global_events {
            if idx >= event_count {
                return Err(TriggerError::InvalidEventIndex(idx));
            }
            configs[idx] = EventConfig {
                scope: TriggerEventScope::Global,
                order_mode: OrderMode::Global,
                priority: IntVal::Small(0),
            };
        }
        for &idx in char_events {
            if idx >= event_count {
                return Err(TriggerError::InvalidEventIndex(idx));
            }
            configs[idx] = EventConfig {
                scope: TriggerEventScope::PerProtagonist,
                order_mode: OrderMode::Lex,
                priority: IntVal::Small(0),
            };
        }
        self.rebuild_configured(configs, whos, HashMap::new())
    }

    pub fn enqueue(&mut self, check_id: CheckId) -> Result<(), TriggerError> {
        if self.candidates.contains_key(&check_id) {
            return Ok(());
        }
        let priority = self
            .configs
            .get(check_id.event_idx)
            .ok_or(TriggerError::InvalidEventIndex(check_id.event_idx))?
            .priority
            .clone();
        let sort_key = self.resolve_sort_key(check_id.event_idx, check_id.who.as_ref())?;
        self.seq = self.seq.wrapping_add(1);
        if self.seq == 0 {
            self.seq = 1;
            self.compact_heap()?;
            self.seq = 2;
        }
        let ver = self.seq;
        let who_is_some = check_id.who.is_some();
        let who_str = check_id
            .who
            .clone()
            .unwrap_or_else(|| self.empty_str.clone());
        let event_idx = check_id.event_idx;
        self.candidates.insert(check_id, ver);
        self.heap.push(Reverse(HeapEntry {
            priority: Reverse(priority),
            event_idx,
            who_is_some,
            sort_key,
            who_str,
            version: ver,
        }));
        Ok(())
    }

    pub fn discard_candidate(&mut self, check_id: &CheckId) {
        self.candidates.remove(check_id);
    }

    pub fn enqueue_always(&mut self) -> Result<(), TriggerError> {
        if self.always.is_empty() {
            return Ok(());
        }
        let items: Vec<CheckId> = self.always.iter().cloned().collect();
        for cid in items {
            self.enqueue(cid)?;
        }
        Ok(())
    }

    pub fn pop_candidate(&mut self) -> Option<CheckId> {
        while let Some(Reverse(entry)) = self.heap.pop() {
            let cid = CheckId {
                event_idx: entry.event_idx,
                who: if entry.who_is_some {
                    Some(entry.who_str)
                } else {
                    None
                },
            };
            if self.candidates.get(&cid) == Some(&entry.version) {
                self.candidates.remove(&cid);
                return Some(cid);
            }
        }
        None
    }

    fn compact_heap(&mut self) -> Result<(), TriggerError> {
        let mut heap_vec: Vec<Reverse<HeapEntry>> = Vec::with_capacity(self.candidates.len());
        let mut keys: Vec<CheckId> = self.candidates.keys().cloned().collect();
        self.seq = 1;
        for cid in keys.drain(..) {
            let priority = self
                .configs
                .get(cid.event_idx)
                .ok_or(TriggerError::InvalidEventIndex(cid.event_idx))?
                .priority
                .clone();
            let sk = self.resolve_sort_key(cid.event_idx, cid.who.as_ref())?;
            let who_is_some = cid.who.is_some();
            let who_str = cid.who.clone().unwrap_or_else(|| self.empty_str.clone());
            let event_idx = cid.event_idx;
            self.candidates.insert(cid, 1);
            heap_vec.push(Reverse(HeapEntry {
                priority: Reverse(priority),
                event_idx,
                who_is_some,
                sort_key: sk,
                who_str,
                version: 1,
            }));
        }
        self.heap = BinaryHeap::from(heap_vec);
        Ok(())
    }

    pub fn maybe_compact(&mut self) -> Result<(), TriggerError> {
        let limit = std::cmp::max(64, self.candidates.len().saturating_mul(4));
        if self.heap.len() > limit {
            self.compact_heap()?;
        }
        Ok(())
    }

    pub fn mark_slot(&mut self, slot: &Slot) -> Result<(), TriggerError> {
        let Some(bucket) = self.subs.get(slot) else {
            return Ok(());
        };
        if bucket.is_empty() {
            return Ok(());
        }
        let to_enqueue: Vec<CheckId> = bucket.iter().cloned().collect();
        for cid in to_enqueue {
            self.enqueue(cid)?;
        }
        Ok(())
    }

    pub fn mark_slots<'a, I>(&mut self, slots: I) -> Result<(), TriggerError>
    where
        I: IntoIterator<Item = &'a Slot>,
    {
        for slot in slots {
            self.mark_slot(slot)?;
        }
        Ok(())
    }

    fn unsub_slot(&mut self, slot: &Slot, check_id: &CheckId) {
        let remove_bucket = match self.subs.get_mut(slot) {
            Some(bucket) => {
                bucket.remove(check_id);
                bucket.is_empty()
            }
            None => false,
        };
        if remove_bucket {
            self.subs.remove(slot);
            match slot {
                Slot::GlobalSub(key, _) => {
                    let remove_group = match self.sub_slots.get_mut(key) {
                        Some(group) => {
                            group.remove(slot);
                            group.is_empty()
                        }
                        None => false,
                    };
                    if remove_group {
                        self.sub_slots.remove(key);
                    }
                }
                Slot::IndexSub(key, _) => {
                    let remove_group = match self.index_sub_slots.get_mut(key) {
                        Some(group) => {
                            group.remove(slot);
                            group.is_empty()
                        }
                        None => false,
                    };
                    if remove_group {
                        self.index_sub_slots.remove(key);
                    }
                }
                Slot::Char(_, key) => {
                    let remove_key = match self.char_key_subs.get_mut(key) {
                        Some(cnt) => {
                            *cnt = cnt.saturating_sub(1);
                            *cnt == 0
                        }
                        None => false,
                    };
                    if remove_key {
                        self.char_key_subs.remove(key);
                    }
                }
                Slot::CharAll(_) => {
                    self.char_all_subs = self.char_all_subs.saturating_sub(1);
                }
                _ => {}
            }
        }
    }

    fn drop_check_inner(&mut self, check_id: &CheckId, keep_external_key: bool) {
        self.candidates.remove(check_id);
        self.always.remove(check_id);
        if !keep_external_key {
            if let Some(who) = &check_id.who {
                self.external_keys.remove(&(check_id.event_idx, who.clone()));
            }
        }
        if let Some(old) = self.deps.remove(check_id) {
            for slot in &old {
                self.unsub_slot(slot, check_id);
            }
        }
    }

    pub fn drop_check(&mut self, check_id: &CheckId) {
        self.drop_check_inner(check_id, false);
    }

    pub fn update_deps<I>(&mut self, check_id: CheckId, new_slots: I) -> Result<(), TriggerError>
    where
        I: IntoIterator<Item = Slot>,
    {
        let scope = self
            .configs
            .get(check_id.event_idx)
            .map(|c| c.scope)
            .ok_or(TriggerError::InvalidEventIndex(check_id.event_idx))?;

        let mut new_reads: FxSet<Slot> = new_slots.into_iter().collect();
        let untracked = new_reads.contains(&Slot::Untracked);
        if untracked || (scope == TriggerEventScope::Global && new_reads.is_empty()) {
            self.always.insert(check_id.clone());
            if untracked {
                new_reads.clear();
            }
        } else {
            self.always.remove(&check_id);
        }

        if let Some(old) = self.deps.get(&check_id) {
            if *old == new_reads {
                return Ok(());
            }
        }

        let old_opt = self.deps.remove(&check_id);
        if let Some(old) = &old_opt {
            for slot in old {
                if !new_reads.contains(slot) {
                    self.unsub_slot(slot, &check_id);
                }
            }
        }

        for slot in &new_reads {
            if old_opt.as_ref().is_some_and(|old| old.contains(slot)) {
                continue;
            }
            let newly_created = !self.subs.contains_key(slot);
            self.subs
                .entry(slot.clone())
                .or_default()
                .insert(check_id.clone());
            if newly_created {
                match slot {
                    Slot::GlobalSub(key, _) => {
                        self.sub_slots
                            .entry(key.clone())
                            .or_default()
                            .insert(slot.clone());
                    }
                    Slot::IndexSub(key, _) => {
                        self.index_sub_slots
                            .entry(key.clone())
                            .or_default()
                            .insert(slot.clone());
                    }
                    Slot::Char(_, key) => {
                        *self.char_key_subs.entry(key.clone()).or_insert(0) += 1;
                    }
                    Slot::CharAll(_) => {
                        self.char_all_subs += 1;
                    }
                    _ => {}
                }
            }
        }

        self.deps.insert(check_id, new_reads);
        Ok(())
    }

    pub fn on_clock_change(&mut self) -> Result<(), TriggerError> {
        self.mark_slot(&Slot::Clock)
    }

    pub fn on_action_change(
        &mut self,
        who: impl Into<Arc<str>>,
        prev_exists: bool,
        next_exists: bool,
    ) -> Result<(), TriggerError> {
        let who_arc: Arc<str> = who.into();
        self.mark_slot(&Slot::CharAction(who_arc.clone()))?;
        if prev_exists != next_exists {
            self.apply_delta_with_roster(
                &[],
                &[(who_arc, prev_exists, next_exists)],
                false,
            )?;
        }
        Ok(())
    }

    /// Apply a delta of changed slots, roster transitions `(who, existed_before, exists_after)`,
    /// and optional clock change with full coarse-to-fine and fine-to-coarse invalidation rules.
    pub fn apply_delta_with_roster(
        &mut self,
        changed_slots: &[Slot],
        roster_changes: &[(Arc<str>, bool, bool)],
        clock_changed: bool,
    ) -> Result<(), TriggerError> {
        if clock_changed {
            self.mark_slot(&Slot::Clock)?;
        }
        let mut global_dirty = false;
        let mut index_dirty = false;
        let track_char_all = self.char_all_subs > 0;
        let mut char_all_dirty: FxSet<Arc<str>> = FxSet::default();

        for slot in changed_slots {
            match slot {
                Slot::Char(who, key) => {
                    if self.char_key_subs.contains_key(key) {
                        self.mark_slot(slot)?;
                    }
                    if track_char_all {
                        char_all_dirty.insert(who.clone());
                    }
                    continue;
                }
                _ => {
                    self.mark_slot(slot)?;
                }
            }
            match slot {
                Slot::Global(key) => {
                    global_dirty = true;
                    self.mark_slot(&Slot::GlobalPresent(key.clone()))?;
                    if let Some(group) = self.sub_slots.get(key) {
                        let subs: Vec<Slot> = group.iter().cloned().collect();
                        for sub_slot in &subs {
                            self.mark_slot(sub_slot)?;
                        }
                    }
                }
                Slot::GlobalSub(key, _) => {
                    global_dirty = true;
                    self.mark_slot(&Slot::Global(key.clone()))?;
                }
                Slot::Index(key) => {
                    index_dirty = true;
                    self.mark_slot(&Slot::IndexPresent(key.clone()))?;
                    if let Some(group) = self.index_sub_slots.get(key) {
                        let subs: Vec<Slot> = group.iter().cloned().collect();
                        for sub_slot in &subs {
                            self.mark_slot(sub_slot)?;
                        }
                    }
                }
                Slot::IndexSub(key, _) => {
                    index_dirty = true;
                    self.mark_slot(&Slot::Index(key.clone()))?;
                }
                _ => {}
            }
        }

        if global_dirty {
            self.mark_slot(&Slot::GlobalAll)?;
        }
        if index_dirty {
            self.mark_slot(&Slot::IndexAll)?;
        }
        for who in char_all_dirty {
            self.mark_slot(&Slot::CharAll(who))?;
        }

        if !roster_changes.is_empty() {
            self.mark_slot(&Slot::Roster)?;
            let per_p = self.per_protagonist.clone();
            for (who, existed_before, exists_after) in roster_changes {
                self.mark_slot(&Slot::CharExists(who.clone()))?;
                self.mark_slot(&Slot::CharAction(who.clone()))?;
                self.mark_slot(&Slot::CharAll(who.clone()))?;
                if *existed_before {
                    for &idx in &per_p {
                        self.drop_check_inner(
                            &CheckId::per_protagonist(idx, who.clone()),
                            *exists_after,
                        );
                    }
                }
                if *exists_after {
                    for &idx in &per_p {
                        self.enqueue(CheckId::per_protagonist(idx, who.clone()))?;
                    }
                }
            }
        }

        self.maybe_compact()
    }

    /// Apply a delta given changed slots, added characters, removed characters, and clock flag.
    pub fn apply_delta<W1, W2, A, R>(
        &mut self,
        changed_slots: &[Slot],
        added_whos: A,
        removed_whos: R,
        clock_changed: bool,
    ) -> Result<(), TriggerError>
    where
        W1: Into<Arc<str>>,
        W2: Into<Arc<str>>,
        A: IntoIterator<Item = W1>,
        R: IntoIterator<Item = W2>,
    {
        let added: HashSet<Arc<str>> = added_whos.into_iter().map(Into::into).collect();
        let removed: HashSet<Arc<str>> = removed_whos.into_iter().map(Into::into).collect();
        let mut all_whos: Vec<Arc<str>> = Vec::new();
        let mut seen: HashSet<Arc<str>> = HashSet::new();
        for w in removed.iter().chain(added.iter()) {
            if seen.insert(w.clone()) {
                all_whos.push(w.clone());
            }
        }
        let roster_changes: Vec<(Arc<str>, bool, bool)> = all_whos
            .into_iter()
            .map(|w| {
                let in_before = removed.contains(&w);
                let in_after = added.contains(&w);
                (w, in_before, in_after)
            })
            .collect();
        self.apply_delta_with_roster(changed_slots, &roster_changes, clock_changed)
    }

    /// Update dependencies and candidate status after an event has fired and been re-evaluated.
    pub fn after_fire<I>(
        &mut self,
        check_id: CheckId,
        still_firing: bool,
        post_reads: I,
    ) -> Result<(), TriggerError>
    where
        I: IntoIterator<Item = Slot>,
    {
        self.update_deps(check_id.clone(), post_reads)?;
        if still_firing {
            self.enqueue(check_id)?;
        } else {
            self.discard_candidate(&check_id);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn priority_ordering_global_int_and_lex() {
        let mut tracker = TriggerTrackerCore::new();
        tracker
            .rebuild_configured(
                vec![
                    EventConfig {
                        scope: TriggerEventScope::PerProtagonist,
                        order_mode: OrderMode::Int,
                        priority: IntVal::Small(0),
                    },
                    EventConfig {
                        scope: TriggerEventScope::PerProtagonist,
                        order_mode: OrderMode::Lex,
                        priority: IntVal::Small(0),
                    },
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: IntVal::Small(0),
                    },
                ],
                ["10", "2"],
                HashMap::new(),
            )
            .unwrap();

        let mut popped = Vec::new();
        while let Some(cid) = tracker.pop_candidate() {
            popped.push((cid.event_idx, cid.who.map(|w| w.to_string())));
        }
        assert_eq!(
            popped,
            vec![
                (0, Some("2".to_string())),
                (0, Some("10".to_string())),
                (1, Some("10".to_string())),
                (1, Some("2".to_string())),
                (2, None),
            ]
        );
    }

    #[test]
    fn coarse_and_fine_slot_invalidation_and_cleanup() {
        let mut tracker = TriggerTrackerCore::new();
        tracker.rebuild(2, &[0], &[1], ["a", "b"]).unwrap();

        while let Some(cid) = tracker.pop_candidate() {
            match (cid.event_idx, cid.who.as_deref()) {
                (0, None) => tracker
                    .update_deps(cid, [Slot::global("idx"), Slot::IndexAll])
                    .unwrap(),
                (1, Some("a")) => tracker
                    .update_deps(
                        cid,
                        [
                            Slot::global_sub("idx", "r1"),
                            Slot::char_key("a", "hp"),
                        ],
                    )
                    .unwrap(),
                (1, Some("b")) => tracker
                    .update_deps(
                        cid,
                        [Slot::index_sub("by_room", "r2"), Slot::char_all("b")],
                    )
                    .unwrap(),
                _ => unreachable!(),
            }
        }

        // Fine write on ("gs", "idx", "r1") wakes (1, "a") AND coarse global watcher (0, None).
        tracker
            .apply_delta(
                &[Slot::global_sub("idx", "r1")],
                Vec::<&str>::new(),
                Vec::<&str>::new(),
                false,
            )
            .unwrap();
        assert_eq!(tracker.pop_candidate(), Some(CheckId::global(0)));
        assert_eq!(
            tracker.pop_candidate(),
            Some(CheckId::per_protagonist(1, "a"))
        );
        assert_eq!(tracker.pop_candidate(), None);

        // Coarse write on ("g", "idx") wakes sub-slot watcher (1, "a") too.
        tracker
            .apply_delta(
                &[Slot::global("idx")],
                Vec::<&str>::new(),
                Vec::<&str>::new(),
                false,
            )
            .unwrap();
        assert_eq!(tracker.pop_candidate(), Some(CheckId::global(0)));
        assert_eq!(
            tracker.pop_candidate(),
            Some(CheckId::per_protagonist(1, "a"))
        );
        assert_eq!(tracker.pop_candidate(), None);

        // Char key write on ("c", "b", "x") wakes char_all("b").
        tracker
            .apply_delta(
                &[Slot::char_key("b", "x")],
                Vec::<&str>::new(),
                Vec::<&str>::new(),
                false,
            )
            .unwrap();
        assert_eq!(
            tracker.pop_candidate(),
            Some(CheckId::per_protagonist(1, "b"))
        );
        assert_eq!(tracker.pop_candidate(), None);

        // IndexSub write wakes IndexAll and exact IndexSub watcher.
        tracker
            .apply_delta(
                &[Slot::index_sub("by_room", "r2")],
                Vec::<&str>::new(),
                Vec::<&str>::new(),
                false,
            )
            .unwrap();
        assert_eq!(tracker.pop_candidate(), Some(CheckId::global(0)));
        assert_eq!(
            tracker.pop_candidate(),
            Some(CheckId::per_protagonist(1, "b"))
        );
        assert_eq!(tracker.pop_candidate(), None);

        // Removing character "a" cleans up sub_slots and subs completely.
        tracker
            .apply_delta(&[], Vec::<&str>::new(), ["a"], false)
            .unwrap();
        assert!(!tracker.sub_slots().contains_key("idx"));
        assert!(!tracker.subs().contains_key(&Slot::global_sub("idx", "r1")));
    }

    #[test]
    fn untracked_and_empty_global_enter_always_and_recover() {
        let mut tracker = TriggerTrackerCore::new();
        tracker.rebuild(2, &[0], &[1], ["a"]).unwrap();
        let g = tracker.pop_candidate().unwrap();
        let p = tracker.pop_candidate().unwrap();

        tracker.update_deps(g.clone(), []).unwrap();
        tracker
            .update_deps(p.clone(), [Slot::Untracked, Slot::char_key("a", "hp")])
            .unwrap();
        assert!(tracker.always_checks().contains(&g));
        assert!(tracker.always_checks().contains(&p));
        assert!(tracker.subs().is_empty());

        tracker.enqueue_always().unwrap();
        assert_eq!(tracker.pop_candidate(), Some(g.clone()));
        assert_eq!(tracker.pop_candidate(), Some(p.clone()));

        // Recovering to tracked slot removes from `always`.
        tracker
            .update_deps(p.clone(), [Slot::char_key("a", "hp")])
            .unwrap();
        assert!(!tracker.always_checks().contains(&p));
    }

    #[test]
    fn compaction_shrinks_stale_heap_entries() {
        let mut tracker = TriggerTrackerCore::new();
        tracker.rebuild(1, &[0], &[], Vec::<&str>::new()).unwrap();
        let g = CheckId::global(0);
        for _ in 0..80 {
            tracker.discard_candidate(&g);
            tracker.enqueue(g.clone()).unwrap();
            tracker.maybe_compact().unwrap();
        }
        assert!(tracker.heap_len() <= 64);
        assert_eq!(tracker.pop_candidate(), Some(g));
        assert_eq!(tracker.pop_candidate(), None);
    }

    #[test]
    fn roster_replace_in_same_batch_preserves_external_sort_key() {
        let mut tracker = TriggerTrackerCore::new();
        let configs = vec![EventConfig {
            scope: TriggerEventScope::PerProtagonist,
            order_mode: OrderMode::External,
            priority: IntVal::Small(0),
        }];
        let mut ext = HashMap::new();
        ext.insert((0, Arc::from("a")), SortKey::Int(IntVal::Small(1)));
        tracker.rebuild_configured(configs, ["a"], ext).unwrap();
        let _ = tracker.pop_candidate();

        tracker
            .set_external_sort_key(0, "a", SortKey::Int(IntVal::Small(2)))
            .unwrap();
        tracker
            .apply_delta_with_roster(&[], &[(Arc::from("a"), true, true)], false)
            .unwrap();
        assert_eq!(
            tracker.pop_candidate(),
            Some(CheckId::per_protagonist(0, "a"))
        );
    }

    #[test]
    fn sort_key_compatibility_and_strict_int_parsing() {
        let mut tracker = TriggerTrackerCore::new();
        let configs = vec![EventConfig {
            scope: TriggerEventScope::PerProtagonist,
            order_mode: OrderMode::External,
            priority: IntVal::Small(0),
        }];
        let mut ext = HashMap::new();
        ext.insert((0, Arc::from("a")), SortKey::Int(IntVal::Small(1)));
        tracker.rebuild_configured(configs, ["a"], ext).unwrap();
        assert!(matches!(
            tracker.set_external_sort_key(0, "b", SortKey::Str(Arc::from("x"))),
            Err(TriggerError::IncompatibleSortKey { event_idx: 0 })
        ));

        assert!(matches!(
            parse_int_sort_key("1_000"),
            Ok(SortKey::Int(IntVal::Small(1000)))
        ));
        assert!(matches!(
            parse_int_sort_key("1_"),
            Err(TriggerError::InvalidIntOrderKey(_))
        ));
        assert!(matches!(
            parse_int_sort_key("_1"),
            Err(TriggerError::InvalidIntOrderKey(_))
        ));
        assert!(matches!(
            parse_int_sort_key("1__0"),
            Err(TriggerError::InvalidIntOrderKey(_))
        ));
        assert!(matches!(
            parse_int_sort_key("\u{ff11}\u{ff10}"),
            Err(TriggerError::UnsupportedIntOrderKey(_))
        ));
    }

    #[test]
    fn static_priority_bands_extreme_ints_and_re_enqueue_preemption() {
        let mut tracker = TriggerTrackerCore::new();
        let huge = IntVal::from_bigint(BigInt::from(10u64).pow(30));
        let neg_huge = IntVal::from_bigint(-BigInt::from(10u64).pow(30));
        tracker
            .rebuild_configured(
                vec![
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: neg_huge,
                    },
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: IntVal::Small(i64::MIN),
                    },
                    EventConfig {
                        scope: TriggerEventScope::PerProtagonist,
                        order_mode: OrderMode::Lex,
                        priority: IntVal::Small(0),
                    },
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: IntVal::Small(0),
                    },
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: IntVal::Small(100),
                    },
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: IntVal::Small(i64::MAX),
                    },
                    EventConfig {
                        scope: TriggerEventScope::Global,
                        order_mode: OrderMode::Global,
                        priority: huge,
                    },
                ],
                ["b", "a"],
                HashMap::new(),
            )
            .unwrap();

        // Highest priority pops first; re-enqueueing it preempts all lower bands.
        assert_eq!(tracker.pop_candidate(), Some(CheckId::global(6)));
        tracker
            .after_fire(CheckId::global(6), true, [Slot::global("x")])
            .unwrap();
        assert_eq!(tracker.pop_candidate(), Some(CheckId::global(6)));

        let mut rest = Vec::new();
        while let Some(cid) = tracker.pop_candidate() {
            rest.push((cid.event_idx, cid.who.map(|w| w.to_string())));
        }
        assert_eq!(
            rest,
            vec![
                (5, None),
                (4, None),
                (2, Some("a".to_string())),
                (2, Some("b".to_string())),
                (3, None),
                (1, None),
                (0, None),
            ]
        );
    }
}
