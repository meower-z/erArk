//! 4-class (`GLOBAL`, `SELF`, `PAIR`, `ROOM`, plus `UNCACHEABLE`) cross-decision premise memo.
//!
//! Uses dense 4x`u64` (256-bit) per-row `valid` / `truthy` bitsets so target pre-rejection
//! (`known_false`) executes in 4 bitwise operations and incremental invalidation reads
//! `Journal._feed` triples directly with zero host callbacks.

use std::collections::HashMap;

use crate::abi::{
    FeedEvent, WorldView, COL_ABSENT, COL_INLINE, I64_MISSING_KEY, SCOPE_ACTION, SCOPE_CHARACTER,
    SCOPE_CLOCK, SCOPE_GLOBAL, SCOPE_ROSTER,
};

/// Number of `u64` words per per-row premise bitset (`4 * 64 = 256` premises).
pub const MAX_MEMO_WORDS: usize = 4;

/// Maximum number of memoized premises tracked in the dense bitset.
pub const MAX_MEMO_PREMISES: usize = MAX_MEMO_WORDS * 64;

/// 256-bit premise bitmask (`[u64; 4]`).
pub type PremiseMask = [u64; MAX_MEMO_WORDS];

/// Empty 256-bit premise mask.
pub const EMPTY_MASK: PremiseMask = [0u64; MAX_MEMO_WORDS];

/// Set bit `bit` in `mask` (ignored if `bit >= MAX_MEMO_PREMISES`).
#[inline]
pub fn mask_set(mask: &mut PremiseMask, bit: usize) {
    if bit < MAX_MEMO_PREMISES {
        mask[bit >> 6] |= 1u64 << (bit & 63);
    }
}

/// Clear all bits present in `clear` from `mask`.
#[inline]
pub fn mask_clear(mask: &mut PremiseMask, clear: &PremiseMask) {
    for i in 0..MAX_MEMO_WORDS {
        mask[i] &= !clear[i];
    }
}

/// Bitwise OR `src` into `dst`.
#[inline]
pub fn mask_or(dst: &mut PremiseMask, src: &PremiseMask) {
    for i in 0..MAX_MEMO_WORDS {
        dst[i] |= src[i];
    }
}

/// Test bit `bit` in `mask`.
#[inline]
pub const fn mask_get(mask: &PremiseMask, bit: usize) -> bool {
    if bit >= MAX_MEMO_PREMISES {
        return false;
    }
    ((mask[bit >> 6] >> (bit & 63)) & 1) != 0
}

/// Return true if any bit is set in `mask`.
#[inline]
pub const fn mask_is_nonzero(mask: &PremiseMask) -> bool {
    let mut acc = 0u64;
    let mut i = 0;
    while i < MAX_MEMO_WORDS {
        acc |= mask[i];
        i += 1;
    }
    acc != 0
}

/// Return the bitwise union of all masks in `masks`.
#[inline]
fn union_masks(masks: &[PremiseMask]) -> PremiseMask {
    let mut acc = EMPTY_MASK;
    for m in masks {
        mask_or(&mut acc, m);
    }
    acc
}

/// Static dependency class assigned by the compiler for each premise/rule.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum DepClass {
    /// Depends on global columns and/or clock (plus optionally own row).
    Global = 0,
    /// Depends solely on the evaluated row's own character columns and constants.
    SelfRow = 1,
    /// Depends on another specific row (pinned primary row or referenced target row).
    Pair = 2,
    /// Depends on room-group membership or room-watched columns of co-located rows.
    Room = 3,
    /// Uses RNG, unindexed bags, full-roster scans, or dynamic escapes; never cached.
    Uncacheable = 4,
}

impl DepClass {
    /// Decode a raw byte into `DepClass`.
    pub const fn from_u8(raw: u8) -> Option<Self> {
        match raw {
            0 => Some(Self::Global),
            1 => Some(Self::SelfRow),
            2 => Some(Self::Pair),
            3 => Some(Self::Room),
            4 => Some(Self::Uncacheable),
            _ => None,
        }
    }
}

