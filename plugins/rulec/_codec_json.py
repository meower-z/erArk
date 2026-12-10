"""Debug JSON serializer and deserializer for ProgramArtifact."""

import json

from plugins.rulec.ir import (
    ConstPool,
    DepClass,
    FuncFingerprint,
    FuncIR,
    Instr,
    Opcode,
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


def encode_program_json(program: ProgramArtifact) -> str:
    """Serialize a ProgramArtifact to deterministic debug JSON."""
    payload = {
        "abi_version": program.abi_version,
        "layout_hash": program.layout_hash,
        "config_hash": program.config_hash,
        "num_scale": program.num_scale,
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
        "tiers": [
            {
                "tier_index": t.tier_index,
                "first_only": t.first_only,
                "threshold": t.threshold,
                "targets": [
                    {
                        "target_id": tg.target_id,
                        "state_machine_id": tg.state_machine_id,
                        "premise_ids": list(tg.premise_ids),
                        "req_mask": list(tg.req_mask),
                    }
                    for tg in t.targets
                ],
            }
            for t in program.tiers
        ],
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
        "premise_fn_ids": list(program.premise_fn_ids),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def decode_program_json(text: str) -> ProgramArtifact:
    """Deserialize a ProgramArtifact from debug JSON."""
    raw = json.loads(text)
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
        )
        for f in raw["functions"]
    )
    tiers = tuple(
        TierSpec(
            tier_index=int(t["tier_index"]),
            first_only=bool(t["first_only"]),
            threshold=int(t["threshold"]),
            targets=tuple(
                TargetSpec(
                    target_id=int(tg["target_id"]),
                    state_machine_id=int(tg["state_machine_id"]),
                    premise_ids=tuple(int(p) for p in tg["premise_ids"]),
                    req_mask=(
                        int(tg["req_mask"][0]),
                        int(tg["req_mask"][1]),
                        int(tg["req_mask"][2]),
                        int(tg["req_mask"][3]),
                    ),
                )
                for tg in t["targets"]
            ),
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
        abi_version=int(raw["abi_version"]),
        layout_hash=int(raw["layout_hash"]),
        config_hash=int(raw["config_hash"]),
        num_scale=int(raw["num_scale"]),
        const_pool=cp,
        functions=funcs,
        tiers=tiers,
        py_escapes=py_escs,
        sinks=sinks,
        fingerprints=fps,
        premise_fn_ids=tuple(int(x) for x in raw["premise_fn_ids"]),
    )
