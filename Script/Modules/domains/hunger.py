from __future__ import annotations

from typing import cast

from Script.Core.num import Num, from_int
from Script.Modules.domains import _store

KEY: str = "hunger.level"
""" 角色饥饿度在 World 中的表键名（hunger.level） """
MAX_LEVEL = from_int(240)
DEFAULT: Num = MAX_LEVEL
""" 角色缺失饥饿度时的默认定点值（240 × 10_000） """


def get(cid: int, game: _store.StateView | None = None) -> Num:
    """读取角色的饥饿度定点值（缺失时返回 DEFAULT）"""
    return cast(Num, _store.get(str(cid), KEY, game, default=DEFAULT))


def set(cid: int, value: Num) -> None:
    """将角色的饥饿度定点值写入实时 World 或离场停放表"""
    _store.put(str(cid), KEY, value, default=DEFAULT)


def sate(cid: int) -> None:
    """将角色饥饿度归零（实时写入当前 World 或离场停放表）"""
    set(cid, Num(0))