/// Immutable invalidation masks and schema slot indices supplied by `VmProgram`.
///
/// Contains zero hardcoded column IDs or gameplay identifiers; every slot index is
/// provided by the compiled program artifact.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MemoInvalidationTables {
    /// Number of memoized premise slots (`<= MAX_MEMO_PREMISES`).
    pub premise_count: usize,
    /// Per-character-column mask cleared on `row` only (`SELF`).
    pub char_self_mask: Vec<PremiseMask>,
    /// Per-character-column mask cleared on all active rows when pinned primary row changes (`PAIR`).
    pub char_player_mask: Vec<PremiseMask>,
    /// Per-character-column mask cleared on `targeted_by[row]` when `row` changes (`PAIR`).
    pub char_ref_mask: Vec<PremiseMask>,
    /// Union of all `PAIR` (target-ref) premises cleared on `row` when its target column changes.
    pub all_ref_mask: PremiseMask,
    /// Per-global-column mask cleared on all active rows (`GLOBAL`).
    pub global_col_mask: Vec<PremiseMask>,
    /// Union mask cleared on all active rows when an unindexed/wildcard global write occurs.
    pub global_all_mask: PremiseMask,
    /// Mask cleared whenever `clock` minute changes.
    pub clock_min_mask: PremiseMask,
    /// Mask cleared whenever `clock // mins_per_hour` changes.
    pub clock_hour_mask: PremiseMask,
    /// Mask cleared whenever `clock // mins_per_day` changes.
    pub clock_day_mask: PremiseMask,
    /// Mask cleared on `old_room U new_room` (or `room_of(row)`) for `ROOM` dependencies.
    pub room_dep_mask: PremiseMask,
    /// Sorted character column slots whose mutation invalidates `room_dep_mask` for `room_of(row)`.
    pub room_watched_cols: Vec<u32>,
    /// Optional mask cleared on `row` upon `SCOPE_ACTION` events.
    pub action_mask: PremiseMask,
    /// Optional character column storing the referenced target ID (for `PAIR` `targeted_by`).
    pub target_col_slot: Option<u32>,
    /// If true, `target_col_slot` stores a row index directly; otherwise an integer character key.
    pub target_col_is_row_index: bool,
    /// Optional character column storing the room/location ID (for `ROOM` `room_members`).
    pub room_col_slot: Option<u32>,
    /// Optional integer key of the pinned primary row (for `char_player_mask`).
    pub primary_int_key: Option<i64>,
    /// Minutes per hour for clock invalidation granularity (default 60).
    pub mins_per_hour: i64,
    /// Minutes per day for clock invalidation granularity (default 1440).
    pub mins_per_day: i64,
}

impl Default for MemoInvalidationTables {
    fn default() -> Self {
        Self {
            premise_count: 0,
            char_self_mask: Vec::new(),
            char_player_mask: Vec::new(),
            char_ref_mask: Vec::new(),
            all_ref_mask: EMPTY_MASK,
            global_col_mask: Vec::new(),
            global_all_mask: EMPTY_MASK,
            clock_min_mask: EMPTY_MASK,
            clock_hour_mask: EMPTY_MASK,
            clock_day_mask: EMPTY_MASK,
            room_dep_mask: EMPTY_MASK,
            room_watched_cols: Vec::new(),
            action_mask: EMPTY_MASK,
            target_col_slot: None,
            target_col_is_row_index: false,
            room_col_slot: None,
            primary_int_key: None,
            mins_per_hour: 60,
            mins_per_day: 1440,
        }
    }
}

/// Cross-decision dense bitset premise memo with incremental `Journal._feed` invalidation.
#[derive(Debug, Clone)]
pub struct PremiseMemo {
    capacity: usize,
    premise_count: usize,
    valid: Vec<PremiseMask>,
    truthy: Vec<PremiseMask>,
    weights: Vec<f64>,
    last_feed_gen: u64,
    last_feed_len: usize,
    last_clock: i64,
    last_roster_epoch: u64,
    initialized: bool,
    key_to_row: HashMap<i64, u32>,
    primary_row: Option<usize>,
    row_target: Vec<Option<usize>>,
    targeted_by: Vec<Vec<usize>>,
    row_room: Vec<Option<i64>>,
    room_members: HashMap<i64, Vec<usize>>,
}

