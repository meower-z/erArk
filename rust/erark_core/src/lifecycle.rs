use std::collections::{HashMap, HashSet};
use std::fmt;
use std::sync::Arc;

use crate::value::IntVal;

/// Errors raised by kernel event table and plugin lifecycle state machines.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LifecycleError {
    Reentrancy,
    NotInTransition,
    DuplicateEvent { name: String, owner: String },
}

impl fmt::Display for LifecycleError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            LifecycleError::Reentrancy => {
                write!(f, "plugin lifecycle transition already in progress")
            }
            LifecycleError::NotInTransition => {
                write!(f, "no plugin lifecycle transition is in progress")
            }
            LifecycleError::DuplicateEvent { name, owner } => {
                write!(f, "event {name:?} is already owned by {owner:?}")
            }
        }
    }
}

impl std::error::Error for LifecycleError {}

/// Pure-Rust module-indexed event table that compiles active events by descending priority,
/// tie-breaking in plugin load order and per-module registration order.
///
/// Mirrors `Script/Kernel/plugins.py::EventTable`:
/// - Tracks per-module registration order, event ownership, and static integer priority.
/// - Re-registering an event under a new module or priority migrates/updates it cleanly.
/// - Recompiles active events in descending priority order, preserving plugin/registration order on ties.
#[derive(Clone, Debug, Default)]
pub struct EventTableCore {
    by_module: HashMap<Arc<str>, Vec<Arc<str>>>,
    owners: HashMap<Arc<str>, Arc<str>>,
    priorities: HashMap<Arc<str>, IntVal>,
    plugins: Vec<Arc<str>>,
    loaded_set: HashSet<Arc<str>>,
    active: Vec<Arc<str>>,
}

impl EventTableCore {
    pub fn new() -> Self {
        Self::default()
    }

    /// Register or transfer ownership of `name` under `module` with default priority `0`.
    ///
    /// Returns `true` if either `module` or the previous owner is currently loaded
    /// (meaning `active` was recompiled and dependent caches should be invalidated).
    pub fn add(&mut self, name: impl Into<Arc<str>>, module: impl Into<Arc<str>>) -> bool {
        self.add_with_priority(name, module, IntVal::Small(0))
    }

    /// Register or transfer ownership of `name` under `module` with static integer `priority`.
    ///
    /// Higher `priority` values compile earlier; equal priorities preserve plugin load order
    /// and per-module registration order.
    pub fn add_with_priority(
        &mut self,
        name: impl Into<Arc<str>>,
        module: impl Into<Arc<str>>,
        priority: impl Into<IntVal>,
    ) -> bool {
        let name_arc: Arc<str> = name.into();
        let mod_arc: Arc<str> = module.into();
        let prio: IntVal = priority.into();
        let prev_owner = self.owners.get(name_arc.as_ref()).cloned();
        if let Some(prev) = &prev_owner {
            if prev.as_ref() != mod_arc.as_ref() {
                if let Some(prev_bucket) = self.by_module.get_mut(prev) {
                    prev_bucket.retain(|item| item.as_ref() != name_arc.as_ref());
                }
            }
        }
        self.owners.insert(name_arc.clone(), mod_arc.clone());
        self.priorities.insert(name_arc.clone(), prio);
        let bucket = self.by_module.entry(mod_arc.clone()).or_default();
        if !bucket.iter().any(|item| item.as_ref() == name_arc.as_ref()) {
            bucket.push(name_arc);
        }
        let affected = self.loaded_set.contains(mod_arc.as_ref())
            || prev_owner
                .as_ref()
                .is_some_and(|p| self.loaded_set.contains(p.as_ref()));
        if affected {
            self.compile();
        }
        affected
    }

    /// Strict registration variant rejecting duplicate event names across any module.
    pub fn add_strict(
        &mut self,
        name: impl Into<Arc<str>>,
        module: impl Into<Arc<str>>,
    ) -> Result<bool, LifecycleError> {
        let name_arc: Arc<str> = name.into();
        if let Some(owner) = self.owners.get(name_arc.as_ref()) {
            return Err(LifecycleError::DuplicateEvent {
                name: name_arc.to_string(),
                owner: owner.to_string(),
            });
        }
        Ok(self.add(name_arc, module))
    }

