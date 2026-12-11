//! Zero-copy buffer ABI constants, world slice views, undo/feed records, and yield reasons.

use std::fmt;

/// Current binary/buffer ABI version shared with the host bridge.
pub const ABI_VERSION: u32 = 1;

/// Fixed-point decimal scale for inline `NUM` cells (4 fractional digits).
pub const NUM_SCALE: i64 = 10_000;

/// Sentinel stored in `row_int_keys` for inactive rows or non-integer row keys.
pub const I64_MISSING_KEY: i64 = i64::MIN;

/// Tri-state column presence tag: cell not explicitly set (read compiled default).
pub const COL_ABSENT: u8 = 0;
/// Tri-state column presence tag: cell stored inline in `cells[flat]`.
pub const COL_INLINE: u8 = 1;
/// Tri-state column presence tag: value spilled to host side table (`DeoptSpill`).
pub const COL_SPILLED: u8 = 2;

/// Binary struct presence tag: struct table absent on this row (matches `_world_store.py`).
pub const STRUCT_ABSENT: u8 = 0;
/// Binary struct presence tag: struct table present on this row (matches `_world_store.py`).
pub const STRUCT_PRESENT: u8 = 1;

/// Return true iff `tag` is a valid binary struct presence byte (`STRUCT_ABSENT` or `STRUCT_PRESENT`).
#[inline]
pub const fn is_valid_struct_present(tag: u8) -> bool {
    tag == STRUCT_ABSENT || tag == STRUCT_PRESENT
}

/// Journal change-feed scope codes matching `Script/Kernel/journal.py`.
pub const SCOPE_GLOBAL: i64 = 0;
pub const SCOPE_CHARACTER: i64 = 1;
pub const SCOPE_ROSTER: i64 = 2;
pub const SCOPE_ACTION: i64 = 3;
pub const SCOPE_CLOCK: i64 = 4;

/// Journal scalar undo lane tags matching `Script/Kernel/journal.py`.
pub const LANE_CHAR_CELL: i64 = 1;
pub const LANE_GLOBAL_CELL: i64 = 2;
pub const LANE_CHAR_STRUCT_PRESENT: i64 = 3;
pub const LANE_GLOBAL_STRUCT_PRESENT: i64 = 4;
pub const LANE_CLOCK: i64 = 5;
pub const LANE_SUB: i64 = 6;

/// Explicit VM exit / yield / deoptimization taxonomy.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum YieldReason {
    Completed = 0,
    PlayerPick = 1,
    OutboxPending = 2,
    ColdPhase = 3,
    ColdCallPy = 4,
    StructuralMutation = 5,
    DeoptOverflow = 6,
    DeoptSpill = 7,
    DeoptTrap = 8,
    ModPatched = 9,
    KeyedRandomActive = 10,
    StepFailed = 11,
}

impl YieldReason {
    /// Total number of `YieldReason` variants.
    pub const COUNT: usize = 12;

    /// Convert a raw discriminant byte into a `YieldReason`.
    pub const fn from_u8(raw: u8) -> Option<Self> {
        match raw {
            0 => Some(Self::Completed),
            1 => Some(Self::PlayerPick),
            2 => Some(Self::OutboxPending),
            3 => Some(Self::ColdPhase),
            4 => Some(Self::ColdCallPy),
            5 => Some(Self::StructuralMutation),
            6 => Some(Self::DeoptOverflow),
            7 => Some(Self::DeoptSpill),
            8 => Some(Self::DeoptTrap),
            9 => Some(Self::ModPatched),
            10 => Some(Self::KeyedRandomActive),
            11 => Some(Self::StepFailed),
            _ => None,
        }
    }

    /// Convert a raw `u32` immediate into a `YieldReason` without truncating upper bits.
    pub const fn from_u32(raw: u32) -> Option<Self> {
        if raw > u8::MAX as u32 {
            None
        } else {
            Self::from_u8(raw as u8)
        }
    }

    /// Raw discriminant byte.
    pub const fn as_u8(self) -> u8 {
        self as u8
    }

    /// Dense array index in `0..Self::COUNT`.
    pub const fn index(self) -> usize {
        self as usize
    }

    /// Whether this reason requires rolling back speculative VM mutations.
    pub const fn requires_rollback(self) -> bool {
        matches!(
            self,
            Self::DeoptOverflow | Self::DeoptSpill | Self::DeoptTrap | Self::StepFailed
        )
    }
}

impl fmt::Display for YieldReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let name = match self {
            Self::Completed => "Completed",
            Self::PlayerPick => "PlayerPick",
            Self::OutboxPending => "OutboxPending",
            Self::ColdPhase => "ColdPhase",
            Self::ColdCallPy => "ColdCallPy",
            Self::StructuralMutation => "StructuralMutation",
            Self::DeoptOverflow => "DeoptOverflow",
            Self::DeoptSpill => "DeoptSpill",
            Self::DeoptTrap => "DeoptTrap",
            Self::ModPatched => "ModPatched",
            Self::KeyedRandomActive => "KeyedRandomActive",
            Self::StepFailed => "StepFailed",
        };
        f.write_str(name)
    }
}

