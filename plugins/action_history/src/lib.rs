use std::collections::BTreeMap;
use std::error::Error;
use std::fmt;
use std::sync::Arc;

use erark_core::{
    Action, ActionStatus, FieldType, GameState, IntVal, PersistentMap, StateError, Value,
};
use erark_macros::erark_plugin;

pub const PLUGIN_ID: &str = "action_history";
pub const HISTORY_KEY: &str = "action_history.recent";
pub const MAX_HISTORY: usize = 5;

const FIELD_ACTION_ID: &str = "action_id";
const FIELD_ACTION_DATA: &str = "action_data";
const FIELD_START: &str = "start";
const FIELD_DURATION: &str = "duration";
const FIELD_STATUS: &str = "status";
const FIELD_INTERRUPTED_AT: &str = "interrupted_at";
const EXPECTED_RECORD_FIELDS: usize = 6;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum CompletionStatus {
    Finished,
    Interrupted { at: i64 },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ActionHistoryError {
    ActionNotCompleted,
    InvalidDuration,
    TimeOverflow,
    InvalidInterruptedAt {
        start: i64,
        end: i64,
        at: i64,
    },
    InvalidAction(String),
    CharacterNotFound(String),
    MalformedHistory(String),
    MalformedRecord(String),
}

impl fmt::Display for ActionHistoryError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ActionHistoryError::ActionNotCompleted => {
                write!(f, "action_history only records finished or interrupted actions")
            }
            ActionHistoryError::InvalidDuration => {
                write!(f, "duration must be non-negative")
            }
            ActionHistoryError::TimeOverflow => {
                write!(f, "start + duration overflows i64")
            }
            ActionHistoryError::InvalidInterruptedAt { start, end, at } => write!(
                f,
                "interrupted_at ({at}) must satisfy {start} <= interrupted_at < {end}"
            ),
            ActionHistoryError::InvalidAction(msg) => write!(f, "invalid action: {msg}"),
            ActionHistoryError::CharacterNotFound(who) => {
                write!(f, "{who} is not in the game")
            }
            ActionHistoryError::MalformedHistory(msg) => {
                write!(f, "malformed action history: {msg}")
            }
            ActionHistoryError::MalformedRecord(msg) => {
                write!(f, "malformed action history record: {msg}")
            }
        }
    }
}

impl Error for ActionHistoryError {}

