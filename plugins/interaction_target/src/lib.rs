use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use erark_core::{
    CommitDelta, CommitRouter, GameState, MapUpdateOp, PersistentMap, StateError, Value, WatchSpec,
};

pub const PLUGIN_ID: &str = "interaction_target";
pub const TARGET_KEY: &str = "interaction_target.target";
pub const TARGETED_BY_INDEX_KEY: &str = "interaction_target.targeted_by";
pub const HELD_BY_KEY: &str = "interaction_target.held_by";
pub const HOLDING_INDEX_KEY: &str = "interaction_target.holding";
pub const HOLD_ACTION_ID: &str = "interaction_target.hold";

fn normalize_non_empty(raw: Option<&str>) -> Option<&str> {
    raw.filter(|s| !s.is_empty())
}

fn normalize_arc(raw: Option<&Arc<str>>) -> Option<Arc<str>> {
    raw.filter(|s| !s.is_empty()).cloned()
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

fn decode_bucket(base: &PersistentMap, key: &str) -> Vec<Arc<str>> {
    decode_str_seq(base.get(key))
}

fn insert_sorted(bucket: &mut Vec<Arc<str>>, item: &Arc<str>) {
    if let Err(pos) = bucket.binary_search_by(|cur| cur.as_ref().cmp(item.as_ref())) {
        bucket.insert(pos, item.clone());
    }
}

fn remove_sorted(bucket: &mut Vec<Arc<str>>, item: &str) {
    if let Ok(pos) = bucket.binary_search_by(|cur| cur.as_ref().cmp(item)) {
        bucket.remove(pos);
    }
}

fn bucket_contains(base: &PersistentMap, key: &str, member: &str) -> bool {
    match base.get(key) {
        Some(Value::Seq(items)) => items
            .iter()
            .any(|v| matches!(v, Value::Str(s) if s.as_ref() == member)),
        _ => false,
    }
}

pub fn target_of<'a>(state: &'a GameState, who: &str) -> Option<&'a str> {
    let character = state.characters.get(who)?;
    match character.data.get(TARGET_KEY) {
        Some(Value::Str(target)) if !target.is_empty() => Some(target.as_ref()),
        _ => None,
    }
}

pub fn targeted_by(state: &GameState, target: &str) -> Vec<Arc<str>> {
    if target.is_empty() {
        return Vec::new();
    }
    if let Some(Value::Map(by_target)) = state.index_value(TARGETED_BY_INDEX_KEY) {
        return decode_str_seq(by_target.get(target));
    }
    let mut found: Vec<Arc<str>> = state
        .characters
        .iter()
        .filter_map(|(who, ch)| match ch.data.get(TARGET_KEY) {
            Some(Value::Str(t)) if t.as_ref() == target => Some(who.clone()),
            _ => None,
        })
        .collect();
    found.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
    found
}

pub fn build_targeted_by_from_pairs<W, T, I>(pairs: I) -> PersistentMap
where
    W: Into<Arc<str>>,
    T: Into<Arc<str>>,
    I: IntoIterator<Item = (W, T)>,
{
    let mut grouped: BTreeMap<Arc<str>, BTreeSet<Arc<str>>> = BTreeMap::new();
    for (who, target) in pairs {
        let who_arc: Arc<str> = who.into();
        let target_arc: Arc<str> = target.into();
        if who_arc.is_empty() || target_arc.is_empty() {
            continue;
        }
        grouped.entry(target_arc).or_default().insert(who_arc);
    }
    if grouped.is_empty() {
        return PersistentMap::empty();
    }
    let entries = grouped.into_iter().map(|(target, actors)| {
        let seq: Vec<Value> = actors.into_iter().map(Value::Str).collect();
        (target, Value::Seq(seq.into()))
    });
    PersistentMap::from_entries(entries)
}

pub fn build_targeted_by(state: &GameState) -> PersistentMap {
    let pairs = state
        .characters
        .iter()
        .filter_map(|(who, ch)| match ch.data.get(TARGET_KEY) {
            Some(Value::Str(t)) if !t.is_empty() => Some((who.clone(), t.clone())),
            _ => None,
        });
    build_targeted_by_from_pairs(pairs)
}

pub fn rebuild_targeted_by_index(state: &GameState) -> GameState {
    state.with_index(TARGETED_BY_INDEX_KEY, Value::Map(build_targeted_by(state)))
}

