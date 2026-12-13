"""
饥饿度遗留读写适配器（Extract 阶段插件模式过渡层）
=================================================
在遗留结算、前提与调试代码尚未完全迁入 plugins/hunger 之前，
提供与原 needs 接口兼容的读取与插件模式 Change 提交门面：
在编角色写入一律经 plugins.hunger 构造器与 contract.submit / commit_changes 提交，
不再原地修改插件自有表；离场角色仍经 roster.offstage 停放表维护。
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


def _submit_or_commit(changes: contract.Changes) -> None:
    if not changes:
        return
    if core.in_settlement():
        contract.submit(changes)
        return
    w = _store.writable_world()
    order = {
        plugin.id: idx for idx, plugin in enumerate(contract.active_plugins())
    }
    contract.commit_changes(w, changes, order)


def get(cid: int, game: _store.StateView | None = None) -> Num:
    """读取角色的饥饿度定点值（缺失时返回 DEFAULT）"""
    return cast(Num, _store.get(str(cid), KEY, game, default=DEFAULT))


def sate(cid: int) -> None:
    """经插件构造器将角色饥饿度归零（在编角色走契约变更，离场角色写停放表）"""
    who = str(cid)
    if core.world().has_character(who):
        _submit_or_commit(hunger_plugin.sate(who))
        return
    _store.put(who, KEY, Num(hunger_plugin.HUNGER_MIN), default=DEFAULT)


def feed(cid: int, amount: Num) -> None:
    """经插件构造器按非负定点量降低角色饥饿度（在编角色走契约变更，离场角色写停放表）"""
    who = str(cid)
    delta = int(amount)
    if core.world().has_character(who):
        _submit_or_commit(hunger_plugin.feed(who, delta))
        return
    if delta < 0:
        raise ValueError(f"feed amount must be >= 0, got {delta}")
    if delta == 0:
        return
    value = max(hunger_plugin.HUNGER_MIN, int(get(cid)) - delta)
    _store.put(who, KEY, Num(value), default=DEFAULT)


def set(cid: int, value: Num) -> None:
    """经插件构造器将角色饥饿度设为合法定点值（在编角色走契约变更，离场角色写停放表）"""
    who = str(cid)
    if core.world().has_character(who):
        _submit_or_commit(hunger_plugin.set_level(who, int(value)))
        return
    _store.put(who, KEY, value, default=DEFAULT)


def add(
    cid: int,
    by: Num,
    *,
    max: Num | None = None,
    min: Num | None = None,
) -> None:
    """给角色饥饿度加上 by，按可选上下界夹紧后经插件契约提交"""
    who = str(cid)
    delta = int(by)
    if (
        core.world().has_character(who)
        and (max is None or int(max) == hunger_plugin.HUNGER_MAX)
        and (min is None or int(min) == hunger_plugin.HUNGER_MIN)
    ):
        _submit_or_commit(hunger_plugin.adjust(who, delta))
        return
    value = int(get(cid)) + delta
    if max is not None and value > int(max):
        value = int(max)
    if min is not None and value < int(min):
        value = int(min)
    set(cid, Num(value))
