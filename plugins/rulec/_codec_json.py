"""ProgramArtifact 的确定性调试 JSON 序列化与严格校验反序列化入口。"""

import json

from plugins.rulec._codec_json_io import (
    decode_func_dict,
    memo_from_dict,
    memo_to_dict,
    req_bool,
    req_dict,
    req_int,
    req_list,
    req_num,
    req_str,
    rs_from_dict,
    rs_to_dict,
    to_mask,
)
from plugins.rulec._codec_wire import CodecError, validate_program
from plugins.rulec.ir import (
    CalendarConfig,
    ConstPool,
    DepClass,
    FuncFingerprint,
    PremiseDesc,
    ProgramArtifact,
    PyEscapeSpec,
    SinkSpec,
    TargetSpec,
    TierSpec,
)


def encode_program_json(program: ProgramArtifact) -> str:
    """将 ProgramArtifact 序列化为键序确定的调试 JSON 字符串。"""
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
                "read_set": rs_to_dict(fn.read_set),
                "callees": list(fn.callees),
                "call_sites": [list(pair) for pair in fn.call_sites],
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
        "memo_tables": memo_to_dict(program.memo_tables),
        "py_escapes": [
            {
                "py_fn_id": e.py_fn_id,
                "qualname": e.qualname,
                "read_only": e.read_only,
                "read_set": (
                    None if e.read_set is None else rs_to_dict(e.read_set)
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


def _decode_json_body(raw: dict[str, object]) -> ProgramArtifact:
    """从已解析 JSON 根对象构造 ProgramArtifact。"""
    cal_d = req_dict(raw["calendar"], "calendar")
    cal = CalendarConfig(
        mins_per_hour=req_int(cal_d["mins_per_hour"], "mins_per_hour"),
        hours_per_day=req_int(cal_d["hours_per_day"], "hours_per_day"),
        days_per_week=req_int(cal_d["days_per_week"], "days_per_week"),
        day_offset=req_int(cal_d["day_offset"], "day_offset"),
    )
    cp_d = req_dict(raw["const_pool"], "const_pool")
    cp = ConstPool(
        ints=tuple(req_int(x, "ints") for x in req_list(cp_d["ints"], "ints")),
        floats=tuple(
            req_num(x, "floats") for x in req_list(cp_d["floats"], "floats")
        ),
        symbols=tuple(
            req_str(x, "symbols") for x in req_list(cp_d["symbols"], "symbols")
        ),
        int_sets=tuple(
            tuple(req_int(x, "int_set") for x in req_list(s, "int_set"))
            for s in req_list(cp_d["int_sets"], "int_sets")
        ),
        const_tables=tuple(
            tuple(req_int(x, "const_table") for x in req_list(t, "const_table"))
            for t in req_list(cp_d["const_tables"], "const_tables")
        ),
    )
    funcs = tuple(
        decode_func_dict(f) for f in req_list(raw["functions"], "functions")
    )
    prems = tuple(
        PremiseDesc(
            prem_id=req_int(pd["prem_id"], "prem_id"),
            fn_id=req_int(pd["fn_id"], "fn_id"),
            py_fn_id=req_int(pd["py_fn_id"], "py_fn_id"),
            dep_class=DepClass[req_str(pd["dep_class"], "dep_class")],
        )
        for pd in (
            req_dict(p, "premise")
            for p in req_list(raw["premises"], "premises")
        )
    )
    tgts = tuple(
        TargetSpec(
            target_id=req_int(td["target_id"], "target_id"),
            outcome_id=req_int(td["outcome_id"], "outcome_id"),
            sort_rank=req_int(td["sort_rank"], "sort_rank"),
            req_mask=to_mask(td["req_mask"], "req_mask"),
            premise_ids=tuple(
                req_int(p, "premise_ids")
                for p in req_list(td["premise_ids"], "premise_ids")
            ),
            base_weight=req_num(td["base_weight"], "base_weight"),
            priority_threshold=req_num(
                td["priority_threshold"], "priority_threshold"
            ),
        )
        for td in (
            req_dict(tg, "target") for tg in req_list(raw["targets"], "targets")
        )
    )
    tiers = tuple(
        TierSpec(
            tier_id=req_int(td["tier_id"], "tier_id"),
            target_indices=tuple(
                req_int(x, "target_indices")
                for x in req_list(td["target_indices"], "target_indices")
            ),
            priority_threshold=req_num(
                td["priority_threshold"], "priority_threshold"
            ),
        )
        for td in (req_dict(t, "tier") for t in req_list(raw["tiers"], "tiers"))
    )
    py_escs = tuple(
        PyEscapeSpec(
            py_fn_id=req_int(ed["py_fn_id"], "py_fn_id"),
            qualname=req_str(ed["qualname"], "qualname"),
            read_only=req_bool(ed["read_only"], "read_only"),
            read_set=(
                None if ed["read_set"] is None else rs_from_dict(ed["read_set"])
            ),
        )
        for ed in (
            req_dict(e, "py_escape")
            for e in req_list(raw["py_escapes"], "py_escapes")
        )
    )
    sinks = tuple(
        SinkSpec(
            req_int(sd["sink_id"], "sink_id"),
            req_str(sd["name"], "name"),
            req_int(sd["arg_count"], "arg_count"),
        )
        for sd in (req_dict(s, "sink") for s in req_list(raw["sinks"], "sinks"))
    )
    fps = tuple(
        FuncFingerprint(
            req_int(fd["fn_id"], "fn_id"),
            req_str(fd["module_name"], "module_name"),
            req_str(fd["attr_name"], "attr_name"),
            req_str(fd["registry_key"], "registry_key"),
            bytes.fromhex(req_str(fd["code_sha256"], "code_sha256")),
        )
        for fd in (
            req_dict(fp, "fingerprint")
            for fp in req_list(raw["fingerprints"], "fingerprints")
        )
    )
    return ProgramArtifact(
        format_version=req_int(raw["format_version"], "format_version"),
        abi_version=req_int(raw["abi_version"], "abi_version"),
        layout_hash=req_int(raw["layout_hash"], "layout_hash"),
        config_hash=req_int(raw["config_hash"], "config_hash"),
        num_scale=req_int(raw["num_scale"], "num_scale"),
        calendar=cal,
        char_col_defaults=tuple(
            req_int(x, "char_col_defaults")
            for x in req_list(raw["char_col_defaults"], "char_col_defaults")
        ),
        global_col_defaults=tuple(
            req_int(x, "global_col_defaults")
            for x in req_list(raw["global_col_defaults"], "global_col_defaults")
        ),
        const_pool=cp,
        functions=funcs,
        premises=prems,
        targets=tgts,
        tiers=tiers,
        memo_tables=memo_from_dict(raw["memo_tables"]),
        py_escapes=py_escs,
        sinks=sinks,
        fingerprints=fps,
    )


def decode_program_json(text: str) -> ProgramArtifact:
    """从调试 JSON 字符串反序列化并执行完整结构合法性校验。"""
    try:
        raw = req_dict(json.loads(text), "root")
        art = _decode_json_body(raw)
    except CodecError:
        raise
    except (
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
    ) as exc:
        raise CodecError(f"invalid program JSON: {exc}") from exc
    validate_program(art)
    return art
