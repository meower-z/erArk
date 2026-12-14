from __future__ import annotations

from fractions import Fraction

from Script.Kernel.world_views import (
    ReadOnlyViolationError as ReadOnlyViolationError,
    StaleViewError as StaleViewError,
)

type NumericBound = int | float | Fraction


class ContractError(RuntimeError):
    """玩法与内核契约违例基类异常"""


class UndeclaredWatchError(ContractError):
    """触发器在严格监听模式下读取了未在 watch 中声明的状态槽时抛出"""
