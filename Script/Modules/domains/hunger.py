"""
饥饿度遗留读写适配器（Extract 阶段过渡层）
==========================================
在遗留结算、前提与调试代码尚未完全迁入 plugins/hunger 之前，
提供与原 needs.get/set 一致的实时 World / roster.offstage 读写门面与语义化 sate/feed 入口；
时间流逝窗口内的在编 feed 经 contract.submit 与增长节拍按序折叠，
底层键名与默认值均以 plugins.hunger 为唯一真源，本模块不重复声明 Schema 表。
"""

from __future__ import annotations

from typing import cast

from Script.Core.num import Num
from Script.Kernel import contract, core
from Script.Modules.domains import _store
from plugins import hunger as hunger_plugin

KEY: str = hunger_plugin.KEY
""" 角色饥饿度在 World 中的表键名（hunger.level） """
DEFAULT: Num = Num(hunger_plugin.DEFAULT_LEVEL)
""" 角色缺失饥饿度时的默认定点值（240 × 10_000） """


def get(cid: int, game: _store.StateView | None = None) -> Num:
    """读取角色的饥饿度定点值（缺失时返回 DEFAULT）"""
    return cast(Num, _store.get(str(cid), KEY, game, default=DEFAULT))


def set(cid: int, value: Num) -> None:
    """将角色的饥饿度定点值写入实时 World 或离场停放表"""
    _store.put(str(cid), KEY, value, default=DEFAULT)


def sate(cid: int) -> None:
    """将角色饥饿度归零（实时写入当前 World 或离场停放表）"""
    set(cid, Num(hunger_plugin.HUNGER_MIN))


def feed(cid: int, amount: Num) -> None:
    """按非负定点量降低角色饥饿度（时间流逝窗口内在编走契约提交，其余实时写入 World 或离场表）"""
    who = str(cid)
    delta = int(amount)
    if delta < 0:
        raise ValueError(f"feed amount must be >= 0, got {delta}")
    w = _store.writable_world()
    if delta == 0:
        return
    if w.has_character(who) and core.current_time_window() is not None:
        contract.submit(hunger_plugin.feed(who, delta))
        return
    value = max(hunger_plugin.HUNGER_MIN, int(get(cid)) - delta)
    _store.put(who, KEY, Num(value), default=DEFAULT)
