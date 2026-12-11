"""Versioned little-endian ERAR binary codec matching erark_vm::VmProgram."""

from plugins.rulec._codec_json import (
    decode_program_json,
    encode_program_json,
)
from plugins.rulec._codec_wire import (
    CodecError,
    MAX_CODE_LEN,
    MAX_SECTION_ITEMS,
    WireReader,
    WireWriter,
    validate_instr,
    validate_program,
)
from plugins.rulec.ir import (
    ABI_VERSION,
    CalendarConfig,
    ConstPool,
    DepClass,
    FuncIR,
    Instr,
    MAGIC,
    MemoInvalidationTables,
    NUM_SCALE,
    PROGRAM_FORMAT_VERSION,
    PremiseDesc,
    ProgramArtifact,
    TargetSpec,
    TierSpec,
    ValType,
)

__all__ = [
    "CodecError",
    "decode_program",
    "decode_program_json",
    "encode_program",
    "encode_program_json",
]


def _decode_dep_class(raw: int) -> DepClass:
    try:
        return DepClass(raw)
    except ValueError as exc:
        raise CodecError(f"invalid DepClass byte {raw}") from exc


def encode_program(program: ProgramArtifact) -> bytes:
    """Serialize a ProgramArtifact into the canonical little-endian ERAR wire format."""
    validate_program(program)
    w = WireWriter()
    w.buf.extend(MAGIC)
    w.u32(program.format_version)
    w.u32(program.abi_version)
    w.u64(program.layout_hash)
    cal = program.calendar
    w.i64(cal.mins_per_hour)
    w.i64(cal.hours_per_day)
    w.i64(cal.days_per_week)
    w.i64(cal.day_offset)
    w.i64_slice(program.char_col_defaults)
    w.i64_slice(program.global_col_defaults)
    cp = program.const_pool
    w.i64_slice(cp.ints)
    w.f64_slice(cp.floats)
    w.u32(len(cp.int_sets))
    for s in cp.int_sets:
        w.i64_slice(s)
    w.u32(len(cp.const_tables))
    for tbl in cp.const_tables:
        w.i64_slice(tbl)
    flat_code: list[Instr] = []
    spans: list[tuple[int, int]] = []
    for fn in program.functions:
        spans.append((len(flat_code), len(fn.instructions)))
        flat_code.extend(fn.instructions)
    w.u32(len(flat_code))
    for ins in flat_code:
        w.buf.extend(ins.to_bytes())
    w.u32(len(program.functions))
    for fn, (offset, length) in zip(program.functions, spans, strict=True):
        w.u32(fn.fn_id)
        w.text(fn.name)
        w.u8(fn.arg_count)
        w.u8(fn.reg_count)
        w.u8(int(fn.dep_class))
        w.u8(1 if fn.is_cold else 0)
        w.u32(offset)
        w.u32(length)
        w.u32(fn.py_fn_id)
    w.u32(len(program.premises))
    for p in program.premises:
        w.u32(p.prem_id)
        w.u32(p.fn_id)
        w.u32(p.py_fn_id)
        w.u8(int(p.dep_class))
    w.u32(len(program.targets))
    for t in program.targets:
        w.u32(t.target_id)
        w.i64(t.outcome_id)
        w.u32(t.sort_rank)
        w.mask(t.req_mask)
        w.u32_slice(t.premise_ids)
        w.f64(t.base_weight)
        w.f64(t.priority_threshold)
    w.u32(len(program.tiers))
    for tier in program.tiers:
        w.u32(tier.tier_id)
        w.u32_slice(tier.target_indices)
        w.f64(tier.priority_threshold)
    m = program.memo_tables
    w.u32(m.premise_count)
    w.mask_slice(m.char_self_mask)
    w.mask_slice(m.char_player_mask)
    w.mask_slice(m.char_ref_mask)
    w.mask(m.all_ref_mask)
    w.mask_slice(m.global_col_mask)
    w.mask(m.global_all_mask)
    w.mask(m.clock_min_mask)
    w.mask(m.clock_hour_mask)
    w.mask(m.clock_day_mask)
    w.mask(m.room_dep_mask)
    w.u32_slice(m.room_watched_cols)
    w.mask(m.action_mask)
    w.opt_u32(m.target_col_slot)
    w.u8(1 if m.target_col_is_row_index else 0)
    w.opt_u32(m.room_col_slot)
    w.opt_i64(m.primary_int_key)
    w.i64(m.mins_per_hour)
    w.i64(m.mins_per_day)
    return bytes(w.buf)


