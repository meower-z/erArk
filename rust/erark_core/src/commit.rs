use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

use crate::slot::Slot;
use crate::state::{GameState, StateError};
use crate::value::FxBuildHasher;

/// Kernel source that triggered a commit-time transition.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum CommitCause {
    ActionStart,
    ActionEnd,
    Event,
    TimeElapse,
    #[default]
    Direct,
}

impl CommitCause {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::ActionStart => "action_start",
            Self::ActionEnd => "action_end",
            Self::Event => "event",
            Self::TimeElapse => "time_elapse",
            Self::Direct => "direct",
        }
    }

    pub fn parse(raw: &str) -> Result<Self, StateError> {
        match raw {
            "action_start" => Ok(Self::ActionStart),
            "action_end" => Ok(Self::ActionEnd),
            "event" => Ok(Self::Event),
            "time_elapse" => Ok(Self::TimeElapse),
            "direct" => Ok(Self::Direct),
            other => Err(StateError::InvalidWatchSpec(format!(
                "unknown commit cause {other:?}"
            ))),
        }
    }
}

/// Immutable delta summary passed to commit-time derived index maintainers.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CommitDelta {
    /// Changed character data key -> set of affected character keys.
    pub char_keys: BTreeMap<Arc<str>, BTreeSet<Arc<str>>>,
    /// Changed top-level global data keys.
    pub global_keys: BTreeSet<Arc<str>>,
    /// Character keys added or removed in this transition.
    pub roster_touched: BTreeSet<Arc<str>>,
    /// Kernel source that triggered this commit.
    pub cause: CommitCause,
}

impl CommitDelta {
    pub fn is_empty(&self) -> bool {
        self.char_keys.is_empty() && self.global_keys.is_empty() && self.roster_touched.is_empty()
    }
}

/// Subscription specification for a commit-time derived index maintainer.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WatchSpec {
    pub char_keys: BTreeSet<Arc<str>>,
    pub global_keys: BTreeSet<Arc<str>>,
    pub roster: bool,
}

impl WatchSpec {
    pub fn new<C, G, S1, S2>(
        char_keys: C,
        global_keys: G,
        roster: bool,
    ) -> Result<Self, StateError>
    where
        S1: Into<Arc<str>>,
        S2: Into<Arc<str>>,
        C: IntoIterator<Item = S1>,
        G: IntoIterator<Item = S2>,
    {
        let ck: BTreeSet<Arc<str>> = char_keys.into_iter().map(Into::into).collect();
        let gk: BTreeSet<Arc<str>> = global_keys.into_iter().map(Into::into).collect();
        let spec = Self {
            char_keys: ck,
            global_keys: gk,
            roster,
        };
        spec.validate()?;
        Ok(spec)
    }

    pub fn validate(&self) -> Result<(), StateError> {
        if self.char_keys.is_empty() && self.global_keys.is_empty() && !self.roster {
            return Err(StateError::InvalidWatchSpec(
                "on_commit requires at least one watched key or roster=True".to_string(),
            ));
        }
        Ok(())
    }
}

/// Pure-Rust commit maintainer callback.
pub type NativeMaintainer = Arc<
    dyn Fn(&GameState, &GameState, &CommitDelta) -> Result<GameState, StateError> + Send + Sync,
>;

/// Unified maintainer slot supporting both native Rust callbacks and host (Python) callback IDs.
#[derive(Clone)]
pub enum MaintainerEntry {
    Native(NativeMaintainer),
    Host(u64),
}

struct Registration {
    watch: WatchSpec,
    entry: MaintainerEntry,
}

/// Module-ordered, key-routed commit-time index sync router.
///
/// Compiles loaded modules into O(1) lookup tables (`by_char_key`, `by_global_key`, `by_roster`)
/// and deduplicates matches strictly in plugin load + registration order.
#[derive(Default)]
pub struct CommitRouter {
    by_module: BTreeMap<Arc<str>, Vec<Registration>>,
    plugins: Vec<Arc<str>>,
    loaded: Vec<MaintainerEntry>,
    by_char_key: HashMap<Arc<str>, Vec<usize>, FxBuildHasher>,
    by_global_key: HashMap<Arc<str>, Vec<usize>, FxBuildHasher>,
    by_roster: Vec<usize>,
}

