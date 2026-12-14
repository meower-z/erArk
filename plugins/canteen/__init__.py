"""食堂插件：以扁平全局映射与派生索引管理食堂货架、开关前提及旧档迁移。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from plugins import action_effect_registry, premise_registry
from Script.Kernel import contract

LEGACY_KEY: str = "base.dining_hall"
RECORD_FIELDS: tuple[str, ...] = (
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
RECORD_DEFAULTS: tuple[int | str, ...] = ("", "", 0, "", -1, 0, 0, 0, 0)
STOCK_EFFECT_ID: str = "canteen.stock"
TAKE_EFFECT_ID: str = "canteen.take"
CLEAR_EFFECT_ID: str = "canteen.clear"
PREMISE_ENABLED: str = "canteen.enabled"

_QUALITY = RECORD_FIELDS.index("quality")
_MAKER = RECORD_FIELDS.index("maker")

type Record = tuple[int | str, ...]
type Shelf = tuple[tuple[str, Mapping[str, int | str]], ...]
type Shelves = tuple[tuple[str, Shelf], ...]

PLUGIN = contract.Plugin("canteen")

_ITEMS: contract.GlobalMap = PLUGIN.global_map(
    "items",
    contract.ValueKind.VEC,
    item_kind=contract.ValueKind.ENUM,
)
_SOLD_OUT: contract.GlobalMap = PLUGIN.global_map(
    "sold_out", contract.ValueKind.BOOL, False
)


def _recipe_order(shelf: str) -> tuple[int, int, str]:
    if shelf.isascii() and shelf.isdigit():
        return (0, int(shelf), shelf)
    return (1, 0, shelf)


def _food_order(entry: tuple[str, Record]) -> tuple[int, bool, str]:
    uid, values = entry
    quality = values[_QUALITY]
    return (
        -(quality if type(quality) is int else 0),
        not values[_MAKER],
        uid,
    )


def to_record(stored: Mapping[str, Any]) -> Record:
    """将食物记录映射按固定字段顺序规整为扁平元组。"""
    out: list[int | str] = []
    for name, default in zip(RECORD_FIELDS, RECORD_DEFAULTS, strict=True):
        value = stored.get(name, default)
        out.append(value if type(value) is type(default) else default)
    return tuple(out)


def _items(view: contract.BaseView) -> Mapping[str, Record]:
    return cast(Mapping[str, Record], view.map(_ITEMS))


def _build_shelves(view: contract.BaseView) -> Shelves:
    grouped: dict[str, list[tuple[str, Record]]] = {
        shelf: [] for shelf in view.map(_SOLD_OUT)
    }
    for uid, item in _items(view).items():
        grouped.setdefault(str(item[0]), []).append((uid, tuple(item[1:])))
    return tuple(
        (
            shelf,
            tuple(
                (uid, dict(zip(RECORD_FIELDS, values, strict=True)))
                for uid, values in sorted(grouped[shelf], key=_food_order)
            ),
        )
        for shelf in sorted(grouped, key=_recipe_order)
    )


SHELVES: contract.IndexDef = PLUGIN.index(
    "shelves", sources=(_ITEMS, _SOLD_OUT), build=_build_shelves
)


def shelves(view: contract.BaseView) -> Shelves:
    """读取派生索引中按食谱编号与品质排好序的食堂货架视图。"""
    raw = view.lookup(SHELVES)
    return cast(Shelves, raw) if isinstance(raw, tuple) else ()


def _mark_sold_out_if_empty(handle: contract.WriteHandle, shelf: str) -> None:
    if any(str(item[0]) == shelf for item in _items(handle).values()):
        return
    handle.put(_SOLD_OUT, shelf, True)


def stock(
    handle: contract.WriteHandle, shelf: str, uid: str, record: Record
) -> None:
    """将一份食物记录上架到指定食谱货架，清除该货架售罄标记并维护迁出旧货架的售罄状态。"""
    if type(shelf) is not str or not shelf:
        raise TypeError(f"shelf must be non-empty str, got {shelf!r}")
    if len(record) != len(RECORD_FIELDS):
        raise ValueError(f"record must have {len(RECORD_FIELDS)} fields")
    existing = _items(handle).get(uid)
    old_shelf = str(existing[0]) if existing else None
    handle.put(_ITEMS, uid, (shelf, *record))
    if shelf in handle.map(_SOLD_OUT):
        handle.delete(_SOLD_OUT, shelf)
    if old_shelf is not None and old_shelf != shelf:
        _mark_sold_out_if_empty(handle, old_shelf)


def take(handle: contract.WriteHandle, uid: str) -> None:
    """从食堂货架取走指定 uid 的食物，货架为空时写入售罄标记。"""
    items = _items(handle)
    shelf = str(items[uid][0])
    handle.delete(_ITEMS, uid)
    _mark_sold_out_if_empty(handle, shelf)


def clear(handle: contract.WriteHandle) -> None:
    """清空食堂全部货架食物与售罄标记。"""
    for uid in tuple(handle.map(_ITEMS)):
        handle.delete(_ITEMS, uid)
    for shelf in tuple(handle.map(_SOLD_OUT)):
        handle.delete(_SOLD_OUT, shelf)


def _stock_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    payload = context.payload
    if not isinstance(payload, tuple) or len(payload) != 3:
        raise TypeError(f"{STOCK_EFFECT_ID} payload must be a 3-tuple")
    shelf, uid, stored = payload
    if not isinstance(stored, Mapping):
        raise TypeError(f"{STOCK_EFFECT_ID} record must be a mapping")
    stock(handle, shelf, uid, to_record(stored))


def _take_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    if type(context.payload) is not str:
        raise TypeError(f"{TAKE_EFFECT_ID} payload must be str")
    take(handle, context.payload)


def _clear_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    clear(handle)


def premise_enabled(view: contract.ReadView, who: str) -> int:
    """食堂插件启用时返回 1，关闭时由 manifest 缺省值返回 0。"""
    return 1


def migrate_legacy_save(ctx: Any) -> None:
    """幂等迁移旧全局键 base.dining_hall 到扁平货架与售罄映射后删除旧键。"""
    legacy = ctx.get_legacy(LEGACY_KEY)
    if legacy is None:
        return
    if (
        isinstance(legacy, Mapping)
        and not ctx.has_field(_ITEMS)
        and not ctx.has_field(_SOLD_OUT)
    ):
        for shelf, foods in legacy.items():
            if not isinstance(foods, Mapping):
                continue
            shelf_key = str(shelf)
            if not foods:
                ctx.put_entry(_SOLD_OUT, shelf_key, True)
                continue
            for uid, stored in foods.items():
                record = to_record(
                    stored if isinstance(stored, Mapping) else {}
                )
                ctx.put_entry(_ITEMS, str(uid), (shelf_key, *record))
    ctx.delete_legacy(LEGACY_KEY)


for _effect_id, _effect in (
    (STOCK_EFFECT_ID, _stock_effect),
    (TAKE_EFFECT_ID, _take_effect),
    (CLEAR_EFFECT_ID, _clear_effect),
):
    action_effect_registry.register_effect(
        _effect_id,
        _effect,
        owner=PLUGIN.id,
    )
premise_registry.register_premise(
    PREMISE_ENABLED,
    premise_enabled,
    owner=PLUGIN.id,
)

__all__ = (
    "CLEAR_EFFECT_ID",
    "LEGACY_KEY",
    "PLUGIN",
    "PREMISE_ENABLED",
    "RECORD_DEFAULTS",
    "RECORD_FIELDS",
    "SHELVES",
    "STOCK_EFFECT_ID",
    "TAKE_EFFECT_ID",
    "clear",
    "migrate_legacy_save",
    "premise_enabled",
    "shelves",
    "stock",
    "take",
    "to_record",
)
