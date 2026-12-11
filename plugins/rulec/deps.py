"""Fixed-point transitive ReadSet analysis, 4-class classification, and cost."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from plugins.rulec.ir import (
    CalendarConfig,
    DepClass,
    EMPTY_MASK,
    FuncIR,
    Instr,
    MemoInvalidationTables,
    NO_COMPILED_FN,
    Opcode,
    PremiseDesc,
    PremiseMask,
    PyEscapeSpec,
    ReadSet,
)

_OP_COSTS: dict[Opcode, int] = {
    Opcode.NOP: 0,
    Opcode.FX_MUL: 2,
    Opcode.FX_DIV: 2,
    Opcode.FX_TO_F64: 2,
    Opcode.RNG_RANDOM: 2,
    Opcode.RNG_RANDBELOW: 2,
    Opcode.RNG_RANDINT: 2,
    Opcode.RNG_CHOICES_IDX: 2,
    Opcode.MEMO_PROBE: 2,
    Opcode.SCAN_TIER: 4,
    Opcode.CALLPY: 10,
}


def classify_read_set(read_set: ReadSet) -> DepClass:
    """Classify a transitive ReadSet into GLOBAL, SELF, PAIR, ROOM, or UNCACHEABLE."""
    if (
        read_set.uses_rng
        or read_set.has_untracked_escape
        or read_set.scans_roster
    ):
        return DepClass.UNCACHEABLE
    if read_set.reads_room or read_set.room_cols:
        return DepClass.ROOM
    if read_set.player_cols or read_set.ref_cols:
        return DepClass.PAIR
    if (
        read_set.global_cols
        or read_set.clock_min
        or read_set.clock_hour
        or read_set.clock_day
    ):
        return DepClass.GLOBAL
    return DepClass.SELF


def estimate_op_cost(instructions: Sequence[Instr]) -> int:
    """Estimate deterministic static VM op cost for an instruction stream."""
    return sum(_OP_COSTS.get(ins.op, 1) for ins in instructions)


def build_req_mask(premise_ids: Sequence[int]) -> PremiseMask:
    """Pack premise indices (0..255) into a 4x64-bit known_false mask."""
    words = [0, 0, 0, 0]
    for pid in premise_ids:
        if not (0 <= pid < 256):
            raise ValueError(f"premise_id out of 0..255 range: {pid}")
        words[pid >> 6] |= 1 << (pid & 63)
    return (words[0], words[1], words[2], words[3])


def _set_mask_bit(words: list[int], bit: int) -> None:
    if 0 <= bit < 256:
        words[bit >> 6] |= 1 << (bit & 63)


def _freeze_mask(words: list[int]) -> PremiseMask:
    return (words[0], words[1], words[2], words[3])


def _ensure_slot_masks(masks: list[list[int]], slot: int) -> list[int]:
    while len(masks) <= slot:
        masks.append([0, 0, 0, 0])
    return masks[slot]


_DEFAULT_CALENDAR = CalendarConfig()


def build_memo_tables(
    premises: Sequence[PremiseDesc],
    functions: Sequence[FuncIR],
    *,
    char_col_count: int = 0,
    global_col_count: int = 0,
    calendar: CalendarConfig = _DEFAULT_CALENDAR,
    target_col_slot: int | None = None,
    target_col_is_row_index: bool = False,
    room_col_slot: int | None = None,
    primary_int_key: int | None = None,
    action_mask: PremiseMask = EMPTY_MASK,
) -> MemoInvalidationTables:
    """Build 4-class PremiseMemo invalidation tables from analyzed premises."""
    premise_count = min(len(premises), 256)
    char_self = [[0, 0, 0, 0] for _ in range(char_col_count)]
    char_player = [[0, 0, 0, 0] for _ in range(char_col_count)]
    char_ref = [[0, 0, 0, 0] for _ in range(char_col_count)]
    global_col = [[0, 0, 0, 0] for _ in range(global_col_count)]
    all_ref = [0, 0, 0, 0]
    global_all = [0, 0, 0, 0]
    clock_min = [0, 0, 0, 0]
    clock_hour = [0, 0, 0, 0]
    clock_day = [0, 0, 0, 0]
    room_dep = [0, 0, 0, 0]
    room_watched: set[int] = set()
    for prem in premises:
        if prem.dep_class is DepClass.UNCACHEABLE or prem.prem_id >= 256:
            continue
        if prem.fn_id == NO_COMPILED_FN or prem.fn_id >= len(functions):
            continue
        rs = functions[prem.fn_id].read_set
        pid = prem.prem_id
        for col in rs.self_cols:
            _set_mask_bit(_ensure_slot_masks(char_self, col), pid)
        for col in rs.player_cols:
            _set_mask_bit(_ensure_slot_masks(char_player, col), pid)
        for col in rs.ref_cols:
            _set_mask_bit(_ensure_slot_masks(char_ref, col), pid)
            _set_mask_bit(all_ref, pid)
        for col in rs.global_cols:
            _set_mask_bit(_ensure_slot_masks(global_col, col), pid)
            _set_mask_bit(global_all, pid)
        if rs.clock_min:
            _set_mask_bit(clock_min, pid)
        if rs.clock_hour:
            _set_mask_bit(clock_hour, pid)
        if rs.clock_day:
            _set_mask_bit(clock_day, pid)
        if rs.reads_room or rs.room_cols:
            _set_mask_bit(room_dep, pid)
            room_watched.update(rs.room_cols)
    return MemoInvalidationTables(
        premise_count=premise_count,
        char_self_mask=tuple(_freeze_mask(m) for m in char_self),
        char_player_mask=tuple(_freeze_mask(m) for m in char_player),
        char_ref_mask=tuple(_freeze_mask(m) for m in char_ref),
        all_ref_mask=_freeze_mask(all_ref),
        global_col_mask=tuple(_freeze_mask(m) for m in global_col),
        global_all_mask=_freeze_mask(global_all),
        clock_min_mask=_freeze_mask(clock_min),
        clock_hour_mask=_freeze_mask(clock_hour),
        clock_day_mask=_freeze_mask(clock_day),
        room_dep_mask=_freeze_mask(room_dep),
        room_watched_cols=tuple(sorted(room_watched)),
        action_mask=action_mask,
        target_col_slot=target_col_slot,
        target_col_is_row_index=target_col_is_row_index,
        room_col_slot=room_col_slot,
        primary_int_key=primary_int_key,
        mins_per_hour=calendar.mins_per_hour,
        mins_per_day=calendar.mins_per_hour * calendar.hours_per_day,
    )


def _seed_read_set(
    func: FuncIR,
    py_escapes: Mapping[int, PyEscapeSpec],
) -> ReadSet:
    rs = func.read_set
    if func.is_cold:
        return replace(rs, has_untracked_escape=True)
    for py_id in func.py_escapes:
        spec = py_escapes.get(py_id)
        if spec is None or not spec.read_only or spec.read_set is None:
            rs = replace(rs, has_untracked_escape=True)
        else:
            rs = rs.union(spec.read_set)
    return rs


def propagate_read_sets(
    functions: Sequence[FuncIR],
    py_escapes: Mapping[int, PyEscapeSpec] | None = None,
) -> dict[int, ReadSet]:
    """Run fixed-point transitive ReadSet propagation across the call graph."""
    esc = py_escapes or {}
    by_id = {fn.fn_id: fn for fn in functions}
    sets: dict[int, ReadSet] = {
        fn.fn_id: _seed_read_set(fn, esc) for fn in functions
    }
    changed = True
    while changed:
        changed = False
        for fn in functions:
            merged = sets[fn.fn_id]
            for callee_id in fn.callees:
                callee_rs = sets.get(callee_id)
                if callee_rs is None:
                    merged = replace(merged, has_untracked_escape=True)
                else:
                    merged = merged.union(callee_rs)
                callee_fn = by_id.get(callee_id)
                if callee_fn is None or callee_fn.is_cold:
                    merged = replace(merged, has_untracked_escape=True)
            if merged != sets[fn.fn_id]:
                sets[fn.fn_id] = merged
                changed = True
    return sets


def analyze_dependencies(
    functions: Sequence[FuncIR],
    py_escapes: Mapping[int, PyEscapeSpec] | None = None,
) -> tuple[FuncIR, ...]:
    """Attach transitive ReadSet, DepClass, and static_op_cost to each FuncIR."""
    sets = propagate_read_sets(functions, py_escapes)
    out: list[FuncIR] = []
    for fn in functions:
        rs = sets[fn.fn_id]
        dep = classify_read_set(rs)
        cost = 0 if fn.is_cold else estimate_op_cost(fn.instructions)
        out.append(
            replace(
                fn,
                read_set=rs,
                dep_class=dep,
                static_op_cost=cost,
            )
        )
    return tuple(out)
