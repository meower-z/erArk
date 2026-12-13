"""
内核玩法契约不可变变更原语
==========================
定义六种受归属约束的不可变 Change 代数数据类型与契约异常类型。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from Script.Kernel.state import JSON, frozen
from Script.Kernel.world_views import (
    ReadOnlyViolationError as ReadOnlyViolationError,
    StaleViewError as StaleViewError,
)

if TYPE_CHECKING:
    from Script.Kernel._contract_fields import (
        CharacterField,
        CharacterMap,
        GlobalField,
        GlobalMap,
    )

type NumericBound = int | float | Fraction


class ContractError(RuntimeError):
    """玩法与内核契约违例基类异常"""


class ConflictingWrites(ContractError):
    """同一提交批次内对同一标量槽或映射子键发生冲突写入时抛出"""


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


class StaleReadError(ContractError):
    """兼容期遗留代码在同一步内读取了已有待提交插件变更的字段时抛出"""


@dataclass(frozen=True, slots=True)
class FieldSet:
    """设置单个标量字段值的变更"""

    owner: str
    field: "CharacterField | GlobalField"
    who: str | None
    value: JSON


@dataclass(frozen=True, slots=True)
class FieldAdd:
    """累加单个数值字段并按操作夹紧边界的变更"""

    owner: str
    field: "CharacterField | GlobalField"
    who: str | None
    delta: NumericBound


@dataclass(frozen=True, slots=True)
class MapPut:
    """写入单个映射表子键的变更"""

    owner: str
    map_field: "CharacterMap | GlobalMap"
    who: str | None
    subkey: str
    value: JSON


@dataclass(frozen=True, slots=True)
class MapDelete:
    """删除单个映射表子键的变更"""

    owner: str
    map_field: "CharacterMap | GlobalMap"
    who: str | None
    subkey: str


@dataclass(frozen=True, slots=True)
class InterruptChange:
    """打断角色当前进行中行动的变更"""

    owner: str
    who: str


@dataclass(frozen=True, slots=True)
class Emit:
    """严格提交后派发的纯数据事件负载"""

    owner: str
    topic: str
    payload: JSON


type Change = FieldSet | FieldAdd | MapPut | MapDelete | InterruptChange | Emit
type Changes = tuple[Change, ...]


def is_change(value: object) -> bool:
    """判断给定对象是否为六种契约变更类型之一"""
    return isinstance(
        value,
        FieldSet | FieldAdd | MapPut | MapDelete | InterruptChange | Emit,
    )


def interrupt(who: str, *, owner: str = "") -> InterruptChange:
    """构造打断角色当前行动的不可变变更"""
    if type(who) is not str or not who:
        raise TypeError(f"who must be non-empty str, got {who!r}")
    return InterruptChange(owner, who)


def emit(topic: str, payload: JSON = None, *, owner: str = "") -> Emit:
    """构造提交后派发的不可变事件负载"""
    if type(topic) is not str or not topic:
        raise TypeError(f"topic must be non-empty str, got {topic!r}")
    return Emit(owner, topic, frozen(payload))
