"""
内核玩法契约不可变变更原语与认领迁移上下文
==========================================
定义六种受归属约束的不可变 Change 代数数据类型、契约异常类型，
以及透明覆盖在编角色与离场停放表的 ClaimContext。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from Script.Kernel.state import EMPTY_DATA, JSON, frozen, map_delete, map_set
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
    from Script.Kernel._contract_plugin import Plugin
    from Script.Kernel._contract_view import BaseView
    from Script.Kernel.world import World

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
type ClaimFn = Callable[["ClaimContext"], None]
type AdoptFn = Callable[["BaseView"], Changes]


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


def encode_change(change: Change) -> JSON:
    match change:
        case FieldSet(owner, field, who, value):
            return ("set", owner, field.key, who, value)
        case FieldAdd(owner, field, who, delta):
            return ("add", owner, field.key, who, delta)
        case MapPut(owner, table, who, key, value):
            return ("put", owner, table.key, who, key, value)
        case MapDelete(owner, table, who, key):
            return ("delete", owner, table.key, who, key)
        case InterruptChange(owner, who):
            return ("interrupt", owner, who)
        case Emit(owner, topic, payload):
            return ("emit", owner, topic, payload)


def decode_change(
    raw: JSON, plugin_of: Callable[[str], Plugin | None]
) -> Change:
    match raw:
        case ("emit", str(owner), str(topic), payload):
            return emit(topic, payload, owner=owner)
        case ("interrupt", str(owner), str(who)):
            return interrupt(who, owner=owner)
        case (op, str(owner), str(key), (str() | None) as who, *args):
            plugin = plugin_of(owner)
            if plugin is None:
                raise RuntimeError(f"inactive pick draft plugin {owner!r}")
            match op, args:
                case "set", [value]:
                    return FieldSet(owner, plugin._fields[key], who, value)
                case "add", [delta] if isinstance(
                    delta, int | float | Fraction
                ):
                    return FieldAdd(owner, plugin._fields[key], who, delta)
                case "put", [str(subkey), value]:
                    return MapPut(owner, plugin._maps[key], who, subkey, value)
                case "delete", [str(subkey)]:
                    return MapDelete(owner, plugin._maps[key], who, subkey)
    raise RuntimeError(f"invalid pick draft change {raw!r}")


class ClaimContext:
    """旧档键认领迁移上下文：透明覆盖在编角色、离场停放角色与全局表"""

    __slots__ = ("_world", "_offstage_key")

    def __init__(self, world: World, offstage_key: str | None = None) -> None:
        self._world = world
        self._offstage_key = offstage_key

    def _offstage_map(self) -> Mapping[str, JSON] | None:
        key = self._offstage_key
        if key is None or not self._world.has_table(None, key):
            return None
        raw = self._world.get_table(None, key)
        return raw if isinstance(raw, Mapping) else None

    def characters(self) -> tuple[str, ...]:
        """返回在编角色与离场停放角色的排序键并集"""
        names = set(self._world.character_keys())
        off = self._offstage_map()
        if off is not None:
            names.update(off.keys())
        return tuple(sorted(names))

    def is_offstage(self, who: str) -> bool:
        """判断指定角色当前是否位于离场停放表而非活跃名册"""
        return not self._world.has_character(who) and (
            (off := self._offstage_map()) is not None and who in off
        )

    def get_legacy(self, key: str, who: str | None = None) -> JSON:
        """读取全局、在编角色或离场停放角色的旧档键值，缺失返回 None"""
        if who is None:
            return (
                self._world.get_table(None, key)
                if self._world.has_table(None, key)
                else None
            )
        if self._world.has_character(who):
            return (
                self._world.get_table(who, key)
                if self._world.has_table(who, key)
                else None
            )
        off = self._offstage_map()
        if off is None:
            return None
        entry = off.get(who)
        return entry.get(key) if isinstance(entry, Mapping) else None

    def has_field(
        self, field: "CharacterField | GlobalField", who: str | None = None
    ) -> bool:
        """判断目标插件字段是否已存在于全局、在编角色或离场停放条目中"""
        if who is None:
            return self._world.has_table(None, field.key)
        if self._world.has_character(who):
            return self._world.has_table(who, field.key)
        off = self._offstage_map()
        if off is None:
            return False
        entry = off.get(who)
        return isinstance(entry, Mapping) and field.key in entry

    def set_field(
        self,
        field: "CharacterField | GlobalField",
        value: JSON,
        who: str | None = None,
    ) -> None:
        """校验边界并将迁移值写入全局、在编角色或离场停放表"""
        from Script.Kernel._contract_fields import validate_column_value

        checked = validate_column_value(
            field.column,
            value,
            min_value=field.min_value,
            max_value=field.max_value,
        )
        if who is None:
            self._world.set_table(None, field.key, checked)
            return
        if self._world.has_character(who):
            self._world.set_table(who, field.key, checked)
            return
        off_key = self._offstage_key
        if off_key is None:
            raise KeyError(who)
        off = self._offstage_map()
        if off is None or who not in off:
            raise KeyError(who)
        entry = off[who]
        base = entry if isinstance(entry, Mapping) else EMPTY_DATA
        updated_entry = map_set(base, field.key, checked)
        self._world.set_table(None, off_key, map_set(off, who, updated_entry))

    def delete_legacy(self, key: str, who: str | None = None) -> None:
        """删除全局、在编角色或离场停放表中的旧档键"""
        if who is None:
            self._world.delete_table(None, key)
            return
        if self._world.has_character(who):
            self._world.delete_table(who, key)
            return
        off_key = self._offstage_key
        if off_key is None:
            return
        off = self._offstage_map()
        if off is None or who not in off:
            return
        entry = off[who]
        if isinstance(entry, Mapping) and key in entry:
            updated_entry = map_delete(entry, key)
            self._world.set_table(
                None, off_key, map_set(off, who, updated_entry)
            )

    def delete_legacy_field(
        self, key: str, subkey: str, who: str | None = None
    ) -> None:
        """删除全局、在编角色或离场停放表中单个共享结构体/映射表的指定子键"""
        if who is None or self._world.has_character(who):
            if not self._world.has_table(who, key):
                return
            current = self._world.get_table(who, key)
            if isinstance(current, Mapping) and subkey in current:
                updated = map_delete(current, subkey)
                if updated:
                    self._world.set_table(who, key, updated)
                else:
                    self._world.delete_table(who, key)
            return
        off_key = self._offstage_key
        if off_key is None:
            return
        off = self._offstage_map()
        if off is None or who not in off:
            return
        entry = off[who]
        if not isinstance(entry, Mapping) or key not in entry:
            return
        subtable = entry[key]
        if not isinstance(subtable, Mapping) or subkey not in subtable:
            return
        updated_sub = map_delete(subtable, subkey)
        updated_entry = (
            map_set(entry, key, updated_sub)
            if updated_sub
            else map_delete(entry, key)
        )
        self._world.set_table(None, off_key, map_set(off, who, updated_entry))
