"""食堂货架领域适配层：通过契约索引与效果注册表桥接 canteen 插件，插件关闭时只读空表且跳过写入。"""

from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

from plugins import action_effect_registry
from Script.Core import game_type
from Script.Kernel import contract, core
from Script.Modules.domains import _store, food_record

PLUGIN_ID = "canteen"
KEY = "base.dining_hall"
SHELVES_INDEX = "canteen.shelves"
STOCK_EFFECT = "canteen.stock"
TAKE_EFFECT = "canteen.take"
CLEAR_EFFECT = "canteen.clear"
_EFFECT_WHO = "0"

type _Stored = tuple[tuple[str, tuple[tuple[str, Mapping[str, Any]], ...]], ...]


def is_open() -> bool:
    """返回食堂插件当前是否已挂载启用。"""
    return contract.active_plugin(PLUGIN_ID) is not None


def _stored() -> _Stored:
    if not is_open():
        return ()
    raw = contract.ReadView(core.world()).lookup(SHELVES_INDEX)
    return cast(_Stored, raw) if isinstance(raw, tuple) else ()


def _run(effect_id: str, payload: object) -> None:
    if not is_open() or not action_effect_registry.has_effect(effect_id):
        return
    action_effect_registry.run_effect(
        effect_id,
        contract.WriteHandle(_store.writable_world()),
        action_effect_registry.ActionEffectContext(
            who=_EFFECT_WHO, payload=payload
        ),
    )


def shelves() -> dict[str, dict[UUID, game_type.Food]]:
    """返回食堂全部有序货架的食物副本；插件关闭时返回空字典。"""
    return {
        recipe: {
            UUID(uid): food_record.food(uid, stored) for uid, stored in foods
        }
        for recipe, foods in _stored()
    }


def shelf(recipe: str) -> dict[UUID, game_type.Food]:
    """返回单个食谱货架的食物副本；不存在或插件关闭时返回空字典。"""
    for name, foods in _stored():
        if name == recipe:
            return {
                UUID(uid): food_record.food(uid, stored)
                for uid, stored in foods
            }
    return {}


def find(recipe: str, uid: str) -> game_type.Food | None:
    """按食谱编号与食物 uid 查找货架食物副本；找不到或插件关闭时返回 None。"""
    for name, foods in _stored():
        if name == recipe:
            for food_uid, stored in foods:
                if food_uid == uid:
                    return food_record.food(uid, stored)
    return None


def stock(recipe: str, new_food: game_type.Food) -> None:
    """通过食堂插件效果上架食物；插件关闭时跳过。"""
    _run(
        STOCK_EFFECT,
        (recipe, str(new_food.uid), food_record.record(new_food)),
    )


def take(recipe: str, uid: str) -> game_type.Food:
    """按食谱编号与食物 uid 从食堂货架取走食物并返回副本；不存在时抛出 KeyError。"""
    found = find(recipe, uid)
    if found is None:
        raise KeyError(uid)
    _run(TAKE_EFFECT, uid)
    return found


def clear() -> None:
    """通过食堂插件效果清空全部货架；插件关闭时跳过。"""
    _run(CLEAR_EFFECT, None)


PICKLED = "dining_hall_data"
""" 版本 8 之前的存档里，罗德岛对象上的食堂货架属性名 """


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从罗德岛对象上删掉 PICKLED 属性。它是不空的 dict 时，把其中的食物记录写进当前缓冲区的 base.dining_hall
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 版本 8 之前的存档里缺了这个属性或它不是 dict 时为 1，计法同 save_handle.update_dict_with_default，其余为 0
    """
    attrs = vars(loaded_dict["rhodes_island"])
    shelves = attrs.pop(PICKLED, None)
    if type(shelves) is not dict:
        return 1 if version < 8 else 0
    if shelves:
        hall = {
            str(recipe): {
                str(uid): food_record.record(f) for uid, f in foods.items()
            }
            for recipe, foods in shelves.items()
        }
        _store.put(None, KEY, cast(core.JSON, hall))
    return 0
