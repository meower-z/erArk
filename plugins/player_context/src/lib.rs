use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::fmt;
use std::sync::Arc;

use erark_core::{
    CommitDelta, CommitRouter, GameState, MapUpdateOp, PersistentMap, StateError, Value, WatchSpec,
};

pub const PLUGIN_ID: &str = "player_context";
pub const PROTAGONIST_KEY: &str = "player_context.protagonist";
pub const SAME_ROOM_INDEX_KEY: &str = "player_context.same_room";
pub const CAN_SEE_HOOK: &str = "player_context.CanSee";
pub const REQUEST_PLAYER_ACTION_HOOK: &str = "player_context.RequestPlayerAction";
pub const LOCATION_KEY: &str = "character_location.location";
pub const BY_LOCATION_INDEX_KEY: &str = "character_location.by_location";

pub const FIELD_PROTAGONIST: &str = "protagonist";
pub const FIELD_LOCATION: &str = "location";
pub const FIELD_OTHERS: &str = "others";
pub const FIELD_ALL: &str = "all";
pub const FIELD_MEMBERS: &str = "members";
pub const FIELD_DEFAULT_TARGET: &str = "default_target";

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PlayerContextError {
    EmptyProtagonistId,
    CharacterNotFound(String),
    KernelState(StateError),
}

impl fmt::Display for PlayerContextError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::EmptyProtagonistId => {
                write!(f, "protagonist must be a non-empty string or None")
            }
            Self::CharacterNotFound(who) => write!(f, "{who} is not an active character"),
            Self::KernelState(err) => write!(f, "{err}"),
        }
    }
}

impl Error for PlayerContextError {}

impl From<StateError> for PlayerContextError {
    fn from(err: StateError) -> Self {
        Self::KernelState(err)
    }
}

fn normalize_non_empty(raw: Option<&str>) -> Option<&str> {
    raw.filter(|s| !s.is_empty())
}

fn location_of_raw<'a>(state: &'a GameState, who: &str) -> Option<&'a str> {
    let ch = state.characters.get(who)?;
    match ch.data.get(LOCATION_KEY) {
        Some(Value::Str(loc)) if !loc.is_empty() => Some(loc.as_ref()),
        _ => None,
    }
}

fn decode_str_seq(val: Option<&Value>) -> Vec<Arc<str>> {
    let Some(Value::Seq(items)) = val else {
        return Vec::new();
    };
    let mut out: Vec<Arc<str>> = items
        .iter()
        .filter_map(|v| match v {
            Value::Str(s) if !s.is_empty() => Some(s.clone()),
            _ => None,
        })
        .collect();
    if !out.windows(2).all(|w| w[0].as_ref() < w[1].as_ref()) {
        out.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
        out.dedup();
    }
    out
}

fn insert_sorted(bucket: &mut Vec<Arc<str>>, who: &Arc<str>) {
    if let Err(pos) = bucket.binary_search_by(|item| item.as_ref().cmp(who.as_ref())) {
        bucket.insert(pos, who.clone());
    }
}

fn remove_sorted(bucket: &mut Vec<Arc<str>>, who: &str) {
    if let Ok(pos) = bucket.binary_search_by(|item| item.as_ref().cmp(who)) {
        bucket.remove(pos);
    }
}

