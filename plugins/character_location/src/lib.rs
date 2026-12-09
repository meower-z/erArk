use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::fmt;
use std::sync::Arc;

use erark_core::{
    CommitDelta, CommitRouter, GameState, MapUpdateOp, PersistentMap, StateError, Value, WatchSpec,
};

pub const LOCATION_KEY: &str = "character_location.location";
pub const INDEX_KEY: &str = "character_location.by_location";
pub const RELOCATE_HOOK: &str = "character_location.Relocate";

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LocationError {
    CharacterNotFound(String),
    EmptyLocationId,
    InvalidLocationValue,
}

impl fmt::Display for LocationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            LocationError::CharacterNotFound(who) => write!(f, "{who} is not an active character"),
            LocationError::EmptyLocationId => write!(f, "location_id must be a non-empty string"),
            LocationError::InvalidLocationValue => {
                write!(f, "stored location value must be None or a non-empty string")
            }
        }
    }
}

impl Error for LocationError {}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LocationTransition {
    pub who: Arc<str>,
    pub old: Option<Arc<str>>,
    pub new: Option<Arc<str>>,
}

fn normalize_non_empty(loc: Option<&str>) -> Option<&str> {
    loc.filter(|s| !s.is_empty())
}

fn normalize_arc(loc: Option<&Arc<str>>) -> Option<Arc<str>> {
    loc.filter(|s| !s.is_empty()).cloned()
}

pub fn location_of<'a>(state: &'a GameState, who: &str) -> Option<&'a str> {
    let character = state.characters.get(who)?;
    match character.data.get(LOCATION_KEY) {
        Some(Value::Str(loc)) if !loc.is_empty() => Some(loc.as_ref()),
        _ => None,
    }
}

pub fn occupants(state: &GameState, location_id: &str) -> Vec<Arc<str>> {
    if location_id.is_empty() {
        return Vec::new();
    }
    if let Some(Value::Map(by_loc)) = state.index_value(INDEX_KEY) {
        return match by_loc.get(location_id) {
            Some(Value::Seq(items)) => items
                .iter()
                .filter_map(|v| match v {
                    Value::Str(who) => Some(who.clone()),
                    _ => None,
                })
                .collect(),
            _ => Vec::new(),
        };
    }
    let mut found: Vec<Arc<str>> = state
        .characters
        .iter()
        .filter_map(|(who, ch)| match ch.data.get(LOCATION_KEY) {
            Some(Value::Str(loc)) if loc.as_ref() == location_id => Some(who.clone()),
            _ => None,
        })
        .collect();
    found.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
    found
}

pub fn headcount(state: &GameState, location_id: &str) -> usize {
    if location_id.is_empty() {
        return 0;
    }
    if let Some(Value::Map(by_loc)) = state.index_value(INDEX_KEY) {
        return match by_loc.get(location_id) {
            Some(Value::Seq(items)) => items.len(),
            _ => 0,
        };
    }
    state
        .characters
        .iter()
        .filter(|(_, ch)| match ch.data.get(LOCATION_KEY) {
            Some(Value::Str(loc)) => loc.as_ref() == location_id,
            _ => false,
        })
        .count()
}

pub fn same_location(state: &GameState, who_a: &str, who_b: &str) -> bool {
    let Some(loc_a) = location_of(state, who_a) else {
        return false;
    };
    if who_a == who_b {
        return true;
    }
    location_of(state, who_b) == Some(loc_a)
}

pub fn plan_relocate(
    state: &GameState,
    who: &str,
    target_location: Option<&str>,
) -> Result<Option<LocationTransition>, LocationError> {
    if matches!(target_location, Some("")) {
        return Err(LocationError::EmptyLocationId);
    }
    let Some(character) = state.characters.get(who) else {
        return Err(LocationError::CharacterNotFound(who.to_string()));
    };
    let old = match character.data.get(LOCATION_KEY) {
        None | Some(Value::Null) => None,
        Some(Value::Str(loc)) if !loc.is_empty() => Some(loc.clone()),
        _ => return Err(LocationError::InvalidLocationValue),
    };
    if old.as_deref() == target_location {
        return Ok(None);
    }
    Ok(Some(LocationTransition {
        who: Arc::from(who),
        old,
        new: target_location.map(Arc::from),
    }))
}

