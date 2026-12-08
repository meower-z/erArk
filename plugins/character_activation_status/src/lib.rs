use std::cmp::Ordering;
use std::collections::HashSet;
use std::fmt;
use std::sync::Arc;

use erark_core::{
    Action, ActionStatus, GameState, MapUpdateOp, PersistentMap, StateBatch, StateError, Value,
    apply_map_updates_with_base,
};

/// Global `GameState.data` key storing hibernated characters' frozen data maps.
pub const OFFSTAGE_KEY: &str = "character_activation_status.offstage";

/// Runtime derived index key in `GameState.index` caching sorted active character keys.
pub const ACTIVE_INDEX_KEY: &str = "character_activation_status.active_index";

/// Built-in kernel idle action id used when restoring a character in Rust tests/helpers.
pub const KERNEL_IDLE_ACTION: &str = "kernel.Idle";

/// Activation state of a character within a single `GameState` snapshot.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ActivationStatus {
    /// Character is active in `GameState.characters`.
    Active,
    /// Character is frozen in `GameState.data[OFFSTAGE_KEY]`.
    Hibernated,
    /// Character does not exist in either table.
    Absent,
}

/// Errors raised when activation invariants or transition preconditions are violated.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ActivationError {
    SingleLocationViolation(String),
    CharacterNotFound(String),
    InvalidOffstageArchive(String),
    StateValueMismatch { who: String, key: String },
    CharacterAlreadyExists(String),
    CharacterNotHibernated(String),
    InvalidCharacterKey,
    KernelState(StateError),
}

impl fmt::Display for ActivationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::SingleLocationViolation(who) => write!(
                f,
                "character {who:?} exists in both active table and offstage archive"
            ),
            Self::CharacterNotFound(who) => write!(f, "character {who:?} does not exist"),
            Self::InvalidOffstageArchive(msg) => write!(f, "invalid offstage archive: {msg}"),
            Self::StateValueMismatch { who, key } => {
                write!(f, "offstage field {key:?} of {who:?} does not match expected old value")
            }
            Self::CharacterAlreadyExists(who) => {
                write!(f, "character {who:?} already exists in offstage archive")
            }
            Self::CharacterNotHibernated(who) => {
                write!(f, "character {who:?} is not in offstage archive")
            }
            Self::InvalidCharacterKey => write!(f, "character key must be non-empty"),
            Self::KernelState(err) => write!(f, "{err}"),
        }
    }
}

impl std::error::Error for ActivationError {}

impl From<StateError> for ActivationError {
    fn from(err: StateError) -> Self {
        Self::KernelState(err)
    }
}

/// Pure Rust representation of immutable kernel effects emitted by activation helpers.
#[derive(Clone, Debug, PartialEq)]
pub enum KernelEffect {
    AddCharacter {
        who: Arc<str>,
        data: PersistentMap,
    },
    RemoveCharacter {
        who: Arc<str>,
    },
    StateChange {
        who: Option<Arc<str>>,
        key: Arc<str>,
        old: Value,
        new: Value,
    },
    Change {
        who: Option<Arc<str>>,
        key: Arc<str>,
        op: Arc<str>,
        operand: Value,
        reason: Value,
    },
}

fn is_ascii_digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}

/// Canonical total order for character keys: ASCII non-negative decimal strings sort
/// numerically ahead of non-numeric keys, with exact lexicographical tie-breaking.
pub fn cmp_character_key(a: &str, b: &str) -> Ordering {
    let a_num = is_ascii_digits(a);
    let b_num = is_ascii_digits(b);
    match (a_num, b_num) {
        (true, false) => Ordering::Less,
        (false, true) => Ordering::Greater,
        (false, false) => a.cmp(b),
        (true, true) => {
            let ta = a.trim_start_matches('0');
            let tb = b.trim_start_matches('0');
            ta.len()
                .cmp(&tb.len())
                .then_with(|| ta.cmp(tb))
                .then_with(|| a.cmp(b))
        }
    }
}

/// Deduplicate and sort character keys in canonical ascending order.
pub fn sort_character_keys<I, S>(keys: I) -> Vec<String>
where
    I: IntoIterator<Item = S>,
    S: Into<String>,
{
    let mut out: Vec<String> = keys.into_iter().map(Into::into).collect();
    out.sort_unstable_by(|a, b| cmp_character_key(a, b));
    out.dedup();
    out
}