fn is_valid_index_map(map: &PersistentMap) -> bool {
    matches!(
        map.get(FIELD_PROTAGONIST),
        Some(Value::Null) | Some(Value::Str(_))
    ) && matches!(
        map.get(FIELD_LOCATION),
        Some(Value::Null) | Some(Value::Str(_))
    ) && matches!(map.get(FIELD_OTHERS), Some(Value::Seq(_)))
        && matches!(map.get(FIELD_ALL), Some(Value::Seq(_)))
        && matches!(map.get(FIELD_MEMBERS), Some(Value::Map(_)))
        && matches!(
            map.get(FIELD_DEFAULT_TARGET),
            Some(Value::Null) | Some(Value::Str(_))
        )
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PlayerContextIndex {
    protagonist: Option<Arc<str>>,
    location: Option<Arc<str>>,
    others: Arc<[Arc<str>]>,
    all: Arc<[Arc<str>]>,
    members: BTreeSet<Arc<str>>,
    default_target: Option<Arc<str>>,
}

impl PlayerContextIndex {
    pub fn empty() -> Self {
        Self {
            protagonist: None,
            location: None,
            others: Arc::from([]),
            all: Arc::from([]),
            members: BTreeSet::new(),
            default_target: None,
        }
    }

    fn from_parts(
        protagonist: Arc<str>,
        location: Option<Arc<str>>,
        others_set: BTreeSet<Arc<str>>,
    ) -> Self {
        let others_vec: Vec<Arc<str>> = others_set.iter().cloned().collect();
        let default_target = others_vec.first().cloned();
        let mut members = others_set;
        members.insert(protagonist.clone());
        let all_vec: Vec<Arc<str>> = members.iter().cloned().collect();
        Self {
            protagonist: Some(protagonist),
            location,
            others: Arc::from(others_vec),
            all: Arc::from(all_vec),
            members,
            default_target,
        }
    }

    pub fn build<W, L, I>(protagonist: Option<&str>, location: Option<&str>, entries: I) -> Self
    where
        W: Into<Arc<str>>,
        L: Into<Arc<str>>,
        I: IntoIterator<Item = (W, Option<L>)>,
    {
        let Some(protag) = normalize_non_empty(protagonist) else {
            return Self::empty();
        };
        let protag_arc: Arc<str> = Arc::from(protag);
        let loc_arc = normalize_non_empty(location).map(Arc::<str>::from);
        let mut others_set: BTreeSet<Arc<str>> = BTreeSet::new();
        for (raw_who, raw_loc) in entries {
            let who: Arc<str> = raw_who.into();
            if who.is_empty() || who.as_ref() == protag {
                continue;
            }
            let matches = match loc_arc.as_deref() {
                None => true,
                Some(target_loc) => raw_loc
                    .map(Into::into)
                    .is_some_and(|l: Arc<str>| l.as_ref() == target_loc),
            };
            if matches {
                others_set.insert(who);
            }
        }
        Self::from_parts(protag_arc, loc_arc, others_set)
    }

    pub fn from_room_bucket<W, I>(protagonist: &str, location: &str, bucket: I) -> Self
    where
        W: Into<Arc<str>>,
        I: IntoIterator<Item = W>,
    {
        let Some(protag) = normalize_non_empty(Some(protagonist)) else {
            return Self::empty();
        };
        let protag_arc: Arc<str> = Arc::from(protag);
        let loc_arc = normalize_non_empty(Some(location)).map(Arc::<str>::from);
        let mut others_set: BTreeSet<Arc<str>> = BTreeSet::new();
        for raw_who in bucket {
            let who: Arc<str> = raw_who.into();
            if !who.is_empty() && who.as_ref() != protag {
                others_set.insert(who);
            }
        }
        Self::from_parts(protag_arc, loc_arc, others_set)
    }

    pub fn from_persistent_map(map: &PersistentMap) -> Option<Self> {
        if !is_valid_index_map(map) {
            return None;
        }
        let protagonist = match map.get(FIELD_PROTAGONIST) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            Some(Value::Null) => None,
            _ => return None,
        };
        let Some(protag_arc) = protagonist else {
            return Some(Self::empty());
        };
        let location = match map.get(FIELD_LOCATION) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            Some(Value::Null) => None,
            _ => return None,
        };
        let others_set: BTreeSet<Arc<str>> = decode_str_seq(map.get(FIELD_OTHERS))
            .into_iter()
            .filter(|w| w.as_ref() != protag_arc.as_ref())
            .collect();
        Some(Self::from_parts(protag_arc, location, others_set))
    }

    pub fn to_persistent_map(&self) -> PersistentMap {
        let protag_val = self
            .protagonist
            .as_ref()
            .map_or(Value::Null, |s| Value::Str(s.clone()));
        let loc_val = self
            .location
            .as_ref()
            .map_or(Value::Null, |s| Value::Str(s.clone()));
        let others_val = Value::Seq(self.others.iter().cloned().map(Value::Str).collect());
        let all_val = Value::Seq(self.all.iter().cloned().map(Value::Str).collect());
        let members_map = PersistentMap::from_entries(
            self.members
                .iter()
                .map(|who| (who.clone(), Value::Bool(true))),
        );
        let default_val = self
            .default_target
            .as_ref()
            .map_or(Value::Null, |s| Value::Str(s.clone()));
        PersistentMap::from_entries([
            (Arc::<str>::from(FIELD_PROTAGONIST), protag_val),
            (Arc::<str>::from(FIELD_LOCATION), loc_val),
            (Arc::<str>::from(FIELD_OTHERS), others_val),
            (Arc::<str>::from(FIELD_ALL), all_val),
            (Arc::<str>::from(FIELD_MEMBERS), Value::Map(members_map)),
            (Arc::<str>::from(FIELD_DEFAULT_TARGET), default_val),
        ])
    }

    pub fn apply_delta(&self, transitions: &[(Arc<str>, bool)]) -> Self {
        let Some(protag) = self.protagonist.as_ref() else {
            return self.clone();
        };
        if transitions.is_empty() {
            return self.clone();
        }
        let mut folded: BTreeMap<&str, (Arc<str>, bool)> = BTreeMap::new();
        for (who, in_room) in transitions {
            if who.is_empty() || who.as_ref() == protag.as_ref() {
                continue;
            }
            folded.insert(who.as_ref(), (who.clone(), *in_room));
        }
        if folded.is_empty() {
            return self.clone();
        }
        let mut changed = false;
        for (who_ref, (_, should_be_in)) in &folded {
            if self.members.contains(*who_ref) != *should_be_in {
                changed = true;
                break;
            }
        }
        if !changed {
            return self.clone();
        }
        let mut others_set: BTreeSet<Arc<str>> = self.others.iter().cloned().collect();
        for (_, (who, should_be_in)) in folded {
            if should_be_in {
                others_set.insert(who);
            } else {
                others_set.remove(who.as_ref());
            }
        }
        Self::from_parts(protag.clone(), self.location.clone(), others_set)
    }

    pub fn protagonist(&self) -> Option<&str> {
        self.protagonist.as_deref()
    }

    pub fn location(&self) -> Option<&str> {
        self.location.as_deref()
    }

    pub fn same_room_characters(&self, include_protagonist: bool) -> &[Arc<str>] {
        if include_protagonist {
            &self.all
        } else {
            &self.others
        }
    }

    pub fn in_same_room(&self, who: &str) -> bool {
        !who.is_empty() && self.members.contains(who)
    }

    pub fn default_room_target(&self) -> Option<&str> {
        self.default_target.as_deref()
    }

    pub fn can_see(&self, who: &str) -> bool {
        self.in_same_room(who)
    }
}