    pub fn contains(&self, name: &str) -> bool {
        self.owners.contains_key(name)
    }

    pub fn owner_of(&self, name: &str) -> Option<&str> {
        self.owners.get(name).map(|s| s.as_ref())
    }

    pub fn priority_of(&self, name: &str) -> Option<&IntVal> {
        self.priorities.get(name)
    }

    pub fn load<S, I>(&mut self, plugins: I) -> &[Arc<str>]
    where
        S: Into<Arc<str>>,
        I: IntoIterator<Item = S>,
    {
        self.plugins = plugins.into_iter().map(Into::into).collect();
        self.loaded_set = self.plugins.iter().cloned().collect();
        self.compile();
        &self.active
    }

    pub fn is_loaded(&self, module: &str) -> bool {
        self.loaded_set.contains(module)
    }

    pub fn active(&self) -> &[Arc<str>] {
        &self.active
    }

    fn compile(&mut self) {
        let mut compiled: Vec<Arc<str>> = Vec::new();
        let mut seen: HashSet<Arc<str>> = HashSet::new();
        for module in &self.plugins {
            if let Some(names) = self.by_module.get(module) {
                for name in names {
                    if seen.insert(name.clone()) {
                        compiled.push(name.clone());
                    }
                }
            }
        }
        let zero = IntVal::Small(0);
        compiled.sort_by(|a, b| {
            let pa = self.priorities.get(a).unwrap_or(&zero);
            let pb = self.priorities.get(b).unwrap_or(&zero);
            pb.cmp(pa)
        });
        self.active = compiled;
    }
}

/// Planned plugin transition computed from the current and target plugin sequences.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TransitionPlan {
    /// Modules leaving the active set, deduplicated in reverse load order (excluding `core_module`).
    pub departing: Vec<Arc<str>>,
    /// Modules entering the active set, deduplicated in forward load order (excluding `core_module`).
    pub arriving: Vec<Arc<str>>,
    /// Subset of previous `plugins` retained in the target set (in previous order).
    pub retained: Vec<Arc<str>>,
    /// Full target plugin sequence.
    pub target: Vec<Arc<str>>,
}

/// Pure-Rust plugin lifecycle state machine with re-entrancy guard and rollback support.
///
/// Mirrors `Script/Kernel/plugins.py::PluginLifecycle`:
/// - Maintains `core_module`, active `plugins`, and `in_transition` flag.
/// - Computes exact `(departing, arriving, retained)` transition plans with deduplication.
/// - Supports phased `set_retained` / `set_target` / `finish_transition` as well as one-shot
///   `commit_transition` / `rollback_transition` so unload/load callbacks run under the
///   re-entrancy guard and rollback restores `retained` atomically.
#[derive(Clone, Debug)]
pub struct PluginLifecycleCore {
    core_module: Arc<str>,
    plugins: Vec<Arc<str>>,
    in_transition: bool,
    pending_retained: Option<Vec<Arc<str>>>,
    pending_target: Option<Vec<Arc<str>>>,
}

impl PluginLifecycleCore {
    pub fn new(core_module: impl Into<Arc<str>>) -> Self {
        let core_arc: Arc<str> = core_module.into();
        Self {
            plugins: vec![core_arc.clone()],
            core_module: core_arc,
            in_transition: false,
            pending_retained: None,
            pending_target: None,
        }
    }

    pub fn core_module(&self) -> &str {
        self.core_module.as_ref()
    }

    pub fn in_transition(&self) -> bool {
        self.in_transition
    }

    pub fn plugins(&self) -> &[Arc<str>] {
        &self.plugins
    }

    /// Return loaded plugin module names excluding `core_module`.
    pub fn loaded(&self) -> Vec<Arc<str>> {
        self.plugins
            .iter()
            .filter(|m| m.as_ref() != self.core_module.as_ref())
            .cloned()
            .collect()
    }