/// Incrementally update a canonically sorted active character list with added/removed keys.
///
/// Uses O(log N) binary search for single-entry additions or removals (the common case for
/// `activate` / `hibernate`) and linear-merge + sort for multi-character batches.
pub fn apply_active_delta(base: &[String], added: &[String], removed: &[String]) -> Vec<String> {
    if added.is_empty() && removed.is_empty() {
        return base.to_vec();
    }
    if added.len() == 1 && removed.is_empty() {
        let key = &added[0];
        return match base.binary_search_by(|probe| cmp_character_key(probe, key)) {
            Ok(_) => base.to_vec(),
            Err(pos) => {
                let mut out = Vec::with_capacity(base.len() + 1);
                out.extend_from_slice(&base[..pos]);
                out.push(key.clone());
                out.extend_from_slice(&base[pos..]);
                out
            }
        };
    }
    if removed.len() == 1 && added.is_empty() {
        let key = &removed[0];
        return match base.binary_search_by(|probe| cmp_character_key(probe, key)) {
            Err(_) => base.to_vec(),
            Ok(pos) => {
                let mut out = Vec::with_capacity(base.len() - 1);
                out.extend_from_slice(&base[..pos]);
                out.extend_from_slice(&base[pos + 1..]);
                out
            }
        };
    }

    let remove_set: HashSet<&str> = removed.iter().map(String::as_str).collect();
    let mut out: Vec<String> = base
        .iter()
        .filter(|k| !remove_set.contains(k.as_str()))
        .cloned()
        .collect();
    if !added.is_empty() {
        let mut existing: HashSet<String> = out.iter().cloned().collect();
        let mut grew = false;
        for key in added {
            if !remove_set.contains(key.as_str()) && existing.insert(key.clone()) {
                out.push(key.clone());
                grew = true;
            }
        }
        if grew {
            out.sort_unstable_by(|a, b| cmp_character_key(a, b));
        }
    }
    out
}

/// Extract and validate the offstage archive `PersistentMap` from `state.data`.
pub fn offstage_archive(state: &GameState) -> Result<PersistentMap, ActivationError> {
    match state.data.get(OFFSTAGE_KEY) {
        None | Some(Value::Null) => Ok(PersistentMap::empty()),
        Some(Value::Map(map)) => Ok(map.clone()),
        Some(_) => Err(ActivationError::InvalidOffstageArchive(
            "archive root must be a map or null".to_string(),
        )),
    }
}

fn archived_entry<'a>(
    archive: &'a PersistentMap,
    who: &str,
) -> Result<Option<&'a PersistentMap>, ActivationError> {
    match archive.get(who) {
        None => Ok(None),
        Some(Value::Map(m)) => Ok(Some(m)),
        Some(_) => Err(ActivationError::InvalidOffstageArchive(format!(
            "entry for {who:?} must be a map"
        ))),
    }
}

/// Return the activation status of `who` in `state`, enforcing the single-location invariant.
pub fn status_of(state: &GameState, who: &str) -> Result<ActivationStatus, ActivationError> {
    if who.is_empty() {
        return Err(ActivationError::InvalidCharacterKey);
    }
    let in_active = state.characters.contains_key(who);
    let archive = offstage_archive(state)?;
    let in_offstage = archived_entry(&archive, who)?.is_some();
    match (in_active, in_offstage) {
        (true, true) => Err(ActivationError::SingleLocationViolation(who.to_string())),
        (true, false) => Ok(ActivationStatus::Active),
        (false, true) => Ok(ActivationStatus::Hibernated),
        (false, false) => Ok(ActivationStatus::Absent),
    }
}

/// Return whether `who` is active in `state.characters`.
pub fn is_active(state: &GameState, who: &str) -> Result<bool, ActivationError> {
    Ok(status_of(state, who)? == ActivationStatus::Active)
}

/// Return whether `who` is hibernated in the offstage archive.
pub fn is_hibernated(state: &GameState, who: &str) -> Result<bool, ActivationError> {
    Ok(status_of(state, who)? == ActivationStatus::Hibernated)
}

/// Return whether `who` exists in either the active table or the offstage archive.
pub fn exists(state: &GameState, who: &str) -> Result<bool, ActivationError> {
    Ok(status_of(state, who)? != ActivationStatus::Absent)
}

/// Verify that no character appears in both `state.characters` and the offstage archive.
pub fn check_single_location_invariant(state: &GameState) -> Result<(), ActivationError> {
    let archive = offstage_archive(state)?;
    for (who, entry) in archive.iter() {
        if !matches!(entry, Value::Map(_)) {
            return Err(ActivationError::InvalidOffstageArchive(format!(
                "entry for {who:?} must be a map"
            )));
        }
        if state.characters.contains_key(who.as_ref()) {
            return Err(ActivationError::SingleLocationViolation(who.to_string()));
        }
    }
    Ok(())
}