pub fn apply_targeted_by_delta(
    base: &PersistentMap,
    transitions: &[(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)],
) -> Vec<(Arc<str>, MapUpdateOp)> {
    if transitions.is_empty() {
        return Vec::new();
    }
    let mut touched_buckets: BTreeMap<Arc<str>, Vec<Arc<str>>> = BTreeMap::new();
    for (who, raw_old, raw_new) in transitions {
        let old_target = normalize_arc(raw_old.as_ref());
        let new_target = normalize_arc(raw_new.as_ref());
        if old_target == new_target {
            if let Some(target) = new_target {
                let already_present = match touched_buckets.get(&target) {
                    Some(bucket) => bucket
                        .binary_search_by(|item| item.as_ref().cmp(who.as_ref()))
                        .is_ok(),
                    None => bucket_contains(base, target.as_ref(), who.as_ref()),
                };
                if !already_present {
                    let bucket = touched_buckets
                        .entry(target.clone())
                        .or_insert_with(|| decode_bucket(base, target.as_ref()));
                    insert_sorted(bucket, who);
                }
            }
            continue;
        }
        if let Some(old) = old_target {
            let bucket = touched_buckets
                .entry(old.clone())
                .or_insert_with(|| decode_bucket(base, old.as_ref()));
            remove_sorted(bucket, who.as_ref());
        }
        if let Some(new) = new_target {
            let bucket = touched_buckets
                .entry(new.clone())
                .or_insert_with(|| decode_bucket(base, new.as_ref()));
            insert_sorted(bucket, who);
        }
    }

    finalize_bucket_updates(base, touched_buckets)
}

fn finalize_bucket_updates(
    base: &PersistentMap,
    touched_buckets: BTreeMap<Arc<str>, Vec<Arc<str>>>,
) -> Vec<(Arc<str>, MapUpdateOp)> {
    let mut updates: Vec<(Arc<str>, MapUpdateOp)> = Vec::new();
    for (key, bucket) in touched_buckets {
        if bucket.is_empty() {
            if base.contains_key(key.as_ref()) {
                updates.push((key, MapUpdateOp::Delete));
            }
        } else {
            let new_val = Value::Seq(bucket.into_iter().map(Value::Str).collect());
            if base.get(key.as_ref()) != Some(&new_val) {
                updates.push((key, MapUpdateOp::Set(new_val)));
            }
        }
    }
    updates
}

pub fn normalize_holders(holders: &[Arc<str>]) -> Vec<Arc<str>> {
    let mut out: Vec<Arc<str>> = holders
        .iter()
        .filter(|h| !h.is_empty())
        .cloned()
        .collect();
    out.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
    out.dedup();
    out
}

pub fn holders_add(current: &[Arc<str>], initiator: &str) -> Vec<Arc<str>> {
    let mut out = normalize_holders(current);
    if !initiator.is_empty() {
        let item: Arc<str> = Arc::from(initiator);
        insert_sorted(&mut out, &item);
    }
    out
}

pub fn holders_remove(current: &[Arc<str>], initiator: &str) -> Vec<Arc<str>> {
    let mut out = normalize_holders(current);
    if !initiator.is_empty() {
        remove_sorted(&mut out, initiator);
    }
    out
}

pub fn holders_remove_many(current: &[Arc<str>], initiators: &[Arc<str>]) -> Vec<Arc<str>> {
    let mut out = normalize_holders(current);
    for initiator in initiators {
        if !initiator.is_empty() {
            remove_sorted(&mut out, initiator.as_ref());
        }
    }
    out
}

pub fn holders_of(state: &GameState, target: &str) -> Vec<Arc<str>> {
    let Some(character) = state.characters.get(target) else {
        return Vec::new();
    };
    decode_str_seq(character.data.get(HELD_BY_KEY))
}

pub fn is_held(state: &GameState, target: &str) -> bool {
    !holders_of(state, target).is_empty()
}

