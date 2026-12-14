from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal

from Script.Kernel import contract

type StatName = Literal[
    "tired",
    "urine",
    "milk",
    "hit",
    "hit_max",
    "mana",
    "mana_max",
    "sanity",
    "sanity_max",
    "angry",
    "sleep",
    "desire",
    "drunk",
]

LEGACY_TABLE_KEY: str = "body.needs"
""" 旧存档中存放打包生理需求字典的表键名 """

PLUGIN = contract.Plugin("body_needs")
""" 角色生理需求平铺字段插件契约声明对象 """

_NEED_TIRED: contract.CharacterField = PLUGIN.character_field(
    "tired", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_URINE: contract.CharacterField = PLUGIN.character_field(
    "urine", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_MILK: contract.CharacterField = PLUGIN.character_field(
    "milk", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_HIT: contract.CharacterField = PLUGIN.character_field(
    "hit", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_HIT_MAX: contract.CharacterField = PLUGIN.character_field(
    "hit_max", contract.ValueKind.INT, 0
)
_NEED_MANA: contract.CharacterField = PLUGIN.character_field(
    "mana", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_MANA_MAX: contract.CharacterField = PLUGIN.character_field(
    "mana_max", contract.ValueKind.INT, 0
)
_NEED_SANITY: contract.CharacterField = PLUGIN.character_field(
    "sanity", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_SANITY_MAX: contract.CharacterField = PLUGIN.character_field(
    "sanity_max", contract.ValueKind.INT, 0
)
_NEED_ANGRY: contract.CharacterField = PLUGIN.character_field(
    "angry", contract.ValueKind.INT, 0
)
_NEED_SLEEP: contract.CharacterField = PLUGIN.character_field(
    "sleep", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)
_NEED_DESIRE: contract.CharacterField = PLUGIN.character_field(
    "desire", contract.ValueKind.INT, 0
)
_NEED_DRUNK: contract.CharacterField = PLUGIN.character_field(
    "drunk", contract.ValueKind.NUM, 0, scale=contract.NUM_SCALE
)

_FIELD_MAP: dict[str, contract.CharacterField] = {
    "tired": _NEED_TIRED,
    "urine": _NEED_URINE,
    "milk": _NEED_MILK,
    "hit": _NEED_HIT,
    "hit_max": _NEED_HIT_MAX,
    "mana": _NEED_MANA,
    "mana_max": _NEED_MANA_MAX,
    "sanity": _NEED_SANITY,
    "sanity_max": _NEED_SANITY_MAX,
    "angry": _NEED_ANGRY,
    "sleep": _NEED_SLEEP,
    "desire": _NEED_DESIRE,
    "drunk": _NEED_DRUNK,
}

STAT_NAMES: tuple[str, ...] = tuple(_FIELD_MAP)
""" 本插件声明的全部 13 项生理需求字段名 """

NUM_STATS: frozenset[str] = frozenset(
    ("tired", "urine", "milk", "hit", "mana", "sanity", "sleep", "drunk")
)
""" 按四位定点整数缩放存储的连续字段名集合 """

INT_STATS: frozenset[str] = frozenset(
    ("hit_max", "mana_max", "sanity_max", "angry", "desire")
)
""" 未缩放整数字段名集合 """

KEYS: Mapping[str, str] = MappingProxyType(
    {name: fld.key for name, fld in _FIELD_MAP.items()}
)
""" 生理需求字段名到 World 平铺表键名的只读映射 """


def _read(
    view: contract.BaseView, field: contract.CharacterField, who: str
) -> int:
    raw = view.get(field, who)
    return raw if type(raw) is int else 0


def get(view: contract.BaseView, who: str, stat: str) -> int:
    """从只读契约视图按字段名读取角色单一项生理需求"""
    return _read(view, _FIELD_MAP[stat], who)


def tired(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_TIRED, who)


def urine(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_URINE, who)


def milk(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_MILK, who)


def hit(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_HIT, who)


def hit_max(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_HIT_MAX, who)


def mana(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_MANA, who)


def mana_max(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_MANA_MAX, who)


def sanity(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_SANITY, who)


def sanity_max(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_SANITY_MAX, who)


def angry(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_ANGRY, who)


def sleep(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_SLEEP, who)


def desire(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_DESIRE, who)


def drunk(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_DRUNK, who)


def set_stat(
    handle: contract.WriteHandle, who: str, stat: str, value: int
) -> None:
    """按字段名即时写入角色单一项生理需求"""
    handle.set(_FIELD_MAP[stat], value, who)


def add_stat(
    handle: contract.WriteHandle,
    who: str,
    stat: str,
    delta: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> None:
    """按字段名累加并按可选上下界夹紧写入角色生理需求"""
    field = _FIELD_MAP[stat]
    value = _read(handle, field, who) + delta
    if max_value is not None and value > max_value:
        value = max_value
    if min_value is not None and value < min_value:
        value = min_value
    handle.set(field, value, who)


def set_tired(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_TIRED, value, who)


def set_urine(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_URINE, value, who)


def set_milk(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_MILK, value, who)


def set_hit(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_HIT, value, who)


def set_hit_max(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_HIT_MAX, value, who)


def set_mana(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_MANA, value, who)


def set_mana_max(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_MANA_MAX, value, who)


def set_sanity(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_SANITY, value, who)


def set_sanity_max(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_SANITY_MAX, value, who)


def set_angry(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_ANGRY, value, who)


def set_sleep(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_SLEEP, value, who)


def set_desire(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_DESIRE, value, who)


def set_drunk(handle: contract.WriteHandle, who: str, value: int) -> None:
    handle.set(_NEED_DRUNK, value, who)


def migrate_legacy_save(ctx: Any) -> None:
    """将旧存档中打包的 body.needs 13 项生理需求一次性拆平写入对应独立字段并清理已认领子键"""
    for who in ctx.characters():
        raw = ctx.get_legacy(LEGACY_TABLE_KEY, who)
        if not isinstance(raw, Mapping):
            continue
        for stat, field in _FIELD_MAP.items():
            if stat not in raw or ctx.has_field(field, who):
                continue
            val = raw[stat]
            if type(val) is int and val != 0:
                ctx.set_field(field, val, who)
        ctx.delete_legacy_fields(LEGACY_TABLE_KEY, STAT_NAMES, who)


__all__ = (
    "INT_STATS",
    "KEYS",
    "LEGACY_TABLE_KEY",
    "NUM_STATS",
    "PLUGIN",
    "STAT_NAMES",
    "StatName",
    "add_stat",
    "angry",
    "desire",
    "drunk",
    "get",
    "hit",
    "hit_max",
    "mana",
    "mana_max",
    "migrate_legacy_save",
    "milk",
    "sanity",
    "sanity_max",
    "set_angry",
    "set_desire",
    "set_drunk",
    "set_hit",
    "set_hit_max",
    "set_mana",
    "set_mana_max",
    "set_milk",
    "set_sanity",
    "set_sanity_max",
    "set_sleep",
    "set_stat",
    "set_tired",
    "set_urine",
    "sleep",
    "tired",
    "urine",
)
