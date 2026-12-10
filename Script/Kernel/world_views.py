"""
内核世界只读视图、防呆护栏异常与冷数据深冻结
==========================================
提供三条 Python 防呆护栏的核心原语：
1. ReadOnlyViolationError：只读锁生效期间拦截一切写操作（含泄露的可变引用）；
2. StaleViewError：epoch 步进后访问过期 ReadOnlyWorldView 立即报错；
3. freeze_cold：递归冻结所有可变容器（dict/Mapping -> MappingProxyType，
   list -> tuple，set -> frozenset），同时严格保留标量类型与 -0.0 符号位。
"""

from collections.abc import Mapping
from enum import Enum as PyEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Protocol

from Script.Kernel.state import Action, GameState

type _ColdScalar = None | bool | int | float | Fraction | str
type ColdValue = (
    _ColdScalar
    | tuple[ColdValue, ...]
    | frozenset[ColdValue]
    | Mapping[ColdValue, ColdValue]
)

_ATOMS: frozenset[type[object]] = frozenset(
    (type(None), bool, int, float, Fraction, str)
)
EMPTY_COLD_MAP: MappingProxyType[ColdValue, ColdValue] = MappingProxyType({})
""" 空只读映射代理单例 """


class ReadOnlyViolationError(RuntimeError):
    """在只读保护区间内尝试写入 World 时抛出的护栏异常"""


class StaleViewError(RuntimeError):
    """访问所属 World epoch 已变更的过期 ReadOnlyWorldView 时抛出的护栏异常"""


def freeze_cold(value: object) -> ColdValue:
    """递归冻结冷区容器为不可变包装，严格保持标量类型与 IEEE-754 符号位"""
    if value is None:
        return None
    kind = type(value)
    if kind in _ATOMS and isinstance(
        value, bool | int | float | Fraction | str
    ):
        return value
    if kind is list:
        assert isinstance(value, list)
        return tuple(freeze_cold(item) for item in value)
    if kind is tuple:
        assert isinstance(value, tuple)
        if not value:
            return ()
        return tuple(freeze_cold(item) for item in value)
    if kind is set or kind is frozenset:
        assert isinstance(value, set | frozenset)
        if not value:
            return frozenset()
        return frozenset(freeze_cold(item) for item in value)
    if kind is dict or isinstance(value, Mapping):
        assert isinstance(value, Mapping)
        if not value:
            return EMPTY_COLD_MAP
        frozen_map: dict[ColdValue, ColdValue] = {
            freeze_cold(k): freeze_cold(v) for k, v in value.items()
        }
        return MappingProxyType(frozen_map)
    if isinstance(value, tuple | list):
        return tuple(freeze_cold(item) for item in value)
    if isinstance(value, set | frozenset):
        return frozenset(freeze_cold(item) for item in value)
    if isinstance(value, PyEnum):
        if isinstance(value, str):
            return str.__str__(value)
        if isinstance(value, int):
            return int.__int__(value)
    raise TypeError(f"unsupported cold value type: {kind.__name__}")


class _ReadableWorld(Protocol):
    """ReadOnlyWorldView 绑定的底层只读能力协议（避免与 world.py 循环导入）"""

    @property
    def clock(self) -> int: ...

    @property
    def sub(self) -> int: ...

    @property
    def epoch(self) -> int: ...

    def character_keys(self) -> tuple[str, ...]: ...

    def has_character(self, key: str) -> bool: ...

    def row_of(self, key: str) -> int: ...

    def key_of(self, row: int) -> str: ...

    def action(self, who_or_row: str | int) -> Action: ...

    def get_col(self, row: int, slot_id: int) -> ColdValue: ...

    def get_global_col(self, slot_id: int) -> ColdValue: ...

    def get_struct_field(
        self, who: str | None, table: str, field: str
    ) -> ColdValue: ...

    def get_table(self, who: str | None, key: str) -> ColdValue: ...

    def get_family(self, who: str | None, key: str) -> ColdValue: ...

    def get_bag(self, who: str | None, key: str) -> ColdValue: ...

    def snapshot(self) -> GameState: ...


class ReadOnlyWorldView:
    """严格只读的代际感知世界视图：零写方法，每次读取校验 epoch 一致性"""

    __slots__ = ("_world", "_epoch")

    _world: _ReadableWorld
    _epoch: int

    def __init__(self, world: _ReadableWorld) -> None:
        """绑定底层世界并记录创建时刻的 epoch"""
        object.__setattr__(self, "_world", world)
        object.__setattr__(self, "_epoch", world.epoch)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(
            f"ReadOnlyWorldView is read-only: cannot set {name!r}"
        )

    def __delattr__(self, name: str) -> None:
        raise AttributeError(
            f"ReadOnlyWorldView is read-only: cannot delete {name!r}"
        )

    def _check_fresh(self) -> _ReadableWorld:
        world = self._world
        if world.epoch != self._epoch:
            raise StaleViewError(
                f"stale ReadOnlyWorldView (view epoch {self._epoch} != "
                f"world epoch {world.epoch})"
            )
        return world

    @property
    def clock(self) -> int:
        """读取当前全局时钟分钟数"""
        return self._check_fresh().clock

    @property
    def sub(self) -> int:
        """读取当前子步计数"""
        return self._check_fresh().sub

    @property
    def epoch(self) -> int:
        """读取视图绑定的当前代际号（若已过期则抛 StaleViewError）"""
        return self._check_fresh().epoch

    def character_keys(self) -> tuple[str, ...]:
        """按字典序返回全部活跃角色键元组"""
        return self._check_fresh().character_keys()

    def has_character(self, key: str) -> bool:
        """判断指定角色键当前是否活跃"""
        return self._check_fresh().has_character(key)

    def row_of(self, key: str) -> int:
        """查询活跃角色键对应的列式行号"""
        return self._check_fresh().row_of(key)

    def key_of(self, row: int) -> str:
        """查询活跃行号对应的角色键"""
        return self._check_fresh().key_of(row)

    def action(self, who_or_row: str | int) -> Action:
        """读取指定角色键或行号的当前不可变行动"""
        return self._check_fresh().action(who_or_row)

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        """按 (row, slot_id) 读取角色列值（缺失时返回列默认值）"""
        return self._check_fresh().get_col(row, slot_id)

    def get_global_col(self, slot_id: int) -> ColdValue:
        """按 slot_id 读取全局列值（缺失时返回列默认值）"""
        return self._check_fresh().get_global_col(slot_id)

    def get_struct_field(
        self, who: str | None, table: str, field: str
    ) -> ColdValue:
        """读取角色或全局结构体表的单个字段值"""
        return self._check_fresh().get_struct_field(who, table, field)

    def get_table(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局整张表的不可变视图（含标量、结构体、族表、兜底表与扩展键）"""
        return self._check_fresh().get_table(who, key)

    def get_family(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局族表的只读不可变映射"""
        return self._check_fresh().get_family(who, key)

    def get_bag(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局兜底表的深冻结值"""
        return self._check_fresh().get_bag(who, key)

    def snapshot(self) -> GameState:
        """物化一份不受后续变更影响的不可变 GameState 快照"""
        return self._check_fresh().snapshot()
