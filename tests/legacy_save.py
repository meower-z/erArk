# -*- coding: UTF-8 -*-
"""
读档测试用的旧存档构造辅助
==========================
old(name, **attrs) 构造按 Script.Core.game_type.<name>（Cache、Character 或 Rhodes_Island）序列化的替身对象；
write_cache 与 write_head 分别写出旧槽位的文件 "1" 与 "0"，write_state 写出旧槽位的文件 "2"，
to_legacy 把一个 save.json 槽位转换成指定版本的旧槽位。
"""

import contextlib
from fractions import Fraction
import json
import os
import pickle
from collections.abc import Iterator, Mapping
from typing import Any
from unittest import mock

from Script.Core import game_type, num
from Script.Modules.domains import _store
from Script.Modules.save_load import index, kernel_state, kernel_values
from Script.Modules.save_load import migrate_fixed_point
from tests.step_oracle_projections import (
    PLUGIN_PROJECTIONS,
    StructFieldProjection,
)

NAMES = ("Cache", "Character", "Rhodes_Island")
""" 旧存档替身类的类名列表 """


def _stand_in(name: str) -> type:
    return type(
        name, (), {"__module__": game_type.__name__, "__qualname__": name}
    )


STAND_INS = {name: _stand_in(name) for name in NAMES}
""" 类名到挂在 Script.Core.game_type 命名空间下的替身类映射 """


@contextlib.contextmanager
def old_classes() -> Iterator[None]:
    """上下文打开期间把替身类挂到 game_type 上，以便 pickle 按类名序列化"""
    with contextlib.ExitStack() as stack:
        for name, cls in STAND_INS.items():
            stack.enter_context(
                mock.patch.object(game_type, name, cls, create=True)
            )
        yield


def old(name: str, /, **attrs: Any) -> Any:
    """
    创建带 attrs 属性的替身对象
    Keyword arguments:
    name -- NAMES 中的类名
    attrs -- 写入对象的属性键值对
    Return arguments:
    Any -- 替身对象
    """
    obj = STAND_INS[name]()
    vars(obj).update(attrs)
    return obj


def dumps(value: object) -> bytes:
    """
    把 value 序列化为 pickle 字节串，替身类按 game_type 下的类名写出
    Keyword arguments:
    value -- 待序列化的值
    Return arguments:
    bytes -- pickle 字节串
    """
    with old_classes():
        return pickle.dumps(value)


def write_cache(save_id: str, cache: object) -> None:
    """
    写出旧存档槽位的文件 "1"
    Keyword arguments:
    save_id -- 存档id
    cache -- 缓存对象，通常由 old("Cache", ...) 构造
    """
    os.makedirs(index.path(save_id), exist_ok=True)
    with open(index.file(save_id, index.CACHE_FILE), "wb") as f:
        f.write(dumps(cache))


def write_head(save_id: str, head: Mapping[str, object]) -> None:
    """
    写出旧存档槽位的文件 "0"
    Keyword arguments:
    save_id -- 存档id
    head -- 存档头字段（版本 1 至 27 的旧槽位含 kernel_state.TOKEN）
    """
    os.makedirs(index.path(save_id), exist_ok=True)
    with open(index.file(save_id, index.HEAD_FILE), "wb") as f:
        f.write(dumps(dict(head)))


def write_state(save_id: str, data: Mapping[str, object]) -> None:
    """
    写出旧存档槽位的文件 "2"
    Keyword arguments:
    save_id -- 存档id
    data -- JSON 对象
    """
    os.makedirs(index.path(save_id), exist_ok=True)
    with open(
        index.file(save_id, kernel_state.LEGACY_FILE), "w", encoding="utf-8"
    ) as f:
        json.dump(data, f, ensure_ascii=False)


def _from_fp_json(raw: Any) -> Any:
    if type(raw) is not int:
        return raw
    if raw % num.SCALE == 0:
        return raw // num.SCALE
    frac = Fraction(raw, num.SCALE)
    return {kernel_values.FRAC: f"{frac.numerator}/{frac.denominator}"}