impl PremiseMemo {
    /// Allocate a memo configured for `premise_count` cached premises (`<= MAX_MEMO_PREMISES`).
    pub fn new(premise_count: usize) -> Self {
        let clamped = premise_count.min(MAX_MEMO_PREMISES);
        Self {
            capacity: 0,
            premise_count: clamped,
            valid: Vec::new(),
            truthy: Vec::new(),
            weights: Vec::new(),
            last_feed_gen: 0,
            last_feed_len: 0,
            last_clock: 0,
            last_roster_epoch: 0,
            initialized: false,
            key_to_row: HashMap::new(),
            primary_row: None,
            row_target: Vec::new(),
            targeted_by: Vec::new(),
            row_room: Vec::new(),
            room_members: HashMap::new(),
        }
    }

    /// Number of memoized premise slots managed by this instance.
    #[inline]
    pub const fn premise_count(&self) -> usize {
        self.premise_count
    }

    /// Reconfigure the memo for a new premise count, clearing all cached state.
    pub fn reset_for_program(&mut self, premise_count: usize) {
        self.premise_count = premise_count.min(MAX_MEMO_PREMISES);
        self.initialized = false;
        self.invalidate_all();
        if self.capacity > 0 {
            self.weights.resize(self.capacity * self.premise_count, 0.0);
        }
    }

    /// Grow per-row tables if `world.capacity` exceeds current memo capacity.
    pub fn ensure_capacity(&mut self, capacity: usize) {
        if capacity <= self.capacity {
            return;
        }
        self.valid.resize(capacity, EMPTY_MASK);
        self.truthy.resize(capacity, EMPTY_MASK);
        self.weights.resize(capacity * self.premise_count, 0.0);
        self.row_target.resize(capacity, None);
        self.targeted_by.resize_with(capacity, Vec::new);
        self.row_room.resize(capacity, None);
        self.capacity = capacity;
    }

    /// Clear all cached validity and truthiness bits across every row.
    pub fn invalidate_all(&mut self) {
        for mask in &mut self.valid {
            *mask = EMPTY_MASK;
        }
        for mask in &mut self.truthy {
            *mask = EMPTY_MASK;
        }
    }

    /// Clear bits in `mask` for a single row.
    #[inline]
    pub fn invalidate_row(&mut self, row: usize, mask: &PremiseMask) {
        if row < self.capacity && mask_is_nonzero(mask) {
            mask_clear(&mut self.valid[row], mask);
            mask_clear(&mut self.truthy[row], mask);
        }
    }

    /// Clear bits in `mask` across all active rows (`0..row_limit` where `rank[row] >= 0`).
    pub fn invalidate_all_active(&mut self, row_limit: usize, rank: &[i64], mask: &PremiseMask) {
        if !mask_is_nonzero(mask) {
            return;
        }
        let limit = row_limit.min(self.capacity).min(rank.len());
        for row in 0..limit {
            if rank[row] >= 0 {
                mask_clear(&mut self.valid[row], mask);
                mask_clear(&mut self.truthy[row], mask);
            }
        }
    }

    /// Probe the memo for `(row, prem_id)`; returns `Some(weight)` on hit.
    #[inline]
    pub fn probe(&self, row: usize, prem_id: usize) -> Option<f64> {
        if row >= self.capacity || prem_id >= self.premise_count {
            return None;
        }
        if mask_get(&self.valid[row], prem_id) {
            Some(self.weights[row * self.premise_count + prem_id])
        } else {
            None
        }
    }

    /// Store a freshly computed premise weight in the memo when cacheable.
    #[inline]
    pub fn store(&mut self, row: usize, prem_id: usize, weight: f64, cacheable: bool) {
        if !cacheable || row >= self.capacity || prem_id >= self.premise_count {
            return;
        }
        let clamped = if weight > 0.0 { weight } else { 0.0 };
        self.weights[row * self.premise_count + prem_id] = clamped;
        let word = prem_id >> 6;
        let bit = 1u64 << (prem_id & 63);
        self.valid[row][word] |= bit;
        if clamped > 0.0 {
            self.truthy[row][word] |= bit;
        } else {
            self.truthy[row][word] &= !bit;
        }
    }

