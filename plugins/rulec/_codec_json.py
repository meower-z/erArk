"""Debug JSON serializer and deserializer for ProgramArtifact."""

import json

from plugins.rulec.ir import (
    CalendarConfig,
    ConstPool,
    DepClass,
    FuncFingerprint,
    FuncIR,
    Instr,
    MemoInvalidationTables,
    Opcode,
    PremiseDesc,
    PremiseMask,
    ProgramArtifact,
    PyEscapeSpec,
    ReadSet,
    SinkSpec,
    TargetSpec,
    TierSpec,
    ValType,
)


def _rs_to_dict(rs: ReadSet) -> dict[str, object]:
    return {
        "self_cols": sorted(rs.self_cols),
        "global_cols": sorted(rs.global_cols),
        "player_cols": sorted(rs.player_cols),
        "ref_cols": sorted(rs.ref_cols),
        "room_cols": sorted(rs.room_cols),
        "clock_min": rs.clock_min,
        "clock_hour": rs.clock_hour,
        "clock_day": rs.clock_day,
        "reads_room": rs.reads_room,
        "uses_rng": rs.uses_rng,
        "has_untracked_escape": rs.has_untracked_escape,
        "scans_roster": rs.scans_roster,
    }


def _rs_from_dict(d: dict[str, object]) -> ReadSet:
    def _fset(key: str) -> frozenset[int]:
        raw = d[key]
        assert isinstance(raw, list)
        return frozenset(int(x) for x in raw)

    return ReadSet(
        self_cols=_fset("self_cols"),
        global_cols=_fset("global_cols"),
        player_cols=_fset("player_cols"),
        ref_cols=_fset("ref_cols"),
        room_cols=_fset("room_cols"),
        clock_min=bool(d["clock_min"]),
        clock_hour=bool(d["clock_hour"]),
        clock_day=bool(d["clock_day"]),
        reads_room=bool(d["reads_room"]),
        uses_rng=bool(d["uses_rng"]),
        has_untracked_escape=bool(d["has_untracked_escape"]),
        scans_roster=bool(d["scans_roster"]),
    )


def _to_mask(raw: list[int]) -> PremiseMask:
    return (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))


def _memo_to_dict(m: MemoInvalidationTables) -> dict[str, object]:
    return {
        "premise_count": m.premise_count,
        "char_self_mask": [list(x) for x in m.char_self_mask],
        "char_player_mask": [list(x) for x in m.char_player_mask],
        "char_ref_mask": [list(x) for x in m.char_ref_mask],
        "all_ref_mask": list(m.all_ref_mask),
        "global_col_mask": [list(x) for x in m.global_col_mask],
        "global_all_mask": list(m.global_all_mask),
        "clock_min_mask": list(m.clock_min_mask),
        "clock_hour_mask": list(m.clock_hour_mask),
        "clock_day_mask": list(m.clock_day_mask),
        "room_dep_mask": list(m.room_dep_mask),
        "room_watched_cols": list(m.room_watched_cols),
        "action_mask": list(m.action_mask),
        "target_col_slot": m.target_col_slot,
        "target_col_is_row_index": m.target_col_is_row_index,
        "room_col_slot": m.room_col_slot,
        "primary_int_key": m.primary_int_key,
        "mins_per_hour": m.mins_per_hour,
        "mins_per_day": m.mins_per_day,
    }


def _as_int(v: object) -> int:
    assert isinstance(v, int)
    return int(v)


def _opt_int(v: object) -> int | None:
    return None if v is None else _as_int(v)