pub fn build_empty_index_map() -> PersistentMap {
    PlayerContextIndex::empty().to_persistent_map()
}

pub fn build_same_room_index_map<W, L, I>(
    protagonist: Option<&str>,
    location: Option<&str>,
    entries: I,
) -> PersistentMap
where
    W: Into<Arc<str>>,
    L: Into<Arc<str>>,
    I: IntoIterator<Item = (W, Option<L>)>,
{
    PlayerContextIndex::build(protagonist, location, entries).to_persistent_map()
}

pub fn build_same_room_from_bucket_map<W, I>(
    protagonist: &str,
    location: &str,
    bucket: I,
) -> PersistentMap
where
    W: Into<Arc<str>>,
    I: IntoIterator<Item = W>,
{
    PlayerContextIndex::from_room_bucket(protagonist, location, bucket).to_persistent_map()
}

pub fn apply_same_room_map_delta(
    base: &PersistentMap,
    transitions: &[(Arc<str>, bool)],
) -> Vec<(Arc<str>, MapUpdateOp)> {
    if transitions.is_empty() {
        return Vec::new();
    }
    let Some(Value::Str(protag)) = base.get(FIELD_PROTAGONIST) else {
        return Vec::new();
    };
    if protag.is_empty() {
        return Vec::new();
    }
    let Some(Value::Map(members)) = base.get(FIELD_MEMBERS) else {
        return Vec::new();
    };
    let mut folded: BTreeMap<&str, (Arc<str>, bool)> = BTreeMap::new();
    for (who, in_room) in transitions {
        if who.is_empty() || who.as_ref() == protag.as_ref() {
            continue;
        }
        folded.insert(who.as_ref(), (who.clone(), *in_room));
    }
    if folded.is_empty() {
        return Vec::new();
    }

    let mut actual: Vec<(Arc<str>, bool)> = Vec::new();
    for (who_ref, (who, should_be_in)) in folded {
        if members.contains_key(who_ref) != should_be_in {
            actual.push((who, should_be_in));
        }
    }
    if actual.is_empty() {
        return Vec::new();
    }

    let mut others = decode_str_seq(base.get(FIELD_OTHERS));
    let mut all = decode_str_seq(base.get(FIELD_ALL));
    let mut members_mut = members.mutate();
    for (who, should_be_in) in actual {
        if should_be_in {
            insert_sorted(&mut others, &who);
            insert_sorted(&mut all, &who);
            members_mut.set(who, Value::Bool(true));
        } else {
            remove_sorted(&mut others, who.as_ref());
            remove_sorted(&mut all, who.as_ref());
            members_mut.remove(who.as_ref());
        }
    }
    let new_default = others
        .first()
        .cloned()
        .map_or(Value::Null, Value::Str);
    let old_default = base.get(FIELD_DEFAULT_TARGET);

    let mut updates = Vec::with_capacity(4);
    updates.push((
        Arc::<str>::from(FIELD_OTHERS),
        MapUpdateOp::Set(Value::Seq(others.into_iter().map(Value::Str).collect())),
    ));
    updates.push((
        Arc::<str>::from(FIELD_ALL),
        MapUpdateOp::Set(Value::Seq(all.into_iter().map(Value::Str).collect())),
    ));
    updates.push((
        Arc::<str>::from(FIELD_MEMBERS),
        MapUpdateOp::Set(Value::Map(members_mut.finish())),
    ));
    if old_default != Some(&new_default) {
        updates.push((
            Arc::<str>::from(FIELD_DEFAULT_TARGET),
            MapUpdateOp::Set(new_default),
        ));
    }
    updates
}