impl From<StateError> for ActionHistoryError {
    fn from(err: StateError) -> Self {
        match err {
            StateError::InvalidDuration => ActionHistoryError::InvalidDuration,
            StateError::CharacterNotFound(who) => ActionHistoryError::CharacterNotFound(who),
            other => ActionHistoryError::InvalidAction(other.to_string()),
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct ActionRecord {
    action_id: Arc<str>,
    action_data: Value,
    start: i64,
    duration: i64,
    completion: CompletionStatus,
}

impl ActionRecord {
    pub fn new(
        action_id: impl Into<Arc<str>>,
        action_data: Value,
        start: i64,
        duration: i64,
        completion: CompletionStatus,
    ) -> Result<Self, ActionHistoryError> {
        if duration < 0 {
            return Err(ActionHistoryError::InvalidDuration);
        }
        let end = start
            .checked_add(duration)
            .ok_or(ActionHistoryError::TimeOverflow)?;
        if let CompletionStatus::Interrupted { at } = completion {
            if at < start || at >= end {
                return Err(ActionHistoryError::InvalidInterruptedAt { start, end, at });
            }
        }
        Ok(Self {
            action_id: action_id.into(),
            action_data,
            start,
            duration,
            completion,
        })
    }

    pub fn from_action(act: &Action) -> Result<Self, ActionHistoryError> {
        act.validate()?;
        let completion = match act.status {
            ActionStatus::InProgress => return Err(ActionHistoryError::ActionNotCompleted),
            ActionStatus::Finished => CompletionStatus::Finished,
            ActionStatus::Interrupted => {
                let at = act.interrupted_at.ok_or_else(|| {
                    ActionHistoryError::InvalidAction(
                        "interrupted action requires interrupted_at".to_string(),
                    )
                })?;
                CompletionStatus::Interrupted { at }
            }
        };
        Self::new(
            act.action_id.clone(),
            act.action_data.clone(),
            act.start,
            act.duration,
            completion,
        )
    }

    pub fn action_id(&self) -> &Arc<str> {
        &self.action_id
    }

    pub fn action_data(&self) -> &Value {
        &self.action_data
    }

    pub fn start(&self) -> i64 {
        self.start
    }

    pub fn duration(&self) -> i64 {
        self.duration
    }

    pub fn completion(&self) -> CompletionStatus {
        self.completion
    }

    pub fn status(&self) -> ActionStatus {
        match self.completion {
            CompletionStatus::Finished => ActionStatus::Finished,
            CompletionStatus::Interrupted { .. } => ActionStatus::Interrupted,
        }
    }

    pub fn interrupted_at(&self) -> Option<i64> {
        match self.completion {
            CompletionStatus::Finished => None,
            CompletionStatus::Interrupted { at } => Some(at),
        }
    }

    pub fn end_time(&self) -> i64 {
        match self.completion {
            CompletionStatus::Finished => self
                .start
                .checked_add(self.duration)
                .expect("validated record start + duration fits in i64"),
            CompletionStatus::Interrupted { at } => at,
        }
    }

    pub fn elapsed(&self) -> i64 {
        self.end_time()
            .checked_sub(self.start)
            .expect("validated record elapsed fits in i64")
    }

    pub fn to_value(&self) -> Value {
        let interrupted = match self.interrupted_at() {
            Some(at) => Value::from(at),
            None => Value::Null,
        };
        Value::Map(PersistentMap::from_entries([
            (FIELD_ACTION_ID, Value::Str(self.action_id.clone())),
            (FIELD_ACTION_DATA, self.action_data.clone()),
            (FIELD_START, Value::from(self.start)),
            (FIELD_DURATION, Value::from(self.duration)),
            (FIELD_STATUS, Value::from(self.status().as_str())),
            (FIELD_INTERRUPTED_AT, interrupted),
        ]))
    }

    pub fn from_value(value: &Value) -> Result<Self, ActionHistoryError> {
        let Value::Map(map) = value else {
            return Err(ActionHistoryError::MalformedRecord(
                "record must be a mapping".to_string(),
            ));
        };
        for (k, _) in map.sorted_entries() {
            if !matches!(
                k.as_ref(),
                FIELD_ACTION_ID
                    | FIELD_ACTION_DATA
                    | FIELD_START
                    | FIELD_DURATION
                    | FIELD_STATUS
                    | FIELD_INTERRUPTED_AT
            ) {
                return Err(ActionHistoryError::MalformedRecord(format!(
                    "unexpected record field {k:?}"
                )));
            }
        }
        if map.len() != EXPECTED_RECORD_FIELDS {
            for req in [
                FIELD_ACTION_ID,
                FIELD_ACTION_DATA,
                FIELD_START,
                FIELD_DURATION,
                FIELD_STATUS,
                FIELD_INTERRUPTED_AT,
            ] {
                if !map.contains_key(req) {
                    return Err(ActionHistoryError::MalformedRecord(format!(
                        "missing required record field {req:?}"
                    )));
                }
            }
        }

        let action_id = match map.get(FIELD_ACTION_ID) {
            Some(Value::Str(s)) => s.clone(),
            _ => {
                return Err(ActionHistoryError::MalformedRecord(
                    "action_id must be a str".to_string(),
                ));
            }
        };
        let action_data = map
            .get(FIELD_ACTION_DATA)
            .expect("checked required field")
            .clone();
        let start = extract_i64_field(map, FIELD_START)?;
        let duration = extract_i64_field(map, FIELD_DURATION)?;
        let status_str = match map.get(FIELD_STATUS) {
            Some(Value::Str(s)) => s.as_ref(),
            _ => {
                return Err(ActionHistoryError::MalformedRecord(
                    "status must be a str".to_string(),
                ));
            }
        };
        let completion = match status_str {
            "finished" => match map.get(FIELD_INTERRUPTED_AT) {
                Some(Value::Null) => CompletionStatus::Finished,
                _ => {
                    return Err(ActionHistoryError::MalformedRecord(
                        "finished record must have null interrupted_at".to_string(),
                    ));
                }
            },
            "interrupted" => {
                let at = extract_i64_field(map, FIELD_INTERRUPTED_AT)?;
                CompletionStatus::Interrupted { at }
            }
            "in_progress" => return Err(ActionHistoryError::ActionNotCompleted),
            other => {
                return Err(ActionHistoryError::MalformedRecord(format!(
                    "unknown action record status {other:?}"
                )));
            }
        };
        Self::new(action_id, action_data, start, duration, completion)
    }

    pub fn py_eq(&self, other: &Self) -> bool {
        self.action_id == other.action_id
            && self.start == other.start
            && self.duration == other.duration
            && self.completion == other.completion
            && self.action_data.py_eq(&other.action_data)
    }
}

fn extract_i64_field(map: &PersistentMap, field: &str) -> Result<i64, ActionHistoryError> {
    match map.get(field) {
        Some(Value::Int(IntVal::Small(n))) => Ok(*n),
        Some(Value::Int(IntVal::Big(_))) => Err(ActionHistoryError::MalformedRecord(format!(
            "{field} overflows i64"
        ))),
        _ => Err(ActionHistoryError::MalformedRecord(format!(
            "{field} must be an int"
        ))),
    }
}

pub fn history_field_type() -> FieldType {
    let mut fields = BTreeMap::new();
    fields.insert(Arc::from(FIELD_ACTION_ID), FieldType::Str);
    fields.insert(Arc::from(FIELD_ACTION_DATA), FieldType::JsonTree);
    fields.insert(Arc::from(FIELD_START), FieldType::Int);
    fields.insert(Arc::from(FIELD_DURATION), FieldType::Int);
    fields.insert(Arc::from(FIELD_STATUS), FieldType::Str);
    fields.insert(
        Arc::from(FIELD_INTERRUPTED_AT),
        FieldType::Optional(Box::new(FieldType::Int)),
    );
    FieldType::List(Box::new(FieldType::Record(fields)))
}

pub fn empty_history_value() -> Value {
    Value::Seq(Arc::from([]))
}

fn append_to_character(
    game: &GameState,
    who: &str,
    record: &ActionRecord,
) -> Result<GameState, ActionHistoryError> {
    let Some(character) = game.characters.get(who) else {
        return Err(ActionHistoryError::CharacterNotFound(who.to_string()));
    };
    let updated = append_record_value(character.data.get(HISTORY_KEY), record)?;
    game.with_value(Some(who), HISTORY_KEY, updated)
        .map_err(ActionHistoryError::from)
}

#[erark_plugin("action_history")]
pub mod plugin {
    use erark_core::{Action, GameState};

    use crate::{ActionHistoryError, ActionRecord, append_to_character};

    #[state_schema(
        scope = "character",
        key = "action_history.recent",
        field_type = super::history_field_type(),
        default = super::empty_history_value(),
        has_rule = true
    )]
    pub const HISTORY_SCHEMA_KEY: &str = super::HISTORY_KEY;

    /// Declarative Rust-native end-action state transition registered in `PluginRegistry`.
    ///
    /// Records every completed or interrupted action settled through `kernel.EndAction`
    /// (actions with a registered `action_end`; no-end actions such as `kernel.Idle` bypass
    /// `kernel.EndAction`). Because `erark_core` does not yet expose Rust `Effects`/`Change`
    /// dispatcher types, this entry operates directly on `&GameState` and `&Action`.
    #[output_hook("kernel.EndAction")]
    pub fn on_end_action(
        game: &GameState,
        act: &Action,
    ) -> Result<GameState, ActionHistoryError> {
        let record = ActionRecord::from_action(act)?;
        apply_history_rule(game, act.who.as_ref(), &record)
    }

    /// Declarative Rust-native state rule for `action_history.recent`.
    #[state_rule("action_history.recent")]
    pub fn apply_history_rule(
        game: &GameState,
        who: &str,
        record: &ActionRecord,
    ) -> Result<GameState, ActionHistoryError> {
        match append_to_character(game, who, record) {
            Ok(next) => Ok(next),
            Err(ActionHistoryError::CharacterNotFound(_)) => Ok(game.clone()),
            Err(err) => Err(err),
        }
    }
}

pub use plugin::{apply_history_rule, on_end_action, plugin_manifest};

pub fn record_completed_action(
    game: &GameState,
    act: &Action,
) -> Result<GameState, ActionHistoryError> {
    let record = ActionRecord::from_action(act)?;
    append_to_character(game, act.who.as_ref(), &record)
}

pub fn append_record_value(
    existing: Option<&Value>,
    record: &ActionRecord,
) -> Result<Value, ActionHistoryError> {
    let mut entries: Vec<Value> = match existing {
        None | Some(Value::Null) => Vec::with_capacity(1),
        Some(Value::Seq(items)) => {
            for item in items.iter() {
                ActionRecord::from_value(item)?;
            }
            let keep = items.len().min(MAX_HISTORY.saturating_sub(1));
            let start_idx = items.len() - keep;
            let mut out = Vec::with_capacity(keep + 1);
            out.extend(items[start_idx..].iter().cloned());
            out
        }
        Some(_) => {
            return Err(ActionHistoryError::MalformedHistory(
                "stored history must be a sequence".to_string(),
            ));
        }
    };
    entries.push(record.to_value());
    if entries.len() > MAX_HISTORY {
        let drop_count = entries.len() - MAX_HISTORY;
        entries.drain(0..drop_count);
    }
    Ok(Value::Seq(entries.into()))
}

pub fn append_record_in_map(
    char_data: &PersistentMap,
    record: &ActionRecord,
) -> Result<PersistentMap, ActionHistoryError> {
    let updated = append_record_value(char_data.get(HISTORY_KEY), record)?;
    Ok(char_data.insert(HISTORY_KEY, updated))
}

pub fn recent_actions_in_map(
    char_data: &PersistentMap,
) -> Result<Vec<ActionRecord>, ActionHistoryError> {
    match char_data.get(HISTORY_KEY) {
        None | Some(Value::Null) => Ok(Vec::new()),
        Some(Value::Seq(items)) => items.iter().map(ActionRecord::from_value).collect(),
        Some(_) => Err(ActionHistoryError::MalformedHistory(
            "stored history must be a sequence".to_string(),
        )),
    }
}

pub fn recent_actions(
    game: &GameState,
    who: &str,
) -> Result<Vec<ActionRecord>, ActionHistoryError> {
    let Some(character) = game.characters.get(who) else {
        return Ok(Vec::new());
    };
    recent_actions_in_map(&character.data)
}

pub fn recent_action_ids_in_map(
    char_data: &PersistentMap,
) -> Result<Vec<Arc<str>>, ActionHistoryError> {
    Ok(recent_actions_in_map(char_data)?
        .into_iter()
        .map(|rec| rec.action_id)
        .collect())
}

pub fn recent_action_ids(
    game: &GameState,
    who: &str,
) -> Result<Vec<Arc<str>>, ActionHistoryError> {
    Ok(recent_actions(game, who)?
        .into_iter()
        .map(|rec| rec.action_id)
        .collect())
}

pub fn last_action_in_map(
    char_data: &PersistentMap,
) -> Result<Option<ActionRecord>, ActionHistoryError> {
    Ok(recent_actions_in_map(char_data)?.pop())
}

pub fn last_action(
    game: &GameState,
    who: &str,
) -> Result<Option<ActionRecord>, ActionHistoryError> {
    Ok(recent_actions(game, who)?.pop())
}

pub fn last_action_id_in_map(
    char_data: &PersistentMap,
) -> Result<Option<Arc<str>>, ActionHistoryError> {
    Ok(last_action_in_map(char_data)?.map(|rec| rec.action_id))
}

pub fn last_action_id(
    game: &GameState,
    who: &str,
) -> Result<Option<Arc<str>>, ActionHistoryError> {
    Ok(last_action(game, who)?.map(|rec| rec.action_id))
}

pub fn has_recent_action_in_map(
    char_data: &PersistentMap,
    action_id: &str,
) -> Result<bool, ActionHistoryError> {
    Ok(recent_actions_in_map(char_data)?
        .iter()
        .any(|rec| rec.action_id.as_ref() == action_id))
}

pub fn has_recent_action(
    game: &GameState,
    who: &str,
    action_id: &str,
) -> Result<bool, ActionHistoryError> {
    Ok(recent_actions(game, who)?
        .iter()
        .any(|rec| rec.action_id.as_ref() == action_id))
}

pub fn recent_action_count_in_map(
    char_data: &PersistentMap,
    action_id: &str,
) -> Result<usize, ActionHistoryError> {
    Ok(recent_actions_in_map(char_data)?
        .iter()
        .filter(|rec| rec.action_id.as_ref() == action_id)
        .count())
}

pub fn recent_action_count(
    game: &GameState,
    who: &str,
    action_id: &str,
) -> Result<usize, ActionHistoryError> {
    Ok(recent_actions(game, who)?
        .iter()
        .filter(|rec| rec.action_id.as_ref() == action_id)
        .count())
}

#[cfg(test)]
mod tests {
    use super::*;
    use erark_core::{
        CallbackTarget, Character, Characters, HookKind, KeyScope, PluginRegistry, Rational,
        decode_json, encode_json,
    };