def _memo_from_dict(d: dict[str, object]) -> MemoInvalidationTables:
    def _mv(key: str) -> tuple[PremiseMask, ...]:
        raw = d[key]
        assert isinstance(raw, list)
        return tuple(_to_mask(x) for x in raw)

    def _m1(key: str) -> PremiseMask:
        raw = d[key]
        assert isinstance(raw, list)
        return _to_mask(raw)

    rw = d["room_watched_cols"]
    assert isinstance(rw, list)
    return MemoInvalidationTables(
        premise_count=_as_int(d["premise_count"]),
        char_self_mask=_mv("char_self_mask"),
        char_player_mask=_mv("char_player_mask"),
        char_ref_mask=_mv("char_ref_mask"),
        all_ref_mask=_m1("all_ref_mask"),
        global_col_mask=_mv("global_col_mask"),
        global_all_mask=_m1("global_all_mask"),
        clock_min_mask=_m1("clock_min_mask"),
        clock_hour_mask=_m1("clock_hour_mask"),
        clock_day_mask=_m1("clock_day_mask"),
        room_dep_mask=_m1("room_dep_mask"),
        room_watched_cols=tuple(int(x) for x in rw),
        action_mask=_m1("action_mask"),
        target_col_slot=_opt_int(d["target_col_slot"]),
        target_col_is_row_index=bool(d["target_col_is_row_index"]),
        room_col_slot=_opt_int(d["room_col_slot"]),
        primary_int_key=_opt_int(d["primary_int_key"]),
        mins_per_hour=_as_int(d["mins_per_hour"]),
        mins_per_day=_as_int(d["mins_per_day"]),
    )