pub fn protagonist<'a>(state: &'a GameState) -> Option<&'a str> {
    match state.data.get(PROTAGONIST_KEY) {
        Some(Value::Str(who)) if !who.is_empty() && state.characters.contains_key(who.as_ref()) => {
            Some(who.as_ref())
        }
        _ => None,
    }
}

pub fn is_protagonist(state: &GameState, who: &str) -> bool {
    !who.is_empty() && protagonist(state) == Some(who)
}

pub fn set_protagonist_state(
    state: &GameState,
    who: Option<&str>,
) -> Result<GameState, PlayerContextError> {
    match who {
        None => {
            if matches!(state.data.get(PROTAGONIST_KEY), None | Some(Value::Null)) {
                return Ok(state.clone());
            }
            Ok(state.with_value(None, PROTAGONIST_KEY, Value::Null)?)
        }
        Some("") => Err(PlayerContextError::EmptyProtagonistId),
        Some(target) => {
            if !state.characters.contains_key(target) {
                return Err(PlayerContextError::CharacterNotFound(target.to_string()));
            }
            if matches!(state.data.get(PROTAGONIST_KEY), Some(Value::Str(cur)) if cur.as_ref() == target)
            {
                return Ok(state.clone());
            }
            Ok(state.with_value(None, PROTAGONIST_KEY, Value::from(target))?)
        }
    }
}