/// Read `who`'s data map transparently from either the active table or the offstage archive.
pub fn read_character(state: &GameState, who: &str) -> Result<PersistentMap, ActivationError> {
    match status_of(state, who)? {
        ActivationStatus::Active => Ok(state
            .characters
            .get(who)
            .expect("active character must exist")
            .data
            .clone()),
        ActivationStatus::Hibernated => {
            let archive = offstage_archive(state)?;
            let data = archived_entry(&archive, who)?
                .expect("hibernated character must exist")
                .clone();
            Ok(data)
        }
        ActivationStatus::Absent => Err(ActivationError::CharacterNotFound(who.to_string())),
    }
}

/// Read a single field from `who`'s data map transparently regardless of activation status.
pub fn read_field(
    state: &GameState,
    who: &str,
    key: &str,
) -> Result<Option<Value>, ActivationError> {
    let data = read_character(state, who)?;
    Ok(data.get(key).cloned())
}

/// Return deterministically ordered active character keys, reading `GameState.index` in O(1)
/// when populated or falling back to sorting `state.characters`.
pub fn active_characters(state: &GameState) -> Vec<String> {
    if let Some(Value::Seq(items)) = state.index.get(ACTIVE_INDEX_KEY) {
        let mut cached = Vec::with_capacity(items.len());
        let mut valid = true;
        for item in items.iter() {
            match item {
                Value::Str(s) => cached.push(s.to_string()),
                _ => {
                    valid = false;
                    break;
                }
            }
        }
        if valid {
            return cached;
        }
    }
    sort_character_keys(state.characters.keys().map(|k| k.to_string()))
}

/// Return deterministically ordered hibernated character keys from the offstage archive.
pub fn hibernated_characters(state: &GameState) -> Result<Vec<String>, ActivationError> {
    let archive = offstage_archive(state)?;
    let mut keys = Vec::with_capacity(archive.len());
    for (who, entry) in archive.iter() {
        if !matches!(entry, Value::Map(_)) {
            return Err(ActivationError::InvalidOffstageArchive(format!(
                "entry for {who:?} must be a map"
            )));
        }
        keys.push(who.to_string());
    }
    Ok(sort_character_keys(keys))
}

fn encode_index_seq(keys: &[String]) -> Value {
    Value::Seq(Arc::from(
        keys.iter()
            .map(|k| Value::Str(Arc::<str>::from(k.as_str())))
            .collect::<Vec<_>>(),
    ))
}

/// Rebuild `GameState.index[ACTIVE_INDEX_KEY]` from `state.characters`.
pub fn rebuild_active_index(state: &GameState) -> GameState {
    let sorted = sort_character_keys(state.characters.keys().map(|k| k.to_string()));
    state.with_index(ACTIVE_INDEX_KEY, encode_index_seq(&sorted))
}

/// Incrementally maintain `GameState.index[ACTIVE_INDEX_KEY]` and check single-location
/// consistency for all characters touched by a commit's roster delta.
pub fn maintain_active_index(
    state: &GameState,
    roster_touched: &[String],
) -> Result<GameState, ActivationError> {
    if roster_touched.is_empty() {
        return Ok(state.clone());
    }
    let archive = offstage_archive(state)?;
    let mut added = Vec::new();
    let mut removed = Vec::new();
    for who in roster_touched {
        let in_active = state.characters.contains_key(who.as_str());
        if in_active && archive.contains_key(who.as_str()) {
            return Err(ActivationError::SingleLocationViolation(who.clone()));
        }
        if in_active {
            added.push(who.clone());
        } else {
            removed.push(who.clone());
        }
    }
    let Some(Value::Seq(items)) = state.index.get(ACTIVE_INDEX_KEY) else {
        return Ok(rebuild_active_index(state));
    };
    let mut current = Vec::with_capacity(items.len());
    for item in items.iter() {
        let Value::Str(s) = item else {
            return Ok(rebuild_active_index(state));
        };
        current.push(s.to_string());
    }
    let updated = apply_active_delta(&current, &added, &removed);
    if updated == current {
        return Ok(state.clone());
    }
    Ok(state.with_index(ACTIVE_INDEX_KEY, encode_index_seq(&updated)))
}

