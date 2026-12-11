use erark_vm::abi::{
    WorldView, ABI_VERSION, COL_INLINE, I64_MISSING_KEY, NUM_SCALE, SCOPE_CHARACTER, SCOPE_CLOCK,
    SCOPE_GLOBAL, SCOPE_ROSTER,
};
use erark_vm::memo::{
    mask_set, MemoInvalidationTables, PremiseMemo, EMPTY_MASK, MAX_MEMO_PREMISES,
};

struct TestWorld {
    capacity: usize,
    row_limit: usize,
    char_stride: usize,
    global_stride: usize,
    clock: i64,
    roster_epoch: u64,
    feed_generation: u64,
    char_cells: Vec<i64>,
    char_col_present: Vec<u8>,
    char_struct_present: Vec<u8>,
    global_cells: Vec<i64>,
    global_col_present: Vec<u8>,
    global_struct_present: Vec<u8>,
    rank: Vec<i64>,
    row_int_keys: Vec<i64>,
    journal_feed: Vec<i64>,
}

impl TestWorld {
    fn new(capacity: usize, char_stride: usize, global_stride: usize) -> Self {
        let mut rank = vec![-1; capacity];
        let mut row_int_keys = vec![I64_MISSING_KEY; capacity];
        for r in 0..capacity {
            rank[r] = r as i64;
            row_int_keys[r] = r as i64;
        }
        Self {
            capacity,
            row_limit: capacity,
            char_stride,
            global_stride,
            clock: 0,
            roster_epoch: 1,
            feed_generation: 1,
            char_cells: vec![0; capacity * char_stride],
            char_col_present: vec![0; capacity * char_stride],
            char_struct_present: Vec::new(),
            global_cells: vec![0; global_stride],
            global_col_present: vec![0; global_stride],
            global_struct_present: Vec::new(),
            rank,
            row_int_keys,
            journal_feed: Vec::new(),
        }
    }

    fn set_char(&mut self, row: usize, slot: usize, val: i64) {
        let flat = row * self.char_stride + slot;
        self.char_cells[flat] = val;
        self.char_col_present[flat] = COL_INLINE;
        self.journal_feed
            .extend_from_slice(&[SCOPE_CHARACTER, row as i64, slot as i64]);
    }

    fn set_global(&mut self, slot: usize, val: i64) {
        self.global_cells[slot] = val;
        self.global_col_present[slot] = COL_INLINE;
        self.journal_feed
            .extend_from_slice(&[SCOPE_GLOBAL, 0, slot as i64]);
    }

    fn set_clock(&mut self, clock: i64) {
        self.clock = clock;
        self.journal_feed.extend_from_slice(&[SCOPE_CLOCK, -1, -1]);
    }

    fn view(&self) -> WorldView<'_> {
        WorldView {
            abi_version: ABI_VERSION,
            layout_hash: 0,
            num_scale: NUM_SCALE,
            char_stride: self.char_stride,
            char_struct_count: 0,
            global_stride: self.global_stride,
            global_struct_count: 0,
            row_count: self.row_limit,
            row_limit: self.row_limit,
            capacity: self.capacity,
            clock: self.clock,
            sub: 0,
            epoch: 0,
            roster_epoch: self.roster_epoch,
            feed_generation: self.feed_generation,
            read_only: false,
            char_cells: &self.char_cells,
            char_col_present: &self.char_col_present,
            char_struct_present: &self.char_struct_present,
            char_col_to_struct: &[],
            global_cells: &self.global_cells,
            global_col_present: &self.global_col_present,
            global_struct_present: &self.global_struct_present,
            global_col_to_struct: &[],
            rank: &self.rank,
            row_int_keys: &self.row_int_keys,
            journal_feed: &self.journal_feed,
        }
    }
}

