"""
gameplay_resolution 的界面编辑（Edit）
======================================
玩家在面板里改了游戏状态而没有定下行动时，选择时的写入与打断随一个 0 分钟的 Edit 行动交给内核。
Edit 开始时重放选择时的写入，重新排上选择时计划的打断，再运行具名编辑（edit 登记的效果代码）。
Edit 没有结束函数：它不收尾，玩家在同一分钟里结算完事件后接着选行动。
"""

from collections.abc import Callable, Mapping, Sequence
from typing import cast

from Script.Kernel import core
from Script.Modules.gameplay_resolution import intent

EDIT = intent.KIND_PREFIX + "Edit"
""" Edit 的 action_id """

type Apply = Callable[[int, Mapping[str, core.JSON]], None]
""" 具名编辑：角色id、参数 """
_named: dict[str, Apply] = {}
""" 当前会话已载入插件的具名编辑表 """
_defs: dict[str, tuple[str, Apply]] = {}
""" 全部已登记具名编辑到 (归属模块名, 处理函数) 的映射 """
_active_plugins: frozenset[str] = frozenset()


def _rebuild_active(plugins: tuple[str, ...]) -> None:
    global _active_plugins
    _active_plugins = frozenset(plugins)
    _named.clear()
    for name, (owner, fn) in _defs.items():
        if owner in _active_plugins:
            _named[name] = fn


core.on_activate(_rebuild_active)


def edit(name: str) -> Callable[[Apply], Apply]:
    """
    装饰器：登记一个具名编辑（Edit 开始时在选择写入与打断之后运行的效果代码），重复登记时报错
    Keyword arguments:
    name -- 名字
    Return arguments:
    Callable -- 装饰器，原样交回被装饰的 fn(who, args)
    """

    def register(fn: Apply) -> Apply:
        if name in _defs:
            raise RuntimeError(f"edit {name} is registered twice")
        owner = fn.__module__
        _defs[name] = (owner, fn)
        if owner in _active_plugins:
            _named[name] = fn
        return fn

    return register


def edit_action(
    origin: str,
    interrupts: Sequence[str] = (),
    effects: Sequence[core.JSON] = (),
    *,
    name: str | None = None,
    args: Mapping[str, core.JSON] | None = None,
) -> core.Action:
    """
    玩家此刻开始的 0 分钟 Edit 行动
    Keyword arguments:
    origin -- 编辑来自哪里（面板或指令），只供查看
    interrupts -- 选择时排下打断的角色键
    effects -- 选择时写 GameState 数据的写入（core.end_pick_draft 交回的）
    name -- 具名编辑的名字，没有时为 None
    args -- 具名编辑的参数
    Return arguments:
    Action -- data 为 origin、interrupts、effects，具名编辑时另有 edit 与 args
    """
    data: dict[str, core.JSON] = {
        "origin": origin,
        "interrupts": tuple(interrupts),
        "effects": tuple(effects),
    }
    if name is not None:
        data["edit"] = name
        data["args"] = dict(args or {})
    return core.Action("0", EDIT, data, core.world().clock, 0)


@core.action(EDIT)
def start_edit(act: core.Action) -> core.Effects:
    """
    Edit 的开始：先用 core.replay_pick_draft 把选择时的写入与打断重放进实时 World，
    最后运行具名编辑
    Keyword arguments:
    act -- Edit 行动
    Return arguments:
    Effects -- 空
    """
    data = cast(Mapping[str, core.JSON], act.action_data)
    core.replay_pick_draft(
        cast(Sequence[core.JSON], data.get("effects", ())),
        cast(Sequence[str], data["interrupts"]),
    )
    if "edit" in data:
        edit_name = str(data["edit"])
        fn = _named.get(edit_name)
        if fn is None:
            raise RuntimeError(f"edit {edit_name} is not active")
        args = cast(Mapping[str, core.JSON], data["args"])
        fn(int(act.who), args)
    return ()
