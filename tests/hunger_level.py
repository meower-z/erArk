"""测试用饥饿度读写辅助函数，直接操作当前 World 或离场停放表中的 hunger.level 字段。"""

from __future__ import annotations

from typing import cast

from plugins import hunger as _hunger
from Script.Core.num import Num
from Script.Modules.domains import _store

KEY: str = "hunger.level"
""" 饥饿度状态表键名 """
DEFAULT: Num = Num(_hunger.DEFAULT_LEVEL)
""" 缺失饥饿度时的默认定点值 """
EAT_PHASE_KEY: str = "hunger.eat_phase"
""" 进食阶段状态表键名 """


def get(cid: int, game: _store.StateView | None = None) -> Num:
    """读取角色饥饿度定点值，缺失时返回默认值。"""
    return cast(Num, _store.get(str(cid), KEY, game, default=DEFAULT))


def set(cid: int, value: Num) -> None:
    """向当前 World 或离场停放表写入角色饥饿度定点值。"""
    _store.put(str(cid), KEY, value, default=DEFAULT)


def sate(cid: int) -> None:
    """将角色饥饿度归零。"""
    set(cid, Num(0))


def get_eat_phase(cid: int, game: _store.StateView | None = None) -> int:
    """读取角色进食阶段，缺失时返回 0。"""
    return cast(
        int,
        _store.get(
            str(cid), EAT_PHASE_KEY, game, default=_hunger.EAT_PHASE_IDLE
        ),
    )


def set_eat_phase(cid: int, value: int) -> None:
    """向当前 World 或离场停放表写入角色进食阶段。"""
    _store.put(str(cid), EAT_PHASE_KEY, value, default=_hunger.EAT_PHASE_IDLE)