#[test]
fn four_class_memo_invalidation_and_known_false_masks() {
    // Columns: 0=self_col, 1=target_col, 2=room_col, 3=room_watched_col, 4=primary_col
    // Premise IDs spanning all 4 u64 words:
    //   0: SELF (col 0)
    //  64: GLOBAL (global col 0)
    //  65: CLOCK min
    //  66: CLOCK hour
    //  67: CLOCK day
    // 128: PAIR (primary row col 4)
    // 129: PAIR (target ref col 0)
    // 192: ROOM (room col 2 + watched col 3)
    // 255: top bit of 4th word (SELF col 0)
    let mut tables = MemoInvalidationTables {
        premise_count: MAX_MEMO_PREMISES,
        char_self_mask: vec![EMPTY_MASK; 5],
        char_player_mask: vec![EMPTY_MASK; 5],
        char_ref_mask: vec![EMPTY_MASK; 5],
        global_col_mask: vec![EMPTY_MASK; 2],
        room_watched_cols: vec![3],
        target_col_slot: Some(1),
        target_col_is_row_index: false,
        room_col_slot: Some(2),
        primary_int_key: Some(0),
        mins_per_hour: 60,
        mins_per_day: 1440,
        ..MemoInvalidationTables::default()
    };
    mask_set(&mut tables.char_self_mask[0], 0);
    mask_set(&mut tables.char_self_mask[0], 255);
    mask_set(&mut tables.global_col_mask[0], 64);
    mask_set(&mut tables.global_all_mask, 64);
    mask_set(&mut tables.clock_min_mask, 65);
    mask_set(&mut tables.clock_hour_mask, 66);
    mask_set(&mut tables.clock_day_mask, 67);
    mask_set(&mut tables.char_player_mask[4], 128);
    mask_set(&mut tables.char_ref_mask[0], 129);
    mask_set(&mut tables.all_ref_mask, 129);
    mask_set(&mut tables.room_dep_mask, 192);

    // 5 rows: keys 0, 1, 2, 3, 5000 (including non-contiguous key)
    let mut w = TestWorld::new(5, 5, 2);
    w.row_int_keys[4] = 5000;
    // Initial graph: rows 1 & 2 target row 3 (key 3); rooms: {0,1}->10, {2}->20, {3,4}->30
    w.set_char(1, 1, 3);
    w.set_char(2, 1, 3);
    w.set_char(0, 2, 10);
    w.set_char(1, 2, 10);
    w.set_char(2, 2, 20);
    w.set_char(3, 2, 30);
    w.set_char(4, 2, 30);
    w.journal_feed.clear();

    let mut memo = PremiseMemo::new(MAX_MEMO_PREMISES);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.row_of_int_key(0), Some(0));
    assert_eq!(memo.row_of_int_key(5000), Some(4));
    assert_eq!(memo.primary_row(), Some(0));

    let populate_all = |m: &mut PremiseMemo| {
        for r in 0..5 {
            for &p in &[0usize, 64, 65, 66, 67, 128, 129, 192, 255] {
                m.store(r, p, 1.5, true);
            }
        }
    };

    // 1. SELF invalidation: only row 1 cleared on col 0 (and not row 0/2)
    populate_all(&mut memo);
    w.set_char(1, 0, 99);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(1, 0), None);
    assert_eq!(memo.probe(1, 255), None);
    assert_eq!(memo.probe(0, 0), Some(1.5));
    assert_eq!(memo.probe(2, 0), Some(1.5));
    assert_eq!(memo.probe(1, 64), Some(1.5));

    // 2. GLOBAL invalidation: clears prem 64 across all active rows
    populate_all(&mut memo);
    w.set_global(0, 1);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    for r in 0..5 {
        assert_eq!(memo.probe(r, 64), None);
        assert_eq!(memo.probe(r, 0), Some(1.5));
    }

    // 3. CLOCK invalidation granularity: +1 min -> only min; +60 min -> min+hour; +1440 -> all 3
    populate_all(&mut memo);
    w.set_clock(1);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 65), None);
    assert_eq!(memo.probe(0, 66), Some(1.5));
    assert_eq!(memo.probe(0, 67), Some(1.5));

    populate_all(&mut memo);
    w.set_clock(60);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 65), None);
    assert_eq!(memo.probe(0, 66), None);
    assert_eq!(memo.probe(0, 67), Some(1.5));

    populate_all(&mut memo);
    w.set_clock(1440);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 65), None);
    assert_eq!(memo.probe(0, 66), None);
    assert_eq!(memo.probe(0, 67), None);

    // 4. PAIR (primary row col 4): non-primary write does NOT clear 128; primary write clears all
    populate_all(&mut memo);
    w.set_char(1, 4, 7);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(2, 128), Some(1.5));
    w.set_char(0, 4, 8);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    for r in 0..5 {
        assert_eq!(memo.probe(r, 128), None);
    }

    // 5. PAIR (target ref): write to row 3 col 0 clears prem 129 on referrers (rows 1 & 2) only
    populate_all(&mut memo);
    w.set_char(3, 0, 55);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(1, 129), None);
    assert_eq!(memo.probe(2, 129), None);
    assert_eq!(memo.probe(0, 129), Some(1.5));
    assert_eq!(memo.probe(4, 129), Some(1.5));

    // Retarget row 1 from key 3 to key 5000 (row 4) -> clears row 1 prem 129 and moves edge
    populate_all(&mut memo);
    w.set_char(1, 1, 5000);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(1, 129), None);
    assert_eq!(memo.probe(2, 129), Some(1.5));

    populate_all(&mut memo);
    w.set_char(3, 0, 56);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(1, 129), Some(1.5)); // no longer targeting row 3
    assert_eq!(memo.probe(2, 129), None);

    populate_all(&mut memo);
    w.set_char(4, 0, 57);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(1, 129), None); // now targeting row 4
    assert_eq!(memo.probe(2, 129), Some(1.5));

    // 6. ROOM: move row 1 from room 10 -> room 20 clears {0, 1, 2} only, not {3, 4}
    populate_all(&mut memo);
    w.set_char(1, 2, 20);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 192), None);
    assert_eq!(memo.probe(1, 192), None);
    assert_eq!(memo.probe(2, 192), None);
    assert_eq!(memo.probe(3, 192), Some(1.5));
    assert_eq!(memo.probe(4, 192), Some(1.5));

    // ROOM watched col 3 on row 1 (now in room 20) clears {1, 2}, leaves {0, 3, 4}
    populate_all(&mut memo);
    w.set_char(1, 3, 1);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 192), Some(1.5));
    assert_eq!(memo.probe(1, 192), None);
    assert_eq!(memo.probe(2, 192), None);
    assert_eq!(memo.probe(3, 192), Some(1.5));

    // 7. UNCACHEABLE store is ignored
    memo.store(0, 10, 5.0, false);
    assert_eq!(memo.probe(0, 10), None);

    // 8. known_false across all 4 words
    let mut req = EMPTY_MASK;
    mask_set(&mut req, 0);
    mask_set(&mut req, 64);
    mask_set(&mut req, 128);
    mask_set(&mut req, 255);
    memo.invalidate_all();
    assert!(!memo.is_target_known_false(0, &req));
    memo.store(0, 0, 1.0, true);
    memo.store(0, 64, 2.0, true);
    assert!(!memo.is_target_known_false(0, &req));
    memo.store(0, 255, 0.0, true); // falsy in 4th word!
    assert!(memo.is_target_known_false(0, &req));

    // 9. feed_generation bump or SCOPE_ROSTER triggers full invalidation
    populate_all(&mut memo);
    w.feed_generation += 1;
    w.journal_feed.clear();
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 0), None);

    populate_all(&mut memo);
    w.journal_feed.extend_from_slice(&[SCOPE_ROSTER, -1, -1]);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &[]);
    }
    assert_eq!(memo.probe(0, 0), None);
}

