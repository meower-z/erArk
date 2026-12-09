use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::sync::Arc;

use crate::state::{Action, ActionStatus, GameState};
use crate::value::FxBuildHasher;

/// Minimal scheduling metadata for one character's current action.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ActionMeta {
    pub action_id: Arc<str>,
    pub end_time: i64,
    pub end_settled: bool,
    pub is_in_progress: bool,
}

impl ActionMeta {
    pub fn new(
        action_id: impl Into<Arc<str>>,
        end_time: i64,
        end_settled: bool,
        is_in_progress: bool,
    ) -> Self {
        Self {
            action_id: action_id.into(),
            end_time,
            end_settled,
            is_in_progress,
        }
    }

    /// Construct metadata from `(start, duration, interrupted_at)` using overflow-safe addition.
    pub fn from_timing(
        action_id: impl Into<Arc<str>>,
        start: i64,
        duration: i64,
        interrupted_at: Option<i64>,
        end_settled: bool,
        is_in_progress: bool,
    ) -> Self {
        let end_time = match interrupted_at {
            Some(at) => at,
            None => start.saturating_add(duration),
        };
        Self::new(action_id, end_time, end_settled, is_in_progress)
    }

    pub fn from_action(action: &Action) -> Self {
        Self {
            action_id: action.action_id.clone(),
            end_time: action.end_time(),
            end_settled: action.end_settled,
            is_in_progress: action.status == ActionStatus::InProgress,
        }
    }
}

#[derive(Clone, Debug)]
struct CharEntry {
    version: u64,
    action_id: Arc<str>,
    end_time: i64,
    end_settled: bool,
    is_in_progress: bool,
}

/// Pure-Rust three-heap lazy-versioned discrete-event action scheduler.
///
/// Mirrors `Script/Kernel/scheduler.py::ActionScheduler` with exact lexicographical
/// character-key tie-breaking, lazy version invalidation, and automatic compaction
/// when total heap entries exceed `max(64, active_entries * 4)`.
#[derive(Clone, Debug, Default)]
pub struct ActionSchedulerCore {
    future: BinaryHeap<Reverse<(i64, Arc<str>, u64)>>,
    ready_end: BinaryHeap<Reverse<(Arc<str>, u64)>>,
    ready_pick: BinaryHeap<Reverse<(Arc<str>, u64)>>,
    entries: HashMap<Arc<str>, CharEntry, FxBuildHasher>,
    ends: HashSet<Arc<str>, FxBuildHasher>,
    seq: u64,
    clock: i64,
}

impl ActionSchedulerCore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn clock(&self) -> i64 {
        self.clock
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    pub fn future_len(&self) -> usize {
        self.future.len()
    }

    pub fn ready_end_len(&self) -> usize {
        self.ready_end.len()
    }

    pub fn ready_pick_len(&self) -> usize {
        self.ready_pick.len()
    }

    pub fn future_entries(&self) -> Vec<(i64, Arc<str>, u64)> {
        self.future
            .iter()
            .map(|Reverse((t, w, v))| (*t, w.clone(), *v))
            .collect()
    }

    pub fn ready_end_entries(&self) -> Vec<(Arc<str>, u64)> {
        self.ready_end
            .iter()
            .map(|Reverse((w, v))| (w.clone(), *v))
            .collect()
    }

    pub fn ready_pick_entries(&self) -> Vec<(Arc<str>, u64)> {
        self.ready_pick
            .iter()
            .map(|Reverse((w, v))| (w.clone(), *v))
            .collect()
    }

    pub fn invalidate(&mut self) {
        self.future.clear();
        self.ready_end.clear();
        self.ready_pick.clear();
        self.entries.clear();
        self.ends.clear();
        self.seq = 0;
        self.clock = 0;
    }

