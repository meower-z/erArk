"""
成就领域适配（achievement）
===========================
将旧版成就读写接口桥接到可选玩法插件 plugins/achievements：
通过插件名、只读索引与行动效果 ID 通信，不直接导入插件；插件关闭时返回默认值并跳过写入。
"""

from collections.abc import Mapping
from typing import Any, cast

from plugins import action_effect_registry
from Script.Core import game_type
from Script.Kernel import contract, core
from Script.Modules.domains import _store
from Script.Modules.save_load import pickled

PLUGIN_ID = "achievements"
"""蚀刻章插件标识"""
KEY = "world.achievement"
"""供蚀刻章插件认领迁移的旧全局键"""
STATE_INDEX = "achievements.state"
"""蚀刻章只读状态索引标识"""
PUT_EFFECT = "achievements.put"
"""写入单个成就字段的行动效果标识"""
_EFFECT_WHO = "0"


def _encode(value: Any) -> core.JSON:
    if isinstance(value, Mapping):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return tuple(_encode(item) for item in value)
    return cast(core.JSON, value)


def _decode(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {int(key): _decode(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_decode(item) for item in value]
    return value


DEFAULT = cast(Mapping[str, core.JSON], _encode(vars(game_type.ACHIEVEMENT())))
""" 没有 world.achievement 时读到的值 """


def is_open() -> bool:
    """判断蚀刻章插件当前是否处于启用状态"""
    return contract.active_plugin(PLUGIN_ID) is not None


def _data() -> Mapping[str, Any]:
    """读取当前成就状态索引；插件关闭或索引未物化时返回默认值"""
    if not is_open():
        return DEFAULT
    raw = contract.ReadView(core.world()).lookup(STATE_INDEX)
    if not isinstance(raw, Mapping):
        return DEFAULT
    return cast(Mapping[str, Any], raw)


def _run(name: str, value: core.JSON) -> None:
    """在蚀刻章插件启用且效果已登记时派发字段写入效果"""
    if not is_open() or not action_effect_registry.has_effect(PUT_EFFECT):
        return
    action_effect_registry.run_effect(
        PUT_EFFECT,
        contract.WriteHandle(_store.writable_world()),
        action_effect_registry.ActionEffectContext(
            who=_EFFECT_WHO, payload=(name, value)
        ),
    )


def get(name: str) -> Any:
    """
    一个属性的值
    Keyword arguments:
    name -- ACHIEVEMENT 的属性名
    Return arguments:
    Any -- 新的值：int、list 或键为 int 的 dict
    """
    return _decode(_data().get(name, DEFAULT[name]))


def done(achievement_id: int) -> bool:
    """
    成就是否已达成，同 achievement_dict.get(achievement_id, False)
    Keyword arguments:
    achievement_id -- 成就编号
    """
    table = cast(Mapping[str, Any], _data().get("achievement_dict", {}))
    return bool(table.get(str(achievement_id), False))


def view() -> game_type.ACHIEVEMENT:
    """
    全部属性，装在一个新的 ACHIEVEMENT 对象里；改它不改 GameState
    Return arguments:
    ACHIEVEMENT -- 成就对象
    """
    shown = game_type.ACHIEVEMENT()
    data = _data()
    for name, default in DEFAULT.items():
        setattr(shown, name, _decode(data.get(name, default)))
    return shown


def stored() -> dict[str, core.JSON]:
    """
    导出全部成就属性的 JSON 字典，供新周目继承携带；插件关闭时返回默认值
    Return arguments:
    dict -- 按属性名编码的成就数据
    """
    data = _data()
    return {name: _encode(data.get(name, DEFAULT[name])) for name in DEFAULT}


def restore(value: Mapping[str, core.JSON]) -> None:
    """
    按 stored 导出的字典逐项恢复成就字段；插件关闭时跳过
    Keyword arguments:
    value -- 按属性名编码的成就数据
    """
    for name, default in DEFAULT.items():
        put(name, value.get(name, default))


def put(name: str, value: Any) -> None:
    """
    把一个属性整个换成 value，写进当前 World
    Keyword arguments:
    name -- ACHIEVEMENT 的属性名
    value -- 新值
    """
    new = _encode(value)
    if _encode(_data().get(name, DEFAULT[name])) != new:
        _run(name, new)


def add(name: str, by: int = 1) -> None:
    """
    计数加 by，同 achievement.name += by
    Keyword arguments:
    name -- 计数的属性名
    by -- 增量
    """
    put(name, get(name) + by)


def append(name: str, item: Any) -> None:
    """
    列表末尾加上 item，同 achievement.name.append(item)
    Keyword arguments:
    name -- 列表的属性名
    item -- 新的一项
    """
    put(name, [*get(name), item])


def set_entry(name: str, key: int, value: Any) -> None:
    """
    字典的一项设为 value，同 achievement.name[key] = value
    Keyword arguments:
    name -- 字典的属性名
    key -- 键
    value -- 值
    """
    put(name, {**get(name), key: value})


def add_entry(name: str, key: int, by: int = 1) -> None:
    """
    字典的一项加 by，没有时从 0 加起，同 setdefault(key, 0) 后 [key] += by
    Keyword arguments:
    name -- 字典的属性名
    key -- 键
    by -- 增量
    """
    values = get(name)
    set_entry(name, key, values.get(key, 0) + by)


def append_entry(name: str, key: int, item: Any) -> None:
    """
    字典的一项是列表，item 不在里面时加到末尾，没有这一项时从空列表开始
    Keyword arguments:
    name -- 字典的属性名
    key -- 键
    item -- 新的一项
    """
    values = get(name)
    listed = values.get(key, [])
    if item not in listed:
        set_entry(name, key, [*listed, item])


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    从旧 pickle 存档取出 achievement 并写入旧全局键 world.achievement 供插件迁移
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 补上或换掉的项数，计法同 save_handle.update_dict_with_default
    """
    default = {"achievement": game_type.ACHIEVEMENT()}
    found, count = pickled.take(loaded_dict, default, version)
    if found:
        _store.put(None, KEY, _encode(vars(found["achievement"])))
    return count