pub fn same_room_characters(state: &GameState, include_protagonist: bool) -> Vec<Arc<str>> {
    if let Some(Value::Map(idx)) = state.index_value(SAME_ROOM_INDEX_KEY) {
        if is_valid_index_map(idx) {
            let field = if include_protagonist {
                FIELD_ALL
            } else {
                FIELD_OTHERS
            };
            return decode_str_seq(idx.get(field));
        }
    }
    let Some(protag) = protagonist(state) else {
        return Vec::new();
    };
    let protag_loc = location_of_raw(state, protag);
    let mut found: Vec<Arc<str>> = state
        .characters
        .iter()
        .filter_map(|(who, _)| {
            if who.as_ref() == protag {
                return include_protagonist.then(|| who.clone());
            }
            let in_room = match protag_loc {
                None => true,
                Some(loc) => location_of_raw(state, who.as_ref()) == Some(loc),
            };
            in_room.then(|| who.clone())
        })
        .collect();
    found.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
    found
}

pub fn in_same_room(state: &GameState, who: &str) -> bool {
    if who.is_empty() {
        return false;
    }
    if let Some(Value::Map(idx)) = state.index_value(SAME_ROOM_INDEX_KEY) {
        if is_valid_index_map(idx) {
            return match idx.get(FIELD_MEMBERS) {
                Some(Value::Map(members)) => members.contains_key(who),
                _ => false,
            };
        }
    }
    let Some(protag) = protagonist(state) else {
        return false;
    };
    if !state.characters.contains_key(who) {
        return false;
    }
    if who == protag {
        return true;
    }
    match location_of_raw(state, protag) {
        None => true,
        Some(loc) => location_of_raw(state, who) == Some(loc),
    }
}

pub fn default_room_target(state: &GameState) -> Option<Arc<str>> {
    if let Some(Value::Map(idx)) = state.index_value(SAME_ROOM_INDEX_KEY) {
        if is_valid_index_map(idx) {
            return match idx.get(FIELD_DEFAULT_TARGET) {
                Some(Value::Str(target)) if !target.is_empty() => Some(target.clone()),
                _ => None,
            };
        }
    }
    same_room_characters(state, false).into_iter().next()
}

pub fn can_see(state: &GameState, who: &str) -> bool {
    in_same_room(state, who)
}

pub fn build_index_for_state(state: &GameState) -> PersistentMap {
    let Some(protag) = protagonist(state) else {
        return build_empty_index_map();
    };
    let protag_loc = location_of_raw(state, protag);
    let entries = state.characters.iter().map(|(who, _)| {
        let loc = location_of_raw(state, who.as_ref()).map(Arc::<str>::from);
        (who.clone(), loc)
    });
    build_same_room_index_map(Some(protag), protag_loc, entries)
}

pub fn rebuild_index(state: &GameState) -> GameState {
    state.with_index(SAME_ROOM_INDEX_KEY, Value::Map(build_index_for_state(state)))
}