    /// Rebuild all three heaps in O(N) from an explicit clock, end-action set, and character actions.
    pub fn rebuild<E, ES, A, W>(&mut self, clock: i64, ends: E, actions: A)
    where
        ES: Into<Arc<str>>,
        E: IntoIterator<Item = ES>,
        W: Into<Arc<str>>,
        A: IntoIterator<Item = (W, ActionMeta)>,
    {
        self.ends = ends.into_iter().map(Into::into).collect();
        self.clock = clock;
        self.entries.clear();

        let mut future_vec: Vec<Reverse<(i64, Arc<str>, u64)>> = Vec::new();
        let mut ready_end_vec: Vec<Reverse<(Arc<str>, u64)>> = Vec::new();
        let mut ready_pick_vec: Vec<Reverse<(Arc<str>, u64)>> = Vec::new();

        for (who_in, meta) in actions {
            let who: Arc<str> = who_in.into();
            let entry = CharEntry {
                version: 1,
                action_id: meta.action_id,
                end_time: meta.end_time,
                end_settled: meta.end_settled,
                is_in_progress: meta.is_in_progress,
            };
            if entry.end_settled {
                ready_pick_vec.push(Reverse((who.clone(), 1)));
            } else if entry.end_time > clock {
                future_vec.push(Reverse((entry.end_time, who.clone(), 1)));
            } else if self.ends.contains(entry.action_id.as_ref()) {
                ready_end_vec.push(Reverse((who.clone(), 1)));
            } else {
                ready_pick_vec.push(Reverse((who.clone(), 1)));
            }
            self.entries.insert(who, entry);
        }

        self.future = BinaryHeap::from(future_vec);
        self.ready_end = BinaryHeap::from(ready_end_vec);
        self.ready_pick = BinaryHeap::from(ready_pick_vec);
        self.seq = 1;
    }

    /// Rebuild directly from a `GameState` snapshot and end-action set.
    pub fn rebuild_from_state<E, ES>(&mut self, state: &GameState, ends: E)
    where
        ES: Into<Arc<str>>,
        E: IntoIterator<Item = ES>,
    {
        let actions: Vec<(Arc<str>, ActionMeta)> = state
            .characters
            .iter()
            .map(|(who, ch)| (who.clone(), ActionMeta::from_action(&ch.action)))
            .collect();
        self.rebuild(state.clock, ends, actions);
    }

    fn push_entry(&mut self, who: Arc<str>, meta: ActionMeta) {
        self.seq = self.seq.wrapping_add(1);
        if self.seq == 0 {
            self.seq = 1;
            self.compact_from_entries();
            self.seq = 2;
        }
        let ver = self.seq;
        let end_settled = meta.end_settled;
        let end_time = meta.end_time;
        let has_end = !end_settled && self.ends.contains(meta.action_id.as_ref());

        self.entries.insert(
            who.clone(),
            CharEntry {
                version: ver,
                action_id: meta.action_id,
                end_time,
                end_settled,
                is_in_progress: meta.is_in_progress,
            },
        );

        if end_settled {
            self.ready_pick.push(Reverse((who, ver)));
        } else if end_time > self.clock {
            self.future.push(Reverse((end_time, who, ver)));
        } else if has_end {
            self.ready_end.push(Reverse((who, ver)));
        } else {
            self.ready_pick.push(Reverse((who, ver)));
        }
    }

    fn compact_from_entries(&mut self) {
        let mut future_vec: Vec<Reverse<(i64, Arc<str>, u64)>> = Vec::new();
        let mut ready_end_vec: Vec<Reverse<(Arc<str>, u64)>> = Vec::new();
        let mut ready_pick_vec: Vec<Reverse<(Arc<str>, u64)>> = Vec::new();
        let clock = self.clock;

        for (who, entry) in self.entries.iter_mut() {
            entry.version = 1;
            if entry.end_settled {
                ready_pick_vec.push(Reverse((who.clone(), 1)));
            } else if entry.end_time > clock {
                future_vec.push(Reverse((entry.end_time, who.clone(), 1)));
            } else if self.ends.contains(entry.action_id.as_ref()) {
                ready_end_vec.push(Reverse((who.clone(), 1)));
            } else {
                ready_pick_vec.push(Reverse((who.clone(), 1)));
            }
        }

        self.future = BinaryHeap::from(future_vec);
        self.ready_end = BinaryHeap::from(ready_end_vec);
        self.ready_pick = BinaryHeap::from(ready_pick_vec);
        self.seq = 1;
    }

    fn maybe_compact(&mut self) {
        let total = self.future.len() + self.ready_end.len() + self.ready_pick.len();
        let limit = std::cmp::max(64, self.entries.len().saturating_mul(4));
        if total > limit {
            self.compact_from_entries();
        }
    }