    fn make_game(whos: &[&str]) -> GameState {
        let mut entries = Vec::with_capacity(whos.len());
        for &who in whos {
            let idle = Action::in_progress(who, "kernel.Idle", Value::Null, 0, 1).unwrap();
            entries.push((
                who,
                Arc::new(Character::new(
                    idle,
                    PersistentMap::empty().insert("hp", Value::from(100i64)),
                )),
            ));
        }
        GameState::new(
            0,
            Characters::from_entries(entries),
            PersistentMap::empty(),
            PersistentMap::empty(),
        )
    }

    fn finished_action(
        who: &str,
        action_id: &str,
        data: Value,
        start: i64,
        duration: i64,
    ) -> Action {
        Action {
            who: Arc::from(who),
            action_id: Arc::from(action_id),
            action_data: data,
            start,
            duration,
            status: ActionStatus::Finished,
            interrupted_at: None,
            end_settled: true,
        }
        .validated()
        .unwrap()
    }

    fn interrupted_action(
        who: &str,
        action_id: &str,
        data: Value,
        start: i64,
        duration: i64,
        interrupted_at: i64,
    ) -> Action {
        Action {
            who: Arc::from(who),
            action_id: Arc::from(action_id),
            action_data: data,
            start,
            duration,
            status: ActionStatus::Interrupted,
            interrupted_at: Some(interrupted_at),
            end_settled: true,
        }
        .validated()
        .unwrap()
    }

