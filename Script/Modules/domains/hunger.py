"""
饥饿度遗留读写适配器（Extract 阶段过渡层）
==========================================
在遗留结算、前提与调试代码尚未完全迁入 plugins/hunger 之前，
提供与原 needs.get/set/add 一致的实时 World 读写门面；底层键名与默认值均以 plugins.hunger 为唯一真源，
本模块不重复声明 Schema 表。
"""

from __future__ import annotations

from typing import cast

from Script.Core.num import Num
from Script.Kernel import contract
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


def add(
    cid: int,
    by: Num,
    *,
    max: Num | None = None,
    min: Num | None = None,
) -> None:
    """给角色饥饿度加上 by，按可选上下界夹紧后写入实时 World"""
    value = int(get(cid)) + int(by)
    if max is not None and value > int(max):
        value = int(max)
    if min is not None and value < int(min):
        value = int(min)
    set(cid, Num(value))


def jitter_growth(cid: int, base: Num) -> Num:
    """经 plugins.hunger 的键控随机流对基础饥饿增量做整百分比浮动"""
    view = contract.view(hunger_plugin.PLUGIN.id)
    return Num(hunger_plugin.jitter_growth(int(base), view, str(cid)))