    /// Return the lexicographically smallest character ready for `end_action`, discarding stale entries.
    pub fn peek_ready_end(&mut self) -> Option<Arc<str>> {
        while let Some(Reverse((who, ver))) = self.ready_end.peek() {
            if self.entries.get(who.as_ref()).map(|e| e.version) == Some(*ver) {
                return Some(who.clone());
            }
            self.ready_end.pop();
        }
        None
    }

    /// Return the lexicographically smallest character ready for `pick_next_action`, discarding stale entries.
    pub fn peek_ready_pick(&mut self) -> Option<Arc<str>> {
        while let Some(Reverse((who, ver))) = self.ready_pick.peek() {
            if self.entries.get(who.as_ref()).map(|e| e.version) == Some(*ver) {
                return Some(who.clone());
            }
            self.ready_pick.pop();
        }
        None
    }

    /// Return the earliest future action end time, or `None` if no valid future actions exist.
    pub fn next_end(&mut self) -> Option<i64> {
        while let Some(Reverse((end_time, who, ver))) = self.future.peek() {
            if self.entries.get(who.as_ref()).map(|e| e.version) == Some(*ver) {
                return Some(*end_time);
            }
            self.future.pop();
        }
        None
    }

    /// Incrementally update a single character's action (or remove the character when `action_opt` is `None`).
    pub fn on_action_change(&mut self, who: impl Into<Arc<str>>, action_opt: Option<ActionMeta>) {
        let who_arc: Arc<str> = who.into();
        if self
            .ready_end
            .peek()
            .is_some_and(|Reverse((top, _))| top.as_ref() == who_arc.as_ref())
        {
            self.ready_end.pop();
        } else if self
            .ready_pick
            .peek()
            .is_some_and(|Reverse((top, _))| top.as_ref() == who_arc.as_ref())
        {
            self.ready_pick.pop();
        }

        match action_opt {
            Some(meta) => self.push_entry(who_arc, meta),
            None => {
                self.entries.remove(who_arc.as_ref());
            }
        }
        self.maybe_compact();
    }

    /// Advance (or rewind) the clock, promoting expired future actions into ready queues.
    ///
    /// Returns character keys whose in-progress no-end actions expired naturally and were marked
    /// `end_settled = true` internally, so the caller can mirror the `FINISHED` action update.
    pub fn on_clock_change(&mut self, new_clock: i64) -> Vec<Arc<str>> {
        if new_clock < self.clock {
            self.clock = new_clock;
            self.compact_from_entries();
            return Vec::new();
        }
        self.clock = new_clock;
        let mut expired_no_end: Vec<Arc<str>> = Vec::new();
        while let Some(Reverse((end_time, _, _))) = self.future.peek() {
            if *end_time > new_clock {
                break;
            }
            let Reverse((_, who, ver)) = self.future.pop().expect("peeked above");
            let Some(entry) = self.entries.get_mut(who.as_ref()) else {
                continue;
            };
            if entry.version != ver {
                continue;
            }
            if !entry.end_settled && self.ends.contains(entry.action_id.as_ref()) {
                self.ready_end.push(Reverse((who, ver)));
            } else {
                self.ready_pick.push(Reverse((who.clone(), ver)));
                if !entry.end_settled && entry.is_in_progress {
                    entry.end_settled = true;
                    entry.is_in_progress = false;
                    expired_no_end.push(who);
                }
            }
        }
        expired_no_end
    }