    #[test]
    fn fifo_eviction_and_chronological_order_up_to_eight_actions() {
        let mut state = make_game(&["alice"]);
        assert!(recent_actions(&state, "alice").unwrap().is_empty());
        assert_eq!(last_action(&state, "alice").unwrap(), None);
        assert_eq!(last_action_id(&state, "alice").unwrap(), None);
        assert!(!has_recent_action(&state, "alice", "act.1").unwrap());
        assert_eq!(recent_action_count(&state, "alice", "act.1").unwrap(), 0);

        for i in 1..=8i64 {
            let act = finished_action(
                "alice",
                &format!("act.{i}"),
                Value::from(i),
                i * 10,
                5,
            );
            state = on_end_action(&state, &act).unwrap();
            let ids: Vec<String> = recent_action_ids(&state, "alice")
                .unwrap()
                .into_iter()
                .map(|s| s.to_string())
                .collect();
            let expected_start = (i - (MAX_HISTORY as i64) + 1).max(1);
            let expected: Vec<String> = (expected_start..=i).map(|k| format!("act.{k}")).collect();
            assert_eq!(ids, expected);
            assert_eq!(
                last_action_id(&state, "alice").unwrap().as_deref(),
                Some(format!("act.{i}").as_str())
            );
        }

        let records = recent_actions(&state, "alice").unwrap();
        assert_eq!(records.len(), MAX_HISTORY);
        assert_eq!(records[0].action_id().as_ref(), "act.4");
        assert_eq!(records[4].action_id().as_ref(), "act.8");
        assert!(!has_recent_action(&state, "alice", "act.3").unwrap());
        assert!(has_recent_action(&state, "alice", "act.4").unwrap());
        assert!(has_recent_action(&state, "alice", "act.8").unwrap());
        assert_eq!(recent_action_count(&state, "alice", "act.6").unwrap(), 1);
    }

