"""
内核世界只读视图、防呆护栏异常与冷数据深冻结
==========================================
提供三条 Python 防呆护栏的核心原语：
1. ReadOnlyViolationError：只读锁生效期间拦截一切写操作（含泄露的可变引用）；
2. StaleViewError：epoch 步进后访问过期 ReadOnlyWorldView 立即报错；
3. freeze_cold：委托内核持久化冻结（dict/Mapping -> 已校验持久化 Map，
   list/tuple -> tuple），拒绝非 JSON 类型（如 set/frozenset 与非 str 映射键），
   同时严格保留标量类型与 -0.0 符号位。
"""

from collections.abc import Mapping
from typing import Protocol, cast

from Script.Kernel.journal import MISSING, MissingType
from Script.Kernel.schema import SchemaLayout
from Script.Kernel.state import JSON, Action, GameState, frozen

type ColdValue = JSON
type Slot = tuple[str, ...]

CLOCK: Slot = ("clock",)
""" 时钟槽 """
ROSTER: Slot = ("roster",)
""" 角色名册遍历或增删槽 """
GLOBAL_ALL: Slot = ("global_all",)
""" 全局数据表遍历槽 """
INDEX_ALL: Slot = ("index_all",)
""" 派生索引表遍历槽 """
UNTRACKED: Slot = ("untracked",)
""" 触发求值发生未追踪读取时的兜底标记槽 """


def column_slot(who: str | None, table: str, field: str | None) -> Slot:
    if who is None:
        return ("g", table) if field is None else ("gf", table, field)
    return ("c", who, table) if field is None else ("cf", who, table, field)


class ReadOnlyViolationError(RuntimeError):
    """在只读保护区间内尝试写入 World 时抛出的护栏异常"""


class StaleViewError(RuntimeError):
    """访问所属 World epoch 已变更的过期 ReadOnlyWorldView 时抛出的护栏异常"""


def freeze_cold(value: object) -> ColdValue:
    """递归冻结冷区容器为已校验深不可变 JSON，严格保持标量类型与 IEEE-754 符号位"""
    return frozen(cast(JSON, value))


class WorldReader:
    """支持只读世界接口（World / ReadOnlyWorldView / 预览适配器）的轻量标记基类"""

    __slots__ = ()


class _ReadableWorld(Protocol):
    """ReadOnlyWorldView 绑定的底层只读能力协议（避免与 world.py 循环导入）"""

    @property
    def clock(self) -> int: ...

    @property
    def sub(self) -> int: ...

    @property
    def epoch(self) -> int: ...

    @property
    def layout(self) -> SchemaLayout: ...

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

    def has_table(self, who: str | None, key: str) -> bool: ...

    def get_index(self, key: str) -> JSON: ...

    def get_table(self, who: str | None, key: str) -> ColdValue: ...

    def get_family(self, who: str | None, key: str) -> ColdValue: ...

    def get_bag(self, who: str | None, key: str) -> ColdValue: ...

    def snapshot(self) -> GameState: ...


class ReadOnlyWorldView(WorldReader):
    """严格只读的代际感知世界视图：零写方法，每次读取校验 epoch 一致性并可选记录状态槽"""

    __slots__ = ("_world", "_epoch", "_reads")

    _world: _ReadableWorld
    _epoch: int
    _reads: set[Slot] | None

    def __init__(
        self, world: _ReadableWorld, *, reads: set[Slot] | None = None
    ) -> None:
        """绑定底层世界、记录创建时刻的 epoch 并可选开启读槽记录"""
        object.__setattr__(self, "_world", world)
        object.__setattr__(self, "_epoch", world.epoch)
        object.__setattr__(self, "_reads", reads)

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
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(CLOCK)
        return world.clock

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
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(ROSTER)
        return world.character_keys()

    def has_character(self, key: str) -> bool:
        """判断指定角色键当前是否活跃"""
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(("e", key))
        return world.has_character(key)

    def row_of(self, key: str) -> int:
        """查询活跃角色键对应的列式行号"""
        return self._check_fresh().row_of(key)

    def key_of(self, row: int) -> str:
        """查询活跃行号对应的角色键"""
        return self._check_fresh().key_of(row)

    def action(self, who_or_row: str | int) -> Action:
        """读取指定角色键或行号的当前不可变行动"""
        world = self._check_fresh()
        act = world.action(who_or_row)
        if self._reads is not None:
            self._reads.add(("a", act.who))
        return act

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        """按 (row, slot_id) 读取角色列值（缺失时返回列默认值）"""
        world = self._check_fresh()
        val = world.get_col(row, slot_id)
        if self._reads is not None:
            col = world.layout.character.columns[slot_id]
            who = world.key_of(row)
            self._reads.add(("e", who))
            self._reads.add(column_slot(who, col.table, col.field))
        return val

    def get_global_col(self, slot_id: int) -> ColdValue:
        """按 slot_id 读取全局列值（缺失时返回列默认值）"""
        world = self._check_fresh()
        val = world.get_global_col(slot_id)
        if self._reads is not None:
            col = world.layout.global_.columns[slot_id]
            self._reads.add(column_slot(None, col.table, col.field))
        return val

    def get_struct_field(
        self, who: str | None, table: str, field: str
    ) -> ColdValue:
        """读取角色或全局结构体表的单个字段值"""
        world = self._check_fresh()
        if self._reads is not None:
            if who is None:
                layout = world.layout.global_
            else:
                self._reads.add(("e", who))
                layout = world.layout.character
            declared = (table, field) in layout.column_index
            self._reads.add(
                column_slot(who, table, field if declared else None)
            )
        return world.get_struct_field(who, table, field)

    def has_table(self, who: str | None, key: str) -> bool:
        """判断角色或全局任意表当前是否显式存在"""
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(("g", key) if who is None else ("c", who, key))
        return world.has_table(who, key)

    def get_index(self, key: str) -> JSON:
        """读取运行态派生索引表中的指定键，缺失时返回 None"""
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(("i", key))
        return world.get_index(key)

    def get_index_entry(
        self, key: str, subkey: str, default: JSON = None
    ) -> JSON | MissingType:
        """读取派生索引映射表的单个子键并记录细粒度索引子槽；整表缺失时返回 MISSING"""
        world = self._check_fresh()
        raw = world.get_index(key)
        if isinstance(raw, Mapping):
            if self._reads is not None:
                self._reads.add(("ip", key))
                self._reads.add(("is", key, subkey))
            return raw.get(subkey, default)
        if self._reads is not None:
            self._reads.add(("i", key))
        return MISSING

    def get_table(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局整张表的不可变视图（含标量、结构体、族表、兜底表与扩展键）"""
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(("g", key) if who is None else ("c", who, key))
        return world.get_table(who, key)

    def get_family(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局族表的只读不可变映射"""
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(("g", key) if who is None else ("c", who, key))
        return world.get_family(who, key)

    def get_bag(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局兜底表的深冻结值"""
        world = self._check_fresh()
        if self._reads is not None:
            self._reads.add(("g", key) if who is None else ("c", who, key))
        return world.get_bag(who, key)

    def mark_untracked(self) -> None:
        """记录非追踪读取哨兵，避免触发器追踪器遗漏后续依赖"""
        if self._reads is not None:
            self._reads.add(UNTRACKED)

    def snapshot(self) -> GameState:
        """物化一份不受后续变更影响的不可变 GameState 快照"""
        world = self._check_fresh()
        self.mark_untracked()
        return world.snapshot()
