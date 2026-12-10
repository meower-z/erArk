"""
内核列式世界核心基座（_WorldBase）
==================================
持有 World 的全部 __slots__ 存储、生命周期初始化、只读/缓冲锁状态、
时钟与通知发件箱、行容量管理、零拷贝缓冲视图导出与角色名册/行动管理。
"""

from __future__ import annotations

from array import array
from collections import deque

from Script.Kernel import _world_undo
from Script.Kernel._world_encoding import (
    _CHAR_TAGS,
    _GLOBAL_TAGS,
    I64_MAX,
    I64_MIN,
    AnyNotice,
    BufferLayout,
    EnumInterner,
)
from Script.Kernel._world_store import _ScopeStore
from Script.Kernel.journal import (
    LANE_CLOCK,
    LANE_SUB,
    OBJ_ACTION,
    OBJ_ADD_CHAR,
    OBJ_CLOCK_BIG,
    OBJ_OUTBOX,
    OBJ_REMOVE_CHAR,
    OBJ_SUB_BIG,
    SCOPE_ACTION,
    SCOPE_CLOCK,
    SCOPE_ROSTER,
    Journal,
)
from Script.Kernel.schema import (
    ColumnKind,
    Schema,
    SchemaLayout,
    default_schema,
)
from Script.Kernel.state import Action, ActionStatus, frozen_action
from Script.Kernel.world_views import ReadOnlyViolationError

type _DirtyBatch = tuple[int, frozenset[int], frozenset[int], frozenset[str]]