pub fn maintain_state(
    _before: &GameState,
    after: &GameState,
    delta: &CommitDelta,
) -> Result<GameState, StateError> {
    let mut current = after.clone();
    let raw_protag_present = !matches!(
        current.data.get(PROTAGONIST_KEY),
        None | Some(Value::Null)
    );
    let after_protag = protagonist(&current).map(Arc::<str>::from);
    if raw_protag_present && after_protag.is_none() {
        current = current.with_value(None, PROTAGONIST_KEY, Value::Null)?;
    }

    let Some(Value::Map(raw_idx)) = current.index_value(SAME_ROOM_INDEX_KEY) else {
        return Ok(rebuild_index(&current));
    };
    if !is_valid_index_map(raw_idx) {
        return Ok(rebuild_index(&current));
    }

    let idx_protag = match raw_idx.get(FIELD_PROTAGONIST) {
        Some(Value::Str(s)) if !s.is_empty() => Some(s.as_ref()),
        _ => None,
    };
    let idx_loc = match raw_idx.get(FIELD_LOCATION) {
        Some(Value::Str(s)) if !s.is_empty() => Some(s.as_ref()),
        _ => None,
    };

    let Some(protag) = after_protag else {
        let already_empty = idx_protag.is_none()
            && idx_loc.is_none()
            && matches!(raw_idx.get(FIELD_OTHERS), Some(Value::Seq(s)) if s.is_empty())
            && matches!(raw_idx.get(FIELD_ALL), Some(Value::Seq(s)) if s.is_empty());
        if already_empty {
            return Ok(current);
        }
        return Ok(current.with_index(SAME_ROOM_INDEX_KEY, Value::Map(build_empty_index_map())));
    };

    let after_loc = location_of_raw(&current, protag.as_ref());
    if idx_protag != Some(protag.as_ref()) || idx_loc != after_loc {
        return Ok(rebuild_index(&current));
    }

    let mut touched: BTreeSet<&str> = BTreeSet::new();
    if let Some(whos) = delta.char_keys.get(LOCATION_KEY) {
        for who in whos {
            if who.as_ref() != protag.as_ref() {
                touched.insert(who.as_ref());
            }
        }
    }
    for who in &delta.roster_touched {
        if who.as_ref() != protag.as_ref() {
            touched.insert(who.as_ref());
        }
    }
    if touched.is_empty() {
        return Ok(current);
    }

    let transitions: Vec<(Arc<str>, bool)> = touched
        .into_iter()
        .map(|who| {
            let in_room = current.characters.contains_key(who)
                && match after_loc {
                    None => true,
                    Some(loc) => location_of_raw(&current, who) == Some(loc),
                };
            (Arc::from(who), in_room)
        })
        .collect();
    let updates = apply_same_room_map_delta(raw_idx, &transitions);
    if updates.is_empty() {
        return Ok(current);
    }
    Ok(current.with_index_updates(SAME_ROOM_INDEX_KEY, &updates))
}

pub fn register_commit_maintainer(
    router: &mut CommitRouter,
    module: impl Into<Arc<str>>,
) -> Result<(), StateError> {
    let watch = WatchSpec::new([LOCATION_KEY], [PROTAGONIST_KEY], true)?;
    router.add_native(module, watch, Arc::new(maintain_state))
}

#[cfg(test)]
mod tests {
    use super::*;
    use erark_core::{Action, Character, Characters, StateBatch, apply_transition};

    fn mk_char(who: &str, loc: Option<&str>) -> Arc<Character> {
        let mut data = PersistentMap::empty();
        if let Some(l) = loc {
            data = data.insert(LOCATION_KEY, Value::from(l));
        }
        Arc::new(Character::new(
            Action::in_progress(who, "kernel.Idle", Value::Null, 0, 1).unwrap(),
            data,
        ))
    }

    fn mk_state(entries: &[(&str, Option<&str>)], protag: Option<&str>) -> GameState {
        let chars = Characters::from_entries(
            entries
                .iter()
                .map(|(who, loc)| (*who, mk_char(who, *loc))),
        );
        let mut data = PersistentMap::empty();
        if let Some(p) = protag {
            data = data.insert(PROTAGONIST_KEY, Value::from(p));
        }
        GameState::new(0, chars, data, PersistentMap::empty())
    }

