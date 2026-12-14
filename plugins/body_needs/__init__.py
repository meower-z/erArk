from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from Script.Kernel import contract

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

KEYS: Mapping[str, str] = MappingProxyType(
    {name: fld.key for name, fld in _FIELD_MAP.items()}
)
""" 生理需求字段名到 World 平铺表键名的只读映射 """


def _read(
    view: contract.BaseView, field: contract.CharacterField, who: str
) -> int:
    raw = view.get(field, who)
    return raw if type(raw) is int else 0


def hit(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_HIT, who)


def hit_max(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_HIT_MAX, who)


def mana(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_MANA, who)


def mana_max(view: contract.BaseView, who: str) -> int:
    return _read(view, _NEED_MANA_MAX, who)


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
        ctx.delete_legacy_fields(LEGACY_TABLE_KEY, _FIELD_MAP, who)


__all__ = (
    "KEYS",
    "LEGACY_TABLE_KEY",
    "PLUGIN",
    "hit",
    "hit_max",
    "mana",
    "mana_max",
    "migrate_legacy_save",
)