impl CommitRouter {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn add_native(
        &mut self,
        module: impl Into<Arc<str>>,
        watch: WatchSpec,
        callback: NativeMaintainer,
    ) -> Result<(), StateError> {
        watch.validate()?;
        self.add_entry(module.into(), watch, MaintainerEntry::Native(callback));
        Ok(())
    }

    pub fn add_host(
        &mut self,
        module: impl Into<Arc<str>>,
        watch: WatchSpec,
        callback_id: u64,
    ) -> Result<(), StateError> {
        watch.validate()?;
        self.add_entry(module.into(), watch, MaintainerEntry::Host(callback_id));
        Ok(())
    }

    fn add_entry(&mut self, module: Arc<str>, watch: WatchSpec, entry: MaintainerEntry) {
        self.by_module
            .entry(module.clone())
            .or_default()
            .push(Registration { watch, entry });
        if self.is_loaded(module.as_ref()) {
            self.compile();
        }
    }

    pub fn load<S, I>(&mut self, plugins: I)
    where
        S: Into<Arc<str>>,
        I: IntoIterator<Item = S>,
    {
        self.plugins = plugins.into_iter().map(Into::into).collect();
        self.compile();
    }

    pub fn has_loaded(&self) -> bool {
        !self.loaded.is_empty()
    }

    pub fn is_loaded(&self, module: &str) -> bool {
        self.plugins.iter().any(|p| p.as_ref() == module)
    }

    fn compile(&mut self) {
        self.loaded.clear();
        self.by_char_key.clear();
        self.by_global_key.clear();
        self.by_roster.clear();

        for module in &self.plugins {
            let Some(regs) = self.by_module.get(module) else {
                continue;
            };
            for reg in regs {
                let idx = self.loaded.len();
                self.loaded.push(reg.entry.clone());
                for key in &reg.watch.char_keys {
                    self.by_char_key.entry(key.clone()).or_default().push(idx);
                }
                for key in &reg.watch.global_keys {
                    self.by_global_key.entry(key.clone()).or_default().push(idx);
                }
                if reg.watch.roster {
                    self.by_roster.push(idx);
                }
            }
        }
    }

    fn matched_indices<'a, C, G>(
        &self,
        char_keys: C,
        global_keys: G,
        has_roster: bool,
    ) -> Vec<usize>
    where
        C: IntoIterator<Item = &'a str>,
        G: IntoIterator<Item = &'a str>,
    {
        if self.loaded.is_empty() {
            return Vec::new();
        }
        if self.loaded.len() <= 64 {
            let mut mask: u64 = 0;
            for key in char_keys {
                if let Some(hits) = self.by_char_key.get(key) {
                    for &idx in hits {
                        mask |= 1u64 << idx;
                    }
                }
            }
            for key in global_keys {
                if let Some(hits) = self.by_global_key.get(key) {
                    for &idx in hits {
                        mask |= 1u64 << idx;
                    }
                }
            }
            if has_roster && !self.by_roster.is_empty() {
                for &idx in &self.by_roster {
                    mask |= 1u64 << idx;
                }
            }
            if mask == 0 {
                return Vec::new();
            }
            let mut out = Vec::with_capacity(mask.count_ones() as usize);
            let mut bits = mask;
            while bits != 0 {
                let idx = bits.trailing_zeros() as usize;
                out.push(idx);
                bits &= bits - 1;
            }
            return out;
        }
        let mut matched: BTreeSet<usize> = BTreeSet::new();
        for key in char_keys {
            if let Some(hits) = self.by_char_key.get(key) {
                matched.extend(hits.iter().copied());
            }
        }
        for key in global_keys {
            if let Some(hits) = self.by_global_key.get(key) {
                matched.extend(hits.iter().copied());
            }
        }
        if has_roster && !self.by_roster.is_empty() {
            matched.extend(self.by_roster.iter().copied());
        }
        matched.into_iter().collect()
    }

    /// Return all matched maintainers deduplicated in load + registration order.
    pub fn match_delta(&self, delta: &CommitDelta) -> Vec<MaintainerEntry> {
        self.match_entries(
            delta.char_keys.keys().map(|k| k.as_ref()),
            delta.global_keys.iter().map(|k| k.as_ref()),
            !delta.roster_touched.is_empty(),
        )
    }

    /// Return all matched `Native | Host` maintainer entries from raw key iterators.
    pub fn match_entries<'a, C, G>(
        &self,
        char_keys: C,
        global_keys: G,
        has_roster: bool,
    ) -> Vec<MaintainerEntry>
    where
        C: IntoIterator<Item = &'a str>,
        G: IntoIterator<Item = &'a str>,
    {
        self.matched_indices(char_keys, global_keys, has_roster)
            .into_iter()
            .map(|idx| self.loaded[idx].clone())
            .collect()
    }

    pub fn is_char_key_watched(&self, key: &str) -> bool {
        self.by_char_key.contains_key(key)
    }

    pub fn is_global_key_watched(&self, key: &str) -> bool {
        self.by_global_key.contains_key(key)
    }

    pub fn is_roster_watched(&self) -> bool {
        !self.by_roster.is_empty()
    }

    /// Fast host-ID query for PyO3 bindings without constructing a full `CommitDelta`.
    pub fn match_host_ids<'a, C, G>(
        &self,
        char_keys: C,
        global_keys: G,
        has_roster: bool,
    ) -> Vec<u64>
    where
        C: IntoIterator<Item = &'a str>,
        G: IntoIterator<Item = &'a str>,
    {
        self.matched_indices(char_keys, global_keys, has_roster)
            .into_iter()
            .filter_map(|idx| match self.loaded[idx] {
                MaintainerEntry::Host(id) => Some(id),
                MaintainerEntry::Native(_) => None,
            })
            .collect()
    }
}

