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
    sparse: bool = False


@dataclass(frozen=True, slots=True)
class PluginProjection:
    characters: tuple[StructFieldProjection, ...] = ()
    legacy_globals: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None


OFFSTAGE_KEY = "roster.offstage"

_NEEDS_FALLBACK: Mapping[str, int] = {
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
}

_BODY_NEEDS_NAMES: tuple[str, ...] = (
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
)

_HUNGER_FIELDS = (
    StructFieldProjection(
        source_key="hunger.level",
        struct_key="body.needs",
        field_name="hunger",
        default_value=2_400_000,
        fallback_struct=_NEEDS_FALLBACK,
    ),
    StructFieldProjection(
        source_key="hunger.eat_phase",
        struct_key="chara.flags",
        field_name="eat_food",
        default_value=0,
        fallback_struct={},
        sparse=True,
    ),
)

ACTION_FIELD_PROJECTIONS: Mapping[str, str] = {
    "hunger.eat_phase": "sp_flag.eat_food",
}

_BODY_NEEDS_FIELDS = tuple(
    StructFieldProjection(
        source_key=f"body_needs.{name}",
        struct_key="body.needs",
        field_name=name,
        default_value=0,
        fallback_struct=_NEEDS_FALLBACK,
    )
    for name in _BODY_NEEDS_NAMES
)

DINING_HALL_KEY = "base.dining_hall"
CANTEEN_ITEMS_KEY = "canteen.items"
CANTEEN_SOLD_OUT_KEY = "canteen.sold_out"
_FOOD_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "quality",
    "maker",
    "recipe",
    "special_seasoning",
    "special_seasoning_amount",
    "milk_ml",
    "urine_ml",
)


def dining_hall(
    items: Mapping[str, Any] | None, sold_out: Mapping[str, Any] | None
) -> dict[str, dict[str, dict[str, Any]]]:
    """将食堂扁平映射 canteen.items 与 canteen.sold_out 还原为旧嵌套货架结构。"""
    hall: dict[str, dict[str, dict[str, Any]]] = {
        shelf: {} for shelf in sold_out or {}
    }
    for uid, item in (items or {}).items():
        hall.setdefault(item[0], {})[uid] = dict(
            zip(_FOOD_FIELDS, item[1:], strict=True)
        )
    return hall


def _canteen_legacy_globals(fields: Mapping[str, Any]) -> dict[str, Any]:
    """将全局表中的食堂插件键投影回旧键 base.dining_hall。"""
    hall = dining_hall(
        fields.get(CANTEEN_ITEMS_KEY), fields.get(CANTEEN_SOLD_OUT_KEY)
    )
    return {DINING_HALL_KEY: hall} if hall else {}


BOOKMARKS_KEY = "map.bookmarks"
"""旧版收藏地点全局键"""
MAP_BOOKMARKS_KEY = "map_bookmarks.places"
"""地图收藏插件的全局字段键"""


def _bookmarks_legacy_globals(fields: Mapping[str, Any]) -> dict[str, Any]:
    """将 map_bookmarks.places 投影回旧键 map.bookmarks 供步进对照比较"""
    places = fields.get(MAP_BOOKMARKS_KEY)
    return {BOOKMARKS_KEY: places} if places else {}


ACHIEVEMENT_KEY = "world.achievement"
"""旧版成就全局键"""
ACHIEVEMENTS_PREFIX = "achievements."
"""蚀刻章插件字段键前缀"""


def _achievements_legacy_globals(fields: Mapping[str, Any]) -> dict[str, Any]:
    """将蚀刻章插件字段投影为旧版 world.achievement 字典，供 step_oracle 对比"""
    from Script.Modules.domains import achievement

    prefix = len(ACHIEVEMENTS_PREFIX)
    owned = {
        key[prefix:]: dict(value) if isinstance(value, Mapping) else value
        for key, value in fields.items()
        if key.startswith(ACHIEVEMENTS_PREFIX)
    }
    if not owned:
        return {}
    return {ACHIEVEMENT_KEY: {**achievement.DEFAULT, **owned}}


PLUGIN_PROJECTIONS = {
    "hunger": PluginProjection(characters=_HUNGER_FIELDS),
    "body_needs": PluginProjection(characters=_BODY_NEEDS_FIELDS),
    "canteen": PluginProjection(legacy_globals=_canteen_legacy_globals),
    "map_bookmarks": PluginProjection(legacy_globals=_bookmarks_legacy_globals),
    "achievements": PluginProjection(
        legacy_globals=_achievements_legacy_globals
    ),
}

CHARACTER_PROJECTIONS = tuple(
    rule
    for projection in PLUGIN_PROJECTIONS.values()
    for rule in projection.characters
)