/// Produce pure kernel effects to atomically activate a hibernated character.
///
/// Idempotent when `who` is already active (returns empty effects); fails with
/// `CharacterNotFound` when absent or `SingleLocationViolation` on corrupted state.
pub fn activate_effects(state: &GameState, who: &str) -> Result<Vec<KernelEffect>, ActivationError> {
    match status_of(state, who)? {
        ActivationStatus::Active => Ok(Vec::new()),
        ActivationStatus::Hibernated => {
            let archive = offstage_archive(state)?;
            let data = archived_entry(&archive, who)?
                .expect("hibernated character must exist")
                .clone();
            let who_arc = Arc::<str>::from(who);
            Ok(vec![
                KernelEffect::Change {
                    who: None,
                    key: Arc::<str>::from(OFFSTAGE_KEY),
                    op: Arc::<str>::from("unpark"),
                    operand: Value::Str(who_arc.clone()),
                    reason: Value::Null,
                },
                KernelEffect::AddCharacter { who: who_arc, data },
            ])
        }
        ActivationStatus::Absent => Err(ActivationError::CharacterNotFound(who.to_string())),
    }
}

/// Produce pure kernel effects to atomically hibernate an active character.
///
/// Idempotent when `who` is already hibernated (returns empty effects); fails with
/// `CharacterNotFound` when absent or `SingleLocationViolation` on corrupted state.
pub fn hibernate_effects(
    state: &GameState,
    who: &str,
) -> Result<Vec<KernelEffect>, ActivationError> {
    match status_of(state, who)? {
        ActivationStatus::Hibernated => Ok(Vec::new()),
        ActivationStatus::Active => {
            let data = state
                .characters
                .get(who)
                .expect("active character must exist")
                .data
                .clone();
            let who_arc = Arc::<str>::from(who);
            let operand = Value::Seq(Arc::from([Value::Str(who_arc.clone()), Value::Map(data)]));
            Ok(vec![
                KernelEffect::RemoveCharacter { who: who_arc },
                KernelEffect::Change {
                    who: None,
                    key: Arc::<str>::from(OFFSTAGE_KEY),
                    op: Arc::<str>::from("park"),
                    operand,
                    reason: Value::Null,
                },
            ])
        }
        ActivationStatus::Absent => Err(ActivationError::CharacterNotFound(who.to_string())),
    }
}

/// Translate a direct field write on `who` into standard kernel effects targeting either
/// the active character table or the offstage archive without leaking storage layout.
pub fn translate_write_effects(
    state: &GameState,
    who: &str,
    key: &str,
    old: Value,
    new: Value,
) -> Result<Vec<KernelEffect>, ActivationError> {
    let who_arc = Arc::<str>::from(who);
    let key_arc = Arc::<str>::from(key);
    match status_of(state, who)? {
        ActivationStatus::Active => Ok(vec![KernelEffect::StateChange {
            who: Some(who_arc),
            key: key_arc,
            old,
            new,
        }]),
        ActivationStatus::Hibernated => Ok(vec![KernelEffect::Change {
            who: None,
            key: Arc::<str>::from(OFFSTAGE_KEY),
            op: Arc::<str>::from("set_field"),
            operand: Value::Seq(Arc::from([
                Value::Str(who_arc),
                Value::Str(key_arc),
                old,
                new,
            ])),
            reason: Value::Null,
        }]),
        ActivationStatus::Absent => Err(ActivationError::CharacterNotFound(who.to_string())),
    }
}

/// Translate a rule-owned `Change` on `who` into standard kernel effects targeting either
/// the active character table or the offstage archive without leaking storage layout.
pub fn translate_change_effects(
    state: &GameState,
    who: &str,
    key: &str,
    op: &str,
    operand: Value,
    reason: Value,
) -> Result<Vec<KernelEffect>, ActivationError> {
    let who_arc = Arc::<str>::from(who);
    let key_arc = Arc::<str>::from(key);
    let op_arc = Arc::<str>::from(op);
    match status_of(state, who)? {
        ActivationStatus::Active => Ok(vec![KernelEffect::Change {
            who: Some(who_arc),
            key: key_arc,
            op: op_arc,
            operand,
            reason,
        }]),
        ActivationStatus::Hibernated => Ok(vec![KernelEffect::Change {
            who: None,
            key: Arc::<str>::from(OFFSTAGE_KEY),
            op: Arc::<str>::from("apply_change"),
            operand: Value::Seq(Arc::from([
                Value::Str(who_arc),
                Value::Str(key_arc),
                Value::Str(op_arc),
                operand,
                reason,
            ])),
            reason: Value::Null,
        }]),
        ActivationStatus::Absent => Err(ActivationError::CharacterNotFound(who.to_string())),
    }
}