    /// O(1) bitwise pre-rejection: returns true iff at least one premise required
    /// by `req_mask` is already cached as valid and falsy (`weight <= 0.0`) for `row`.
    #[inline]
    pub fn is_target_known_false(&self, row: usize, req_mask: &PremiseMask) -> bool {
        if row >= self.capacity {
            return false;
        }
        let v = &self.valid[row];
        let t = &self.truthy[row];
        let mut acc = 0u64;
        for i in 0..MAX_MEMO_WORDS {
            acc |= req_mask[i] & v[i] & !t[i];
        }
        acc != 0
    }

    /// Resolve an integer character key to its active row index in O(1).
    #[inline]
    pub fn row_of_int_key(&self, key: i64) -> Option<usize> {
        self.key_to_row.get(&key).map(|&r| r as usize)
    }

    /// Return the resolved primary row index (if configured and active).
    #[inline]
    pub const fn primary_row(&self) -> Option<usize> {
        self.primary_row
    }

    /// Synchronize key lookup indices, pair/room graphs, and memo validity with `world`.
    pub fn sync_with_world(
        &mut self,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        if tables.premise_count != self.premise_count {
            self.reset_for_program(tables.premise_count);
        }
        self.ensure_capacity(world.capacity);

        if !self.initialized || world.roster_epoch != self.last_roster_epoch {
            self.rebuild_all_indices(world, tables, char_col_defaults);
            self.invalidate_all();
            self.last_roster_epoch = world.roster_epoch;
            self.last_feed_gen = world.feed_generation;
            self.last_feed_len = world.journal_feed.len();
            self.last_clock = world.clock;
            self.initialized = true;
            return;
        }

        self.invalidate_from_feed(world, tables, char_col_defaults);
    }

    /// Incrementally invalidate cached premise bits from `world.journal_feed`.
    pub fn invalidate_from_feed(
        &mut self,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        self.ensure_capacity(world.capacity);

        if world.feed_generation != self.last_feed_gen || world.journal_feed.len() < self.last_feed_len
        {
            self.invalidate_all();
            self.rebuild_dynamic_edges(world, tables, char_col_defaults);
            self.last_feed_gen = world.feed_generation;
            self.last_feed_len = world.journal_feed.len();
            self.last_clock = world.clock;
            return;
        }

        let mut saw_clock_event = false;
        let pending = &world.journal_feed[self.last_feed_len..];
        for chunk in pending.chunks_exact(3) {
            let scope = chunk[0];
            let row_id = chunk[1];
            let slot_id = chunk[2];

            if scope == SCOPE_ROSTER {
                self.rebuild_all_indices(world, tables, char_col_defaults);
                self.invalidate_all();
                self.last_roster_epoch = world.roster_epoch;
                self.last_feed_gen = world.feed_generation;
                self.last_feed_len = world.journal_feed.len();
                self.last_clock = world.clock;
                return;
            }
            if scope == SCOPE_CLOCK {
                saw_clock_event = true;
                continue;
            }
            self.apply_single_event(
                FeedEvent {
                    scope_code: scope,
                    row_id,
                    slot_id,
                },
                world,
                tables,
                char_col_defaults,
            );
        }

        self.apply_clock_invalidation(world, tables, saw_clock_event);
        self.last_feed_gen = world.feed_generation;
        self.last_feed_len = world.journal_feed.len();
        self.last_clock = world.clock;
    }

    /// Apply a single locally generated VM write event to keep the memo coherent mid-call.
    pub fn apply_local_feed_event(
        &mut self,
        event: FeedEvent,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        if !self.initialized {
            return;
        }
        if event.scope_code == SCOPE_ROSTER {
            self.rebuild_all_indices(world, tables, char_col_defaults);
            self.invalidate_all();
        } else if event.scope_code == SCOPE_CLOCK {
            self.apply_clock_invalidation(world, tables, true);
            self.last_clock = world.clock;
        } else {
            self.apply_single_event(event, world, tables, char_col_defaults);
        }
    }