def _group_by_struct(
    rules: tuple[StructFieldProjection, ...],
) -> tuple[tuple[str, tuple[StructFieldProjection, ...]], ...]:
    grouped: dict[str, list[StructFieldProjection]] = {}
    for rule in rules:
        grouped.setdefault(rule.struct_key, []).append(rule)
    return tuple((k, tuple(v)) for k, v in grouped.items())


_STRUCT_GROUPS = _group_by_struct(CHARACTER_PROJECTIONS)


def _apply_struct_group(
    data: dict[Any, Any],
    struct_key: str,
    rules: tuple[StructFieldProjection, ...],
) -> bool:
    raw_struct = data.get(struct_key)
    struct_is_map = isinstance(raw_struct, Mapping)
    if rules[0].sparse:
        if struct_is_map:
            assert isinstance(raw_struct, Mapping)
            projected: dict[str, Any] | None = None
            changed = False
            for rule in rules:
                if rule.field_name in raw_struct or rule.source_key not in data:
                    continue
                val = data.pop(rule.source_key)
                changed = True
                if val != rule.default_value:
                    if projected is None:
                        projected = dict(raw_struct)
                    projected[rule.field_name] = val
            if projected is not None:
                data[struct_key] = projected
            return changed
        if struct_key not in data and any(
            rule.source_key in data for rule in rules
        ):
            projected = {}
            for rule in rules:
                if rule.source_key in data:
                    val = data.pop(rule.source_key)
                    if val != rule.default_value:
                        projected[rule.field_name] = val
            data[struct_key] = projected
            return True
        return False
    if struct_is_map:
        assert isinstance(raw_struct, Mapping)
        projected = None
        for rule in rules:
            has_source = rule.source_key in data
            if rule.field_name in raw_struct:
                continue
            if projected is None:
                projected = dict(raw_struct)
            projected[rule.field_name] = (
                data.pop(rule.source_key) if has_source else rule.default_value
            )
        if projected is not None:
            data[struct_key] = projected
            return True
        return False
    if struct_key not in data and any(
        rule.source_key in data for rule in rules
    ):
        projected = dict(rules[0].fallback_struct)
        for rule in rules:
            if rule.source_key in data:
                projected[rule.field_name] = data.pop(rule.source_key)
        if projected != rules[0].fallback_struct:
            data[struct_key] = projected
        return True
    return False


def project_char_mapping(data: Mapping[Any, Any]) -> Mapping[Any, Any]:
    """按声明的迁移投影表规整角色映射，保持迁移前后摘要与差分一致"""
    if not _STRUCT_GROUPS:
        return data
    out: dict[Any, Any] | None = None
    for struct_key, rules in _STRUCT_GROUPS:
        target = data if out is None else out
        raw_struct = target.get(struct_key)
        if rules[0].sparse:
            needs_proj = any(
                rule.source_key in target
                and (
                    not isinstance(raw_struct, Mapping)
                    or rule.field_name not in raw_struct
                )
                for rule in rules
            )
        elif isinstance(raw_struct, Mapping):
            needs_proj = any(
                rule.field_name not in raw_struct for rule in rules
            )
        else:
            needs_proj = struct_key not in target and any(
                rule.source_key in target for rule in rules
            )
        if not needs_proj:
            continue
        if out is None:
            out = dict(data)
        _apply_struct_group(out, struct_key, rules)
    return data if out is None else out


def project_action_data(action_data: Any) -> Any:
    """将行动意图 fields 中已迁移的插件字段路径投影回旧路径，保持步级轨迹一致"""
    if not isinstance(action_data, Mapping):
        return action_data
    raw_fields = action_data.get("fields")
    if not isinstance(raw_fields, Mapping) or not any(
        key in raw_fields for key in ACTION_FIELD_PROJECTIONS
    ):
        return action_data
    out = dict(action_data)
    out["fields"] = {
        ACTION_FIELD_PROJECTIONS.get(k, k): v for k, v in raw_fields.items()
    }
    return out


def _project_plugin_globals(data: Mapping[Any, Any]) -> Mapping[Any, Any]:
    out: dict[Any, Any] | None = None
    for plugin_id, projection in PLUGIN_PROJECTIONS.items():
        if projection.legacy_globals is None:
            continue
        prefix = f"{plugin_id}."
        owned = {
            k: v
            for k, v in data.items()
            if isinstance(k, str) and k.startswith(prefix)
        }
        if not owned:
            continue
        if out is None:
            out = dict(data)
        for key in owned:
            del out[key]
        out.update(projection.legacy_globals(owned))
    return data if out is None else out


def project_global_mapping(data: Mapping[Any, Any]) -> Mapping[Any, Any]:
    """投影全局映射中的插件键与离场角色键名，保持迁移前后摘要一致。"""
    data = _project_plugin_globals(data)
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