    #[test]
    fn finished_and_interrupted_actions_preserve_timing_invariants() {
        let base = make_game(&["bob"]);
        let fin = finished_action("bob", "work.shift", Value::from("lab"), 100, 30);
        let intr = interrupted_action("bob", "walk.patrol", Value::from("north"), 130, 40, 147);

        let s1 = record_completed_action(&base, &fin).unwrap();
        let s2 = record_completed_action(&s1, &intr).unwrap();

        let recs = recent_actions(&s2, "bob").unwrap();
        assert_eq!(recs.len(), 2);

        assert_eq!(recs[0].status(), ActionStatus::Finished);
        assert_eq!(recs[0].interrupted_at(), None);
        assert_eq!(recs[0].start(), 100);
        assert_eq!(recs[0].duration(), 30);
        assert_eq!(recs[0].end_time(), 130);
        assert_eq!(recs[0].elapsed(), 30);

        assert_eq!(recs[1].status(), ActionStatus::Interrupted);
        assert_eq!(recs[1].interrupted_at(), Some(147));
        assert_eq!(recs[1].start(), 130);
        assert_eq!(recs[1].duration(), 40);
        assert_eq!(recs[1].end_time(), 147);
        assert_eq!(recs[1].elapsed(), 17);

        let last = last_action(&s2, "bob").unwrap().unwrap();
        assert!(last.py_eq(&recs[1]));
    }