/// Compact 4-word scalar undo record matching the single-lane fixed-point `Journal._scalar`
/// layout: `(lane_tag, flat_index, old_cell, old_present)` for atomic value + tri-state
/// presence restoration.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ScalarUndo {
    pub lane_tag: i64,
    pub flat_index: i64,
    pub old_cell: i64,
    pub old_present: i64,
}

impl ScalarUndo {
    /// Pack into 4 little-endian `i64` words for batch append into host `Journal._scalar`.
    pub const fn to_words(self) -> [i64; 4] {
        [
            self.lane_tag,
            self.flat_index,
            self.old_cell,
            self.old_present,
        ]
    }
}

/// Compact 3-word change-feed event matching `Journal._feed` layout.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeedEvent {
    pub scope_code: i64,
    pub row_id: i64,
    pub slot_id: i64,
}

impl FeedEvent {
    /// Pack into 3 little-endian `i64` words for batch append into host `Journal._feed`.
    pub const fn to_words(self) -> [i64; 3] {
        [self.scope_code, self.row_id, self.slot_id]
    }
}

/// Buffered sink emission produced by `Opcode::Emit`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EmittedEvent {
    pub sink_id: u32,
    pub args: Vec<i64>,
}

/// Return value from a host read-only escape callback (`CALLPY`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum HostCallResult {
    /// Raw 64-bit integer register value.
    Int(i64),
    /// IEEE-754 `f64` value (bit-cast into register or returned directly to `MEMO_PROBE`).
    Float(f64),
    /// Host aborted or requested yield (e.g. exception -> `StepFailed` or `ColdCallPy`).
    Yield(YieldReason),
}

/// Immutable zero-copy view over single-lane fixed-point columnar world buffers for VM reads
/// and memo synchronization.
///
/// Follows the single-lane fixed-point world ABI:
/// - Inline numeric (`NUM`) columns are stored as `i64` fixed-point values scaled by
///   `num_scale == NUM_SCALE` (`10_000`) directly in `char_cells` / `global_cells` (no separate
///   denominator slice).
/// - `char_col_present` / `global_col_present` use tri-state tags (`COL_ABSENT`, `COL_INLINE`,
///   `COL_SPILLED`).
/// - `char_struct_present` / `global_struct_present` use binary tags (`STRUCT_ABSENT = 0`,
///   `STRUCT_PRESENT = 1`) matching `Script/Kernel/_world_store.py`.
/// - `char_col_to_struct` / `global_col_to_struct` map each column slot to `-1` (non-struct)
///   or `0..*_struct_count` (owning struct index), or are empty when `*_struct_count == 0`.
#[derive(Debug, Clone, Copy)]
pub struct WorldView<'a> {
    pub abi_version: u32,
    pub layout_hash: u64,
    pub num_scale: i64,
    pub char_stride: usize,
    pub char_struct_count: usize,
    pub global_stride: usize,
    pub global_struct_count: usize,
    pub row_count: usize,
    pub row_limit: usize,
    pub capacity: usize,
    pub clock: i64,
    pub sub: i64,
    pub epoch: i64,
    pub roster_epoch: u64,
    pub feed_generation: u64,
    pub read_only: bool,
    pub char_cells: &'a [i64],
    pub char_col_present: &'a [u8],
    pub char_struct_present: &'a [u8],
    pub char_col_to_struct: &'a [i32],
    pub global_cells: &'a [i64],
    pub global_col_present: &'a [u8],
    pub global_struct_present: &'a [u8],
    pub global_col_to_struct: &'a [i32],
    pub rank: &'a [i64],
    pub row_int_keys: &'a [i64],
    pub journal_feed: &'a [i64],
}

/// Borrowed mutable view over writable columnar world buffers for VM store opcodes and rollback.
///
/// Returned by [`crate::vm::VmHost::world_slices_mut`] only when the host world is writable;
/// read-only hosts return `None` without ever constructing `&mut` references over read-only memory.
pub struct WorldSlicesMut<'a> {
    pub char_cells: &'a mut [i64],
    pub char_col_present: &'a mut [u8],
    pub char_struct_present: &'a mut [u8],
    pub global_cells: &'a mut [i64],
    pub global_col_present: &'a mut [u8],
    pub global_struct_present: &'a mut [u8],
}