/// Park `who`'s frozen data map into `archive`, enforcing the single-location invariant.
pub fn park_in_archive(
    archive: &PersistentMap,
    is_active: bool,
    who: &str,
    data: PersistentMap,
) -> Result<PersistentMap, ActivationError> {
    if who.is_empty() {
        return Err(ActivationError::InvalidCharacterKey);
    }
    if is_active {
        return Err(ActivationError::SingleLocationViolation(who.to_string()));
    }
    if archive.contains_key(who) {
        return Err(ActivationError::CharacterAlreadyExists(who.to_string()));
    }
    let (updated, _, _) = apply_map_updates_with_base(
        archive,
        true,
        &[(Arc::<str>::from(who), MapUpdateOp::Set(Value::Map(data)))],
    );
    Ok(updated)
}

/// Remove `who` from `archive` and return `(updated_archive, restored_data)`.
pub fn unpark_from_archive(
    archive: &PersistentMap,
    is_active: bool,
    who: &str,
) -> Result<(PersistentMap, PersistentMap), ActivationError> {
    if who.is_empty() {
        return Err(ActivationError::InvalidCharacterKey);
    }
    if is_active {
        return Err(ActivationError::SingleLocationViolation(who.to_string()));
    }
    let Some(restored) = archived_entry(archive, who)?.cloned() else {
        return Err(ActivationError::CharacterNotHibernated(who.to_string()));
    };
    let (updated, _, _) = apply_map_updates_with_base(
        archive,
        true,
        &[(Arc::<str>::from(who), MapUpdateOp::Delete)],
    );
    Ok((updated, restored))
}

/// Validate `old` against `char_data[key]` (missing equals `Value::Null`) and return
/// the updated character `PersistentMap`.
pub fn update_archived_field(
    char_data: &PersistentMap,
    who: &str,
    key: &str,
    old: &Value,
    new: Value,
) -> Result<PersistentMap, ActivationError> {
    let current = char_data.get(key).unwrap_or(&Value::Null);
    if !current.py_eq(old) {
        return Err(ActivationError::StateValueMismatch {
            who: who.to_string(),
            key: key.to_string(),
        });
    }
    Ok(char_data.insert(Arc::<str>::from(key), new))
}

/// Update one field of a hibernated character inside `archive`, enforcing `old` equality
/// and the single-location invariant.
pub fn set_field_in_archive(
    archive: &PersistentMap,
    is_active: bool,
    who: &str,
    key: &str,
    old: &Value,
    new: Value,
) -> Result<PersistentMap, ActivationError> {
    if who.is_empty() {
        return Err(ActivationError::InvalidCharacterKey);
    }
    if is_active {
        return Err(ActivationError::SingleLocationViolation(who.to_string()));
    }
    let Some(char_data) = archived_entry(archive, who)? else {
        return Err(ActivationError::CharacterNotHibernated(who.to_string()));
    };
    let updated_char = update_archived_field(char_data, who, key, old, new)?;
    let (updated_archive, _, _) = apply_map_updates_with_base(
        archive,
        true,
        &[(
            Arc::<str>::from(who),
            MapUpdateOp::Set(Value::Map(updated_char)),
        )],
    );
    Ok(updated_archive)
}

/// Replace an existing hibernated character's data map inside `archive`.
pub fn replace_archived_character(
    archive: &PersistentMap,
    is_active: bool,
    who: &str,
    data: PersistentMap,
) -> Result<PersistentMap, ActivationError> {
    if who.is_empty() {
        return Err(ActivationError::InvalidCharacterKey);
    }
    if is_active {
        return Err(ActivationError::SingleLocationViolation(who.to_string()));
    }
    if archived_entry(archive, who)?.is_none() {
        return Err(ActivationError::CharacterNotHibernated(who.to_string()));
    }
    let (updated_archive, _, _) = apply_map_updates_with_base(
        archive,
        true,
        &[(Arc::<str>::from(who), MapUpdateOp::Set(Value::Map(data)))],
    );
    Ok(updated_archive)
}