    #[test]
    fn rejects_in_progress_and_malformed_history() {
        let state = make_game(&["alice"]);
        let in_prog = Action::in_progress("alice", "work", Value::Null, 0, 10).unwrap();
        assert_eq!(
            on_end_action(&state, &in_prog),
            Err(ActionHistoryError::ActionNotCompleted)
        );
        assert_eq!(
            record_completed_action(&state, &in_prog),
            Err(ActionHistoryError::ActionNotCompleted)
        );

        let missing_char_act = finished_action("ghost", "work", Value::Null, 0, 10);
        assert_eq!(on_end_action(&state, &missing_char_act).unwrap(), state);
        assert_eq!(
            record_completed_action(&state, &missing_char_act),
            Err(ActionHistoryError::CharacterNotFound("ghost".to_string()))
        );

        let bad_non_seq = state
            .with_value(Some("alice"), HISTORY_KEY, Value::from(42i64))
            .unwrap();
        assert!(matches!(
            recent_actions(&bad_non_seq, "alice"),
            Err(ActionHistoryError::MalformedHistory(_))
        ));

        let extra_field_record = Value::Map(
            PersistentMap::empty()
                .insert("action_id", Value::from("x"))
                .insert("action_data", Value::Null)
                .insert("start", Value::from(0i64))
                .insert("duration", Value::from(5i64))
                .insert("status", Value::from("finished"))
                .insert("interrupted_at", Value::Null)
                .insert("extra", Value::Bool(true)),
        );
        assert!(matches!(
            ActionRecord::from_value(&extra_field_record),
            Err(ActionHistoryError::MalformedRecord(_))
        ));

        let missing_field_record = Value::Map(
            PersistentMap::empty()
                .insert("action_id", Value::from("x"))
                .insert("action_data", Value::Null)
                .insert("start", Value::from(0i64))
                .insert("duration", Value::from(5i64))
                .insert("status", Value::from("finished")),
        );
        assert!(matches!(
            ActionRecord::from_value(&missing_field_record),
            Err(ActionHistoryError::MalformedRecord(_))
        ));

        let in_prog_record = Value::Map(
            PersistentMap::empty()
                .insert("action_id", Value::from("x"))
                .insert("action_data", Value::Null)
                .insert("start", Value::from(0i64))
                .insert("duration", Value::from(5i64))
                .insert("status", Value::from("in_progress"))
                .insert("interrupted_at", Value::Null),
        );
        assert_eq!(
            ActionRecord::from_value(&in_prog_record),
            Err(ActionHistoryError::ActionNotCompleted)
        );

        let bad_interrupt_range = Value::Map(
            PersistentMap::empty()
                .insert("action_id", Value::from("x"))
                .insert("action_data", Value::Null)
                .insert("start", Value::from(10i64))
                .insert("duration", Value::from(5i64))
                .insert("status", Value::from("interrupted"))
                .insert("interrupted_at", Value::from(15i64)),
        );
        assert!(matches!(
            ActionRecord::from_value(&bad_interrupt_range),
            Err(ActionHistoryError::InvalidInterruptedAt { .. })
        ));
    }