def _unscale_character_fixed_point(cdata: dict[str, Any]) -> None:
    raw_needs = cdata.get("body.needs")
    if isinstance(raw_needs, dict):
        for key in migrate_fixed_point._FP_NEEDS_KEYS:
            if key in raw_needs:
                raw_needs[key] = _from_fp_json(raw_needs[key])
    raw_meters = cdata.get("h.meters")
    if isinstance(raw_meters, dict):
        for key in migrate_fixed_point._FP_H_METERS_KEYS:
            if key in raw_meters:
                raw_meters[key] = _from_fp_json(raw_meters[key])
    raw_status = cdata.get("body.status")
    if isinstance(raw_status, dict):
        for key, val in raw_status.items():
            raw_status[key] = _from_fp_json(val)
    raw_ability = cdata.get("player.ability")
    if (
        isinstance(raw_ability, dict)
        and "today_sanity_point_cost" in raw_ability
    ):
        raw_ability["today_sanity_point_cost"] = _from_fp_json(
            raw_ability["today_sanity_point_cost"]
        )
    raw_dirty = cdata.get("body.dirty")
    if isinstance(raw_dirty, dict):
        if "absorbed_total_semen" in raw_dirty:
            raw_dirty["absorbed_total_semen"] = _from_fp_json(
                raw_dirty["absorbed_total_semen"]
            )
        body_semen = raw_dirty.get("body_semen")
        if isinstance(body_semen, dict):
            for entry in body_semen.values():
                if isinstance(entry, list) and len(entry) >= 3:
                    entry[0] = _from_fp_json(entry[0])
        semen_flow = raw_dirty.get("semen_flow")
        if isinstance(semen_flow, list):
            for flow in semen_flow:
                if not isinstance(flow, dict):
                    continue
                targets = flow.get("targets")
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if (
                        isinstance(target, dict)
                        and "remaining_volume" in target
                    ):
                        target["remaining_volume"] = _from_fp_json(
                            target["remaining_volume"]
                        )


def _dict_or_empty(raw: object) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _fold_character_fields(
    roster: dict[str, Any],
    rows: dict[str, Any],
    rules: tuple[StructFieldProjection, ...],
) -> None:
    for who, fields in rows.items():
        row = roster.get(who)
        if not isinstance(row, dict) or not isinstance(fields, dict):
            continue
        for rule in rules:
            if rule.source_key in fields:
                val = fields[rule.source_key]
                if rule.sparse and val == rule.default_value:
                    continue
                target = row.setdefault(rule.struct_key, {})
                if isinstance(target, dict):
                    target[rule.field_name] = val


def unscale_fixed_point_document(doc: dict[str, Any]) -> None:
    """将 v36+ 存档 JSON 中的定点数连续字段还原为 v35 以前的未缩放表示。"""
    data = _dict_or_empty(doc.get("data"))
    rosters = {
        "characters": {
            who: ch.get("data")
            for who, ch in _dict_or_empty(doc.get("characters")).items()
            if isinstance(ch, dict)
        },
        "offstage": _dict_or_empty(data.get(_store.OFFSTAGE)),
    }
    plugins = doc.get("plugins")
    if isinstance(plugins, dict):
        for plugin_id, projection in PLUGIN_PROJECTIONS.items():
            block = _dict_or_empty(plugins.pop(plugin_id, None))
            payload = _dict_or_empty(block.get("data"))
            global_fields = payload.get("global")
            if projection.legacy_globals and isinstance(global_fields, dict):
                data.update(projection.legacy_globals(global_fields))
            for scope, roster in rosters.items():
                _fold_character_fields(
                    roster,
                    _dict_or_empty(payload.get(scope)),
                    projection.characters,
                )
        if not plugins:
            del doc["plugins"]
    for roster in rosters.values():
        for row in roster.values():
            if isinstance(row, dict):
                _unscale_character_fixed_point(row)


def to_legacy(save_id: str, cache: object, version: int = 27) -> None:
    """
    把槽位的 save.json 转换为指定版本（1 至 27）的旧槽位：删除 save.json，
    带校验标记的存档头写为文件 "0"，cache 写为文件 "1"，带同标记与目标版本的状态写为文件 "2"
    Keyword arguments:
    save_id -- 存档id
    cache -- 缓存对象，通常由 old("Cache", ...) 构造
    version -- 写入文件 "2" 的版本号
    """
    data = index.document(save_id)
    head = index.head(save_id)
    os.remove(index.file(save_id, index.SAVE_FILE))
    token = "legacy-token"
    state = {key: value for key, value in data.items() if key != "head"}
    if (
        isinstance(state.get("version"), int)
        and state["version"] >= 36
        and version <= 35
    ):
        unscale_fixed_point_document(state)
    state.update({"version": version, kernel_state.TOKEN: token})
    write_head(save_id, {**head, kernel_state.TOKEN: token})
    write_cache(save_id, cache)
    write_state(save_id, state)
