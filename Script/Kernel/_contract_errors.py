from __future__ import annotations

from collections.abc import Iterable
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


class UndeclaredLegacyReadError(ContractError):
    """契约插件读取了未在清单 legacy_reads 中声明的遗留表键时抛出"""


EMPTY_LEGACY_READS: frozenset[str] = frozenset()


def normalize_legacy_reads(keys: Iterable[str] | None) -> frozenset[str]:
    """校验并将遗留只读键集合规范化为不可变 frozenset"""
    if keys is None or keys is EMPTY_LEGACY_READS:
        return EMPTY_LEGACY_READS
    if isinstance(keys, str | bytes):
        raise TypeError(
            f"legacy_reads must be an iterable of key strings, got {type(keys).__name__}"
        )
    if isinstance(keys, frozenset) and all(
        type(k) is str and k and k == k.strip() for k in keys
    ):
        return keys
    out: set[str] = set()
    for k in keys:
        if type(k) is not str or not k or k != k.strip():
            raise ValueError(
                f"legacy_reads key must be non-empty str, got {k!r}"
            )
        out.add(k)
    return frozenset(out) if out else EMPTY_LEGACY_READS


def validate_legacy_read(
    plugin_id: str,
    allowed: frozenset[str],
    key: str,
    who: str | None,
) -> None:
    """校验遗留边界读取参数与当前插件已声明的 legacy_reads 白名单"""
    if type(key) is not str:
        raise TypeError(f"legacy key must be str, got {key!r}")
    if not key or key != key.strip():
        raise ValueError(f"legacy key must be non-empty str, got {key!r}")
    if who is not None and type(who) is not str:
        raise TypeError(f"who must be str or None, got {who!r}")
    if key not in allowed:
        raise UndeclaredLegacyReadError(
            f"plugin {plugin_id!r} read undeclared legacy key {key!r}"
        )