#[test]
fn pair_and_room_invalidation_uses_char_col_defaults_when_col_absent() {
    // Columns: 0=ref_col, 1=target_col (default -> key 2), 2=room_col (default -> room 42), 3=room_watched
    let mut tables = MemoInvalidationTables {
        premise_count: 8,
        char_ref_mask: vec![EMPTY_MASK; 4],
        room_watched_cols: vec![3],
        target_col_slot: Some(1),
        target_col_is_row_index: false,
        room_col_slot: Some(2),
        mins_per_hour: 60,
        mins_per_day: 1440,
        ..MemoInvalidationTables::default()
    };
    mask_set(&mut tables.char_ref_mask[0], 1);
    mask_set(&mut tables.all_ref_mask, 1);
    mask_set(&mut tables.room_dep_mask, 2);

    // Default target key = 2 (row 2), default room = 42.
    let defaults = [0i64, 2, 42, 0];

    // All cells start COL_ABSENT, so row 0 and row 1 inherit default target=row 2 and room=42.
    // Override row 3 to a different room (99) and different target (key 0) so we can verify
    // selective invalidation.
    let mut w = TestWorld::new(4, 4, 0);
    w.set_char(3, 1, 0);
    w.set_char(3, 2, 99);
    w.journal_feed.clear();

    let mut memo = PremiseMemo::new(8);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &defaults);
    }

    for r in 0..4 {
        memo.store(r, 1, 2.0, true);
        memo.store(r, 2, 3.0, true);
    }

    // Mutate row 2's ref_col (slot 0): rows 0, 1, 2 (whose COL_ABSENT target defaults to key 2)
    // must have PAIR premise 1 invalidated, while row 3 (targeting key 0) stays cached.
    w.set_char(2, 0, 77);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &defaults);
    }
    assert_eq!(memo.probe(0, 1), None);
    assert_eq!(memo.probe(1, 1), None);
    assert_eq!(memo.probe(2, 1), None);
    assert_eq!(memo.probe(3, 1), Some(2.0));

    // Re-populate and mutate room_watched col (slot 3) on row 1 (COL_ABSENT room defaults to 42):
    // rows 0, 1, 2 (all in default room 42) must have ROOM premise 2 invalidated; row 3 (room 99) stays cached.
    for r in 0..4 {
        memo.store(r, 2, 3.0, true);
    }
    w.set_char(1, 3, 5);
    {
        let s = w.view();
        memo.sync_with_world(&s, &tables, &defaults);
    }
    assert_eq!(memo.probe(0, 2), None);
    assert_eq!(memo.probe(1, 2), None);
    assert_eq!(memo.probe(2, 2), None);
    assert_eq!(memo.probe(3, 2), Some(3.0));
}