    fn apply_clock_invalidation(
        &mut self,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        saw_clock_event: bool,
    ) {
        let mut mask = EMPTY_MASK;
        if world.clock != self.last_clock {
            mask_or(&mut mask, &tables.clock_min_mask);
            let mph = tables.mins_per_hour.max(1);
            let mpd = tables.mins_per_day.max(1);
            if world.clock.div_euclid(mph) != self.last_clock.div_euclid(mph) {
                mask_or(&mut mask, &tables.clock_hour_mask);
            }
            if world.clock.div_euclid(mpd) != self.last_clock.div_euclid(mpd) {
                mask_or(&mut mask, &tables.clock_day_mask);
            }
        } else if saw_clock_event {
            // Clock event appeared with unchanged clock value (e.g., synthetic test or sub-step):
            // conservatively clear all clock masks so stale reads are impossible.
            mask_or(&mut mask, &tables.clock_min_mask);
            mask_or(&mut mask, &tables.clock_hour_mask);
            mask_or(&mut mask, &tables.clock_day_mask);
        }
        if mask_is_nonzero(&mask) {
            self.invalidate_all_active(world.row_limit, world.rank, &mask);
        }
    }

    fn apply_single_event(
        &mut self,
        event: FeedEvent,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        match event.scope_code {
            SCOPE_GLOBAL => {
                if event.slot_id < 0 {
                    self.invalidate_all_active(world.row_limit, world.rank, &tables.global_all_mask);
                } else {
                    let slot = event.slot_id as usize;
                    if let Some(mask) = tables.global_col_mask.get(slot) {
                        self.invalidate_all_active(world.row_limit, world.rank, mask);
                    } else {
                        self.invalidate_all_active(
                            world.row_limit,
                            world.rank,
                            &tables.global_all_mask,
                        );
                    }
                }
            }
            SCOPE_CHARACTER => {
                if event.row_id < 0 {
                    self.invalidate_all();
                    self.rebuild_dynamic_edges(world, tables, char_col_defaults);
                    return;
                }
                let row = event.row_id as usize;
                if row >= self.capacity || row >= world.row_limit {
                    return;
                }
                if event.slot_id < 0 {
                    // Whole-row or struct-table mutation: clear entire row + dependent pair/room rows.
                    self.valid[row] = EMPTY_MASK;
                    self.truthy[row] = EMPTY_MASK;
                    if self.primary_row == Some(row) {
                        let pmask = union_masks(&tables.char_player_mask);
                        self.invalidate_all_active(world.row_limit, world.rank, &pmask);
                    }
                    let mut ref_mask = tables.all_ref_mask;
                    mask_or(&mut ref_mask, &union_masks(&tables.char_ref_mask));
                    self.invalidate_referrers(row, &ref_mask);
                    self.update_target_edge(row, world, tables, char_col_defaults);
                    self.update_room_edge_and_invalidate(row, world, tables, char_col_defaults);
                    return;
                }

                let slot = event.slot_id as usize;
                let out_of_range = slot >= world.char_stride
                    && slot >= tables.char_self_mask.len()
                    && slot >= tables.char_player_mask.len()
                    && slot >= tables.char_ref_mask.len();
                if out_of_range {
                    // Character cold-slot (family/bag) write beyond per-column mask tables:
                    // conservatively invalidate all character-dependent masks for `row`.
                    self.valid[row] = EMPTY_MASK;
                    self.truthy[row] = EMPTY_MASK;
                    if self.primary_row == Some(row) {
                        let pmask = union_masks(&tables.char_player_mask);
                        self.invalidate_all_active(world.row_limit, world.rank, &pmask);
                    }
                    let mut ref_mask = tables.all_ref_mask;
                    mask_or(&mut ref_mask, &union_masks(&tables.char_ref_mask));
                    self.invalidate_referrers(row, &ref_mask);
                    self.invalidate_room_of_row(row, &tables.room_dep_mask);
                    return;
                }

                // 1. SELF invalidation (O(1))
                if let Some(mask) = tables.char_self_mask.get(slot) {
                    self.invalidate_row(row, mask);
                } else if !tables.char_self_mask.is_empty() {
                    let all_self = union_masks(&tables.char_self_mask);
                    self.invalidate_row(row, &all_self);
                }

                // 2. PAIR (pinned primary row) invalidation
                if self.primary_row == Some(row) {
                    if let Some(mask) = tables.char_player_mask.get(slot) {
                        self.invalidate_all_active(world.row_limit, world.rank, mask);
                    } else if !tables.char_player_mask.is_empty() {
                        let all_player = union_masks(&tables.char_player_mask);
                        self.invalidate_all_active(world.row_limit, world.rank, &all_player);
                    }
                }

                // 3. PAIR (referenced target row -> referrers) invalidation
                if let Some(mask) = tables.char_ref_mask.get(slot) {
                    if mask_is_nonzero(mask) {
                        self.invalidate_referrers(row, mask);
                    }
                } else if !tables.char_ref_mask.is_empty() {
                    let mut ref_mask = tables.all_ref_mask;
                    mask_or(&mut ref_mask, &union_masks(&tables.char_ref_mask));
                    self.invalidate_referrers(row, &ref_mask);
                }

                // 4. PAIR (target pointer column changed on `row`)
                if tables.target_col_slot == Some(slot as u32) {
                    self.invalidate_row(row, &tables.all_ref_mask);
                    self.update_target_edge(row, world, tables, char_col_defaults);
                }

                // 5. ROOM (room pointer column changed on `row`)
                if tables.room_col_slot == Some(slot as u32) {
                    self.update_room_edge_and_invalidate(row, world, tables, char_col_defaults);
                } else if tables.room_watched_cols.binary_search(&(slot as u32)).is_ok() {
                    // 6. ROOM (watched column changed on `row` -> invalidate `room_of(row)`)
                    self.invalidate_room_of_row(row, &tables.room_dep_mask);
                }
            }
            SCOPE_ACTION => {
                if event.row_id < 0 {
                    self.invalidate_all_active(world.row_limit, world.rank, &tables.action_mask);
                } else {
                    let row = event.row_id as usize;
                    self.invalidate_row(row, &tables.action_mask);
                }
            }
            _ => {}
        }
    }

