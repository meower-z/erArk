"""
角色的污浊数据编解码（dirty_codec）
==================================
提供 DIRTY 与内核持久化 JSON 之间的稀疏编解码与结构相等比对，供 dirty 领域模块调用。
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, TypeGuard

from Script.Config import game_config
from Script.Core import game_type, num
from Script.Core.num import Num
from Script.Kernel import core, schema, state as kernel_state

MAPS = frozenset((dict, MappingProxyType, *kernel_state.PERSISTENT_MAP_TYPES))
""" 编解码与比对时跳过 Mapping 抽象基类检查的映射类型 """

FIELD_ORDER: tuple[str, ...] = (
    "body_semen",
    "cloth_semen",
    "cloth_locker_semen",
    "locker_init",
    "body_semen_in_unconscious",
    "cloth_semen_in_unconscious",
    "a_clean",
    "enema_capacity",
    "semen_flow",
    "penis_dirty_dict",
    "absorbed_total_semen",
    "condom_decoration",
)
""" 编码输出的规范字段顺序 """
SCHEMA_FIELDS: Mapping[str, schema.ColumnSpec] = {
    "body_semen": schema.Bag(core.EMPTY_DATA),
    "cloth_semen": schema.Bag(core.EMPTY_DATA),
    "cloth_locker_semen": schema.Bag(core.EMPTY_DATA),
    "locker_init": schema.Bool(False),
    "body_semen_in_unconscious": schema.Vec(schema.ColumnKind.INT, None, ()),
    "cloth_semen_in_unconscious": schema.Vec(schema.ColumnKind.INT, None, ()),
    "a_clean": schema.Int(0),
    "enema_capacity": schema.Int(0),
    "semen_flow": schema.Bag(()),
    "penis_dirty_dict": schema.Bag(core.EMPTY_DATA),
    "absorbed_total_semen": schema.Num(0, scale=num.SCALE),
    "condom_decoration": schema.Bag(core.EMPTY_DATA),
}
""" body.dirty 的声明式字段规格 """


def canonical(data: Mapping[str, core.JSON]) -> dict[str, core.JSON]:
    """按 FIELD_ORDER 重排稀疏污浊字典键序，未知键保留在末尾"""
    out: dict[str, core.JSON] = {
        key: data[key] for key in FIELD_ORDER if key in data
    }
    if len(out) < len(data):
        for key, val in data.items():
            if key not in out:
                out[key] = val
    return out


def is_mapping(value: object) -> TypeGuard[Mapping[Any, Any]]:
    """快速判断对象是否为映射，常见映射类型跳过 Mapping 抽象基类检查"""
    return type(value) in MAPS or isinstance(value, Mapping)


def is_zero_entry(cur: Any, lv: Any, total: Any) -> bool:
    """判断精液表条目是否为整型全零默认值"""
    return (
        cur == 0
        and type(cur) is int
        and lv == 0
        and type(lv) is int
        and total == 0
        and type(total) is int
    )


def _encode_table(table: Any, exact_cur: bool = False) -> dict[str, core.JSON]:
    if not is_mapping(table):
        return {}
    out: dict[str, core.JSON] = {}
    for k, v in table.items():
        if isinstance(v, (list, tuple)) and len(v) >= 4:
            cur = num.exact(v[1]) if exact_cur else v[1]
            lv = v[2]
            total = v[3]
            if not is_zero_entry(cur, lv, total):
                out[str(k)] = (cur, lv, total)
    return out


def _decode_table(
    stored: Any, config_map: Mapping[int, Any]
) -> dict[int, list[Any]]:
    out: dict[int, list[Any]] = {
        k: [cfg.name, 0, 0, 0] for k, cfg in config_map.items()
    }
    if is_mapping(stored):
        for k_str, entry in stored.items():
            k = int(k_str)
            name = config_map[k].name if k in config_map else ""
            out[k] = [name, entry[0], entry[1], entry[2]]
    return out


def _encode_flow(flows: Any, exact: bool = False) -> tuple[core.JSON, ...]:
    if not isinstance(flows, (list, tuple)) or not flows:
        return ()
    out: list[core.JSON] = []
    for flow in flows:
        if not isinstance(flow, Mapping):
            continue
        item: dict[str, core.JSON] = {}
        if "source" in flow and isinstance(flow["source"], Mapping):
            item["source"] = dict(flow["source"])
        if "targets" in flow and isinstance(flow["targets"], (list, tuple)):
            t_list: list[core.JSON] = []
            for t in flow["targets"]:
                if isinstance(t, Mapping):
                    td = dict(t)
                    if exact and "remaining_volume" in td:
                        td["remaining_volume"] = num.exact(
                            td["remaining_volume"]
                        )
                    t_list.append(td)
            item["targets"] = tuple(t_list)
        out.append(item)
    return tuple(out)


def _decode_flow(stored: Any) -> list[dict[str, Any]]:
    if not isinstance(stored, (list, tuple)) or not stored:
        return []
    out: list[dict[str, Any]] = []
    for flow in stored:
        if not isinstance(flow, Mapping):
            continue
        item: dict[str, Any] = {}
        if "source" in flow and isinstance(flow["source"], Mapping):
            item["source"] = dict(flow["source"])
        if "targets" in flow and isinstance(flow["targets"], (list, tuple)):
            item["targets"] = [
                dict(t) for t in flow["targets"] if isinstance(t, Mapping)
            ]
        out.append(item)
    return out


def _encode_condom(dec: Any) -> dict[str, core.JSON]:
    if not is_mapping(dec) or not dec:
        return {}
    out: dict[str, core.JSON] = {}
    for k, v in dec.items():
        if isinstance(k, (list, tuple)) and len(k) == 2:
            key = f"{k[0]}:{k[1]}"
        else:
            key = str(k)
        out[key] = tuple(v) if isinstance(v, (list, tuple)) else ()
    return out


def _decode_condom(stored: Any) -> dict[tuple[int, int], list[int]]:
    if not is_mapping(stored) or not stored:
        return {}
    out: dict[tuple[int, int], list[int]] = {}
    for k_str, v in stored.items():
        parts = str(k_str).split(":", 1)
        key = (int(parts[0]), int(parts[1]))
        out[key] = list(v) if isinstance(v, (list, tuple)) else []
    return out


def encode(d: game_type.DIRTY, exact: bool = False) -> dict[str, core.JSON]:
    """将 DIRTY 对象稀疏编码为可写入内核状态的字典"""
    out: dict[str, core.JSON] = {}
    bs = _encode_table(getattr(d, "body_semen", None), exact_cur=exact)
    if bs:
        out["body_semen"] = bs
    cs = _encode_table(getattr(d, "cloth_semen", None))
    if cs:
        out["cloth_semen"] = cs
    locker_raw = getattr(d, "cloth_locker_semen", None)
    cls = _encode_table(locker_raw)
    if cls:
        out["cloth_locker_semen"] = cls
        out["locker_init"] = True
    elif is_mapping(locker_raw) and len(locker_raw) > 0:
        out["locker_init"] = True

    bu = getattr(d, "body_semen_in_unconscious", None)
    if bu:
        out["body_semen_in_unconscious"] = tuple(bu)
    cu = getattr(d, "cloth_semen_in_unconscious", None)
    if cu:
        out["cloth_semen_in_unconscious"] = tuple(cu)

    ac = getattr(d, "a_clean", 0)
    if ac:
        out["a_clean"] = ac
    ec = getattr(d, "enema_capacity", 0)
    if ec:
        out["enema_capacity"] = ec

    flow = _encode_flow(getattr(d, "semen_flow", None), exact=exact)
    if flow:
        out["semen_flow"] = flow

    pd = getattr(d, "penis_dirty_dict", None)
    if is_mapping(pd) and pd:
        out["penis_dirty_dict"] = {str(k): bool(v) for k, v in pd.items()}

    abs_raw = getattr(d, "absorbed_total_semen", Num(0))
    abs_val: Num = num.exact(abs_raw) if exact else abs_raw
    if abs_val != 0 or type(abs_val) is not int:
        out["absorbed_total_semen"] = abs_val

    cd = _encode_condom(getattr(d, "condom_decoration", None))
    if cd:
        out["condom_decoration"] = cd
    return out


def decode(raw: Mapping[str, Any]) -> game_type.DIRTY:
    """将内核存储的稀疏污浊映射解码为完整的 DIRTY 对象"""
    d = game_type.DIRTY()
    d.body_semen = _decode_table(
        raw.get("body_semen"), game_config.config_body_part
    )
    d.cloth_semen = _decode_table(
        raw.get("cloth_semen"), game_config.config_clothing_type
    )
    if raw.get("locker_init") or raw.get("cloth_locker_semen"):
        d.cloth_locker_semen = _decode_table(
            raw.get("cloth_locker_semen"), game_config.config_clothing_type
        )
    else:
        d.cloth_locker_semen = {}
    if "body_semen_in_unconscious" in raw:
        d.body_semen_in_unconscious = list(raw["body_semen_in_unconscious"])
    if "cloth_semen_in_unconscious" in raw:
        d.cloth_semen_in_unconscious = list(raw["cloth_semen_in_unconscious"])
    d.a_clean = raw.get("a_clean", 0)
    d.enema_capacity = raw.get("enema_capacity", 0)
    d.semen_flow = _decode_flow(raw.get("semen_flow"))
    if "penis_dirty_dict" in raw:
        d.penis_dirty_dict = dict(raw["penis_dirty_dict"])
    d.absorbed_total_semen = raw.get("absorbed_total_semen", Num(0))
    d.condom_decoration = _decode_condom(raw.get("condom_decoration"))
    return d


def same_json(a: Any, b: Any) -> bool:
    """按值与类型递归比对两个已编码的污浊 JSON 值是否相等"""
    if a is b:
        return True
    ka, kb = type(a), type(b)
    if ka is tuple and kb is tuple:
        return len(a) == len(b) and all(
            same_json(x, y) for x, y in zip(a, b, strict=True)
        )
    if is_mapping(a) and is_mapping(b):
        return a.keys() == b.keys() and all(same_json(a[k], b[k]) for k in a)
    return ka is kb and a == b