    fn strs(items: Vec<Arc<str>>) -> Vec<String> {
        items.into_iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn protagonist_queries_and_set_validation() {
        let s0 = mk_state(&[("alice", Some("bridge")), ("bob", Some("dorm"))], None);
        assert_eq!(protagonist(&s0), None);
        assert!(!is_protagonist(&s0, "alice"));
        assert!(!can_see(&s0, "alice"));
        assert!(!in_same_room(&s0, "alice"));
        assert_eq!(default_room_target(&s0), None);
        assert!(same_room_characters(&s0, false).is_empty());
        assert!(same_room_characters(&s0, true).is_empty());

        let s1 = set_protagonist_state(&s0, Some("alice")).unwrap();
        assert_eq!(protagonist(&s1), Some("alice"));
        assert!(is_protagonist(&s1, "alice"));
        assert!(!is_protagonist(&s1, "bob"));
        assert_eq!(set_protagonist_state(&s1, Some("alice")).unwrap(), s1);

        assert_eq!(
            set_protagonist_state(&s1, Some("")),
            Err(PlayerContextError::EmptyProtagonistId)
        );
        assert_eq!(
            set_protagonist_state(&s1, Some("ghost")),
            Err(PlayerContextError::CharacterNotFound("ghost".to_string()))
        );

        let s2 = set_protagonist_state(&s1, None).unwrap();
        assert_eq!(protagonist(&s2), None);
        assert_eq!(set_protagonist_state(&s2, None).unwrap(), s2);
    }

    #[test]
    fn indexed_and_unindexed_queries_match_in_located_and_unlocated_modes() {
        let raw_located = mk_state(
            &[
                ("charlie", Some("bridge")),
                ("alice", Some("bridge")),
                ("bob", Some("dorm")),
                ("drifter", None),
            ],
            Some("alice"),
        );
        let idx_located = rebuild_index(&raw_located);
        assert_eq!(raw_located, idx_located);
        assert!(idx_located.index_value(SAME_ROOM_INDEX_KEY).is_some());

        for state in [&raw_located, &idx_located] {
            assert_eq!(strs(same_room_characters(state, false)), vec!["charlie"]);
            assert_eq!(
                strs(same_room_characters(state, true)),
                vec!["alice", "charlie"]
            );
            assert!(in_same_room(state, "alice"));
            assert!(in_same_room(state, "charlie"));
            assert!(!in_same_room(state, "bob"));
            assert!(!in_same_room(state, "drifter"));
            assert!(!in_same_room(state, "ghost"));
            assert_eq!(default_room_target(state).as_deref(), Some("charlie"));
            assert!(can_see(state, "alice"));
            assert!(can_see(state, "charlie"));
            assert!(!can_see(state, "bob"));
            assert!(!can_see(state, "drifter"));
            assert!(!can_see(state, "ghost"));
        }

        let raw_unlocated = mk_state(
            &[("charlie", None), ("alice", None), ("bob", None)],
            Some("alice"),
        );
        let idx_unlocated = rebuild_index(&raw_unlocated);
        for state in [&raw_unlocated, &idx_unlocated] {
            assert_eq!(
                strs(same_room_characters(state, false)),
                vec!["bob", "charlie"]
            );
            assert_eq!(
                strs(same_room_characters(state, true)),
                vec!["alice", "bob", "charlie"]
            );
            assert!(in_same_room(state, "alice"));
            assert!(in_same_room(state, "bob"));
            assert!(in_same_room(state, "charlie"));
            assert!(!in_same_room(state, "ghost"));
            assert_eq!(default_room_target(state).as_deref(), Some("bob"));
            assert!(can_see(state, "bob"));
            assert!(!can_see(state, "ghost"));
        }
    }

    #[test]
    fn commit_router_maintains_index_and_clears_removed_protagonist() {
        let mut router = CommitRouter::new();
        register_commit_maintainer(&mut router, "player_context").unwrap();
        router.load(["player_context"]);

        let s0 = rebuild_index(&mk_state(
            &[
                ("alice", Some("bridge")),
                ("bob", Some("dorm")),
                ("carol", Some("medbay")),
            ],
            Some("alice"),
        ));
        assert_eq!(default_room_target(&s0), None);

        let mut b1 = StateBatch::new(s0.clone());
        b1.set_value(Some("bob"), LOCATION_KEY, Value::from("bridge"))
            .unwrap();
        let c1 = b1.finish_tracked();
        let (s1, _) = apply_transition(
            &router,
            &s0,
            c1.state,
            &c1.changed_slots,
            &c1.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert_eq!(strs(same_room_characters(&s1, false)), vec!["bob"]);
        assert_eq!(default_room_target(&s1).as_deref(), Some("bob"));
        assert!(can_see(&s1, "bob"));

        let mut b_noop = StateBatch::new(s1.clone());
        b_noop
            .set_value(Some("carol"), LOCATION_KEY, Value::from("dorm"))
            .unwrap();
        let c_noop = b_noop.finish_tracked();
        let (s_noop, _) = apply_transition(
            &router,
            &s1,
            c_noop.state,
            &c_noop.changed_slots,
            &c_noop.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert!(s1.index.ptr_eq(&s_noop.index));

        let mut b2 = StateBatch::new(s_noop.clone());
        b2.set_value(Some("alice"), LOCATION_KEY, Value::from("dorm"))
            .unwrap();
        let c2 = b2.finish_tracked();
        let (s2, _) = apply_transition(
            &router,
            &s_noop,
            c2.state,
            &c2.changed_slots,
            &c2.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert_eq!(strs(same_room_characters(&s2, false)), vec!["carol"]);
        assert_eq!(default_room_target(&s2).as_deref(), Some("carol"));
        assert!(!can_see(&s2, "bob"));
        assert!(can_see(&s2, "carol"));

        let mut b3 = StateBatch::new(s2.clone());
        b3.remove_character("alice").unwrap();
        let c3 = b3.finish_tracked();
        let (s3, _) = apply_transition(
            &router,
            &s2,
            c3.state,
            &c3.changed_slots,
            &c3.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert_eq!(protagonist(&s3), None);
        assert_eq!(s3.data.get(PROTAGONIST_KEY), Some(&Value::Null));
        assert!(same_room_characters(&s3, true).is_empty());
        assert_eq!(default_room_target(&s3), None);
        assert!(!can_see(&s3, "carol"));
    }

    #[test]
    fn player_context_index_roundtrip_and_delta_parity() {
        let idx = PlayerContextIndex::build(
            Some("alice"),
            Some("bridge"),
            [
                ("charlie", Some("bridge")),
                ("bob", Some("dorm")),
                ("alice", Some("bridge")),
            ],
        );
        assert_eq!(idx.protagonist(), Some("alice"));
        assert_eq!(idx.location(), Some("bridge"));
        assert_eq!(idx.default_room_target(), Some("charlie"));
        assert!(idx.in_same_room("alice"));
        assert!(idx.in_same_room("charlie"));
        assert!(!idx.in_same_room("bob"));

        let pm = idx.to_persistent_map();
        let decoded = PlayerContextIndex::from_persistent_map(&pm).unwrap();
        assert_eq!(idx, decoded);

        let updated = idx.apply_delta(&[
            (Arc::from("bob"), true),
            (Arc::from("charlie"), false),
            (Arc::from("alice"), false),
        ]);
        assert_eq!(updated.default_room_target(), Some("bob"));
        assert!(updated.in_same_room("alice"));
        assert!(updated.in_same_room("bob"));
        assert!(!updated.in_same_room("charlie"));

        let from_bucket =
            PlayerContextIndex::from_room_bucket("alice", "bridge", ["bob", "alice"]);
        assert_eq!(updated, from_bucket);

        let noop_updates = apply_same_room_map_delta(&pm, &[(Arc::from("bob"), false)]);
        assert!(noop_updates.is_empty());
    }
}