#[test]
fn scope_character_out_of_range_slot_invalidates_self_pair_and_room_premises() {
    // 4 scalar columns: 0=self_col, 1=target_col, 2=room_col, 3=player_col
    // Mask tables are sized to char_stride (4). Family/bag writes emit slot_id >= char_stride (4+).
    let mut tables = MemoInvalidationTables {
        premise_count: 16,
        char_self_mask: vec![EMPTY_MASK; 4],
        char_player_mask: vec![EMPTY_MASK; 4],
        char_ref_mask: vec![EMPTY_MASK; 4],
        target_col_slot: Some(1),
        target_col_is_row_index: false,
        room_col_slot: Some(2),
        primary_int_key: Some(0),
        mins_per_hour: 60,
        mins_per_day: 1440,
        ..MemoInvalidationTables::default()
    };
    // prem 0: SELF (col 0)
    // prem 1: SELF host bag premise (not listed in any scalar column mask)
    // prem 2: PAIR (primary row col 3)
    // prem 3: PAIR (target ref col 0)
    // prem 4: ROOM
    mask_set(&mut tables.char_self_mask[0], 0);
    mask_set(&mut tables.char_player_mask[3], 2);
    mask_set(&mut tables.char_ref_mask[0], 3);
    mask_set(&mut tables.all_ref_mask, 3);
    mask_set(&mut tables.room_dep_mask, 4);

    // 4 rows:
    // - row 0 (primary) in room 10
    // - row 1 in room 20, targets row 2
    // - row 2 in room 20
    // - row 3 in room 30 (isolated from row 2)
    let mut w = TestWorld::new(4, 4, 0);
    w.set_char(1, 1, 2); // row 1 targets row 2
    w.set_char(0, 2, 10);
    w.set_char(1, 2, 20);
    w.set_char(2, 2, 20);
    w.set_char(3, 2, 30);
    w.journal_feed.clear();

    let mut memo = PremiseMemo::new(16);
    memo.sync_with_world(&w.view(), &tables, &[]);

    let populate = |m: &mut PremiseMemo| {
        for r in 0..4 {
            for p in 0..5 {
                m.store(r, p, 2.5, true);
            }
        }
    };

    // 1. Emit SCOPE_CHARACTER with slot_id == char_stride (4, family/bag write) on row 2.
    populate(&mut memo);
    w.journal_feed
        .extend_from_slice(&[SCOPE_CHARACTER, 2, w.char_stride as i64]);
    memo.sync_with_world(&w.view(), &tables, &[]);

    // Row 2's own SELF (0), host-bag SELF (1), and ROOM (4) must be invalidated.
    assert_eq!(memo.probe(2, 0), None);
    assert_eq!(memo.probe(2, 1), None);
    assert_eq!(memo.probe(2, 4), None);
    // Row 1 targets row 2 -> PAIR-ref prem 3 on row 1 invalidated.
    assert_eq!(memo.probe(1, 3), None);
    // Row 1 shares room 20 with row 2 -> ROOM prem 4 on row 1 invalidated.
    assert_eq!(memo.probe(1, 4), None);
    // Unrelated rows keep their unaffected entries.
    assert_eq!(memo.probe(1, 0), Some(2.5));
    assert_eq!(memo.probe(3, 0), Some(2.5));
    assert_eq!(memo.probe(3, 3), Some(2.5));
    assert_eq!(memo.probe(3, 4), Some(2.5));
    // Row 2 is not primary -> PAIR-player prem 2 on other rows stays cached.
    assert_eq!(memo.probe(3, 2), Some(2.5));

    // 2. Emit SCOPE_CHARACTER with slot_id == char_stride + 3 (bag write) on primary row 0.
    populate(&mut memo);
    w.journal_feed
        .extend_from_slice(&[SCOPE_CHARACTER, 0, (w.char_stride + 3) as i64]);
    memo.sync_with_world(&w.view(), &tables, &[]);

    // Primary row write must invalidate PAIR-player prem 2 on ALL active rows.
    for r in 0..4 {
        assert_eq!(memo.probe(r, 2), None);
    }
    assert_eq!(memo.probe(0, 0), None);
    assert_eq!(memo.probe(0, 1), None);
    assert_eq!(memo.probe(0, 4), None);
    assert_eq!(memo.probe(3, 0), Some(2.5));
    assert_eq!(memo.probe(3, 4), Some(2.5));
}