/// Apply `KernelEffect`s produced by this crate directly to an `erark_core::GameState`
/// (including offstage rule reduction and active-index maintenance).
pub fn apply_effects_to_state(
    state: &GameState,
    effects: &[KernelEffect],
) -> Result<GameState, ActivationError> {
    let mut current = state.clone();
    let mut roster_touched: Vec<String> = Vec::new();
    for effect in effects {
        match effect {
            KernelEffect::AddCharacter { who, data } => {
                let clock = current.clock;
                let mut batch = StateBatch::new(current);
                let idle = Action {
                    who: who.clone(),
                    action_id: Arc::<str>::from(KERNEL_IDLE_ACTION),
                    action_data: Value::Null,
                    start: clock,
                    duration: 0,
                    status: ActionStatus::Finished,
                    interrupted_at: None,
                    end_settled: true,
                };
                batch.add_character(who.clone(), idle, data.clone())?;
                current = batch.finish();
                roster_touched.push(who.to_string());
            }
            KernelEffect::RemoveCharacter { who } => {
                let mut batch = StateBatch::new(current);
                batch.remove_character(who.as_ref())?;
                current = batch.finish();
                roster_touched.push(who.to_string());
            }
            KernelEffect::StateChange { who, key, old, new } => {
                let cur_val = current
                    .value(who.as_deref(), key.as_ref())?
                    .unwrap_or(&Value::Null);
                if !cur_val.py_eq(old) {
                    return Err(ActivationError::StateValueMismatch {
                        who: who.as_deref().unwrap_or("<global>").to_string(),
                        key: key.to_string(),
                    });
                }
                current = current.with_value(who.as_deref(), key.clone(), new.clone())?;
            }
            KernelEffect::Change {
                who: None,
                key,
                op,
                operand,
                ..
            } if key.as_ref() == OFFSTAGE_KEY => {
                let archive = offstage_archive(&current)?;
                let next_archive = match op.as_ref() {
                    "park" => {
                        let Value::Seq(parts) = operand else {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "park operand must be (who, data)".to_string(),
                            ));
                        };
                        if parts.len() != 2 {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "park operand must have length 2".to_string(),
                            ));
                        }
                        let (Value::Str(who), Value::Map(data)) = (&parts[0], &parts[1]) else {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "park operand types must be (str, map)".to_string(),
                            ));
                        };
                        park_in_archive(
                            &archive,
                            current.characters.contains_key(who.as_ref()),
                            who.as_ref(),
                            data.clone(),
                        )?
                    }
                    "unpark" => {
                        let Value::Str(who) = operand else {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "unpark operand must be str".to_string(),
                            ));
                        };
                        let (updated, _) = unpark_from_archive(
                            &archive,
                            current.characters.contains_key(who.as_ref()),
                            who.as_ref(),
                        )?;
                        updated
                    }
                    "set_field" => {
                        let Value::Seq(parts) = operand else {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "set_field operand must be (who, key, old, new)".to_string(),
                            ));
                        };
                        if parts.len() != 4 {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "set_field operand must have length 4".to_string(),
                            ));
                        }
                        let (Value::Str(who), Value::Str(field_key)) = (&parts[0], &parts[1])
                        else {
                            return Err(ActivationError::InvalidOffstageArchive(
                                "set_field who and key must be str".to_string(),
                            ));
                        };
                        set_field_in_archive(
                            &archive,
                            current.characters.contains_key(who.as_ref()),
                            who.as_ref(),
                            field_key.as_ref(),
                            &parts[2],
                            parts[3].clone(),
                        )?
                    }
                    other => {
                        return Err(ActivationError::InvalidOffstageArchive(format!(
                            "unsupported offstage op {other:?}"
                        )));
                    }
                };
                current = current.with_value(None, OFFSTAGE_KEY, Value::Map(next_archive))?;
            }
            KernelEffect::Change { key, .. } => {
                return Err(ActivationError::InvalidOffstageArchive(format!(
                    "external rule {key:?} cannot be reduced without kernel rule dispatch"
                )));
            }
        }
    }
    if !roster_touched.is_empty() {
        current = maintain_active_index(&current, &roster_touched)?;
    }
    Ok(current)
}

#[cfg(test)]
mod tests {
    use super::*;
    use erark_core::{Character, Characters, Rational};

    fn make_char(who: &str, data: PersistentMap) -> Arc<Character> {
        let act = Action {
            who: Arc::<str>::from(who),
            action_id: Arc::<str>::from(KERNEL_IDLE_ACTION),
            action_data: Value::Null,
            start: 0,
            duration: 0,
            status: ActionStatus::Finished,
            interrupted_at: None,
            end_settled: true,
        };
        Arc::new(Character::new(act, data))
    }