    fn invalidate_referrers(&mut self, target_row: usize, mask: &PremiseMask) {
        if target_row >= self.targeted_by.len() || !mask_is_nonzero(mask) {
            return;
        }
        // Index by position so we don't clone the referrer list while mutating `self.valid`.
        let len = self.targeted_by[target_row].len();
        for idx in 0..len {
            let referrer = self.targeted_by[target_row][idx];
            if referrer < self.capacity {
                mask_clear(&mut self.valid[referrer], mask);
                mask_clear(&mut self.truthy[referrer], mask);
            }
        }
    }

    fn invalidate_room_id(&mut self, room_id: i64, mask: &PremiseMask) {
        if !mask_is_nonzero(mask) {
            return;
        }
        if let Some(members) = self.room_members.get(&room_id) {
            for &member in members {
                if member < self.capacity {
                    mask_clear(&mut self.valid[member], mask);
                    mask_clear(&mut self.truthy[member], mask);
                }
            }
        }
    }

    fn invalidate_room_of_row(&mut self, row: usize, mask: &PremiseMask) {
        if !mask_is_nonzero(mask) {
            return;
        }
        self.invalidate_row(row, mask);
        if let Some(room_id) = self.row_room.get(row).copied().flatten() {
            self.invalidate_room_id(room_id, mask);
        }
    }

    fn rebuild_all_indices(
        &mut self,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        self.key_to_row.clear();

        let limit = world.row_limit.min(world.capacity);
        for row in 0..limit {
            if world.rank[row] < 0 {
                continue;
            }
            let key = world.row_int_keys[row];
            if key == I64_MISSING_KEY {
                continue;
            }
            self.key_to_row.insert(key, row as u32);
        }
        self.primary_row = tables
            .primary_int_key
            .and_then(|k| self.row_of_int_key(k));

        self.rebuild_dynamic_edges(world, tables, char_col_defaults);
    }