impl<'a> WorldView<'a> {
    /// Verify ABI version, scale, buffer length invariants, and column-to-struct mappings.
    pub fn validate(&self, expected_layout_hash: u64) -> Result<(), YieldReason> {
        if self.abi_version != ABI_VERSION || self.num_scale != NUM_SCALE {
            return Err(YieldReason::DeoptTrap);
        }
        if expected_layout_hash != 0 && self.layout_hash != expected_layout_hash {
            return Err(YieldReason::DeoptTrap);
        }
        if self.row_limit > self.capacity || self.row_count > self.row_limit {
            return Err(YieldReason::DeoptTrap);
        }
        let expected_char_cells = self
            .capacity
            .checked_mul(self.char_stride)
            .ok_or(YieldReason::DeoptTrap)?;
        let expected_char_structs = self
            .capacity
            .checked_mul(self.char_struct_count)
            .ok_or(YieldReason::DeoptTrap)?;
        if self.char_cells.len() != expected_char_cells
            || self.char_col_present.len() != expected_char_cells
            || self.char_struct_present.len() != expected_char_structs
            || self.global_cells.len() != self.global_stride
            || self.global_col_present.len() != self.global_stride
            || self.global_struct_present.len() != self.global_struct_count
            || self.rank.len() != self.capacity
            || self.row_int_keys.len() != self.capacity
            || self.journal_feed.len() % 3 != 0
        {
            return Err(YieldReason::DeoptTrap);
        }
        let char_map_ok = self.char_col_to_struct.len() == self.char_stride
            || (self.char_struct_count == 0 && self.char_col_to_struct.is_empty());
        let global_map_ok = self.global_col_to_struct.len() == self.global_stride
            || (self.global_struct_count == 0 && self.global_col_to_struct.is_empty());
        if !char_map_ok || !global_map_ok {
            return Err(YieldReason::DeoptTrap);
        }
        for &sid in self.char_col_to_struct {
            if sid != -1 && (sid < 0 || (sid as usize) >= self.char_struct_count) {
                return Err(YieldReason::DeoptTrap);
            }
        }
        for &sid in self.global_col_to_struct {
            if sid != -1 && (sid < 0 || (sid as usize) >= self.global_struct_count) {
                return Err(YieldReason::DeoptTrap);
            }
        }
        Ok(())
    }

    /// Return true iff `row` is within `row_limit` and currently active (`rank >= 0`).
    #[inline]
    pub fn is_row_active(&self, row: usize) -> bool {
        row < self.row_limit && self.rank.get(row).copied().unwrap_or(-1) >= 0
    }

    /// Compute bounds-checked flat index `row * char_stride + slot` for an active row.
    #[inline]
    pub fn char_flat(&self, row: usize, slot: usize) -> Result<usize, YieldReason> {
        if !self.is_row_active(row) || slot >= self.char_stride {
            return Err(YieldReason::DeoptTrap);
        }
        row.checked_mul(self.char_stride)
            .and_then(|base| base.checked_add(slot))
            .filter(|&flat| flat < self.char_cells.len())
            .ok_or(YieldReason::DeoptTrap)
    }

    /// Compute bounds-checked flat struct presence index `row * char_struct_count + sid` when
    /// character column `slot` belongs to a struct table, or `Ok(None)` for non-struct columns.
    #[inline]
    pub fn char_struct_flat(&self, row: usize, slot: usize) -> Result<Option<usize>, YieldReason> {
        if self.char_struct_count == 0 {
            return Ok(None);
        }
        let sid = *self
            .char_col_to_struct
            .get(slot)
            .ok_or(YieldReason::DeoptTrap)?;
        if sid == -1 {
            return Ok(None);
        }
        if sid < 0 || (sid as usize) >= self.char_struct_count {
            return Err(YieldReason::DeoptTrap);
        }
        row.checked_mul(self.char_struct_count)
            .and_then(|base| base.checked_add(sid as usize))
            .filter(|&flat| flat < self.char_struct_present.len())
            .map(Some)
            .ok_or(YieldReason::DeoptTrap)
    }

    /// Validate a global column slot index.
    #[inline]
    pub fn global_flat(&self, slot: usize) -> Result<usize, YieldReason> {
        if slot >= self.global_stride {
            return Err(YieldReason::DeoptTrap);
        }
        Ok(slot)
    }

    /// Return the owning global struct presence index when global column `slot` belongs to a
    /// struct table, or `Ok(None)` for non-struct columns.
    #[inline]
    pub fn global_struct_slot(&self, slot: usize) -> Result<Option<usize>, YieldReason> {
        if self.global_struct_count == 0 {
            return Ok(None);
        }
        let sid = *self
            .global_col_to_struct
            .get(slot)
            .ok_or(YieldReason::DeoptTrap)?;
        if sid == -1 {
            return Ok(None);
        }
        if sid < 0 || (sid as usize) >= self.global_struct_count {
            return Err(YieldReason::DeoptTrap);
        }
        let sid = sid as usize;
        if sid >= self.global_struct_present.len() {
            return Err(YieldReason::DeoptTrap);
        }
        Ok(Some(sid))
    }
}