pub fn build_by_location_from_pairs<W, L, I>(pairs: I) -> PersistentMap
where
    W: Into<Arc<str>>,
    L: Into<Arc<str>>,
    I: IntoIterator<Item = (W, L)>,
{
    let mut grouped: BTreeMap<Arc<str>, BTreeSet<Arc<str>>> = BTreeMap::new();
    for (who, loc) in pairs {
        let loc_arc: Arc<str> = loc.into();
        if loc_arc.is_empty() {
            continue;
        }
        grouped.entry(loc_arc).or_default().insert(who.into());
    }
    if grouped.is_empty() {
        return PersistentMap::empty();
    }
    let entries = grouped.into_iter().map(|(loc, members)| {
        let seq: Vec<Value> = members.into_iter().map(Value::Str).collect();
        (loc, Value::Seq(seq.into()))
    });
    PersistentMap::from_entries(entries)
}

pub fn build_by_location(state: &GameState) -> PersistentMap {
    let pairs = state
        .characters
        .iter()
        .filter_map(|(who, ch)| match ch.data.get(LOCATION_KEY) {
            Some(Value::Str(loc)) if !loc.is_empty() => Some((who.clone(), loc.clone())),
            _ => None,
        });
    build_by_location_from_pairs(pairs)
}

pub fn rebuild_index(state: &GameState) -> GameState {
    state.with_index(INDEX_KEY, Value::Map(build_by_location(state)))
}