class _WorldBase:
    """World 的核心存储、名册、时钟与缓冲生命周期基类"""

    __slots__ = (
        "_schema",
        "_layout",
        "_interner",
        "_clock",
        "_sub",
        "_epoch",
        "_read_only_depth",
        "_buffer_lock_depth",
        "_journal",
        "_outbox",
        "_capacity",
        "_next_row",
        "_free_rows",
        "_key_to_row",
        "_row_to_key",
        "_cached_keys",
        "_rank",
        "_actions",
        "_char_store",
        "_global_store",
        "_dirty_base_epoch",
        "_global_dirty_epoch",
        "_dirty_action_rows",
        "_dirty_roster_keys",
        "_pending_roster_keys",
        "_dirty_history",
    )

    def __init__(
        self,
        schema: Schema | None = None,
        *,
        clock: int = 0,
        sub: int = 0,
        initial_capacity: int = 16,
    ) -> None:
        """依据给定 Schema（默认全局模式）初始化列式存储与事务日志"""
        if type(clock) is not int:
            raise TypeError("clock must be exact int")
        if type(sub) is not int:
            raise TypeError("sub must be exact int")
        if type(initial_capacity) is not int or initial_capacity < 0:
            raise ValueError("initial_capacity must be a non-negative int")
        resolved = default_schema() if schema is None else schema
        layout = resolved.column_layout()
        self._schema: Schema = resolved
        self._layout: SchemaLayout = layout
        self._interner: EnumInterner = EnumInterner()
        self._clock: int = clock
        self._sub: int = sub
        self._epoch: int = 0
        self._read_only_depth: int = 0
        self._buffer_lock_depth: int = 0
        self._journal: Journal = Journal()
        self._outbox: list[AnyNotice] = []

        for slot in (*layout.character.columns, *layout.global_.columns):
            if slot.spec.kind is ColumnKind.ENUM and isinstance(
                slot.spec.table, tuple
            ):
                self._interner.seed(slot.spec.table)

        cap = max(initial_capacity, 1)
        self._capacity: int = cap
        self._next_row: int = 0
        self._free_rows: list[int] = []
        self._key_to_row: dict[str, int] = {}
        self._row_to_key: list[str | None] = [None] * cap
        self._cached_keys: tuple[str, ...] | None = ()
        self._rank: array[int] = array("q", [-1] * cap)
        self._actions: list[Action | None] = [None] * cap
        self._char_store = _ScopeStore(
            resolved,
            layout.character,
            resolved.tables_by_scope("character"),
            _CHAR_TAGS,
            cap,
            self._interner,
            self._journal,
        )
        self._global_store = _ScopeStore(
            resolved,
            layout.global_,
            resolved.tables_by_scope("global"),
            _GLOBAL_TAGS,
            1,
            self._interner,
            self._journal,
        )
        self._dirty_base_epoch, self._global_dirty_epoch = 0, -1
        self._dirty_action_rows: set[int] = set()
        self._dirty_roster_keys: set[str] = set()
        self._pending_roster_keys: set[str] = set()
        self._dirty_history: deque[_DirtyBatch] = deque()

    @property
    def schema(self) -> Schema:
        """返回本世界绑定的状态模式"""
        return self._schema

    @property
    def layout(self) -> SchemaLayout:
        """返回本世界绑定的确定性双作用域列布局"""
        return self._layout

    @property
    def journal(self) -> Journal:
        """返回本世界的事务日志与变更订阅流"""
        return self._journal

    @property
    def epoch(self) -> int:
        """返回当前只读视图代际号"""
        return self._epoch

    @property
    def read_only_depth(self) -> int:
        """返回当前活跃只读保护锁的嵌套深度"""
        return self._read_only_depth

    @property
    def capacity(self) -> int:
        """返回当前角色行缓冲容量"""
        return self._capacity

    @property
    def rank(self) -> array[int]:
        """返回各角色行在当前活跃名册中的字典序排名（非活跃行为 -1）"""
        return self._rank

    @property
    def clock(self) -> int:
        """读取当前全局时钟分钟数"""
        return self._clock

    @clock.setter
    def clock(self, value: int) -> None:
        self.set_clock(value)

    @property
    def sub(self) -> int:
        """读取当前子步计数"""
        return self._sub

    @sub.setter
    def sub(self, value: int) -> None:
        self.set_sub(value)

    @property
    def actions(self) -> list[Action]:
        """返回当前全部活跃角色的不可变行动列表"""
        return [
            act for act in self._actions[: self._next_row] if act is not None
        ]

    @property
    def outbox(self) -> list[AnyNotice]:
        """返回当前待派发通知发件箱的浅副本"""
        return list(self._outbox)

    def _require_writable(self) -> None:
        if self._read_only_depth > 0:
            raise ReadOnlyViolationError(
                "World is locked read-only: mutation is forbidden"
            )

    def _recompute_rank(self) -> None:
        keys = tuple(sorted(self._key_to_row))
        self._cached_keys = keys
        rank = self._rank
        for row in range(self._next_row):
            rank[row] = -1
        for idx, key in enumerate(keys):
            rank[self._key_to_row[key]] = idx

    def _grow_capacity(self, min_capacity: int) -> None:
        if self._buffer_lock_depth > 0:
            raise RuntimeError(
                "cannot resize World buffers while buffers are locked"
            )
        new_cap = self._capacity
        while new_cap < min_capacity:
            new_cap *= 2
        delta = new_cap - self._capacity
        self._char_store.grow(delta)
        self._rank.extend(array("q", [-1] * delta))
        self._row_to_key.extend([None] * delta)
        self._actions.extend([None] * delta)
        self._capacity = new_cap

    def reserve(self, capacity: int) -> None:
        """提前预留至少 capacity 行的连续列缓冲，避免在 lock_buffers 期间触发扩容"""
        self._require_writable()
        if type(capacity) is not int or capacity < 0:
            raise ValueError("capacity must be a non-negative int")
        if capacity > self._capacity:
            self._grow_capacity(capacity)

    def buffer_views(
        self,
    ) -> tuple[memoryview, memoryview, memoryview, memoryview, BufferLayout]:
        """导出四条连续 array('q') 列缓冲的零拷贝 memoryview 及布局元数据"""
        cs = self._char_store
        gs = self._global_store
        meta = BufferLayout(
            char_stride=cs.stride,
            global_stride=gs.stride,
            row_count=len(self._key_to_row),
            row_limit=self._next_row,
            capacity=self._capacity,
            itemsize=cs.cells.itemsize,
            char_col_offsets=self._layout.character.column_index,
            global_col_offsets=self._layout.global_.column_index,
        )
        return (
            memoryview(cs.cells),
            memoryview(cs.dens),
            memoryview(gs.cells),
            memoryview(gs.dens),
            meta,
        )

    def _clear_dirty(self) -> None:
        self._char_store.dirty_rows.clear()
        self._char_store.dirty_unindexed_tables.clear()
        self._global_store.dirty_rows.clear()
        self._global_store.dirty_unindexed_tables.clear()
        self._dirty_action_rows.clear()
        self._dirty_roster_keys.clear()
        self._pending_roster_keys.clear()
        self._dirty_history.clear()
        self._global_dirty_epoch, self._dirty_base_epoch = -1, self._epoch

    def bump_epoch(self) -> int:
        """递增世界代际号，归档本代际脏行并使此前创建的所有 ReadOnlyWorldView 立即过期"""
        return _world_undo.archive_dirty_and_bump_epoch(self)

    def set_clock(self, value: int) -> None:
        """更新全局时钟并记录撤销与变更流"""
        self._require_writable()
        if type(value) is not int:
            raise TypeError("clock must be exact int")
        old = self._clock
        if old == value:
            return
        if self._journal.mark_depth > 0:
            if I64_MIN <= old <= I64_MAX:
                self._journal.record_scalar(LANE_CLOCK, 0, old, 0)
            else:
                self._journal.record_object(OBJ_CLOCK_BIG, 0, 0, old)
        self._clock = value
        self._journal.record_change(SCOPE_CLOCK, 0, 0)

    def set_sub(self, value: int) -> None:
        """更新子步计数并记录撤销与变更流"""
        self._require_writable()
        if type(value) is not int:
            raise TypeError("sub must be exact int")
        old = self._sub
        if old == value:
            return
        if self._journal.mark_depth > 0:
            if I64_MIN <= old <= I64_MAX:
                self._journal.record_scalar(LANE_SUB, 0, old, 0)
            else:
                self._journal.record_object(OBJ_SUB_BIG, 0, 0, old)
        self._sub = value
        self._journal.record_change(SCOPE_CLOCK, 0, 1)

    def emit_notice(self, notice: AnyNotice) -> None:
        """向通知发件箱追加一条通知并支持事务/投机回滚"""
        self._require_writable()
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_OUTBOX, 0, 0, tuple(self._outbox))
        self._outbox.append(notice)

    def drain_outbox(self) -> tuple[AnyNotice, ...]:
        """排空并返回当前全部待派发通知，支持事务/投机回滚"""
        self._require_writable()
        if not self._outbox:
            return ()
        snapshot = tuple(self._outbox)
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_OUTBOX, 0, 0, snapshot)
        self._outbox.clear()
        return snapshot

    def character_keys(self) -> tuple[str, ...]:
        """按确定性字典序返回全部活跃角色键元组"""
        cached = self._cached_keys
        if cached is not None:
            return cached
        keys = tuple(sorted(self._key_to_row))
        self._cached_keys = keys
        return keys

    def has_character(self, key: str) -> bool:
        """判断指定角色键是否活跃"""
        return key in self._key_to_row

    def row_of(self, key: str) -> int:
        """返回活跃角色键对应的行号，不存在时抛 KeyError"""
        return self._key_to_row[key]

    def key_of(self, row: int) -> str:
        """返回活跃行号对应的角色键，越界抛 IndexError，空槽抛 KeyError"""
        if row < 0 or row >= self._next_row:
            raise IndexError(f"row {row} out of range")
        key = self._row_to_key[row]
        if key is None:
            raise KeyError(f"row {row} is inactive")
        return key

    def _resolve_row(self, who_or_row: str | int) -> int:
        if type(who_or_row) is str:
            assert isinstance(who_or_row, str)
            return self._key_to_row[who_or_row]
        if type(who_or_row) is int:
            assert isinstance(who_or_row, int)
            self.key_of(who_or_row)
            return who_or_row
        raise TypeError(f"expected str key or int row, got {who_or_row!r}")

    def _check_active_row(self, row: int) -> None:
        if row < 0 or row >= self._next_row:
            raise IndexError(f"row {row} out of range")
        if self._row_to_key[row] is None:
            raise KeyError(f"row {row} is inactive")

    def _scope_target(self, who: str | None) -> tuple[_ScopeStore, int]:
        if who is None:
            return self._global_store, 0
        return self._char_store, self._key_to_row[who]

    def action(self, who_or_row: str | int) -> Action:
        """读取角色键或行号对应的当前不可变 Action"""
        row = self._resolve_row(who_or_row)
        act = self._actions[row]
        assert act is not None
        return act

    def set_action(self, who_or_row: str | int, action: Action) -> None:
        """更新角色当前行动，校验 who 一致并记录撤销与变更流"""
        self._require_writable()
        row = self._resolve_row(who_or_row)
        key = self._row_to_key[row]
        assert key is not None
        if not isinstance(action, Action):
            raise TypeError(f"expected Action, got {action!r}")
        if action.who != key:
            raise ValueError(
                f"action.who {action.who!r} does not match character {key!r}"
            )
        frozen_act = frozen_action(action)
        old_act = self._actions[row]
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_ACTION, row, 0, old_act)
        self._actions[row] = frozen_act
        self._dirty_action_rows.add(row)
        self._journal.record_change(SCOPE_ACTION, row, 0)

    def add_character(self, key: str, action: Action | None = None) -> int:
        """新增活跃角色并分配列式行号，维护字典序 rank 与事务日志"""
        self._require_writable()
        if type(key) is not str:
            raise TypeError(f"character key must be str, got {key!r}")
        if key in self._key_to_row:
            raise ValueError(f"character {key!r} already exists")
        if action is None:
            act = Action(
                key,
                "",
                None,
                self._clock,
                0,
                ActionStatus.FINISHED,
                None,
                True,
            )
        else:
            if not isinstance(action, Action):
                raise TypeError(f"expected Action, got {action!r}")
            if action.who != key:
                raise ValueError(
                    f"action.who {action.who!r} does not match {key!r}"
                )
            act = frozen_action(action)
        if self._free_rows:
            row = self._free_rows.pop()
            from_free = True
        else:
            row = self._next_row
            if row >= self._capacity:
                self._grow_capacity(row + 1)
            self._next_row = row + 1
            from_free = False
        self._key_to_row[key] = row
        self._row_to_key[row] = key
        self._actions[row] = act
        self._recompute_rank()
        self._dirty_roster_keys.add(key)
        self._pending_roster_keys.add(key)
        self._char_store.dirty_rows.add(row)
        self._dirty_action_rows.add(row)
        if self._journal.mark_depth > 0:
            self._journal.record_object(OBJ_ADD_CHAR, row, key, from_free)
        self._journal.record_change(SCOPE_ROSTER, row, 0)
        return row

    def remove_character(self, key: str) -> None:
        """移除活跃角色并回收行槽，必要时记录完整行快照以供回滚复原"""
        self._require_writable()
        row = self._key_to_row[key]
        if self._journal.mark_depth > 0:
            act = self._actions[row]
            assert act is not None
            record = _world_undo.snapshot_removed_row(
                self._char_store, row, act
            )
            self._journal.record_object(OBJ_REMOVE_CHAR, row, key, record)
        _world_undo.clear_removed_row(self._char_store, row)
        del self._key_to_row[key]
        self._row_to_key[row] = None
        self._actions[row] = None
        self._free_rows.append(row)
        self._recompute_rank()
        self._dirty_roster_keys.add(key)
        self._pending_roster_keys.add(key)
        self._char_store.dirty_rows.add(row)
        self._dirty_action_rows.add(row)
        self._journal.record_change(SCOPE_ROSTER, row, 0)