/// Construct a `CommitDelta` from tracked write slots and optional O(1) `ptr_eq`-pruned state diff.
pub fn build_delta(
    before: &GameState,
    after: &GameState,
    changed_slots: &[Slot],
    roster_touched: &BTreeSet<Arc<str>>,
    scan_fallback: bool,
) -> CommitDelta {
    build_delta_with_cause(
        before,
        after,
        changed_slots,
        roster_touched,
        scan_fallback,
        CommitCause::Direct,
    )
}

/// Construct a `CommitDelta` with an explicit `CommitCause`.
pub fn build_delta_with_cause(
    before: &GameState,
    after: &GameState,
    changed_slots: &[Slot],
    roster_touched: &BTreeSet<Arc<str>>,
    scan_fallback: bool,
    cause: CommitCause,
) -> CommitDelta {
    let mut char_keys: BTreeMap<Arc<str>, BTreeSet<Arc<str>>> = BTreeMap::new();
    let mut global_keys: BTreeSet<Arc<str>> = BTreeSet::new();
    let mut roster_set: BTreeSet<Arc<str>> = roster_touched.clone();

    for slot in changed_slots {
        match slot {
            Slot::Char(who, key) => {
                char_keys
                    .entry(key.clone())
                    .or_default()
                    .insert(who.clone());
            }
            Slot::Global(key) | Slot::GlobalSub(key, _) => {
                global_keys.insert(key.clone());
            }
            _ => {}
        }
    }

    if scan_fallback {
        if !before.characters.ptr_eq(&after.characters) {
            for who in before.characters.keys() {
                if !after.characters.contains_key(who.as_ref()) {
                    roster_set.insert(who.clone());
                }
            }
            for (who, after_c) in after.characters.iter() {
                let Some(before_c) = before.characters.get(who.as_ref()) else {
                    roster_set.insert(who.clone());
                    continue;
                };
                if Arc::ptr_eq(before_c, after_c) || before_c.data.ptr_eq(&after_c.data) {
                    continue;
                }
                for (key, after_val) in after_c.data.iter() {
                    if before_c.data.get(key.as_ref()) != Some(after_val) {
                        char_keys
                            .entry(key.clone())
                            .or_default()
                            .insert(who.clone());
                    }
                }
                for key in before_c.data.keys() {
                    if !after_c.data.contains_key(key.as_ref()) {
                        char_keys
                            .entry(key.clone())
                            .or_default()
                            .insert(who.clone());
                    }
                }
            }
        }
        if !before.data.ptr_eq(&after.data) {
            for (key, after_val) in after.data.iter() {
                if before.data.get(key.as_ref()) != Some(after_val) {
                    global_keys.insert(key.clone());
                }
            }
            for key in before.data.keys() {
                if !after.data.contains_key(key.as_ref()) {
                    global_keys.insert(key.clone());
                }
            }
        }
    }

    CommitDelta {
        char_keys,
        global_keys,
        roster_touched: roster_set,
        cause,
    }
}