pub fn holding_of(state: &GameState, initiator: &str) -> Vec<Arc<str>> {
    if initiator.is_empty() {
        return Vec::new();
    }
    if let Some(Value::Map(by_holder)) = state.index_value(HOLDING_INDEX_KEY) {
        return decode_str_seq(by_holder.get(initiator));
    }
    let mut found: Vec<Arc<str>> = state
        .characters
        .iter()
        .filter_map(|(target, ch)| {
            let holders = decode_str_seq(ch.data.get(HELD_BY_KEY));
            if holders
                .binary_search_by(|h| h.as_ref().cmp(initiator))
                .is_ok()
            {
                Some(target.clone())
            } else {
                None
            }
        })
        .collect();
    found.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
    found
}

pub fn build_holding_from_pairs<T, H, I>(pairs: I) -> PersistentMap
where
    T: Into<Arc<str>>,
    H: IntoIterator<Item = Arc<str>>,
    I: IntoIterator<Item = (T, H)>,
{
    let mut grouped: BTreeMap<Arc<str>, BTreeSet<Arc<str>>> = BTreeMap::new();
    for (target, holders) in pairs {
        let target_arc: Arc<str> = target.into();
        if target_arc.is_empty() {
            continue;
        }
        for holder in holders {
            if holder.is_empty() {
                continue;
            }
            grouped.entry(holder).or_default().insert(target_arc.clone());
        }
    }
    if grouped.is_empty() {
        return PersistentMap::empty();
    }
    let entries = grouped.into_iter().map(|(holder, targets)| {
        let seq: Vec<Value> = targets.into_iter().map(Value::Str).collect();
        (holder, Value::Seq(seq.into()))
    });
    PersistentMap::from_entries(entries)
}

pub fn build_holding(state: &GameState) -> PersistentMap {
    let pairs = state.characters.iter().filter_map(|(target, ch)| {
        let holders = decode_str_seq(ch.data.get(HELD_BY_KEY));
        if holders.is_empty() {
            None
        } else {
            Some((target.clone(), holders))
        }
    });
    build_holding_from_pairs(pairs)
}

pub fn rebuild_holding_index(state: &GameState) -> GameState {
    state.with_index(HOLDING_INDEX_KEY, Value::Map(build_holding(state)))
}

pub fn rebuild_indices(state: &GameState) -> GameState {
    let with_targeted = rebuild_targeted_by_index(state);
    rebuild_holding_index(&with_targeted)
}

pub fn apply_holding_delta(
    base: &PersistentMap,
    transitions: &[(Arc<str>, Vec<Arc<str>>, Vec<Arc<str>>)],
) -> Vec<(Arc<str>, MapUpdateOp)> {
    if transitions.is_empty() {
        return Vec::new();
    }
    let mut touched_buckets: BTreeMap<Arc<str>, Vec<Arc<str>>> = BTreeMap::new();
    for (target, raw_old, raw_new) in transitions {
        if target.is_empty() {
            continue;
        }
        let old_set: BTreeSet<Arc<str>> = raw_old
            .iter()
            .filter(|h| !h.is_empty())
            .cloned()
            .collect();
        let new_set: BTreeSet<Arc<str>> = raw_new
            .iter()
            .filter(|h| !h.is_empty())
            .cloned()
            .collect();
        for removed in old_set.difference(&new_set) {
            let bucket = touched_buckets
                .entry(removed.clone())
                .or_insert_with(|| decode_bucket(base, removed.as_ref()));
            remove_sorted(bucket, target.as_ref());
        }
        for added in new_set.difference(&old_set) {
            let bucket = touched_buckets
                .entry(added.clone())
                .or_insert_with(|| decode_bucket(base, added.as_ref()));
            insert_sorted(bucket, target);
        }
        for kept in old_set.intersection(&new_set) {
            let already_present = match touched_buckets.get(kept) {
                Some(bucket) => bucket
                    .binary_search_by(|item| item.as_ref().cmp(target.as_ref()))
                    .is_ok(),
                None => bucket_contains(base, kept.as_ref(), target.as_ref()),
            };
            if !already_present {
                let bucket = touched_buckets
                    .entry(kept.clone())
                    .or_insert_with(|| decode_bucket(base, kept.as_ref()));
                insert_sorted(bucket, target);
            }
        }
    }

    finalize_bucket_updates(base, touched_buckets)
}

pub fn compute_hold_duration(clock: i64, holder_end_times: &[i64]) -> i64 {
    let mut best: i64 = 1;
    for &end_time in holder_end_times {
        let remaining = end_time.saturating_sub(clock);
        if remaining > best {
            best = remaining;
        }
    }
    best
}