def encode_program_json(program: ProgramArtifact) -> str:
    """Serialize a ProgramArtifact to deterministic debug JSON."""
    cal = program.calendar
    payload = {
        "format_version": program.format_version,
        "abi_version": program.abi_version,
        "layout_hash": program.layout_hash,
        "config_hash": program.config_hash,
        "num_scale": program.num_scale,
        "calendar": {
            "mins_per_hour": cal.mins_per_hour,
            "hours_per_day": cal.hours_per_day,
            "days_per_week": cal.days_per_week,
            "day_offset": cal.day_offset,
        },
        "char_col_defaults": list(program.char_col_defaults),
        "global_col_defaults": list(program.global_col_defaults),
        "const_pool": {
            "ints": list(program.const_pool.ints),
            "floats": list(program.const_pool.floats),
            "symbols": list(program.const_pool.symbols),
            "int_sets": [list(s) for s in program.const_pool.int_sets],
            "const_tables": [list(t) for t in program.const_pool.const_tables],
        },
        "functions": [
            {
                "fn_id": fn.fn_id,
                "name": fn.name,
                "arg_count": fn.arg_count,
                "reg_count": fn.reg_count,
                "return_type": fn.return_type.name,
                "dep_class": fn.dep_class.name,
                "is_cold": fn.is_cold,
                "blocker": fn.blocker,
                "py_fn_id": fn.py_fn_id,
                "static_op_cost": fn.static_op_cost,
                "read_set": _rs_to_dict(fn.read_set),
                "callees": list(fn.callees),
                "py_escapes": list(fn.py_escapes),
                "instructions": [
                    [ins.op.name, ins.dst, ins.a, ins.b, ins.imm]
                    for ins in fn.instructions
                ],
            }
            for fn in program.functions
        ],
        "premises": [
            {
                "prem_id": p.prem_id,
                "fn_id": p.fn_id,
                "py_fn_id": p.py_fn_id,
                "dep_class": p.dep_class.name,
            }
            for p in program.premises
        ],
        "targets": [
            {
                "target_id": tg.target_id,
                "outcome_id": tg.outcome_id,
                "sort_rank": tg.sort_rank,
                "req_mask": list(tg.req_mask),
                "premise_ids": list(tg.premise_ids),
                "base_weight": tg.base_weight,
                "priority_threshold": tg.priority_threshold,
            }
            for tg in program.targets
        ],
        "tiers": [
            {
                "tier_id": t.tier_id,
                "target_indices": list(t.target_indices),
                "priority_threshold": t.priority_threshold,
            }
            for t in program.tiers
        ],
        "memo_tables": _memo_to_dict(program.memo_tables),
        "py_escapes": [
            {
                "py_fn_id": e.py_fn_id,
                "qualname": e.qualname,
                "read_only": e.read_only,
                "read_set": (
                    None if e.read_set is None else _rs_to_dict(e.read_set)
                ),
            }
            for e in program.py_escapes
        ],
        "sinks": [
            {"sink_id": s.sink_id, "name": s.name, "arg_count": s.arg_count}
            for s in program.sinks
        ],
        "fingerprints": [
            {
                "fn_id": fp.fn_id,
                "module_name": fp.module_name,
                "attr_name": fp.attr_name,
                "registry_key": fp.registry_key,
                "code_sha256": fp.hex_digest(),
            }
            for fp in program.fingerprints
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def decode_program_json(text: str) -> ProgramArtifact:
    """Deserialize a ProgramArtifact from debug JSON."""
    raw = json.loads(text)
    cal_d = raw["calendar"]
    cal = CalendarConfig(
        mins_per_hour=int(cal_d["mins_per_hour"]),
        hours_per_day=int(cal_d["hours_per_day"]),
        days_per_week=int(cal_d["days_per_week"]),
        day_offset=int(cal_d["day_offset"]),
    )
    cp_d = raw["const_pool"]
    cp = ConstPool(
        ints=tuple(int(x) for x in cp_d["ints"]),
        floats=tuple(float(x) for x in cp_d["floats"]),
        symbols=tuple(str(x) for x in cp_d["symbols"]),
        int_sets=tuple(tuple(int(x) for x in s) for s in cp_d["int_sets"]),
        const_tables=tuple(
            tuple(int(x) for x in t) for t in cp_d["const_tables"]
        ),
    )
    funcs = tuple(
        FuncIR(
            fn_id=int(f["fn_id"]),
            name=str(f["name"]),
            arg_count=int(f["arg_count"]),
            reg_count=int(f["reg_count"]),
            return_type=ValType[f["return_type"]],
            instructions=tuple(
                Instr(Opcode[op], int(d), int(a), int(b), int(imm))
                for op, d, a, b, imm in f["instructions"]
            ),
            dep_class=DepClass[f["dep_class"]],
            read_set=_rs_from_dict(f["read_set"]),
            static_op_cost=int(f["static_op_cost"]),
            callees=tuple(int(x) for x in f["callees"]),
            py_escapes=tuple(int(x) for x in f["py_escapes"]),
            is_cold=bool(f["is_cold"]),
            blocker=str(f["blocker"]),
            py_fn_id=int(f["py_fn_id"]),
        )
        for f in raw["functions"]
    )
    prems = tuple(
        PremiseDesc(
            prem_id=int(p["prem_id"]),
            fn_id=int(p["fn_id"]),
            py_fn_id=int(p["py_fn_id"]),
            dep_class=DepClass[p["dep_class"]],
        )
        for p in raw["premises"]
    )
    tgts = tuple(
        TargetSpec(
            target_id=int(tg["target_id"]),
            outcome_id=int(tg["outcome_id"]),
            sort_rank=int(tg["sort_rank"]),
            req_mask=_to_mask(tg["req_mask"]),
            premise_ids=tuple(int(p) for p in tg["premise_ids"]),
            base_weight=float(tg["base_weight"]),
            priority_threshold=float(tg["priority_threshold"]),
        )
        for tg in raw["targets"]
    )
    tiers = tuple(
        TierSpec(
            tier_id=int(t["tier_id"]),
            target_indices=tuple(int(x) for x in t["target_indices"]),
            priority_threshold=float(t["priority_threshold"]),
        )
        for t in raw["tiers"]
    )
    py_escs = tuple(
        PyEscapeSpec(
            py_fn_id=int(e["py_fn_id"]),
            qualname=str(e["qualname"]),
            read_only=bool(e["read_only"]),
            read_set=(
                None if e["read_set"] is None else _rs_from_dict(e["read_set"])
            ),
        )
        for e in raw["py_escapes"]
    )
    sinks = tuple(
        SinkSpec(int(s["sink_id"]), str(s["name"]), int(s["arg_count"]))
        for s in raw["sinks"]
    )
    fps = tuple(
        FuncFingerprint(
            int(fp["fn_id"]),
            str(fp["module_name"]),
            str(fp["attr_name"]),
            str(fp["registry_key"]),
            bytes.fromhex(str(fp["code_sha256"])),
        )
        for fp in raw["fingerprints"]
    )
    return ProgramArtifact(
        format_version=int(raw["format_version"]),
        abi_version=int(raw["abi_version"]),
        layout_hash=int(raw["layout_hash"]),
        config_hash=int(raw["config_hash"]),
        num_scale=int(raw["num_scale"]),
        calendar=cal,
        char_col_defaults=tuple(int(x) for x in raw["char_col_defaults"]),
        global_col_defaults=tuple(int(x) for x in raw["global_col_defaults"]),
        const_pool=cp,
        functions=funcs,
        premises=prems,
        targets=tgts,
        tiers=tiers,
        memo_tables=_memo_from_dict(raw["memo_tables"]),
        py_escapes=py_escs,
        sinks=sinks,
        fingerprints=fps,
    )
