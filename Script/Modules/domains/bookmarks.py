"""
收藏地点领域适配（bookmarks）
===========================
将旧版收藏地点读写接口桥接到可选玩法插件 plugins/map_bookmarks：
通过插件名、只读索引与行动效果 ID 通信，不直接导入插件；插件关闭时读空并跳过写入。
"""

from typing import Any, cast

from plugins import action_effect_registry
from Script.Kernel import contract, core
from Script.Modules.domains import _store
from Script.Modules.save_load import pickled

PLUGIN_ID = "map_bookmarks"
"""地图收藏插件标识"""
KEY = "map.bookmarks"
"""供地图收藏插件认领迁移的旧全局键"""
LIST_INDEX = "map_bookmarks.list"
"""地图收藏只读索引标识"""
ADD_EFFECT = "map_bookmarks.add"
"""添加收藏地点的行动效果标识"""
REMOVE_EFFECT = "map_bookmarks.remove"
"""取消收藏地点的行动效果标识"""
RESET_EFFECT = "map_bookmarks.reset"
"""重置默认收藏地点的行动效果标识"""
PICKLED = "collect_position_list"
"""旧版 pickle 存档中的收藏地点属性名"""
_EFFECT_WHO = "0"


def is_open() -> bool:
    """判断地图收藏插件当前是否处于启用状态"""
    return contract.active_plugin(PLUGIN_ID) is not None


def places() -> list[list[str]]:
    """读取当前全部收藏地点路径；插件关闭或索引未物化时返回空列表"""
    if not is_open():
        return []
    raw = contract.ReadView(core.world()).lookup(LIST_INDEX)
    if not isinstance(raw, tuple):
        return []
    return [list(place) for place in cast(tuple[tuple[str, ...], ...], raw)]


def _run(effect_id: str, payload: object) -> None:
    """在地图收藏插件启用且效果已登记时派发指定收藏效果"""
    if not is_open() or not action_effect_registry.has_effect(effect_id):
        return
    action_effect_registry.run_effect(
        effect_id,
        contract.WriteHandle(_store.writable_world()),
        action_effect_registry.ActionEffectContext(
            who=_EFFECT_WHO, payload=payload
        ),
    )


def add(position: list[str]) -> None:
    """把场景坐标追加进收藏列表；插件关闭时跳过"""
    _run(ADD_EFFECT, tuple(position))


def remove(position: list[str]) -> None:
    """移除首个匹配的收藏坐标；插件关闭时跳过"""
    _run(REMOVE_EFFECT, tuple(position))


def reset() -> None:
    """将收藏地点重置为新游戏默认列表；插件关闭时跳过"""
    _run(RESET_EFFECT, None)


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """从旧存档取出 collect_position_list 写入旧键 map.bookmarks，返回补齐或替换计数"""
    found, count = pickled.take(loaded_dict, {PICKLED: []}, version)
    if stored := found.get(PICKLED):
        value = tuple(tuple(place) for place in stored)
        _store.put(None, KEY, cast(core.JSON, value))
    return count