    #[test]
    fn multi_character_isolation_structural_sharing_and_immutability() {
        let s0 = make_game(&["alice", "bob"]);
        let act_a1 = finished_action("alice", "study", Value::Null, 0, 15);
        let act_a2 = finished_action("alice", "study", Value::Null, 15, 20);
        let s1 = on_end_action(&s0, &act_a1).unwrap();
        let s2 = on_end_action(&s1, &act_a2).unwrap();

        assert!(recent_actions(&s0, "alice").unwrap().is_empty());
        assert_eq!(recent_actions(&s1, "alice").unwrap().len(), 1);
        assert_eq!(recent_actions(&s2, "alice").unwrap().len(), 2);
        assert_eq!(recent_action_count(&s2, "alice", "study").unwrap(), 2);

        assert!(recent_actions(&s2, "bob").unwrap().is_empty());
        let bob0 = s0.characters.get("bob").unwrap();
        let bob2 = s2.characters.get("bob").unwrap();
        assert!(Arc::ptr_eq(bob0, bob2));
        assert!(bob0.data.ptr_eq(&bob2.data));

        assert!(recent_actions(&s2, "unknown").unwrap().is_empty());
        assert_eq!(last_action(&s2, "unknown").unwrap(), None);
        assert!(!has_recent_action(&s2, "unknown", "study").unwrap());
        assert_eq!(recent_action_count(&s2, "unknown", "study").unwrap(), 0);
    }

    #[test]
    fn deterministic_json_round_trip_with_rational_nested_maps_and_bigint() {
        let payload = Value::Map(
            PersistentMap::empty()
                .insert("ratio", Value::Rational(Rational::new(7, 72).unwrap()))
                .insert("big", Value::Int(IntVal::from(i128::MAX)))
                .insert(
                    "nested",
                    Value::from(vec![
                        Value::Null,
                        Value::Bool(true),
                        Value::Map(PersistentMap::empty().insert("tag", Value::from("ok"))),
                    ]),
                ),
        );
        let rec = ActionRecord::new(
            "research.exp",
            payload,
            200,
            60,
            CompletionStatus::Interrupted { at: 225 },
        )
        .unwrap();
        let val = rec.to_value();
        let encoded = encode_json(&val).unwrap();
        let decoded = decode_json(&encoded, true).unwrap();
        let restored = ActionRecord::from_value(&decoded).unwrap();
        assert!(rec.py_eq(&restored));
        assert_eq!(rec, restored);

        let s0 = make_game(&["alice"]);
        let s1 = apply_history_rule(&s0, "alice", &rec).unwrap();
        let stored = s1.value(Some("alice"), HISTORY_KEY).unwrap().unwrap();
        let raw_hist = encode_json(stored).unwrap();
        let decoded_hist = decode_json(&raw_hist, true).unwrap();
        let s2 = s0
            .with_value(Some("alice"), HISTORY_KEY, decoded_hist)
            .unwrap();
        assert_eq!(recent_actions(&s2, "alice").unwrap(), vec![rec]);
    }

