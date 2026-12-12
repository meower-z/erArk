"""
角色的 H 状态编解码（h_state_codec）
===================================
提供 BODY_H_STATE 与内核持久化 JSON 之间的稀疏编解码，供 h_state 领域模块调用。
"""

from collections.abc import Mapping
import datetime
from types import MappingProxyType
from typing import Any, TypeGuard, cast

from Script.Config import game_config
from Script.Core import game_type
from Script.Design import game_time
from Script.Kernel import core, schema, state as kernel_state

MAPS = frozenset((dict, MappingProxyType, *kernel_state.PERSISTENT_MAP_TYPES))
""" 跳过 Mapping 抽象基类检查的映射类型 """


def is_mapping(value: object) -> TypeGuard[Mapping[Any, Any]]:
    """快速判断对象是否为映射，常见映射类型跳过 Mapping 抽象基类检查"""
    return type(value) in MAPS or isinstance(value, Mapping)


SCALAR_DEFAULTS: Mapping[str, core.JSON] = {
    "bondage": 0,
    "insert_position": -1,
    "insert_position_change_save": -1,
    "shoot_position_body": -1,
    "shoot_position_cloth": -1,
    "current_sex_position": -1,
    "pre_sex_position": -1,
    "current_womb_sex_position": 0,
    "extra_orgasm_count": 0,
    "endure_not_shot_count": 0,
    "just_shoot": 0,
    "orgasm_edge": 0,
    "time_stop_release": False,
    "condom_info_show_flag": False,
    "condom_count": (0, 0),
    "used_semen_energy_agent": False,
    "npc_active_h": False,
    "h_in_love_hotel": False,
    "h_in_bathroom": False,
    "group_sex_lock_flag": False,
    "all_group_sex_temple_run": False,
    "npc_ai_type_in_group_sex": 0,
    "pretend_sleep": False,
    "sex_assist": False,
    "hidden_sex_discovery_dregree": 0,
    "shoot_semen_amount": 0,
}
INT_ORGASM_DICTS = (
    "orgasm_level",
    "orgasm_edge_count",
    "time_stop_orgasm_count",
    "extra_orgasm_feel",
)
_PARTS = ("mouth", "L_hand", "R_hand", "penis", "anal")
_EMPTY_SIDE: core.JSON = (dict.fromkeys(_PARTS, (-1, -1)), ((-1,), -1))
_DEFAULT_TEMPLATE_FROZEN: core.JSON = {"A": _EMPTY_SIDE, "B": _EMPTY_SIDE}


def _scalar_col(name: str, default: core.JSON) -> schema.ColumnSpec:
    if name == "condom_count":
        return schema.Vec(schema.ColumnKind.INT, 2, (0, 0))
    if name == "shoot_semen_amount":
        return schema.Num(0)
    if type(default) is bool:
        return schema.Bool(default)
    return schema.Int(cast(int, default))


SCHEMA_FIELDS: Mapping[str, schema.ColumnSpec] = (
    {
        name: _scalar_col(name, default)
        for name, default in SCALAR_DEFAULTS.items()
    }
    | {name: schema.Bag(core.EMPTY_DATA) for name in INT_ORGASM_DICTS}
    | {
        "plural_orgasm_set": schema.Vec(schema.ColumnKind.INT, None, ()),
        "orgasm_count": schema.Bag(core.EMPTY_DATA),
        "body_item": schema.Bag(core.EMPTY_DATA),
        "group_sex_body_template_dict": schema.Bag(None),
    }
)
""" h.state 的声明式字段规格 """


def _freeze(value: Any) -> core.JSON:
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(x) for x in value)
    if isinstance(value, dict):
        return {str(k): _freeze(v) for k, v in value.items()}
    return cast(core.JSON, value)


def _thaw(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_thaw(x) for x in value]
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    return value


def encode_end(end_time: Any) -> int | None:
    """将道具结束时刻编码为内核分钟数，无效时刻返回 None"""
    if not isinstance(end_time, datetime.datetime) or end_time.year <= 1:
        return None
    return game_time.minutes(end_time)


def decode_end(raw: Any) -> datetime.datetime | None:
    """将内核分钟数还原为游戏内 datetime，None 或 datetime 原样返回"""
    if raw is None or isinstance(raw, datetime.datetime):
        return raw
    return game_time.at(int(raw))


def body_item_name(item_idx: int) -> str:
    """按身体道具编号查找静态显示名称，找不到时返回空串"""
    cfg = game_config.config_body_item.get(item_idx)
    if cfg is not None and cfg.item_id in game_config.config_item:
        return game_config.config_item[cfg.item_id].name
    return ""


def feel_state_ids() -> list[int]:
    """返回角色状态配置中全部快感类型（type == 0）的状态编号列表"""
    return game_config.config_character_state_type_data.get(0, [])


