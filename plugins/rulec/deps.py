"""不动点传递读取集合分析、四类依赖分级、失效掩码表与静态代价估算。"""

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
    RowOrigin,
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
    """将传递读取集合归类为全局、自身、双人、同房或不可缓存五档之一。"""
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
    if read_set.self_cols:
        return DepClass.SELF
    return DepClass.GLOBAL


def estimate_op_cost(instructions: Sequence[Instr]) -> int:
    """计算指令流的确定性静态操作代价。"""
    return sum(_OP_COSTS.get(ins.op, 1) for ins in instructions)


def build_req_mask(premise_ids: Sequence[int]) -> PremiseMask:
    """将 0..255 范围内的前提编号打包为 4x64 位位掩码。"""
    words = [0, 0, 0, 0]
    for pid in premise_ids:
        if not (0 <= pid < 256):
            raise ValueError(f"premise_id out of 0..255 range: {pid}")
        words[pid >> 6] |= 1 << (pid & 63)
    return (words[0], words[1], words[2], words[3])


def _set_mask_bit(words: list[int], bit: int) -> None:
    """在 4 字位掩码列表中置位指定前提位。"""
    if 0 <= bit < 256:
        words[bit >> 6] |= 1 << (bit & 63)


def _freeze_mask(words: list[int]) -> PremiseMask:
    """将可变 4 字位掩码列表冻结为不可变四元组。"""
    return (words[0], words[1], words[2], words[3])


def _ensure_slot_masks(masks: list[list[int]], slot: int) -> list[int]:
    """确保槽位掩码表扩展到包含 slot，并返回该槽位掩码。"""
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
    """根据已分析前提列表构建四类记忆化失效掩码表。"""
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
    """合并函数自身直接读取集合与已注册只读宿主逃逸的声明依赖。"""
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


def _remap_callee_read_set(callee_rs: ReadSet, origin_raw: int) -> ReadSet:
    """按调用点实参行来源重映射被调函数的自身列与目标引用列依赖。"""
    try:
        origin = RowOrigin(origin_raw)
    except ValueError:
        origin = RowOrigin.UNKNOWN
    if origin is RowOrigin.SELF:
        return callee_rs
    self_cols: frozenset[int] = frozenset()
    player_cols = callee_rs.player_cols
    ref_cols: frozenset[int] = frozenset()
    scans_roster = callee_rs.scans_roster or bool(callee_rs.ref_cols)
    if origin is RowOrigin.PLAYER:
        player_cols = player_cols | callee_rs.self_cols
    elif origin is RowOrigin.REF:
        ref_cols = callee_rs.self_cols
    else:
        if callee_rs.self_cols:
            scans_roster = True
    return ReadSet(
        self_cols=self_cols,
        global_cols=callee_rs.global_cols,
        player_cols=player_cols,
        ref_cols=ref_cols,
        room_cols=callee_rs.room_cols,
        clock_min=callee_rs.clock_min,
        clock_hour=callee_rs.clock_hour,
        clock_day=callee_rs.clock_day,
        reads_room=callee_rs.reads_room,
        uses_rng=callee_rs.uses_rng,
        has_untracked_escape=callee_rs.has_untracked_escape,
        scans_roster=scans_roster,
    )


def _iter_call_sites(fn: FuncIR) -> tuple[tuple[int, int], ...]:
    """返回函数调用点列表，缺省时按自身行来源兼容纯 callees 字段。"""
    if not fn.call_sites:
        return tuple((cid, int(RowOrigin.SELF)) for cid in fn.callees)
    covered = {cid for cid, _ in fn.call_sites}
    extras = tuple(
        (cid, int(RowOrigin.SELF)) for cid in fn.callees if cid not in covered
    )
    return fn.call_sites + extras


def propagate_read_sets(
    functions: Sequence[FuncIR],
    py_escapes: Mapping[int, PyEscapeSpec] | None = None,
) -> dict[int, ReadSet]:
    """沿调用图执行带实参行来源重映射的不动点传递读取集合分析。"""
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
            for callee_id, origin_raw in _iter_call_sites(fn):
                callee_rs = sets.get(callee_id)
                if callee_rs is None:
                    merged = replace(merged, has_untracked_escape=True)
                else:
                    remapped = _remap_callee_read_set(callee_rs, origin_raw)
                    merged = merged.union(remapped)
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
    """为每个函数附加传递读取集合、四类依赖分级与静态指令代价。"""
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