/// Inputs describing a snapshot transition for commit-time maintainer routing.
pub struct TransitionInput<'a> {
    pub before: &'a GameState,
    pub after: GameState,
    pub changed_slots: &'a [Slot],
    pub roster_touched: &'a BTreeSet<Arc<str>>,
    pub scan_fallback: bool,
    pub cause: CommitCause,
}

/// Unified snapshot-transition primitive executing matched native and host maintainers in order.
///
/// Enforces clock invariance across every maintainer call.
pub fn apply_transition<F>(
    router: &CommitRouter,
    before: &GameState,
    after: GameState,
    changed_slots: &[Slot],
    roster_touched: &BTreeSet<Arc<str>>,
    scan_fallback: bool,
    run_host: F,
) -> Result<(GameState, CommitDelta), StateError>
where
    F: FnMut(u64, &GameState, &GameState, &CommitDelta) -> Result<GameState, StateError>,
{
    apply_transition_with_cause(
        router,
        TransitionInput {
            before,
            after,
            changed_slots,
            roster_touched,
            scan_fallback,
            cause: CommitCause::Direct,
        },
        run_host,
    )
}

/// Unified snapshot-transition primitive with explicit `CommitCause`.
pub fn apply_transition_with_cause<F>(
    router: &CommitRouter,
    input: TransitionInput<'_>,
    mut run_host: F,
) -> Result<(GameState, CommitDelta), StateError>
where
    F: FnMut(u64, &GameState, &GameState, &CommitDelta) -> Result<GameState, StateError>,
{
    let TransitionInput {
        before,
        after,
        changed_slots,
        roster_touched,
        scan_fallback,
        cause,
    } = input;
    if !router.has_loaded() {
        return Ok((
            after,
            CommitDelta {
                cause,
                ..CommitDelta::default()
            },
        ));
    }
    let delta = build_delta_with_cause(
        before,
        &after,
        changed_slots,
        roster_touched,
        scan_fallback,
        cause,
    );
    let matched = router.match_delta(&delta);
    if matched.is_empty() {
        return Ok((after, delta));
    }
    let mut current = after;
    for entry in matched {
        let prev_clock = current.clock;
        let next = match entry {
            MaintainerEntry::Native(func) => func(before, &current, &delta)?,
            MaintainerEntry::Host(callback_id) => run_host(callback_id, before, &current, &delta)?,
        };
        if next.clock != prev_clock {
            return Err(StateError::ClockChangedByMaintainer);
        }
        current = next;
    }
    Ok((current, delta))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::{Action, Character, Characters};
    use crate::value::{PersistentMap, Value};
    use std::sync::Mutex;

    fn mk_char(who: &str, data: PersistentMap) -> Arc<Character> {
        Arc::new(Character::new(
            Action::in_progress(who, "idle", Value::Null, 0, 10).unwrap(),
            data,
        ))
    }

    #[test]
    fn router_respects_load_order_dedups_and_ignores_unloaded() {
        let mut router = CommitRouter::new();
        assert!(WatchSpec::new(Vec::<&str>::new(), Vec::<&str>::new(), false).is_err());

        router
            .add_host(
                "unloaded_mod",
                WatchSpec::new(["pos"], ["glob"], true).unwrap(),
                99,
            )
            .unwrap();
        router
            .add_host(
                "inner_mod",
                WatchSpec::new(["pos", "tag"], ["glob"], true).unwrap(),
                1,
            )
            .unwrap();
        router
            .add_host("outer_mod", WatchSpec::new(["pos"], Vec::<&str>::new(), false).unwrap(), 2)
            .unwrap();
        router
            .add_host("inner_mod", WatchSpec::new(Vec::<&str>::new(), ["glob"], false).unwrap(), 3)
            .unwrap();

        assert!(!router.has_loaded());
        router.load(["inner_mod", "outer_mod"]);
        assert!(router.has_loaded());
        assert!(router.is_loaded("inner_mod"));
        assert!(!router.is_loaded("unloaded_mod"));

        // Delta hitting multiple watch keys of inner_mod(1) only returns 1 once, in load + reg order: [1, 3, 2].
        let mut delta = CommitDelta::default();
        delta
            .char_keys
            .entry(Arc::from("pos"))
            .or_default()
            .insert(Arc::from("0"));
        delta.global_keys.insert(Arc::from("glob"));
        delta.roster_touched.insert(Arc::from("0"));

        let ids = router.match_host_ids(["pos"], ["glob"], true);
        assert_eq!(ids, vec![1, 3, 2]);

        // Dynamic registration on already-loaded module recompiles immediately.
        router
            .add_host("outer_mod", WatchSpec::new(Vec::<&str>::new(), ["dyn"], false).unwrap(), 4)
            .unwrap();
        assert_eq!(router.match_host_ids(Vec::<&str>::new(), ["dyn"], false), vec![4]);
    }

    #[test]
    fn build_delta_scan_fallback_uses_ptr_eq_pruning() {
        let shared_c = mk_char("1", PersistentMap::empty().insert("hp", Value::from(10i64)));
        let before = GameState::new(
            0,
            Characters::from_entries([
                ("0", mk_char("0", PersistentMap::empty().insert("pos", Value::from("a")))),
                ("1", shared_c.clone()),
            ]),
            PersistentMap::empty().insert("flag", Value::Bool(false)),
            PersistentMap::empty(),
        );
        let after = before
            .with_value(Some("0"), "pos", Value::from("b"))
            .unwrap()
            .with_value(None, "flag", Value::Bool(true))
            .unwrap();

        let delta = build_delta(&before, &after, &[], &BTreeSet::new(), true);
        assert_eq!(
            delta.char_keys.get("pos"),
            Some(&BTreeSet::from([Arc::from("0")]))
        );
        assert_eq!(delta.char_keys.len(), 1);
        assert!(delta.global_keys.contains("flag"));
        assert!(delta.roster_touched.is_empty());
    }

    #[test]
    fn apply_transition_runs_native_and_host_and_enforces_clock_invariance() {
        let log: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
        let log_clone = log.clone();

        let mut router = CommitRouter::new();
        router
            .add_native(
                "m1",
                WatchSpec::new(Vec::<&str>::new(), ["src"], false).unwrap(),
                Arc::new(move |_before, current, _delta| {
                    log_clone.lock().unwrap().push("native".to_string());
                    Ok(current.with_index("derived", Value::from(42i64)))
                }),
            )
            .unwrap();
        router
            .add_host("m2", WatchSpec::new(Vec::<&str>::new(), ["src"], false).unwrap(), 7)
            .unwrap();
        router.load(["m1", "m2"]);

        let before = GameState::empty(10);
        let after = before.with_value(None, "src", Value::from(1i64)).unwrap();

        let (final_state, delta) = apply_transition(
            &router,
            &before,
            after.clone(),
            &[Slot::global("src")],
            &BTreeSet::new(),
            false,
            |cid, _b, cur, _d| {
                assert_eq!(cid, 7);
                log.lock().unwrap().push(format!("host:{cid}"));
                Ok(cur.with_index("host_seen", Value::Bool(true)))
            },
        )
        .unwrap();

        assert_eq!(*log.lock().unwrap(), vec!["native", "host:7"]);
        assert_eq!(final_state.index_value("derived"), Some(&Value::from(42i64)));
        assert_eq!(final_state.index_value("host_seen"), Some(&Value::Bool(true)));
        assert!(delta.global_keys.contains("src"));

        // Clock mutation by maintainer is rejected.
        let err = apply_transition(
            &router,
            &before,
            after,
            &[Slot::global("src")],
            &BTreeSet::new(),
            false,
            |_cid, _b, cur, _d| Ok(cur.with_clock(cur.clock + 1)),
        )
        .unwrap_err();
        assert_eq!(err, StateError::ClockChangedByMaintainer);
    }
}