    fn sample_state() -> GameState {
        let c1_data = PersistentMap::from_entries([
            ("hp", Value::from(100i64)),
            ("mood", Value::Str(Arc::<str>::from("calm"))),
            (
                "ratio",
                Value::Rational(Rational::new(3, 4).expect("valid rational")),
            ),
            (
                "nested",
                Value::Map(PersistentMap::from_entries([
                    ("tag", Value::Bool(true)),
                    (
                        "items",
                        Value::Seq(Arc::from([Value::from(1i64), Value::from(2i64)])),
                    ),
                ])),
            ),
        ]);
        let c10_data = PersistentMap::empty();
        let chars = Characters::from_entries([
            ("10", make_char("10", c10_data)),
            ("2", make_char("2", c1_data)),
        ]);
        let offstage = PersistentMap::from_entries([(
            "5",
            Value::Map(PersistentMap::from_entries([
                ("hp", Value::from(55i64)),
                ("note", Value::Str(Arc::<str>::from("away"))),
            ])),
        )]);
        let data = PersistentMap::from_entries([(OFFSTAGE_KEY, Value::Map(offstage))]);
        rebuild_active_index(&GameState::new(12, chars, data, PersistentMap::empty()))
    }

    #[test]
    fn canonical_key_ordering_handles_numeric_large_and_alpha_keys() {
        let keys = vec![
            "bob",
            "10",
            "2",
            "0",
            "alice",
            "01",
            "1",
            "999999999999999999999999999999",
            "1000000000000000000000000000000",
            "2",
        ];
        assert_eq!(
            sort_character_keys(keys),
            vec![
                "0",
                "01",
                "1",
                "2",
                "10",
                "999999999999999999999999999999",
                "1000000000000000000000000000000",
                "alice",
                "bob",
            ]
        );
    }

    #[test]
    fn incremental_active_delta_matches_full_sort() {
        let base = sort_character_keys(["1", "5", "10"]);
        let added_one = apply_active_delta(&base, &["2".to_string()], &[]);
        assert_eq!(added_one, vec!["1", "2", "5", "10"]);

        let dup_add = apply_active_delta(&added_one, &["2".to_string()], &[]);
        assert_eq!(dup_add, added_one);

        let removed_one = apply_active_delta(&added_one, &[], &["5".to_string()]);
        assert_eq!(removed_one, vec!["1", "2", "10"]);

        let missing_remove = apply_active_delta(&removed_one, &[], &["99".to_string()]);
        assert_eq!(missing_remove, removed_one);

        let batch = apply_active_delta(
            &removed_one,
            &["0".to_string(), "alpha".to_string(), "3".to_string()],
            &["2".to_string(), "alpha".to_string()],
        );
        assert_eq!(batch, vec!["0", "1", "3", "10"]);
    }

    #[test]
    fn hibernate_and_activate_round_trip_is_lossless_and_preserves_single_location() {
        let s0 = sample_state();
        assert_eq!(active_characters(&s0), vec!["2", "10"]);
        assert_eq!(hibernated_characters(&s0).unwrap(), vec!["5"]);
        assert!(is_active(&s0, "2").unwrap());
        assert!(is_hibernated(&s0, "5").unwrap());
        assert!(!exists(&s0, "99").unwrap());

        let original_2 = read_character(&s0, "2").unwrap();
        let hib_eff = hibernate_effects(&s0, "2").unwrap();
        let s1 = apply_effects_to_state(&s0, &hib_eff).unwrap();

        check_single_location_invariant(&s1).unwrap();
        assert!(!is_active(&s1, "2").unwrap());
        assert!(is_hibernated(&s1, "2").unwrap());
        assert_eq!(active_characters(&s1), vec!["10"]);
        assert_eq!(hibernated_characters(&s1).unwrap(), vec!["2", "5"]);
        assert_eq!(read_character(&s1, "2").unwrap(), original_2);

        assert!(hibernate_effects(&s1, "2").unwrap().is_empty());

        let act_eff = activate_effects(&s1, "2").unwrap();
        let s2 = apply_effects_to_state(&s1, &act_eff).unwrap();

        check_single_location_invariant(&s2).unwrap();
        assert!(is_active(&s2, "2").unwrap());
        assert!(!is_hibernated(&s2, "2").unwrap());
        assert_eq!(active_characters(&s2), vec!["2", "10"]);
        assert_eq!(read_character(&s2, "2").unwrap(), original_2);
        assert!(activate_effects(&s2, "2").unwrap().is_empty());
    }

    #[test]
    fn empty_data_character_survives_hibernate_activate_round_trip() {
        let s0 = sample_state();
        assert_eq!(read_character(&s0, "10").unwrap(), PersistentMap::empty());

        let s1 = apply_effects_to_state(&s0, &hibernate_effects(&s0, "10").unwrap()).unwrap();
        assert!(is_hibernated(&s1, "10").unwrap());
        assert!(exists(&s1, "10").unwrap());
        assert_eq!(read_character(&s1, "10").unwrap(), PersistentMap::empty());

        let s2 = apply_effects_to_state(&s1, &activate_effects(&s1, "10").unwrap()).unwrap();
        assert!(is_active(&s2, "10").unwrap());
        assert!(!is_hibernated(&s2, "10").unwrap());
        assert_eq!(read_character(&s2, "10").unwrap(), PersistentMap::empty());
    }