    /// Compute the transition plan without entering transition state.
    pub fn plan_transition<S, I>(&self, target: I) -> TransitionPlan
    where
        S: Into<Arc<str>>,
        I: IntoIterator<Item = S>,
    {
        let target_vec: Vec<Arc<str>> = target.into_iter().map(Into::into).collect();
        let prev_set: HashSet<&str> = self.plugins.iter().map(|s| s.as_ref()).collect();
        let new_set: HashSet<&str> = target_vec.iter().map(|s| s.as_ref()).collect();

        let mut departing: Vec<Arc<str>> = Vec::new();
        let mut seen_dep: HashSet<&str> = HashSet::new();
        for module in self.plugins.iter().rev() {
            let m = module.as_ref();
            if m != self.core_module.as_ref() && !new_set.contains(m) && seen_dep.insert(m) {
                departing.push(module.clone());
            }
        }

        let mut arriving: Vec<Arc<str>> = Vec::new();
        let mut seen_arr: HashSet<&str> = HashSet::new();
        for module in &target_vec {
            let m = module.as_ref();
            if m != self.core_module.as_ref() && !prev_set.contains(m) && seen_arr.insert(m) {
                arriving.push(module.clone());
            }
        }

        let retained: Vec<Arc<str>> = self
            .plugins
            .iter()
            .filter(|m| new_set.contains(m.as_ref()))
            .cloned()
            .collect();

        TransitionPlan {
            departing,
            arriving,
            retained,
            target: target_vec,
        }
    }

    /// Enter transition state and return the computed `TransitionPlan`.
    pub fn begin_transition<S, I>(&mut self, target: I) -> Result<TransitionPlan, LifecycleError>
    where
        S: Into<Arc<str>>,
        I: IntoIterator<Item = S>,
    {
        if self.in_transition {
            return Err(LifecycleError::Reentrancy);
        }
        let plan = self.plan_transition(target);
        self.in_transition = true;
        self.pending_retained = Some(plan.retained.clone());
        self.pending_target = Some(plan.target.clone());
        Ok(plan)
    }

    /// Update active plugins to `retained` while remaining in transition state.
    pub fn set_retained(&mut self) -> Result<(), LifecycleError> {
        if !self.in_transition {
            return Err(LifecycleError::NotInTransition);
        }
        if let Some(retained) = &self.pending_retained {
            self.plugins = retained.clone();
        }
        Ok(())
    }

    /// Update active plugins to `target` while remaining in transition state.
    pub fn set_target(&mut self) -> Result<(), LifecycleError> {
        if !self.in_transition {
            return Err(LifecycleError::NotInTransition);
        }
        if let Some(target) = &self.pending_target {
            self.plugins = target.clone();
        }
        Ok(())
    }

    /// Exit transition state without altering `self.plugins`.
    pub fn finish_transition(&mut self) {
        self.in_transition = false;
        self.pending_retained = None;
        self.pending_target = None;
    }

    /// Commit `target` and exit transition state.
    pub fn commit_transition(&mut self) -> Result<(), LifecycleError> {
        if !self.in_transition {
            return Err(LifecycleError::NotInTransition);
        }
        if let Some(target) = self.pending_target.take() {
            self.plugins = target;
        }
        self.pending_retained = None;
        self.in_transition = false;
        Ok(())
    }

