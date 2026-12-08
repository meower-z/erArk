use std::cmp::Ordering;
use std::collections::HashSet;
use std::fmt;
use std::sync::Arc;

use erark_core::{GameState, PersistentMap, StateError, Value};

/// Global `GameState.data` key storing hibernated characters' frozen data maps.
pub const OFFSTAGE_KEY: &str = "character_activation_status.offstage";

/// Runtime derived index key in `GameState.index` caching sorted active character keys.
pub const ACTIVE_INDEX_KEY: &str = "character_activation_status.active_index";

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
            Self::StateValueMismatch { who, key } => write!(
                f,
                "offstage field {key:?} of {who:?} does not match expected old value"
            ),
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

/// Validate that every entry in `archive` is a map and disjoint from `active_keys`.
pub fn check_archive_disjoint(
    active_keys: &HashSet<String>,
    archive: &PersistentMap,
) -> Result<(), ActivationError> {
    for (who, entry) in archive.iter() {
        if !matches!(entry, Value::Map(_)) {
            return Err(ActivationError::InvalidOffstageArchive(format!(
                "entry for {who:?} must be a map"
            )));
        }
        if active_keys.contains(who.as_ref()) {
            return Err(ActivationError::SingleLocationViolation(who.to_string()));
        }
    }
    Ok(())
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

/// Verify that no character appears in both `state.characters` and the offstage archive.
pub fn check_single_location_invariant(state: &GameState) -> Result<(), ActivationError> {
    let archive = offstage_archive(state)?;
    let active_keys: HashSet<String> = state.characters.keys().map(|k| k.to_string()).collect();
    check_archive_disjoint(&active_keys, &archive)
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

#[cfg(test)]
mod tests {
    use super::*;
    use erark_core::{Action, ActionStatus, Character, Characters, Rational};

    fn make_char(who: &str, data: PersistentMap) -> Arc<Character> {
        let act = Action {
            who: Arc::<str>::from(who),
            action_id: Arc::<str>::from("kernel.Idle"),
            action_data: Value::Null,
            start: 0,
            duration: 0,
            status: ActionStatus::Finished,
            interrupted_at: None,
            end_settled: true,
        };
        Arc::new(Character::new(act, data))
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
    fn status_read_and_single_location_invariant_work_on_game_state() {
        let active_data = PersistentMap::from_entries([
            ("hp", Value::from(100i64)),
            ("ratio", Value::Rational(Rational::new(3, 4).unwrap())),
        ]);
        let offstage_data = PersistentMap::from_entries([("hp", Value::from(55i64))]);
        let state = GameState::new(
            0,
            Characters::from_entries([("2", make_char("2", active_data.clone()))]),
            PersistentMap::from_entries([(
                OFFSTAGE_KEY,
                Value::Map(PersistentMap::from_entries([(
                    "5",
                    Value::Map(offstage_data.clone()),
                )])),
            )]),
            PersistentMap::empty(),
        );

        check_single_location_invariant(&state).unwrap();
        assert_eq!(status_of(&state, "2").unwrap(), ActivationStatus::Active);
        assert_eq!(status_of(&state, "5").unwrap(), ActivationStatus::Hibernated);
        assert_eq!(status_of(&state, "9").unwrap(), ActivationStatus::Absent);
        assert_eq!(read_character(&state, "2").unwrap(), active_data);
        assert_eq!(read_character(&state, "5").unwrap(), offstage_data);
        assert_eq!(
            read_character(&state, "9"),
            Err(ActivationError::CharacterNotFound("9".to_string()))
        );

        let corrupted = state
            .with_value(
                None,
                OFFSTAGE_KEY,
                Value::Map(PersistentMap::from_entries([(
                    "2",
                    Value::Map(PersistentMap::empty()),
                )])),
            )
            .unwrap();
        assert_eq!(
            status_of(&corrupted, "2"),
            Err(ActivationError::SingleLocationViolation("2".to_string()))
        );
        assert_eq!(
            check_single_location_invariant(&corrupted),
            Err(ActivationError::SingleLocationViolation("2".to_string()))
        );
    }

    #[test]
    fn update_archived_field_checks_old_value_and_updates_losslessly() {
        let base = PersistentMap::from_entries([("hp", Value::from(55i64))]);
        let next = update_archived_field(&base, "5", "hp", &Value::from(55i64), Value::from(70i64))
            .unwrap();
        assert_eq!(next.get("hp"), Some(&Value::from(70i64)));

        let with_new =
            update_archived_field(&next, "5", "fatigue", &Value::Null, Value::from(12i64)).unwrap();
        assert_eq!(with_new.get("fatigue"), Some(&Value::from(12i64)));

        let bad = update_archived_field(
            &with_new,
            "5",
            "hp",
            &Value::from(55i64),
            Value::from(99i64),
        );
        assert!(matches!(bad, Err(ActivationError::StateValueMismatch { .. })));
    }
}
