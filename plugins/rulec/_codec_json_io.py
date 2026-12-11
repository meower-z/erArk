"""调试 JSON 编解码器的严格类型校验与子结构读写辅助函数。"""

from plugins.rulec._codec_wire import CodecError
from plugins.rulec.ir import (
    DepClass,
    FuncIR,
    Instr,
    MemoInvalidationTables,
    Opcode,
    PremiseMask,
    ReadSet,
    ValType,
)


def req_dict(v: object, label: str) -> dict[str, object]:
    """校验对象为字典，否则抛出 CodecError。"""
    if not isinstance(v, dict):
        raise CodecError(f"expected object for {label}")
    return v


def req_list(v: object, label: str) -> list[object]:
    """校验对象为列表，否则抛出 CodecError。"""
    if not isinstance(v, list):
        raise CodecError(f"expected list for {label}")
    return v


def req_int(v: object, label: str) -> int:
    """校验对象为非布尔整数，否则抛出 CodecError。"""
    if type(v) is not int:
        raise CodecError(f"expected int for {label}")
    return v


def opt_int(v: object, label: str) -> int | None:
    """校验对象为 None 或非布尔整数。"""
    return None if v is None else req_int(v, label)


def req_num(v: object, label: str) -> float:
    """校验对象为非布尔数值并转为 float。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise CodecError(f"expected float for {label}")
    return float(v)


def req_bool(v: object, label: str) -> bool:
    """校验对象为布尔值，否则抛出 CodecError。"""
    if type(v) is not bool:
        raise CodecError(f"expected bool for {label}")
    return v


def req_str(v: object, label: str) -> str:
    """校验对象为字符串，否则抛出 CodecError。"""
    if type(v) is not str:
        raise CodecError(f"expected str for {label}")
    return v


def to_mask(raw: object, label: str) -> PremiseMask:
    """将长度为 4 的整数列表解码为 PremiseMask 四元组。"""
    items = req_list(raw, label)
    if len(items) != 4:
        raise CodecError(f"expected 4-word mask for {label}")
    return (
        req_int(items[0], label),
        req_int(items[1], label),
        req_int(items[2], label),
        req_int(items[3], label),
    )


def rs_to_dict(rs: ReadSet) -> dict[str, object]:
    """将 ReadSet 转为可排序 JSON 字典。"""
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


def rs_from_dict(raw: object) -> ReadSet:
    """从 JSON 对象严格解码 ReadSet。"""
    d = req_dict(raw, "read_set")

    def _fset(key: str) -> frozenset[int]:
        return frozenset(req_int(x, key) for x in req_list(d[key], key))

    return ReadSet(
        self_cols=_fset("self_cols"),
        global_cols=_fset("global_cols"),
        player_cols=_fset("player_cols"),
        ref_cols=_fset("ref_cols"),
        room_cols=_fset("room_cols"),
        clock_min=req_bool(d["clock_min"], "clock_min"),
        clock_hour=req_bool(d["clock_hour"], "clock_hour"),
        clock_day=req_bool(d["clock_day"], "clock_day"),
        reads_room=req_bool(d["reads_room"], "reads_room"),
        uses_rng=req_bool(d["uses_rng"], "uses_rng"),
        has_untracked_escape=req_bool(
            d["has_untracked_escape"], "has_untracked_escape"
        ),
        scans_roster=req_bool(d["scans_roster"], "scans_roster"),
    )


def memo_to_dict(m: MemoInvalidationTables) -> dict[str, object]:
    """将 MemoInvalidationTables 转为 JSON 字典。"""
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


def memo_from_dict(raw: object) -> MemoInvalidationTables:
    """从 JSON 对象严格解码 MemoInvalidationTables。"""
    d = req_dict(raw, "memo_tables")

    def _mv(key: str) -> tuple[PremiseMask, ...]:
        return tuple(to_mask(x, key) for x in req_list(d[key], key))

    return MemoInvalidationTables(
        premise_count=req_int(d["premise_count"], "premise_count"),
        char_self_mask=_mv("char_self_mask"),
        char_player_mask=_mv("char_player_mask"),
        char_ref_mask=_mv("char_ref_mask"),
        all_ref_mask=to_mask(d["all_ref_mask"], "all_ref_mask"),
        global_col_mask=_mv("global_col_mask"),
        global_all_mask=to_mask(d["global_all_mask"], "global_all_mask"),
        clock_min_mask=to_mask(d["clock_min_mask"], "clock_min_mask"),
        clock_hour_mask=to_mask(d["clock_hour_mask"], "clock_hour_mask"),
        clock_day_mask=to_mask(d["clock_day_mask"], "clock_day_mask"),
        room_dep_mask=to_mask(d["room_dep_mask"], "room_dep_mask"),
        room_watched_cols=tuple(
            req_int(x, "room_watched_cols")
            for x in req_list(d["room_watched_cols"], "room_watched_cols")
        ),
        action_mask=to_mask(d["action_mask"], "action_mask"),
        target_col_slot=opt_int(d["target_col_slot"], "target_col_slot"),
        target_col_is_row_index=req_bool(
            d["target_col_is_row_index"], "target_col_is_row_index"
        ),
        room_col_slot=opt_int(d["room_col_slot"], "room_col_slot"),
        primary_int_key=opt_int(d["primary_int_key"], "primary_int_key"),
        mins_per_hour=req_int(d["mins_per_hour"], "mins_per_hour"),
        mins_per_day=req_int(d["mins_per_day"], "mins_per_day"),
    )


def decode_func_dict(raw: object) -> FuncIR:
    """从 JSON 字典解码单个 FuncIR 描述符及其指令流与调用点。"""
    f = req_dict(raw, "function")
    ins_out: list[Instr] = []
    for item in req_list(f["instructions"], "instructions"):
        arr = req_list(item, "instr")
        if len(arr) != 5:
            raise CodecError("instruction tuple must have 5 fields")
        ins_out.append(
            Instr(
                Opcode[req_str(arr[0], "op")],
                req_int(arr[1], "dst"),
                req_int(arr[2], "a"),
                req_int(arr[3], "b"),
                req_int(arr[4], "imm"),
            )
        )
    cs_raw = f.get("call_sites", [])
    cs_out: list[tuple[int, int]] = []
    for pair in req_list(cs_raw, "call_sites"):
        p = req_list(pair, "call_site")
        if len(p) != 2:
            raise CodecError("call_site pair must have 2 fields")
        cs_out.append((req_int(p[0], "callee_id"), req_int(p[1], "origin")))
    return FuncIR(
        fn_id=req_int(f["fn_id"], "fn_id"),
        name=req_str(f["name"], "name"),
        arg_count=req_int(f["arg_count"], "arg_count"),
        reg_count=req_int(f["reg_count"], "reg_count"),
        return_type=ValType[req_str(f["return_type"], "return_type")],
        instructions=tuple(ins_out),
        dep_class=DepClass[req_str(f["dep_class"], "dep_class")],
        read_set=rs_from_dict(f["read_set"]),
        static_op_cost=req_int(f["static_op_cost"], "static_op_cost"),
        callees=tuple(
            req_int(x, "callees") for x in req_list(f["callees"], "callees")
        ),
        py_escapes=tuple(
            req_int(x, "py_escapes")
            for x in req_list(f["py_escapes"], "py_escapes")
        ),
        is_cold=req_bool(f["is_cold"], "is_cold"),
        blocker=req_str(f["blocker"], "blocker"),
        py_fn_id=req_int(f["py_fn_id"], "py_fn_id"),
        call_sites=tuple(cs_out),
    )