    /// Roll back to `retained` and exit transition state.
    pub fn rollback_transition(&mut self) -> Result<Vec<Arc<str>>, LifecycleError> {
        if !self.in_transition {
            return Err(LifecycleError::NotInTransition);
        }
        let retained = self.pending_retained.take().unwrap_or_default();
        self.plugins = retained.clone();
        self.pending_target = None;
        self.in_transition = false;
        Ok(retained)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn event_table_load_order_dedup_and_ownership_migration() {
        let mut table = EventTableCore::new();
        assert!(!table.add("ev_a", "mod_a"));
        assert!(!table.add("ev_b", "mod_b"));
        assert!(!table.add("ev_dead", "mod_dead"));

        let active: Vec<&str> = table
            .load(["core", "mod_a", "mod_b", "mod_a"])
            .iter()
            .map(|s| s.as_ref())
            .collect();
        assert_eq!(active, vec!["ev_a", "ev_b"]);
        assert!(table.is_loaded("mod_a"));
        assert!(!table.is_loaded("mod_dead"));

        // Strict duplicate check rejects existing event name.
        assert!(matches!(
            table.add_strict("ev_a", "mod_c"),
            Err(LifecycleError::DuplicateEvent { .. })
        ));

        // Late registration on unloaded module does not affect active list.
        assert!(!table.add("ev_dead2", "mod_dead"));
        assert_eq!(table.active().len(), 2);

        // Ownership migration off a loaded module recompiles immediately.
        assert!(table.add("ev_a", "mod_dead"));
        assert_eq!(table.owner_of("ev_a"), Some("mod_dead"));
        assert_eq!(
            table.active().iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["ev_b"]
        );

        // Migrating back onto loaded module restores it.
        assert!(table.add("ev_a", "mod_a"));
        assert_eq!(
            table.active().iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["ev_a", "ev_b"]
        );
    }

    #[test]
    fn event_table_sorts_by_descending_priority_and_preserves_ties() {
        let mut table = EventTableCore::new();
        assert!(!table.add_with_priority("low", "mod_a", -10));
        assert!(!table.add_with_priority("def_a1", "mod_a", 0));
        assert!(!table.add_with_priority("def_a2", "mod_a", 0));
        assert!(!table.add_with_priority("def_b", "mod_b", 0));
        assert!(!table.add_with_priority("high_b", "mod_b", 100));
        assert!(!table.add_with_priority("min_p", "mod_a", i64::MIN));
        assert!(!table.add_with_priority("max_p", "mod_b", i64::MAX));

        let active: Vec<&str> = table
            .load(["core", "mod_a", "mod_b"])
            .iter()
            .map(|s| s.as_ref())
            .collect();
        assert_eq!(
            active,
            vec!["max_p", "high_b", "def_a1", "def_a2", "def_b", "low", "min_p"]
        );
        assert_eq!(table.priority_of("high_b"), Some(&IntVal::Small(100)));

        // Re-registering on loaded module with new priority recompiles immediately.
        assert!(table.add_with_priority("low", "mod_a", 100));
        assert_eq!(
            table.active().iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["max_p", "low", "high_b", "def_a1", "def_a2", "def_b", "min_p"]
        );
    }

    #[test]
    fn lifecycle_transition_dedup_reentrancy_and_rollback() {
        let mut lc = PluginLifecycleCore::new("core");
        assert!(lc.loaded().is_empty());
        assert!(!lc.in_transition());

        // Duplicate modules in target are deduplicated in arriving.
        let plan = lc
            .begin_transition(["core", "mod_a", "mod_b", "mod_a"])
            .unwrap();
        assert!(lc.in_transition());
        assert!(plan.departing.is_empty());
        assert_eq!(
            plan.arriving.iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["mod_a", "mod_b"]
        );
        assert_eq!(
            plan.retained.iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["core"]
        );

        // Re-entrancy rejected while in transition.
        assert_eq!(
            lc.begin_transition(["core"]),
            Err(LifecycleError::Reentrancy)
        );
        lc.commit_transition().unwrap();
        assert!(!lc.in_transition());
        assert_eq!(
            lc.loaded().iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["mod_a", "mod_b", "mod_a"]
        );

        // Reorder triggers neither departing nor arriving.
        let plan2 = lc.begin_transition(["core", "mod_b", "mod_a"]).unwrap();
        assert!(plan2.departing.is_empty());
        assert!(plan2.arriving.is_empty());
        lc.commit_transition().unwrap();

        // Rollback restores retained set cleanly.
        let plan3 = lc
            .begin_transition(["core", "mod_b", "mod_c"])
            .unwrap();
        assert_eq!(
            plan3.departing.iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["mod_a"]
        );
        assert_eq!(
            plan3.arriving.iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["mod_c"]
        );
        let retained = lc.rollback_transition().unwrap();
        assert!(!lc.in_transition());
        assert_eq!(
            retained.iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["core", "mod_b"]
        );
        assert_eq!(
            lc.loaded().iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["mod_b"]
        );
    }
}