    #[test]
    fn transparent_read_and_write_work_for_active_and_hibernated_characters() {
        let s0 = sample_state();

        let e_active =
            translate_write_effects(&s0, "2", "hp", Value::from(100i64), Value::from(80i64))
                .unwrap();
        let e_hib =
            translate_write_effects(&s0, "5", "hp", Value::from(55i64), Value::from(70i64))
                .unwrap();
        let e_hib_new = translate_write_effects(
            &s0,
            "5",
            "fatigue",
            Value::Null,
            Value::from(15i64),
        )
        .unwrap();

        let mut combined = Vec::new();
        combined.extend(e_active);
        combined.extend(e_hib);
        combined.extend(e_hib_new);

        let s1 = apply_effects_to_state(&s0, &combined).unwrap();
        assert_eq!(read_field(&s1, "2", "hp").unwrap(), Some(Value::from(80i64)));
        assert_eq!(read_field(&s1, "5", "hp").unwrap(), Some(Value::from(70i64)));
        assert_eq!(
            read_field(&s1, "5", "fatigue").unwrap(),
            Some(Value::from(15i64))
        );

        let bad_old =
            translate_write_effects(&s1, "5", "hp", Value::from(55i64), Value::from(99i64))
                .unwrap();
        assert!(matches!(
            apply_effects_to_state(&s1, &bad_old),
            Err(ActivationError::StateValueMismatch { .. })
        ));
    }

    #[test]
    fn translate_change_targets_active_and_hibernated_without_leaking_layout() {
        let s0 = sample_state();
        let act = translate_change_effects(
            &s0,
            "2",
            "energy",
            "add",
            Value::from(5i64),
            Value::Str(Arc::<str>::from("rest")),
        )
        .unwrap();
        assert_eq!(
            act,
            vec![KernelEffect::Change {
                who: Some(Arc::<str>::from("2")),
                key: Arc::<str>::from("energy"),
                op: Arc::<str>::from("add"),
                operand: Value::from(5i64),
                reason: Value::Str(Arc::<str>::from("rest")),
            }]
        );

        let hib = translate_change_effects(
            &s0,
            "5",
            "energy",
            "add",
            Value::from(5i64),
            Value::Str(Arc::<str>::from("rest")),
        )
        .unwrap();
        assert_eq!(
            hib,
            vec![KernelEffect::Change {
                who: None,
                key: Arc::<str>::from(OFFSTAGE_KEY),
                op: Arc::<str>::from("apply_change"),
                operand: Value::Seq(Arc::from([
                    Value::Str(Arc::<str>::from("5")),
                    Value::Str(Arc::<str>::from("energy")),
                    Value::Str(Arc::<str>::from("add")),
                    Value::from(5i64),
                    Value::Str(Arc::<str>::from("rest")),
                ])),
                reason: Value::Null,
            }]
        );
    }

    #[test]
    fn single_location_violation_and_unknown_characters_fail_loudly() {
        let s0 = sample_state();
        assert_eq!(
            activate_effects(&s0, "999"),
            Err(ActivationError::CharacterNotFound("999".to_string()))
        );
        assert_eq!(
            hibernate_effects(&s0, "999"),
            Err(ActivationError::CharacterNotFound("999".to_string()))
        );
        assert_eq!(
            read_character(&s0, "999"),
            Err(ActivationError::CharacterNotFound("999".to_string()))
        );

        let dup_offstage = PersistentMap::from_entries([(
            "2",
            Value::Map(PersistentMap::from_entries([("hp", Value::from(1i64))])),
        )]);
        let corrupted = s0
            .with_value(None, OFFSTAGE_KEY, Value::Map(dup_offstage))
            .unwrap();
        assert_eq!(
            status_of(&corrupted, "2"),
            Err(ActivationError::SingleLocationViolation("2".to_string()))
        );
        assert_eq!(
            check_single_location_invariant(&corrupted),
            Err(ActivationError::SingleLocationViolation("2".to_string()))
        );
        assert_eq!(
            maintain_active_index(&corrupted, &["2".to_string()]),
            Err(ActivationError::SingleLocationViolation("2".to_string()))
        );
    }
}