def encode(hs: game_type.BODY_H_STATE) -> dict[str, core.JSON]:
    """将 BODY_H_STATE 对象稀疏编码为可写入内核状态的字典"""
    out: dict[str, core.JSON] = {}
    for name, default in SCALAR_DEFAULTS.items():
        val = getattr(hs, name, default)
        if name == "condom_count":
            val = tuple(val) if isinstance(val, (list, tuple)) else (0, 0)
        if val != default or type(val) is not type(default):
            out[name] = cast(core.JSON, val)
    plural = getattr(hs, "plural_orgasm_set", None)
    if plural:
        out["plural_orgasm_set"] = tuple(sorted(plural))
    for dname in INT_ORGASM_DICTS:
        raw_d = getattr(hs, dname, None)
        if is_mapping(raw_d):
            kept = {str(k): v for k, v in raw_d.items() if v}
            if kept:
                out[dname] = kept
    oc = getattr(hs, "orgasm_count", None)
    if is_mapping(oc):
        kept_oc: dict[str, core.JSON] = {
            str(k): (v[0], v[1])
            for k, v in oc.items()
            if isinstance(v, (list, tuple))
            and len(v) >= 2
            and (v[0], v[1]) != (0, 0)
        }
        if kept_oc:
            out["orgasm_count"] = kept_oc
    bi = getattr(hs, "body_item", None)
    if is_mapping(bi):
        kept_bi: dict[str, core.JSON] = {}
        for k, entry in bi.items():
            if isinstance(entry, (list, tuple)) and len(entry) >= 3:
                active, end_enc = bool(entry[1]), encode_end(entry[2])
                if active or end_enc is not None:
                    kept_bi[str(k)] = (active, end_enc)
        if kept_bi:
            out["body_item"] = kept_bi
    tpl = getattr(hs, "group_sex_body_template_dict", None)
    if is_mapping(tpl):
        frozen_tpl = _freeze(tpl)
        if frozen_tpl != _DEFAULT_TEMPLATE_FROZEN:
            out["group_sex_body_template_dict"] = frozen_tpl
    return out


def _decode_group_sex_template(raw: Any) -> dict[str, Any]:
    """按固定侧序（A/B）与固定部位序（_PARTS）还原群交模板字典"""
    if not is_mapping(raw):
        return cast(dict[str, Any], _thaw(raw))
    side_order = ("A", "B")
    ordered_sides = [s for s in side_order if s in raw] + sorted(
        s for s in raw if s not in side_order
    )
    out: dict[str, Any] = {}
    for side in ordered_sides:
        entry = raw[side]
        if (
            isinstance(entry, (list, tuple))
            and len(entry) >= 1
            and is_mapping(entry[0])
        ):
            parts_raw = entry[0]
            ordered_parts = [p for p in _PARTS if p in parts_raw] + sorted(
                p for p in parts_raw if p not in _PARTS
            )
            parts = {p: _thaw(parts_raw[p]) for p in ordered_parts}
            out[side] = [parts, *(_thaw(x) for x in entry[1:])]
        else:
            out[side] = _thaw(entry)
    return out


def fill_feel_defaults(hs: game_type.BODY_H_STATE) -> None:
    feel_ids = feel_state_ids()
    for name in INT_ORGASM_DICTS:
        setattr(hs, name, dict.fromkeys(feel_ids, 0) | getattr(hs, name))
    hs.orgasm_count = {sid: [0, 0] for sid in feel_ids} | hs.orgasm_count


def decode(
    raw: Mapping[str, Any], *, sparse: bool = False
) -> game_type.BODY_H_STATE:
    """将内核存储的稀疏 H 状态映射解码为完整的 BODY_H_STATE 对象"""
    hs = game_type.BODY_H_STATE()
    for name in SCALAR_DEFAULTS:
        if name in raw:
            val = raw[name]
            setattr(hs, name, list(val) if name == "condom_count" else val)
    if "plural_orgasm_set" in raw:
        hs.plural_orgasm_set = {*raw["plural_orgasm_set"]}
    for dname in INT_ORGASM_DICTS:
        stored_d = raw.get(dname, {})
        if is_mapping(stored_d):
            setattr(hs, dname, {int(k): v for k, v in stored_d.items()})
    stored_oc = raw.get("orgasm_count", {})
    if is_mapping(stored_oc):
        for k, v in stored_oc.items():
            hs.orgasm_count[int(k)] = [v[0], v[1]]
    if not sparse:
        fill_feel_defaults(hs)
    bi_out: dict[int, list[Any]] = {
        idx: [body_item_name(idx), False, None]
        for idx in game_config.config_body_item
    }
    stored_bi = raw.get("body_item", {})
    if is_mapping(stored_bi):
        for k, v in stored_bi.items():
            idx = int(k)
            bi_out[idx] = [body_item_name(idx), bool(v[0]), decode_end(v[1])]
    hs.body_item = bi_out
    if "group_sex_body_template_dict" in raw:
        hs.group_sex_body_template_dict = _decode_group_sex_template(
            raw["group_sex_body_template_dict"]
        )
    return hs