fn decode_bucket(base: &PersistentMap, loc: &str) -> Vec<Arc<str>> {
    let Some(Value::Seq(items)) = base.get(loc) else {
        return Vec::new();
    };
    let mut out: Vec<Arc<str>> = items
        .iter()
        .filter_map(|v| match v {
            Value::Str(who) => Some(who.clone()),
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

pub fn apply_occupancy_delta(
    base: &PersistentMap,
    transitions: &[(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)],
) -> Vec<(Arc<str>, MapUpdateOp)> {
    if transitions.is_empty() {
        return Vec::new();
    }
    if transitions.len() == 1 {
        let (who, raw_old, raw_new) = &transitions[0];
        let old_loc = normalize_arc(raw_old.as_ref());
        let new_loc = normalize_arc(raw_new.as_ref());
        if old_loc != new_loc {
            let mut updates: Vec<(Arc<str>, MapUpdateOp)> = Vec::with_capacity(2);
            if let Some(old) = old_loc {
                let mut bucket = decode_bucket(base, old.as_ref());
                let orig_len = bucket.len();
                remove_sorted(&mut bucket, who.as_ref());
                if bucket.is_empty() {
                    if base.contains_key(old.as_ref()) {
                        updates.push((old, MapUpdateOp::Delete));
                    }
                } else if bucket.len() != orig_len {
                    let new_val = Value::Seq(bucket.into_iter().map(Value::Str).collect());
                    updates.push((old, MapUpdateOp::Set(new_val)));
                }
            }
            if let Some(new) = new_loc {
                let mut bucket = decode_bucket(base, new.as_ref());
                let orig_len = bucket.len();
                insert_sorted(&mut bucket, who);
                if bucket.len() != orig_len {
                    let new_val = Value::Seq(bucket.into_iter().map(Value::Str).collect());
                    updates.push((new, MapUpdateOp::Set(new_val)));
                }
            }
            return updates;
        }
    }
    let mut touched_buckets: BTreeMap<Arc<str>, Vec<Arc<str>>> = BTreeMap::new();
    for (who, raw_old, raw_new) in transitions {
        let old_loc = normalize_arc(raw_old.as_ref());
        let new_loc = normalize_arc(raw_new.as_ref());
        if old_loc == new_loc {
            if let Some(loc) = new_loc {
                let already_present = match touched_buckets.get(&loc) {
                    Some(bucket) => bucket
                        .binary_search_by(|item| item.as_ref().cmp(who.as_ref()))
                        .is_ok(),
                    None => match base.get(loc.as_ref()) {
                        Some(Value::Seq(items)) => items
                            .iter()
                            .any(|v| matches!(v, Value::Str(s) if s.as_ref() == who.as_ref())),
                        _ => false,
                    },
                };
                if !already_present {
                    let bucket = touched_buckets
                        .entry(loc.clone())
                        .or_insert_with(|| decode_bucket(base, loc.as_ref()));
                    insert_sorted(bucket, who);
                }
            }
            continue;
        }
        if let Some(old) = old_loc {
            let bucket = touched_buckets
                .entry(old.clone())
                .or_insert_with(|| decode_bucket(base, old.as_ref()));
            remove_sorted(bucket, who.as_ref());
        }
        if let Some(new) = new_loc {
            let bucket = touched_buckets
                .entry(new.clone())
                .or_insert_with(|| decode_bucket(base, new.as_ref()));
            insert_sorted(bucket, who);
        }
    }

    let mut updates: Vec<(Arc<str>, MapUpdateOp)> = Vec::new();
    for (loc, bucket) in touched_buckets {
        if bucket.is_empty() {
            if base.contains_key(loc.as_ref()) {
                updates.push((loc, MapUpdateOp::Delete));
            }
        } else {
            let new_val = Value::Seq(bucket.into_iter().map(Value::Str).collect());
            if base.get(loc.as_ref()) != Some(&new_val) {
                updates.push((loc, MapUpdateOp::Set(new_val)));
            }
        }
    }
    updates
}

pub fn maintain_index(
    before: &GameState,
    after: &GameState,
    delta: &CommitDelta,
) -> Result<GameState, StateError> {
    let mut touched: BTreeSet<&str> = BTreeSet::new();
    if let Some(whos) = delta.char_keys.get(LOCATION_KEY) {
        for who in whos {
            touched.insert(who.as_ref());
        }
    }
    for who in &delta.roster_touched {
        touched.insert(who.as_ref());
    }
    if touched.is_empty() {
        return Ok(after.clone());
    }
    let Some(Value::Map(current)) = after.index_value(INDEX_KEY) else {
        return Ok(rebuild_index(after));
    };
    let transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> = touched
        .into_iter()
        .map(|who| {
            (
                Arc::from(who),
                normalize_non_empty(location_of(before, who)).map(Arc::from),
                normalize_non_empty(location_of(after, who)).map(Arc::from),
            )
        })
        .collect();
    let updates = apply_occupancy_delta(current, &transitions);
    if updates.is_empty() {
        return Ok(after.clone());
    }
    Ok(after.with_index_updates(INDEX_KEY, &updates))
}

pub fn register_commit_maintainer(
    router: &mut CommitRouter,
    module: impl Into<Arc<str>>,
) -> Result<(), StateError> {
    let watch = WatchSpec::new([LOCATION_KEY], Vec::<&str>::new(), true)?;
    router.add_native(module, watch, Arc::new(maintain_index))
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

    fn mk_state(entries: &[(&str, Option<&str>)]) -> GameState {
        let chars = Characters::from_entries(
            entries
                .iter()
                .map(|(who, loc)| (*who, mk_char(who, *loc))),
        );
        GameState::new(0, chars, PersistentMap::empty(), PersistentMap::empty())
    }

    fn strs(items: Vec<Arc<str>>) -> Vec<String> {
        items.into_iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn queries_work_both_unindexed_and_indexed_with_sorted_occupants() {
        let raw = mk_state(&[
            ("charlie", Some("bridge")),
            ("alice", Some("bridge")),
            ("bob", Some("dorm")),
            ("drifter", None),
        ]);
        let indexed = rebuild_index(&raw);

        for state in [&raw, &indexed] {
            assert_eq!(location_of(state, "alice"), Some("bridge"));
            assert_eq!(location_of(state, "bob"), Some("dorm"));
            assert_eq!(location_of(state, "drifter"), None);
            assert_eq!(location_of(state, "ghost"), None);

            assert_eq!(strs(occupants(state, "bridge")), vec!["alice", "charlie"]);
            assert_eq!(strs(occupants(state, "dorm")), vec!["bob"]);
            assert!(occupants(state, "empty").is_empty());
            assert!(occupants(state, "").is_empty());

            assert_eq!(headcount(state, "bridge"), 2);
            assert_eq!(headcount(state, "dorm"), 1);
            assert_eq!(headcount(state, "empty"), 0);
            assert_eq!(headcount(state, ""), 0);

            assert!(same_location(state, "alice", "charlie"));
            assert!(same_location(state, "alice", "alice"));
            assert!(!same_location(state, "alice", "bob"));
            assert!(!same_location(state, "drifter", "drifter"));
            assert!(!same_location(state, "ghost", "ghost"));
            assert!(!same_location(state, "alice", "ghost"));
        }

        assert_eq!(raw, indexed);
        assert!(indexed.data.is_empty());
        assert!(indexed.index_value(INDEX_KEY).is_some());
    }

    #[test]
    fn plan_relocate_validates_and_short_circuits_idempotent_moves() {
        let state = rebuild_index(&mk_state(&[
            ("alice", Some("bridge")),
            ("drifter", None),
        ]));

        assert_eq!(plan_relocate(&state, "alice", Some("bridge")).unwrap(), None);
        assert_eq!(plan_relocate(&state, "drifter", None).unwrap(), None);

        let moved = plan_relocate(&state, "alice", Some("dorm"))
            .unwrap()
            .expect("expected transition");
        assert_eq!(moved.who.as_ref(), "alice");
        assert_eq!(moved.old.as_deref(), Some("bridge"));
        assert_eq!(moved.new.as_deref(), Some("dorm"));

        let unplaced = plan_relocate(&state, "alice", None)
            .unwrap()
            .expect("expected unplace transition");
        assert_eq!(unplaced.old.as_deref(), Some("bridge"));
        assert_eq!(unplaced.new, None);

        assert_eq!(
            plan_relocate(&state, "ghost", Some("dorm")),
            Err(LocationError::CharacterNotFound("ghost".to_string()))
        );
        assert_eq!(
            plan_relocate(&state, "alice", Some("")),
            Err(LocationError::EmptyLocationId)
        );

        let corrupted = state
            .with_value(Some("alice"), LOCATION_KEY, Value::from(42i64))
            .unwrap();
        assert_eq!(
            plan_relocate(&corrupted, "alice", Some("dorm")),
            Err(LocationError::InvalidLocationValue)
        );
    }

    #[test]
    fn commit_router_maintains_reverse_index_incrementally_across_relocate_and_roster() {
        let mut router = CommitRouter::new();
        register_commit_maintainer(&mut router, "character_location").unwrap();
        router.load(["character_location"]);

        let s0 = rebuild_index(&mk_state(&[
            ("alice", Some("bridge")),
            ("bob", Some("dorm")),
        ]));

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

        assert_eq!(strs(occupants(&s1, "bridge")), vec!["alice", "bob"]);
        assert_eq!(headcount(&s1, "dorm"), 0);
        if let Some(Value::Map(by_loc)) = s1.index_value(INDEX_KEY) {
            assert!(!by_loc.contains_key("dorm"));
        } else {
            panic!("expected by_location map");
        }

        let mut b2 = StateBatch::new(s1.clone());
        let new_act = Action::in_progress("carol", "kernel.Idle", Value::Null, 0, 1).unwrap();
        b2.add_character(
            "carol",
            new_act,
            PersistentMap::empty().insert(LOCATION_KEY, Value::from("medbay")),
        )
        .unwrap();
        b2.remove_character("alice").unwrap();
        let c2 = b2.finish_tracked();
        let (s2, _) = apply_transition(
            &router,
            &s1,
            c2.state,
            &c2.changed_slots,
            &c2.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();

        assert_eq!(strs(occupants(&s2, "bridge")), vec!["bob"]);
        assert_eq!(strs(occupants(&s2, "medbay")), vec!["carol"]);
        assert_eq!(location_of(&s2, "alice"), None);

        assert_eq!(strs(occupants(&s0, "bridge")), vec!["alice"]);
        assert_eq!(strs(occupants(&s0, "dorm")), vec!["bob"]);

        let mut b3 = StateBatch::new(s2.clone());
        b3.set_value(Some("bob"), LOCATION_KEY, Value::Null).unwrap();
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

        assert_eq!(headcount(&s3, "bridge"), 0);
        assert_eq!(location_of(&s3, "bob"), None);
        assert_eq!(strs(occupants(&s3, "medbay")), vec!["carol"]);
    }

    #[test]
    fn maintain_index_rebuilds_when_index_missing_and_handles_room_swaps() {
        let mut router = CommitRouter::new();
        register_commit_maintainer(&mut router, "character_location").unwrap();
        router.load(["character_location"]);

        let unindexed = mk_state(&[("alice", Some("room_a")), ("bob", Some("room_b"))]);
        let mut b1 = StateBatch::new(unindexed.clone());
        b1.set_value(Some("alice"), LOCATION_KEY, Value::from("room_b"))
            .unwrap();
        b1.set_value(Some("bob"), LOCATION_KEY, Value::from("room_a"))
            .unwrap();
        let c1 = b1.finish_tracked();
        let (after, _) = apply_transition(
            &router,
            &unindexed,
            c1.state,
            &c1.changed_slots,
            &c1.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();

        assert_eq!(strs(occupants(&after, "room_a")), vec!["bob"]);
        assert_eq!(strs(occupants(&after, "room_b")), vec!["alice"]);
        assert!(after.index_value(INDEX_KEY).is_some());

        let mut b2 = StateBatch::new(after.clone());
        b2.set_value(Some("alice"), LOCATION_KEY, Value::from("room_a"))
            .unwrap();
        b2.set_value(Some("bob"), LOCATION_KEY, Value::from("room_b"))
            .unwrap();
        let c2 = b2.finish_tracked();
        let (swapped_back, _) = apply_transition(
            &router,
            &after,
            c2.state,
            &c2.changed_slots,
            &c2.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert_eq!(strs(occupants(&swapped_back, "room_a")), vec!["alice"]);
        assert_eq!(strs(occupants(&swapped_back, "room_b")), vec!["bob"]);
    }

    #[test]
    fn unrelated_char_keys_and_noop_deltas_preserve_index_identity() {
        let mut router = CommitRouter::new();
        register_commit_maintainer(&mut router, "character_location").unwrap();
        router.load(["character_location"]);

        let s0 = rebuild_index(&mk_state(&[
            ("alice", Some("bridge")),
            ("bob", Some("dorm")),
        ]));
        let mut batch = StateBatch::new(s0.clone());
        batch
            .set_value(Some("alice"), "hp", Value::from(100i64))
            .unwrap();
        let committed = batch.finish_tracked();
        let (s1, _) = apply_transition(
            &router,
            &s0,
            committed.state,
            &committed.changed_slots,
            &committed.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert!(s0.index.ptr_eq(&s1.index));

        let Some(Value::Map(by_loc)) = s0.index_value(INDEX_KEY) else {
            panic!("expected index map");
        };
        assert!(apply_occupancy_delta(by_loc, &[]).is_empty());
        let noop_leave = vec![(Arc::from("ghost"), Some(Arc::from("nonexistent")), None)];
        assert!(apply_occupancy_delta(by_loc, &noop_leave).is_empty());
        let same_room = vec![(
            Arc::from("alice"),
            Some(Arc::from("bridge")),
            Some(Arc::from("bridge")),
        )];
        assert!(apply_occupancy_delta(by_loc, &same_room).is_empty());
    }

    #[test]
    fn build_from_pairs_dedups_sorts_and_skips_empty_locations() {
        let map = build_by_location_from_pairs([
            ("zoe", "hall"),
            ("amy", "hall"),
            ("zoe", "hall"),
            ("bob", ""),
            ("kai", "lab"),
        ]);
        assert_eq!(map.len(), 2);
        assert!(!map.contains_key(""));
        assert_eq!(
            map.get("hall"),
            Some(&Value::Seq(vec![Value::from("amy"), Value::from("zoe")].into()))
        );
        assert_eq!(
            map.get("lab"),
            Some(&Value::Seq(vec![Value::from("kai")].into()))
        );
    }

    #[test]
    fn same_round_add_relocate_and_remove_readd_stay_consistent() {
        let mut router = CommitRouter::new();
        register_commit_maintainer(&mut router, "character_location").unwrap();
        router.load(["character_location"]);

        let s0 = rebuild_index(&mk_state(&[("alice", Some("bridge"))]));

        let mut b1 = StateBatch::new(s0.clone());
        let act_c = Action::in_progress("carol", "kernel.Idle", Value::Null, 0, 1).unwrap();
        b1.add_character(
            "carol",
            act_c,
            PersistentMap::empty().insert(LOCATION_KEY, Value::from("bridge")),
        )
        .unwrap();
        b1.set_value(Some("carol"), LOCATION_KEY, Value::from("lab"))
            .unwrap();
        b1.remove_character("alice").unwrap();
        let act_a = Action::in_progress("alice", "kernel.Idle", Value::Null, 0, 1).unwrap();
        b1.add_character(
            "alice",
            act_a,
            PersistentMap::empty().insert(LOCATION_KEY, Value::from("dorm")),
        )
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

        assert_eq!(headcount(&s1, "bridge"), 0);
        assert_eq!(strs(occupants(&s1, "dorm")), vec!["alice"]);
        assert_eq!(strs(occupants(&s1, "lab")), vec!["carol"]);

        let mut b2 = StateBatch::new(s1.clone());
        let act_d = Action::in_progress("dave", "kernel.Idle", Value::Null, 0, 1).unwrap();
        b2.add_character(
            "dave",
            act_d,
            PersistentMap::empty().insert(LOCATION_KEY, Value::from("dorm")),
        )
        .unwrap();
        b2.remove_character("dave").unwrap();
        let c2 = b2.finish_tracked();
        let (s2, _) = apply_transition(
            &router,
            &s1,
            c2.state,
            &c2.changed_slots,
            &c2.roster_touched,
            false,
            |_id, _b, cur, _d| Ok(cur.clone()),
        )
        .unwrap();
        assert_eq!(strs(occupants(&s2, "dorm")), vec!["alice"]);
    }
}
