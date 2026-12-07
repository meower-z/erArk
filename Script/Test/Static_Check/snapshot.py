# -*- coding: UTF-8 -*-
"""
静态检查系统 - 全局状态快照序列化
支持从不可变 GameState 或当前全局状态提取涉事角色身份与场景快照并转为 JSON 字符串，
供检查失败时随日志一并落盘。
"""

from __future__ import annotations

import dataclasses
import datetime
import json
from typing import TYPE_CHECKING

from Script.Core import constant
from Script.Modules.domains import identity, scene_state
from .context import CheckContext

if TYPE_CHECKING:
    from typing import Any
    from Script.Kernel import core

MAX_DEPTH = 15
MAX_SNAPSHOT_CHARACTERS = 30


def _to_json_safe(value: object, depth: int, visited: set) -> Any:
    """递归地将任意 Python 对象转换为 JSON 可序列化结构，超深或成环时以 repr 兜底。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime.datetime) or isinstance(value, datetime.date):
        return value.isoformat()
    if depth >= MAX_DEPTH:
        try:
            return repr(value)
        except Exception:
            return "<不可repr对象>"
    obj_id = id(value)
    if obj_id in visited:
        return f"<循环引用: {type(value).__name__}>"
    if isinstance(value, dict):
        visited = visited | {obj_id}
        result = {}
        for k, v in value.items():
            try:
                safe_key = k if isinstance(k, str) else repr(k)
                result[safe_key] = _to_json_safe(v, depth + 1, visited)
            except Exception as e:
                result[repr(k)] = f"<转换失败: {e}>"
        return result
    if isinstance(value, (set, frozenset, tuple, list)):
        visited = visited | {obj_id}
        try:
            items = list(value)
            if isinstance(value, (set, frozenset)):
                try:
                    items = sorted(items)
                except TypeError:
                    pass
            return [_to_json_safe(item, depth + 1, visited) for item in items]
        except Exception as e:
            return f"<转换失败: {e}>"
    if hasattr(value, "__dict__"):
        visited = visited | {obj_id}
        try:
            return _to_json_safe(vars(value), depth + 1, visited)
        except Exception as e:
            try:
                return repr(value)
            except Exception:
                return f"<不可repr对象: {e}>"
    try:
        return repr(value)
    except Exception:
        return "<不可repr对象>"


def _scene_snapshot(
    game: core.GameState | None = None,
) -> dict[str, dict[str, Any]]:
    """按 constant.scene_data 顺序构造有在场角色或门锁非 0 的场景快照字典。"""
    if game is not None:
        ctx = CheckContext(game)
        doors = ctx.scene_closed
        scenes = {}
        for path in constant.scene_data:
            people = ctx.room_occupants(path)
            if people or path in doors:
                scenes[path] = {
                    "character_list": list(people),
                    "close_flag": doors.get(path, 0),
                }
        return scenes
    doors = scene_state.closed()
    scenes = {}
    for path in constant.scene_data:
        people = scene_state.occupants(path)
        if people or path in doors:
            scenes[path] = {
                "character_list": list(people),
                "close_flag": doors.get(path, 0),
            }
    return scenes


def build_snapshot(
    involved_character_ids: list[int] | set[int] | None = None,
    *,
    game: core.GameState | None = None,
) -> dict:
    """
    构造涉事角色身份与场景快照字典；传入 game 时纯只读访问该不可变快照，不触碰全局状态。
    """
    snapshot: dict[str, Any] = {}
    if game is not None:
        ctx = CheckContext(game)
        all_ids = ctx.all_cids
        if involved_character_ids is None:
            dumped_ids = list(all_ids)
        else:
            keep_ids = sorted(
                (set(involved_character_ids) | {0}) & set(ctx.identity_set)
            )
            dumped_ids = keep_ids[:MAX_SNAPSHOT_CHARACTERS]
            snapshot[f"{identity.KEY}_omitted"] = (
                f"共{len(all_ids)}个角色，涉事{len(keep_ids)}个，仅转储前{len(dumped_ids)}个{dumped_ids}，"
                f"未转储的涉事角色id={keep_ids[MAX_SNAPSHOT_CHARACTERS:]}"
            )
        dumped_records: dict[int, Any] = {}
        for cid in dumped_ids:
            one = ctx.identity_of(cid)
            if one is not None:
                dumped_records[cid] = dataclasses.asdict(one)
        snapshot[identity.KEY] = _to_json_safe(dumped_records, 0, set())
    else:
        table = identity.table()
        if involved_character_ids is None:
            dumped_ids = list(table)
        else:
            keep_ids = sorted((set(involved_character_ids) | {0}) & set(table))
            dumped_ids = keep_ids[:MAX_SNAPSHOT_CHARACTERS]
            snapshot[f"{identity.KEY}_omitted"] = (
                f"共{len(table)}个角色，涉事{len(keep_ids)}个，仅转储前{len(dumped_ids)}个{dumped_ids}，"
                f"未转储的涉事角色id={keep_ids[MAX_SNAPSHOT_CHARACTERS:]}"
            )
        snapshot[identity.KEY] = _to_json_safe(
            {cid: dataclasses.asdict(table[cid]) for cid in dumped_ids},
            0,
            set(),
        )
    try:
        snapshot["scene_data"] = _scene_snapshot(game)
    except Exception as e:
        snapshot["scene_data"] = f"<字段快照失败: {e}>"
    return snapshot


def _json_default_fallback(obj: object) -> str:
    """json.dumps 的 default 兜底函数。"""
    try:
        return repr(obj)
    except Exception:
        return "<不可序列化对象>"


def dump_snapshot_json(
    involved_character_ids: list[int] | set[int] | None = None,
    *,
    game: core.GameState | None = None,
) -> str:
    """构造状态快照并序列化为紧凑的单行 JSON 字符串（保留中文可读性）。"""
    snapshot = build_snapshot(involved_character_ids, game=game)
    try:
        return json.dumps(
            snapshot, ensure_ascii=False, default=_json_default_fallback
        )
    except Exception as e:
        return f"<快照序列化失败: {e}>"
