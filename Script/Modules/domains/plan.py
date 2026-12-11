"""
玩家的寻路与睡觉存档：全局键 plan.route 与 plan.sleep_save
========================================================
plan.route 在玩家寻路途中为 [目标场景, 这一段的出发场景, 跟着走的干员id, 是否仍打开地图面板]，不在寻路时为 null。
plan.sleep_save 为 True 时玩家睡觉了，行动收尾时要自动存档。
没有某一项时路线为 None，标记为 False。读交回可以改的新值（场景是列表）。写入整值替换一个键，值没变时不写。
"""

from collections.abc import Mapping, Sequence
from typing import Any, cast

from Script.Kernel import schema
from Script.Modules.domains import _store
from Script.Modules.save_load import pickled

ROUTE = "plan.route"
""" 玩家寻路的全局键 """
SLEEP_SAVE = "plan.sleep_save"
""" 睡觉存档标记的全局键 """

schema.declare_bag(ROUTE, "global", default=None)
schema.declare_scalar(SLEEP_SAVE, "global", schema.Bool(False))


def _thawed(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thawed(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_thawed(item) for item in value]
    return value


def route(game: _store.StateView | None = None) -> list[Any] | None:
    """
    玩家寻路途中的路线，不在寻路时为 None
    Return arguments:
    list | None -- [目标场景, 这一段的出发场景, 跟着走的干员id, 是否仍打开地图面板] 的新列表
    """
    return cast(list[Any] | None, _thawed(_store.get(None, ROUTE, game)))


def set_route(value: Sequence[Any] | None) -> None:
    """
    换掉玩家的路线，写进当前 World
    Keyword arguments:
    value -- 路线，None 为不在寻路
    """
    new = _thawed(value)
    if route() != new:
        _store.put(None, ROUTE, new)


def sleep_save(game: _store.StateView | None = None) -> bool:
    """玩家睡觉了、行动收尾时要自动存档时为 True"""
    return cast(bool, _store.get(None, SLEEP_SAVE, game))


def set_sleep_save(on: bool) -> None:
    """
    设下或清掉睡觉存档标记，写进当前 World
    Keyword arguments:
    on -- 设下为 True
    """
    if sleep_save() != on:
        _store.put(None, SLEEP_SAVE, on)


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从旧存档属性表剥离遗留 plan_queue，并将玩家路线与睡觉存档标记写进当前缓冲区
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 补上或换掉的项数，计法同 save_handle.update_dict_with_default
    """
    default: dict[str, Any] = {
        "plan_queue": {},
        "player_route": None,
        "pl_sleep_save_flag": False,
    }
    found, count = pickled.take(loaded_dict, default, version)
    if not found:
        return 0
    set_route(found["player_route"])
    set_sleep_save(found["pl_sleep_save_flag"])
    return count