    /// Apply a batch of changed actions, removed character keys, and an optional clock update.
    pub fn apply_delta<W1, W2, C, R>(
        &mut self,
        changed_actions: C,
        removed_whos: R,
        new_clock: Option<i64>,
    ) -> Vec<Arc<str>>
    where
        W1: Into<Arc<str>>,
        W2: Into<Arc<str>>,
        C: IntoIterator<Item = (W1, ActionMeta)>,
        R: IntoIterator<Item = W2>,
    {
        for who in removed_whos {
            let key: Arc<str> = who.into();
            self.entries.remove(key.as_ref());
        }
        for (who, meta) in changed_actions {
            self.push_entry(who.into(), meta);
        }
        let expired = match new_clock {
            Some(nc) => self.on_clock_change(nc),
            None => Vec::new(),
        };
        self.maybe_compact();
        expired
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn meta(action_id: &str, end_time: i64, end_settled: bool, in_progress: bool) -> ActionMeta {
        ActionMeta::new(action_id, end_time, end_settled, in_progress)
    }

    #[test]
    fn lex_tie_break_and_ready_queues() {
        let mut sched = ActionSchedulerCore::new();
        let keys = ["z", "10", "2", "0", "#first", "a", "B"];
        sched.rebuild(
            0,
            ["work"],
            keys.iter().map(|k| (*k, meta("work", 5, false, true))),
        );
        assert_eq!(sched.next_end(), Some(5));
        assert_eq!(sched.peek_ready_end(), None);
        assert_eq!(sched.peek_ready_pick(), None);

        let expired = sched.on_clock_change(5);
        assert!(expired.is_empty());

        let expected = ["#first", "0", "10", "2", "B", "a", "z"];
        for who in expected {
            assert_eq!(sched.peek_ready_end().as_deref(), Some(who));
            sched.on_action_change(who, Some(meta("work", 5, true, false)));
        }
        assert_eq!(sched.peek_ready_end(), None);
        for who in expected {
            assert_eq!(sched.peek_ready_pick().as_deref(), Some(who));
            sched.on_action_change(who, Some(meta("rest", 55, false, true)));
        }
        assert_eq!(sched.peek_ready_pick(), None);
        assert_eq!(sched.next_end(), Some(55));
    }

    #[test]
    fn no_end_expiration_marks_settled_and_promotes_to_pick() {
        let mut sched = ActionSchedulerCore::new();
        sched.rebuild(
            0,
            ["work"],
            [
                ("a", meta("work", 5, false, true)),
                ("b", meta("idle", 5, false, true)),
                ("c", meta("idle", 9, false, true)),
            ],
        );
        let expired = sched.on_clock_change(5);
        assert_eq!(
            expired.iter().map(|s| s.as_ref()).collect::<Vec<_>>(),
            vec!["b"]
        );
        assert_eq!(sched.peek_ready_end().as_deref(), Some("a"));
        assert_eq!(sched.peek_ready_pick().as_deref(), Some("b"));
        assert_eq!(sched.next_end(), Some(9));
    }

    #[test]
    fn stale_version_invalidation_and_compaction() {
        let mut sched = ActionSchedulerCore::new();
        sched.rebuild(0, ["work"], [("a", meta("work", 100, false, true))]);
        for i in 1..=80 {
            sched.on_action_change("a", Some(meta("work", 100 + i, false, true)));
        }
        let total = sched.future_len() + sched.ready_end_len() + sched.ready_pick_len();
        assert!(total <= 64, "compaction failed, total={total}");
        assert_eq!(sched.next_end(), Some(180));
    }

    #[test]
    fn remove_and_readd_has_no_aba_and_rewind_rebuilds() {
        let mut sched = ActionSchedulerCore::new();
        sched.rebuild(
            0,
            ["work"],
            [
                ("driver", meta("idle", 2, false, true)),
                ("x", meta("work", 10, false, true)),
            ],
        );
        sched.on_clock_change(2);
        sched.apply_delta(Vec::<(&str, ActionMeta)>::new(), ["x"], None);
        sched.apply_delta([("x", meta("work", 54, false, true))], Vec::<&str>::new(), None);
        assert_eq!(sched.next_end(), Some(54));

        // Rewind clock rebuilds future heap cleanly for unsettled actions.
        sched.on_action_change("driver", Some(meta("work", 3, false, true)));
        sched.on_clock_change(3);
        assert_eq!(sched.peek_ready_end().as_deref(), Some("driver"));
        let rewound = sched.on_clock_change(0);
        assert!(rewound.is_empty());
        assert_eq!(sched.clock(), 0);
        assert_eq!(sched.peek_ready_end(), None);
        assert_eq!(sched.next_end(), Some(3));
    }

    #[test]
    fn overflow_safe_timing() {
        let m = ActionMeta::from_timing("work", i64::MAX - 5, 100, None, false, true);
        assert_eq!(m.end_time, i64::MAX);
        let interrupted = ActionMeta::from_timing("work", 10, 100, Some(15), false, false);
        assert_eq!(interrupted.end_time, 15);
    }
}