    /// Rebuild `row_target`/`targeted_by` and `row_room`/`room_members` graphs from `world`.
    pub fn rebuild_dynamic_edges(
        &mut self,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        self.ensure_capacity(world.capacity);
        for slot in &mut self.row_target {
            *slot = None;
        }
        for refs in &mut self.targeted_by {
            refs.clear();
        }
        for room in &mut self.row_room {
            *room = None;
        }
        self.room_members.clear();

        let limit = world.row_limit.min(world.capacity);
        for row in 0..limit {
            if world.rank[row] < 0 {
                continue;
            }
            if let Some(target_row) = self.read_target_row(row, world, tables, char_col_defaults) {
                self.row_target[row] = Some(target_row);
                if target_row < self.targeted_by.len() {
                    self.targeted_by[target_row].push(row);
                }
            }
            if let Some(room_id) = self.read_room_id(row, world, tables, char_col_defaults) {
                self.row_room[row] = Some(room_id);
                self.room_members.entry(room_id).or_default().push(row);
            }
        }
    }

    fn read_target_row(
        &self,
        row: usize,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) -> Option<usize> {
        let slot = tables.target_col_slot? as usize;
        if slot >= world.char_stride || !world.is_row_active(row) {
            return None;
        }
        let flat = row * world.char_stride + slot;
        let raw = match world.char_col_present.get(flat).copied()? {
            COL_INLINE => world.char_cells[flat],
            COL_ABSENT => *char_col_defaults.get(slot)?,
            _ => return None,
        };
        if tables.target_col_is_row_index {
            if raw >= 0 && world.is_row_active(raw as usize) {
                Some(raw as usize)
            } else {
                None
            }
        } else {
            self.row_of_int_key(raw)
        }
    }

    fn read_room_id(
        &self,
        row: usize,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) -> Option<i64> {
        let slot = tables.room_col_slot? as usize;
        if slot >= world.char_stride || !world.is_row_active(row) {
            return None;
        }
        let flat = row * world.char_stride + slot;
        match world.char_col_present.get(flat).copied()? {
            COL_INLINE => Some(world.char_cells[flat]),
            COL_ABSENT => char_col_defaults.get(slot).copied(),
            _ => None,
        }
    }

    fn update_target_edge(
        &mut self,
        row: usize,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        if row >= self.capacity {
            return;
        }
        let old_target = self.row_target[row];
        let new_target = self.read_target_row(row, world, tables, char_col_defaults);
        if old_target == new_target {
            return;
        }
        if let Some(old_t) = old_target {
            if let Some(refs) = self.targeted_by.get_mut(old_t) {
                if let Some(pos) = refs.iter().position(|&r| r == row) {
                    refs.swap_remove(pos);
                }
            }
        }
        self.row_target[row] = new_target;
        if let Some(new_t) = new_target {
            if let Some(refs) = self.targeted_by.get_mut(new_t) {
                if !refs.contains(&row) {
                    refs.push(row);
                }
            }
        }
    }

    fn update_room_edge_and_invalidate(
        &mut self,
        row: usize,
        world: &WorldView<'_>,
        tables: &MemoInvalidationTables,
        char_col_defaults: &[i64],
    ) {
        if row >= self.capacity {
            return;
        }
        let old_room = self.row_room[row];
        let new_room = self.read_room_id(row, world, tables, char_col_defaults);

        if let Some(old_r) = old_room {
            self.invalidate_room_id(old_r, &tables.room_dep_mask);
            if old_room != new_room {
                let mut remove_key = false;
                if let Some(members) = self.room_members.get_mut(&old_r) {
                    if let Some(pos) = members.iter().position(|&r| r == row) {
                        members.swap_remove(pos);
                    }
                    remove_key = members.is_empty();
                }
                if remove_key {
                    self.room_members.remove(&old_r);
                }
            }
        }

        self.row_room[row] = new_room;
        if let Some(new_r) = new_room {
            if old_room != new_room {
                let members = self.room_members.entry(new_r).or_default();
                if !members.contains(&row) {
                    members.push(row);
                }
            }
            self.invalidate_room_id(new_r, &tables.room_dep_mask);
        }
        self.invalidate_row(row, &tables.room_dep_mask);
    }
}
