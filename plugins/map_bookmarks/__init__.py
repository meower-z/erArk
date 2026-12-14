"""
地图收藏插件（plugins.map_bookmarks）
=====================================
可选玩法插件：通过全局字段 map_bookmarks.places 保存地图收藏地点，
发布只读索引 map_bookmarks.list，并通过 action_effect_registry 登记增删与重置效果。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from plugins import action_effect_registry
from Script.Kernel import contract

type Place = tuple[str, ...]
"""单个场景坐标路径"""
type Places = tuple[Place, ...]
"""按收藏先后排列的场景坐标列表"""

LEGACY_KEY: str = "map.bookmarks"
"""旧版收藏地点全局键"""
START: Places = (
    ("中枢", "博士房间"),
    ("中枢", "博士办公室"),
    ("贸易", "成人用品店"),
    ("书", "藏品馆"),
)
"""新游戏默认收藏地点"""
ADD_EFFECT_ID: str = "map_bookmarks.add"
"""添加收藏地点的行动效果标识"""
REMOVE_EFFECT_ID: str = "map_bookmarks.remove"
"""取消收藏地点的行动效果标识"""
RESET_EFFECT_ID: str = "map_bookmarks.reset"
"""重置默认收藏地点的行动效果标识"""

PLUGIN = contract.Plugin("map_bookmarks")
"""地图收藏插件声明"""

_PLACES: contract.GlobalField = PLUGIN.global_field(
    "places", contract.ValueKind.VEC, (), item_kind=contract.ValueKind.VEC
)

KEY: str = _PLACES.key
"""收藏地点字段在 World 中的全局键"""


def _as_places(raw: object) -> Places:
    """将原始序列规范化为不可变的场景坐标元组列表"""
    if not isinstance(raw, tuple | list):
        return ()
    return tuple(tuple(place) for place in raw)


def places(view: contract.BaseView) -> Places:
    """读取当前全部收藏地点坐标"""
    return _as_places(view.get(_PLACES))


PLACES_INDEX: contract.IndexDef = PLUGIN.index(
    "list", sources=(_PLACES,), build=places
)
"""供跨层只读查询的收藏地点索引"""


def _put(handle: contract.WriteHandle, value: Places) -> None:
    """仅当新值与当前值不同时写入收藏地点字段"""
    if places(handle) != value:
        handle.set(_PLACES, value)


def add(handle: contract.WriteHandle, position: Sequence[str]) -> None:
    """将场景坐标追加到收藏列表末尾（允许重复）"""
    _put(handle, (*places(handle), tuple(position)))


def remove(handle: contract.WriteHandle, position: Sequence[str]) -> None:
    """移除收藏列表中首个匹配的场景坐标；不存在时抛 ValueError"""
    value = list(places(handle))
    value.remove(tuple(position))
    _put(handle, tuple(value))


def reset(handle: contract.WriteHandle) -> None:
    """将收藏列表重置为新游戏默认地点 START"""
    _put(handle, START)


def _position(payload: object) -> Sequence[str]:
    """校验并提取行动效果载荷中的场景坐标序列"""
    if not isinstance(payload, tuple | list):
        raise TypeError(f"bookmark payload must be a sequence: {payload!r}")
    return cast(Sequence[str], payload)


def _add_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    """响应 map_bookmarks.add 效果并追加收藏地点"""
    add(handle, _position(context.payload))


def _remove_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    """响应 map_bookmarks.remove 效果并移除收藏地点"""
    remove(handle, _position(context.payload))


def _reset_effect(
    handle: contract.WriteHandle,
    context: action_effect_registry.ActionEffectContext,
) -> None:
    """响应 map_bookmarks.reset 效果并重置默认收藏地点"""
    reset(handle)


def migrate_legacy_save(ctx: Any) -> None:
    """将旧键 map.bookmarks 迁入插件字段 map_bookmarks.places 并删除旧键"""
    legacy = ctx.get_legacy(LEGACY_KEY)
    if legacy is None:
        return
    if not ctx.has_field(_PLACES):
        ctx.set_field(_PLACES, _as_places(legacy))
    ctx.delete_legacy(LEGACY_KEY)


for _effect_id, _effect in (
    (ADD_EFFECT_ID, _add_effect),
    (REMOVE_EFFECT_ID, _remove_effect),
    (RESET_EFFECT_ID, _reset_effect),
):
    action_effect_registry.register_effect(
        _effect_id,
        _effect,
        owner=PLUGIN.id,
    )

__all__ = (
    "ADD_EFFECT_ID",
    "KEY",
    "LEGACY_KEY",
    "PLACES_INDEX",
    "PLUGIN",
    "REMOVE_EFFECT_ID",
    "RESET_EFFECT_ID",
    "START",
    "add",
    "migrate_legacy_save",
    "places",
    "remove",
    "reset",
)