def decode_program(data: bytes) -> ProgramArtifact:
    """Deserialize and validate a canonical little-endian ERAR binary program."""
    r = WireReader(data)
    magic = r.take(4)
    if magic != MAGIC:
        raise CodecError(f"invalid magic {magic!r}")
    format_ver = r.u32()
    if format_ver != PROGRAM_FORMAT_VERSION:
        raise CodecError(f"unsupported format_version {format_ver}")
    abi_ver = r.u32()
    if abi_ver != ABI_VERSION:
        raise CodecError(f"unsupported abi_version {abi_ver}")
    layout_hash = r.u64()
    cal = CalendarConfig(r.i64(), r.i64(), r.i64(), r.i64())
    char_defs = r.i64_vec()
    global_defs = r.i64_vec()
    ints = r.i64_vec()
    floats = r.f64_vec()
    sets = tuple(r.i64_vec() for _ in range(r.count(MAX_SECTION_ITEMS, "sets")))
    tables = tuple(
        r.i64_vec() for _ in range(r.count(MAX_SECTION_ITEMS, "tables"))
    )
    cp = ConstPool(ints=ints, floats=floats, int_sets=sets, const_tables=tables)
    code_count = r.count(MAX_CODE_LEN, "code")
    code: list[Instr] = []
    for idx in range(code_count):
        try:
            ins = Instr.from_bytes(r.take(8))
        except ValueError as exc:
            raise CodecError(f"invalid instruction at {idx}") from exc
        validate_instr(idx, ins)
        code.append(ins)
    funcs: list[FuncIR] = []
    for _ in range(r.count(MAX_SECTION_ITEMS, "functions")):
        fid = r.u32()
        name = r.text()
        argc = r.u8()
        regc = r.u8()
        dep = _decode_dep_class(r.u8())
        is_fb = r.u8() != 0
        offset = r.u32()
        length = r.u32()
        py_fn_id = r.u32()
        if offset + length > len(code):
            raise CodecError(f"function {name} code span out of bounds")
        funcs.append(
            FuncIR(
                fn_id=fid,
                name=name,
                arg_count=argc,
                reg_count=regc,
                return_type=ValType.INT,
                instructions=tuple(code[offset : offset + length]),
                dep_class=dep,
                is_cold=is_fb,
                py_fn_id=py_fn_id,
            )
        )
    prems = tuple(
        PremiseDesc(r.u32(), r.u32(), r.u32(), _decode_dep_class(r.u8()))
        for _ in range(r.count(MAX_SECTION_ITEMS, "premises"))
    )
    tgts = tuple(
        TargetSpec(
            target_id=r.u32(),
            outcome_id=r.i64(),
            sort_rank=r.u32(),
            req_mask=r.mask(),
            premise_ids=r.u32_vec(),
            base_weight=r.f64(),
            priority_threshold=r.f64(),
        )
        for _ in range(r.count(MAX_SECTION_ITEMS, "targets"))
    )
    tiers = tuple(
        TierSpec(
            tier_id=r.u32(),
            target_indices=r.u32_vec(),
            priority_threshold=r.f64(),
        )
        for _ in range(r.count(MAX_SECTION_ITEMS, "tiers"))
    )
    memo = MemoInvalidationTables(
        premise_count=r.u32(),
        char_self_mask=r.mask_vec(),
        char_player_mask=r.mask_vec(),
        char_ref_mask=r.mask_vec(),
        all_ref_mask=r.mask(),
        global_col_mask=r.mask_vec(),
        global_all_mask=r.mask(),
        clock_min_mask=r.mask(),
        clock_hour_mask=r.mask(),
        clock_day_mask=r.mask(),
        room_dep_mask=r.mask(),
        room_watched_cols=r.u32_vec(),
        action_mask=r.mask(),
        target_col_slot=r.opt_u32(),
        target_col_is_row_index=r.u8() != 0,
        room_col_slot=r.opt_u32(),
        primary_int_key=r.opt_i64(),
        mins_per_hour=r.i64(),
        mins_per_day=r.i64(),
    )
    if r.remaining() != 0:
        raise CodecError(f"{r.remaining()} trailing bytes in ERAR program")
    art = ProgramArtifact(
        format_version=format_ver,
        abi_version=abi_ver,
        layout_hash=layout_hash,
        num_scale=NUM_SCALE,
        calendar=cal,
        char_col_defaults=char_defs,
        global_col_defaults=global_defs,
        const_pool=cp,
        functions=tuple(funcs),
        premises=prems,
        targets=tgts,
        tiers=tiers,
        memo_tables=memo,
    )
    validate_program(art)
    return art
