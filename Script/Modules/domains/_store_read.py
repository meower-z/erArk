from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, cast

from Script.Kernel import core, world_access
from Script.Kernel.journal import MissingType
from Script.Kernel.world_access import StateView, reader

OFFSTAGE = "roster.offstage"
""" 不在活跃角色表里的角色持久化数据停放表：角色键 -> 持久化数据映射 """


def has_character(who: str, game: StateView | None = None) -> bool:
    """判断角色键是否存在于活跃角色集合中"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        return cast(Any, view).has_character(who)
    return who in view.characters


def character_keys(game: StateView | None = None) -> Iterable[str]:
    """返回活跃角色键的确定性只读序列或映射视图"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        return cast(Iterable[str], cast(Any, view).character_keys())
    return view.characters


def _offstage_table(view: core.WorldReader) -> Mapping[str, Any] | None:
    w = cast(Any, view)
    if not w.has_table(None, OFFSTAGE):
        return None
    raw = w.get_table(None, OFFSTAGE)
    return raw if isinstance(raw, Mapping) else None


def _offstage_entry(
    view: core.WorldReader, who: str
) -> Mapping[str, Any] | None:
    offstage = _offstage_table(view)
    entry = offstage.get(who) if offstage is not None else None
    return entry if isinstance(entry, Mapping) else None


def _offstage_get(
    view: core.WorldReader, who: str, key: str, default: core.JSON = None
) -> core.JSON:
    entry = _offstage_entry(view, who)
    return (
        cast(core.JSON, entry.get(key, default))
        if entry is not None
        else default
    )


def has_table(who: str | None, key: str, game: StateView | None = None) -> bool:
    """判断全局、活跃角色或离场停放表是否显式存有指定表键"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        w = cast(Any, view)
        if who is None or w.has_character(who):
            return bool(w.has_table(who, key))
        entry = _offstage_entry(view, who)
        return entry is not None and key in entry
    if who is None:
        return key in view.data
    if (char := view.characters.get(who)) is not None:
        return key in char.data
    raw_off = view.data.get(OFFSTAGE)
    entry = raw_off.get(who) if isinstance(raw_off, Mapping) else None
    return isinstance(entry, Mapping) and key in entry


def stored_value(
    who: str | None, key: str, game: StateView | None = None
) -> core.JSON:
    """读取全局、活跃角色或离场停放表的原始存值，缺失返回 None"""
    view = reader(game)
    if type(view) is core.World:
        value = world_access.stored_value(view, who, key)
        if isinstance(value, MissingType):
            return _offstage_get(view, cast(str, who), key)
        return value
    if isinstance(view, core.WorldReader):
        w = cast(Any, view)
        if who is None:
            return w.get_table(None, key) if w.has_table(None, key) else None
        if w.has_character(who):
            return w.get_table(who, key) if w.has_table(who, key) else None
        return _offstage_get(view, who, key)
    if who is None:
        return view.data.get(key)
    char = view.characters.get(who)
    if char is not None:
        return char.data.get(key)
    raw_off = view.data.get(OFFSTAGE)
    if not isinstance(raw_off, Mapping):
        return None
    entry = raw_off.get(who)
    return (
        cast(core.JSON, entry.get(key)) if isinstance(entry, Mapping) else None
    )


def get_field(
    who: str | None,
    key: str,
    field: str,
    default: core.JSON,
    game: StateView | None = None,
) -> core.JSON:
    """按列直读结构体单字段（离场角色与冷快照回退映射读取，缺失返回 default）"""
    view = reader(game)
    if type(view) is core.World:
        value = world_access.get_field(view, who, key, field, default)
        if not isinstance(value, MissingType):
            return value
    if isinstance(view, core.WorldReader):
        w = cast(Any, view)
        if who is None or w.has_character(who):
            try:
                return cast(core.JSON, w.get_struct_field(who, key, field))
            except KeyError:
                return default
        raw = _offstage_get(view, who, key)
    else:
        raw = stored_value(who, key, view)
    return (
        cast(core.JSON, raw.get(field, default))
        if isinstance(raw, Mapping)
        else default
    )
