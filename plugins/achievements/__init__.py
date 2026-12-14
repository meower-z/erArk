"""
蚀刻章可选玩法插件（plugins.achievements）
==========================================
通过强类型全局字段与全局映射表保存成就达成状态与累计记录，发布只读索引
achievements.state，登记写入效果 achievements.put 与查看指令 see_achievement，
并负责认领迁移旧存档键 world.achievement。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plugins import action_effect_registry, instruct_registry
from Script.Kernel import contract

LEGACY_KEY: str = "world.achievement"
"""旧版成就全局键"""
PUT_EFFECT_ID: str = "achievements.put"
"""写入单个成就字段的行动效果标识"""
SEE_INSTRUCT_ID: str = "see_achievement"
"""查看蚀刻章指令标识"""
SEE_PANEL_ID: int = 38
"""查看蚀刻章面板编号（对应 constant.Panel.SEE_ACHIEVEMENT）"""
COUNT_NAMES: tuple[str, ...] = (
    "field_commission_count",
    "equipment_repair_count",
    "equipment_maintenance_count",
    "time_stop_duration",
    "production_count",
    "harvest_count",
    "handle_official_business_count",
    "make_food_count",
    "gift_count",
    "health_check_count",
    "aromatherapy_count",
    "h_with_daughter_count",
)
"""整数字段成就计数名列表"""
LIST_NAMES: tuple[str, ...] = (
    "buy_item_count_list",
    "body_report_chara_count_list",
    "visited_nation_list",
)
"""整数列表字段名列表"""
RECORD_NAMES: tuple[str, ...] = (
    "hidden_sex_record",
    "exhibitionism_sex_record",
    "sleep_sex_record",
    "drunk_sex_record",
)
"""整数键值记录映射字段名列表"""

PLUGIN = contract.Plugin("achievements")
"""蚀刻章可选玩法插件契约声明"""

_INT = contract.ValueKind.INT
_FIELDS: dict[str, contract.GlobalField] = {
    **{name: PLUGIN.global_field(name, _INT, 0) for name in COUNT_NAMES},
    **{
        name: PLUGIN.global_field(
            name, contract.ValueKind.VEC, (), item_kind=_INT
        )
        for name in LIST_NAMES
    },
}
_MAPS: dict[str, contract.GlobalMap] = {
    "achievement_dict": PLUGIN.global_map(
        "achievement_dict", contract.ValueKind.BOOL, False
    ),
    "group_sex_record": PLUGIN.global_map(
        "group_sex_record", contract.ValueKind.VEC, item_kind=_INT
    ),
    **{name: PLUGIN.global_map(name, _INT, 0) for name in RECORD_NAMES},
}

NAMES: tuple[str, ...] = (*_FIELDS, *_MAPS)
"""全部成就属性名集合"""
KEYS: tuple[str, ...] = (
    *(field.key for field in _FIELDS.values()),
    *(table.key for table in _MAPS.values()),
)
"""插件在 World 中声明的全部全局键"""


def state(view: contract.BaseView) -> Mapping[str, Any]:
    """按属性名汇总当前全部成就字段与映射表的值"""
    return {
        **{name: view.get(field) for name, field in _FIELDS.items()},
        **{name: view.map(table) for name, table in _MAPS.items()},
    }


STATE_INDEX: contract.IndexDef = PLUGIN.index(
    "state", sources=(*_FIELDS.values(), *_MAPS.values()), build=state
)
"""供跨层只读查询的成就状态索引"""


def _put_map(
    handle: contract.WriteHandle,
    table: contract.GlobalMap,
    value: Mapping[Any, Any],
) -> None:
    """将全局映射表按差异同步为 value"""
    new = {str(key): item for key, item in value.items()}
    current = handle.map(table)
    for key in tuple(current):
        if key not in new:
            handle.delete(table, key)
    for key, item in new.items():
        if key not in current or current[key] != item:
            handle.put(table, key, item)


def put(handle: contract.WriteHandle, name: str, value: Any) -> None:
    """按属性名写入单个成就字段或映射表，值未变化时跳过"""
    if name in _FIELDS:
        field = _FIELDS[name]
        if handle.get(field) != value:
            handle.set(field, value)
        return
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} value must be a mapping: {value!r}")
    _put_map(handle, _MAPS[name], value)


def _put_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    """处理 achievements.put 效果载荷 (属性名, 新值)"""
    payload = context.payload
    if not isinstance(payload, tuple) or len(payload) != 2:
        raise TypeError(f"{PUT_EFFECT_ID} payload must be a 2-tuple")
    put(handle, payload[0], payload[1])


def _see_instruct(
    handle: contract.WriteHandle, context: instruct_registry.InstructContext
) -> int:
    """打开蚀刻章面板的指令处理函数，返回 SEE_PANEL_ID"""
    return SEE_PANEL_ID


def _freeze(value: Any) -> Any:
    """将嵌套列表递归转为不可变元组，供契约字段与映射写入"""
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)
    return value


def migrate_legacy_save(ctx: Any) -> None:
    """认领旧版全局键 world.achievement 并迁移到本插件各字段后删除旧键"""
    legacy = ctx.get_legacy(LEGACY_KEY)
    if legacy is None:
        return
    if isinstance(legacy, Mapping):
        for name, field in _FIELDS.items():
            if name in legacy and not ctx.has_field(field):
                ctx.set_field(field, _freeze(legacy[name]))
        for name, table in _MAPS.items():
            entries = legacy.get(name)
            if isinstance(entries, Mapping):
                for key, item in entries.items():
                    ctx.put_entry(table, str(key), _freeze(item))
    ctx.delete_legacy(LEGACY_KEY)


action_effect_registry.register_effect(
    PUT_EFFECT_ID, _put_effect, owner=PLUGIN.id
)
instruct_registry.register_instruct(
    SEE_INSTRUCT_ID, _see_instruct, owner=PLUGIN.id
)

__all__ = (
    "COUNT_NAMES",
    "KEYS",
    "LEGACY_KEY",
    "LIST_NAMES",
    "NAMES",
    "PLUGIN",
    "PUT_EFFECT_ID",
    "RECORD_NAMES",
    "SEE_INSTRUCT_ID",
    "SEE_PANEL_ID",
    "STATE_INDEX",
    "migrate_legacy_save",
    "put",
    "state",
)
