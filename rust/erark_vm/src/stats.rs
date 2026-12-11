//! Deterministic VM telemetry counters (ops, calls, memo hit/miss, and per-reason escapes).

use crate::abi::YieldReason;

/// Cumulative execution counters maintained by [`crate::VmEngine`].
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct VmStats {
    /// Total bytecode instructions executed across all frames.
    pub ops_executed: u64,
    /// Total compiled rule function calls (`CALL_RULE` + compiled `MEMO_PROBE` misses).
    pub rule_calls: u64,
    /// Total read-only host callback invocations (`CALLPY` / cold premises / overrides).
    pub host_calls: u64,
    /// Total premise memo hits.
    pub memo_hits: u64,
    /// Total premise memo misses.
    pub memo_misses: u64,
    /// Total targets skipped in O(1) via 4-word `known_false` bitmask.
    pub known_false_skips: u64,
    /// Total `SCAN_TIER` invocations.
    pub tier_scans: u64,
    /// Total buffered `EMIT` sink events.
    pub emits: u64,
    /// Total speculative write rollbacks triggered by trapping/deopt exits.
    pub rollbacks: u64,
    /// Per-`YieldReason` occurrence counts.
    pub yield_counts: [u64; YieldReason::COUNT],
}

impl VmStats {
    /// Increment the counter for a specific `YieldReason`.
    #[inline]
    pub fn record_yield(&mut self, reason: YieldReason) {
        self.yield_counts[reason.index()] += 1;
    }

    /// Read the count for a specific `YieldReason`.
    #[inline]
    pub const fn yield_count(&self, reason: YieldReason) -> u64 {
        self.yield_counts[reason.index()]
    }

    /// Reset all counters to zero.
    pub fn reset(&mut self) {
        *self = Self::default();
    }
}
