"""
步级比对键名迁移投影配置
========================
声明处于键迁移期的标量键到旧结构体子键的投影规则，使 step_oracle_digest 保持通用。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class StructFieldProjection:
    """单个角色标量键投影回旧结构体子键的声明"""

    source_key: str
    struct_key: str
    field_name: str
    default_value: int
    fallback_struct: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class PluginProjection:
    characters: tuple[StructFieldProjection, ...] = ()
    legacy_globals: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None


OFFSTAGE_KEY = "roster.offstage"

_HUNGER_FIELDS = (
    StructFieldProjection(
        source_key="hunger.level",
        struct_key="body.needs",
        field_name="hunger",
        default_value=2_400_000,
        fallback_struct={
            "tired": 0,
            "hunger": 2_400_000,
            "urine": 0,
            "milk": 0,
            "hit": 0,
            "hit_max": 0,
            "mana": 0,
            "mana_max": 0,
            "sanity": 0,
            "sanity_max": 0,
            "angry": 0,
            "sleep": 0,
            "desire": 0,
            "drunk": 0,
        },
    ),
)

PLUGIN_PROJECTIONS = {
    "hunger": PluginProjection(characters=_HUNGER_FIELDS),
}

CHARACTER_PROJECTIONS = tuple(
    rule
    for projection in PLUGIN_PROJECTIONS.values()
    for rule in projection.characters
)


def _apply_struct_projection(
    data: dict[Any, Any], rule: StructFieldProjection
) -> bool:
    """将单条迁移投影应用到可变角色映射，混合态不丢弃源键以避免遮盖不一致"""
    has_source = rule.source_key in data
    raw_struct = data.get(rule.struct_key)
    struct_is_map = isinstance(raw_struct, Mapping)
    struct_has_field = struct_is_map and rule.field_name in raw_struct
    if has_source and struct_has_field:
        return False
    if struct_is_map and not struct_has_field:
        assert isinstance(raw_struct, Mapping)
        val = data.pop(rule.source_key) if has_source else rule.default_value
        projected = dict(raw_struct)
        projected[rule.field_name] = val
        data[rule.struct_key] = projected
        return True
    if rule.struct_key not in data and has_source:
        val = data.pop(rule.source_key)
        if val != rule.default_value:
            projected = dict(rule.fallback_struct)
            projected[rule.field_name] = val
            data[rule.struct_key] = projected
        return True
    return False


def project_char_mapping(data: Mapping[Any, Any]) -> Mapping[Any, Any]:
    """按声明的迁移投影表规整角色映射，保持迁移前后摘要与差分一致"""
    if not CHARACTER_PROJECTIONS:
        return data
    out: dict[Any, Any] | None = None
    for rule in CHARACTER_PROJECTIONS:
        target = data if out is None else out
        has_source = rule.source_key in target
        raw_struct = target.get(rule.struct_key)
        needs_proj = (
            isinstance(raw_struct, Mapping)
            and rule.field_name not in raw_struct
        ) or (has_source and rule.struct_key not in target)
        if not needs_proj:
            continue
        if out is None:
            out = dict(data)
        _apply_struct_projection(out, rule)
    return data if out is None else out


def project_global_mapping(data: Mapping[Any, Any]) -> Mapping[Any, Any]:
    """对全局数据中的离场角色条目应用与在编角色一致的键名投影"""
    raw_offstage = data.get(OFFSTAGE_KEY)
    if not isinstance(raw_offstage, Mapping):
        return data
    changed = False
    projected_off: dict[Any, Any] = {}
    for who, entry in raw_offstage.items():
        if isinstance(entry, Mapping):
            mapped = project_char_mapping(entry)
            if mapped is not entry:
                changed = True
            projected_off[who] = mapped
        else:
            projected_off[who] = entry
    if not changed:
        return data
    out = dict(data)
    out[OFFSTAGE_KEY] = projected_off
    return out