    #[test]
    fn plugin_manifest_registers_schema_and_native_hooks() {
        let manifest = plugin_manifest();
        assert_eq!(manifest.name.as_ref(), PLUGIN_ID);
        assert_eq!(manifest.schemas.len(), 1);
        assert_eq!(manifest.hooks.len(), 2);

        let mut reg = PluginRegistry::new();
        reg.load(manifest).unwrap();
        assert!(
            reg.schemas()
                .slot_of(KeyScope::Character, HISTORY_KEY)
                .is_some()
        );
        let spec = reg
            .schemas()
            .spec_of(KeyScope::Character, HISTORY_KEY)
            .unwrap();
        assert!(spec.has_rule);
        assert_eq!(spec.default, empty_history_value());

        let state = make_game(&["alice"]);
        let fin = finished_action("alice", "rest", Value::from("dorm"), 0, 10);
        let intr = interrupted_action("alice", "work", Value::Null, 10, 20, 15);
        let s1 = on_end_action(&state, &fin).unwrap();
        let s2 = on_end_action(&s1, &intr).unwrap();
        let hist_val = s2.value(Some("alice"), HISTORY_KEY).unwrap().unwrap();
        reg.schemas()
            .validate(KeyScope::Character, HISTORY_KEY, hist_val)
            .unwrap();

        let output_hooks = reg.hooks_by_kind(HookKind::OutputHook);
        assert_eq!(output_hooks.len(), 1);
        assert_eq!(output_hooks[0].1.target_name.as_ref(), "kernel.EndAction");
        assert_eq!(
            output_hooks[0].1.callback,
            CallbackTarget::RustNative(Arc::from("action_history::on_end_action"))
        );

        let state_rules = reg.hooks_by_kind(HookKind::StateRule);
        assert_eq!(state_rules.len(), 1);
        assert_eq!(state_rules[0].1.target_name.as_ref(), HISTORY_KEY);
        assert_eq!(
            state_rules[0].1.callback,
            CallbackTarget::RustNative(Arc::from("action_history::apply_history_rule"))
        );
    }

    #[test]
    fn map_helpers_and_boundary_validation() {
        assert_eq!(
            ActionRecord::new("a", Value::Null, 0, -1, CompletionStatus::Finished),
            Err(ActionHistoryError::InvalidDuration)
        );
        assert_eq!(
            ActionRecord::new("a", Value::Null, i64::MAX, 1, CompletionStatus::Finished),
            Err(ActionHistoryError::TimeOverflow)
        );
        assert_eq!(
            ActionRecord::new(
                "a",
                Value::Null,
                10,
                0,
                CompletionStatus::Interrupted { at: 10 }
            ),
            Err(ActionHistoryError::InvalidInterruptedAt {
                start: 10,
                end: 10,
                at: 10
            })
        );

        let mut data = PersistentMap::empty().insert(HISTORY_KEY, Value::Null);
        assert!(recent_actions_in_map(&data).unwrap().is_empty());
        assert_eq!(last_action_in_map(&data).unwrap(), None);
        assert_eq!(last_action_id_in_map(&data).unwrap(), None);

        let rec1 = ActionRecord::new("eat", Value::Null, 0, 5, CompletionStatus::Finished).unwrap();
        let rec2 = ActionRecord::new(
            "eat",
            Value::Null,
            5,
            10,
            CompletionStatus::Interrupted { at: 8 },
        )
        .unwrap();
        data = append_record_in_map(&data, &rec1).unwrap();
        data = append_record_in_map(&data, &rec2).unwrap();
        assert_eq!(
            recent_action_ids_in_map(&data)
                .unwrap()
                .iter()
                .map(|s| s.as_ref())
                .collect::<Vec<_>>(),
            vec!["eat", "eat"]
        );
        assert_eq!(last_action_in_map(&data).unwrap(), Some(rec2));
        assert_eq!(
            last_action_id_in_map(&data).unwrap().as_deref(),
            Some("eat")
        );
        assert!(has_recent_action_in_map(&data, "eat").unwrap());
        assert_eq!(recent_action_count_in_map(&data, "eat").unwrap(), 2);
    }
}
