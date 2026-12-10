"""Fixed-point transitive ReadSet analysis, 4-class classification, and cost."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from plugins.rulec.ir import (
    DepClass,
    FuncIR,
    Instr,
    Opcode,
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


def build_req_mask(premise_ids: Sequence[int]) -> tuple[int, int, int, int]:
    """Pack premise indices (0..255) into a 4x64-bit known_false mask."""
    words = [0, 0, 0, 0]
    for pid in premise_ids:
        if not (0 <= pid < 256):
            raise ValueError(f"premise_id out of 0..255 range: {pid}")
        words[pid >> 6] |= 1 << (pid & 63)
    return (words[0], words[1], words[2], words[3])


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