pub fn maintain_targeted_by_index(
    before: &GameState,
    after: &GameState,
    delta: &CommitDelta,
) -> Result<GameState, StateError> {
    let mut touched: BTreeSet<&str> = BTreeSet::new();
    if let Some(whos) = delta.char_keys.get(TARGET_KEY) {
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
    let Some(Value::Map(current)) = after.index_value(TARGETED_BY_INDEX_KEY) else {
        return Ok(rebuild_targeted_by_index(after));
    };
    let transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> = touched
        .into_iter()
        .map(|who| {
            (
                Arc::from(who),
                normalize_non_empty(target_of(before, who)).map(Arc::from),
                normalize_non_empty(target_of(after, who)).map(Arc::from),
            )
        })
        .collect();
    let updates = apply_targeted_by_delta(current, &transitions);
    if updates.is_empty() {
        return Ok(after.clone());
    }
    Ok(after.with_index_updates(TARGETED_BY_INDEX_KEY, &updates))
}

pub fn maintain_holding_index(
    before: &GameState,
    after: &GameState,
    delta: &CommitDelta,
) -> Result<GameState, StateError> {
    let mut touched: BTreeSet<&str> = BTreeSet::new();
    if let Some(whos) = delta.char_keys.get(HELD_BY_KEY) {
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
    let Some(Value::Map(current)) = after.index_value(HOLDING_INDEX_KEY) else {
        return Ok(rebuild_holding_index(after));
    };
    let transitions: Vec<(Arc<str>, Vec<Arc<str>>, Vec<Arc<str>>)> = touched
        .into_iter()
        .map(|target| {
            (
                Arc::from(target),
                holders_of(before, target),
                holders_of(after, target),
            )
        })
        .collect();
    let updates = apply_holding_delta(current, &transitions);
    if updates.is_empty() {
        return Ok(after.clone());
    }
    Ok(after.with_index_updates(HOLDING_INDEX_KEY, &updates))
}

pub fn register_commit_maintainers(
    router: &mut CommitRouter,
    module: impl Into<Arc<str>>,
) -> Result<(), StateError> {
    let mod_name: Arc<str> = module.into();
    let target_watch = WatchSpec::new([TARGET_KEY], Vec::<&str>::new(), true)?;
    router.add_native(
        mod_name.clone(),
        target_watch,
        Arc::new(maintain_targeted_by_index),
    )?;
    let hold_watch = WatchSpec::new([HELD_BY_KEY], Vec::<&str>::new(), true)?;
    router.add_native(mod_name, hold_watch, Arc::new(maintain_holding_index))
}

#[cfg(test)]
mod tests {
    use super::*;
    use character_location::LOCATION_KEY;
    use erark_core::{Action, Character, Characters, StateBatch, apply_transition};

    fn mk_char(
        who: &str,
        loc: Option<&str>,
        target: Option<&str>,
        holders: &[&str],
    ) -> Arc<Character> {
        let mut data = PersistentMap::empty();
        if let Some(l) = loc {
            data = data.insert(LOCATION_KEY, Value::from(l));
        }
        if let Some(t) = target {
            data = data.insert(TARGET_KEY, Value::from(t));
        }
        if !holders.is_empty() {
            let seq: Vec<Value> = holders.iter().map(|h| Value::from(*h)).collect();
            data = data.insert(HELD_BY_KEY, Value::Seq(seq.into()));
        }
        Arc::new(Character::new(
            Action::in_progress(who, "kernel.Idle", Value::Null, 0, 1).unwrap(),
            data,
        ))
    }

    fn mk_state(entries: &[(&str, Option<&str>, Option<&str>, &[&str])]) -> GameState {
        let chars = Characters::from_entries(
            entries
                .iter()
                .map(|(who, loc, target, holders)| (*who, mk_char(who, *loc, *target, holders))),
        );
        GameState::new(0, chars, PersistentMap::empty(), PersistentMap::empty())
    }

    fn strs(items: Vec<Arc<str>>) -> Vec<String> {
        items.into_iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn targeted_by_queries_match_unindexed_and_indexed() {
        let raw = mk_state(&[
            ("charlie", Some("bridge"), Some("bob"), &[]),
            ("alice", Some("bridge"), Some("bob"), &[]),
            ("bob", Some("bridge"), None, &[]),
        ]);
        let indexed = rebuild_indices(&raw);

        for state in [&raw, &indexed] {
            assert_eq!(target_of(state, "alice"), Some("bob"));
            assert_eq!(target_of(state, "bob"), None);
            assert_eq!(target_of(state, "ghost"), None);
            assert_eq!(strs(targeted_by(state, "bob")), vec!["alice", "charlie"]);
            assert!(targeted_by(state, "alice").is_empty());
            assert!(targeted_by(state, "").is_empty());
        }
        assert_eq!(raw, indexed);
        assert!(indexed.index_value(TARGETED_BY_INDEX_KEY).is_some());
    }

    #[test]
    fn holder_set_ops_are_sorted_deduplicated_and_idempotent() {
        let empty: Vec<Arc<str>> = Vec::new();
        let s1 = holders_add(&empty, "zoe");
        let s2 = holders_add(&s1, "amy");
        let s3 = holders_add(&s2, "zoe");
        assert_eq!(strs(s3.clone()), vec!["amy", "zoe"]);

        let s4 = holders_remove(&s3, "amy");
        assert_eq!(strs(s4.clone()), vec!["zoe"]);
        let s5 = holders_remove(&s4, "absent");
        assert_eq!(strs(s5.clone()), vec!["zoe"]);

        let s6 = holders_remove_many(&s3, &[Arc::from("zoe"), Arc::from("amy")]);
        assert!(s6.is_empty());
    }

    #[test]
    fn multi_holder_reverse_index_and_commit_maintainers_stay_consistent() {
        let mut router = CommitRouter::new();
        register_commit_maintainers(&mut router, PLUGIN_ID).unwrap();
        router.load([PLUGIN_ID]);

        let s0 = rebuild_indices(&mk_state(&[
            ("a1", Some("bridge"), Some("b"), &[]),
            ("a2", Some("bridge"), None, &[]),
            ("b", Some("bridge"), None, &["a1"]),
            ("c", Some("bridge"), None, &[]),
        ]));
        assert_eq!(strs(targeted_by(&s0, "b")), vec!["a1"]);
        assert_eq!(strs(holders_of(&s0, "b")), vec!["a1"]);
        assert!(is_held(&s0, "b"));
        assert!(!is_held(&s0, "c"));
        assert_eq!(strs(holding_of(&s0, "a1")), vec!["b"]);
        assert!(holding_of(&s0, "a2").is_empty());

        let mut b1 = StateBatch::new(s0.clone());
        b1.set_value(Some("a2"), TARGET_KEY, Value::from("b")).unwrap();
        b1.set_value(
            Some("b"),
            HELD_BY_KEY,
            Value::Seq(vec![Value::from("a1"), Value::from("a2")].into()),
        )
        .unwrap();
        b1.set_value(
            Some("c"),
            HELD_BY_KEY,
            Value::Seq(vec![Value::from("a1")].into()),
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
        assert_eq!(strs(targeted_by(&s1, "b")), vec!["a1", "a2"]);
        assert_eq!(strs(holding_of(&s1, "a1")), vec!["b", "c"]);
        assert_eq!(strs(holding_of(&s1, "a2")), vec!["b"]);

        let mut b2 = StateBatch::new(s1.clone());
        b2.set_value(Some("b"), HELD_BY_KEY, Value::Seq(vec![Value::from("a2")].into()))
            .unwrap();
        b2.remove_character("c").unwrap();
        b2.set_value(Some("a1"), TARGET_KEY, Value::Null).unwrap();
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
        assert_eq!(strs(targeted_by(&s2, "b")), vec!["a2"]);
        assert!(holding_of(&s2, "a1").is_empty());
        assert_eq!(strs(holding_of(&s2, "a2")), vec!["b"]);
        if let Some(Value::Map(by_holder)) = s2.index_value(HOLDING_INDEX_KEY) {
            assert!(!by_holder.contains_key("a1"));
        } else {
            panic!("expected holding index map");
        }
    }

    #[test]
    fn compute_hold_duration_clamps_to_at_least_one() {
        assert_eq!(compute_hold_duration(10, &[]), 1);
        assert_eq!(compute_hold_duration(10, &[5, 10]), 1);
        assert_eq!(compute_hold_duration(10, &[12, 25, 18]), 15);
    }
}
