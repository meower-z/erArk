"""
内核列式世界撤销重放、角色行回收快照与零开销上下文管理器
========================================================
封装 Journal 标量/对象撤销回调的实现逻辑、角色移除行的快照/清理/复原辅助函数，
以及 lock_buffers / read_only_guard / speculate / transaction 四个零生成器上下文管理器。
"""

from __future__ import annotations

from types import TracebackType
from typing import TYPE_CHECKING

from Script.Kernel import _world_structs
from Script.Kernel._world_encoding import _RemovedCharRecord
from Script.Kernel._world_store import _ScopeStore
from Script.Kernel.effects import Notice
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_CHAR_COL_PRESENT,
    LANE_CHAR_STRUCT_PRESENT,
    LANE_CLOCK,
    LANE_GLOBAL_CELL,
    LANE_GLOBAL_COL_PRESENT,
    LANE_GLOBAL_STRUCT_PRESENT,
    LANE_SUB,
    MISSING,
    OBJ_ACTION,
    OBJ_ADD_CHAR,
    OBJ_CLOCK_BIG,
    OBJ_OUTBOX,
    OBJ_REMOVE_CHAR,
    OBJ_SUB_BIG,
)
from Script.Kernel.state import Action
from Script.Kernel.world_views import ReadOnlyWorldView

if TYPE_CHECKING:
    from Script.Kernel._world_base import _WorldBase
    from Script.Kernel.world import World

_DIRTY_HISTORY_LIMIT = 64
_EMPTY_INT_FSET: frozenset[int] = frozenset()
_EMPTY_STR_FSET: frozenset[str] = frozenset()

type _DirtySnapshot = tuple[
    int,
    int,
    int,
    frozenset[int],
    frozenset[str],
    frozenset[int],
    frozenset[str],
    frozenset[int],
    frozenset[str],
    frozenset[str],
]


def clear_pending_flush(world: _WorldBase) -> None:
    """清空尚未回流的非索引表名与待上报角色名册集合"""
    if world._char_store.dirty_unindexed_tables:
        world._char_store.dirty_unindexed_tables.clear()
    if world._global_store.dirty_unindexed_tables:
        world._global_store.dirty_unindexed_tables.clear()
    if world._pending_roster_keys:
        world._pending_roster_keys.clear()


def snapshot_dirty(world: _WorldBase) -> _DirtySnapshot:
    """截取当前脏行、脏名册、脏历史水位与待回流名册快照，供回滚精确复原"""
    return (
        len(world._dirty_history),
        world._dirty_base_epoch,
        world._global_dirty_epoch,
        frozenset(world._char_store.dirty_rows),
        frozenset(world._char_store.dirty_unindexed_tables),
        frozenset(world._global_store.dirty_rows),
        frozenset(world._global_store.dirty_unindexed_tables),
        frozenset(world._dirty_action_rows),
        frozenset(world._dirty_roster_keys),
        frozenset(world._pending_roster_keys),
    )


def restore_dirty(world: _WorldBase, snap: _DirtySnapshot) -> None:
    """回滚后恢复脏追踪与待回流名册状态，防止已撤销的名册或行变更泄漏进历史或监听"""
    (
        hist_len,
        base_ep,
        glob_ep,
        c_rows,
        c_unidx,
        g_rows,
        g_unidx,
        a_rows,
        r_keys,
        p_roster,
    ) = snap
    world._char_store.dirty_unindexed_tables.clear()
    world._char_store.dirty_unindexed_tables.update(c_unidx)
    world._global_store.dirty_unindexed_tables.clear()
    world._global_store.dirty_unindexed_tables.update(g_unidx)
    world._pending_roster_keys.clear()
    world._pending_roster_keys.update(p_roster)
    if world._dirty_base_epoch == base_ep:
        while len(world._dirty_history) > hist_len:
            world._dirty_history.pop()
        world._global_dirty_epoch = glob_ep
        world._char_store.dirty_rows.clear()
        world._char_store.dirty_rows.update(c_rows)
        world._global_store.dirty_rows.clear()
        world._global_store.dirty_rows.update(g_rows)
        world._dirty_action_rows.clear()
        world._dirty_action_rows.update(a_rows)
        world._dirty_roster_keys.clear()
        world._dirty_roster_keys.update(r_keys)
    else:
        world._dirty_base_epoch = max(world._dirty_base_epoch, world._epoch + 1)


def archive_dirty_and_bump_epoch(world: _WorldBase) -> int:
    """归档本代际脏行、行动与名册变更集并递增世界代际号"""
    cur = world._epoch
    if world._global_store.dirty_rows:
        world._global_dirty_epoch = cur
        world._global_store.dirty_rows.clear()
    d_rows = world._char_store.dirty_rows
    a_rows = world._dirty_action_rows
    r_keys = world._dirty_roster_keys
    if d_rows or a_rows or r_keys:
        if len(world._dirty_history) == _DIRTY_HISTORY_LIMIT:
            world._dirty_base_epoch = world._dirty_history.popleft()[0] + 1
        world._dirty_history.append(
            (
                cur,
                frozenset(d_rows) if d_rows else _EMPTY_INT_FSET,
                frozenset(a_rows) if a_rows else _EMPTY_INT_FSET,
                frozenset(r_keys) if r_keys else _EMPTY_STR_FSET,
            )
        )
        d_rows.clear()
        a_rows.clear()
        r_keys.clear()
    world._epoch = cur + 1
    return world._epoch


def snapshot_removed_row(
    store: _ScopeStore, row: int, action: Action
) -> _RemovedCharRecord:
    """为即将移除的角色行截取完整快照以支持事务回滚复原"""
    c_start = row * store.stride
    c_end = c_start + store.stride
    s_start = row * store.struct_count
    s_end = s_start + store.struct_count
    f_start = row * store.fam_count
    b_start = row * store.bag_count
    row_extras = store.extras[row]
    return _RemovedCharRecord(
        action=action,
        cells=store.cells[c_start:c_end],
        dens=store.dens[c_start:c_end],
        col_present=bytes(store.col_present[c_start:c_end]),
        struct_present=bytes(store.struct_present[s_start:s_end]),
        spills=tuple(
            (idx, store.spill[idx])
            for idx in range(c_start, c_end)
            if idx in store.spill
        ),
        struct_extras=tuple(
            (idx, tuple(store.struct_extras[idx].items()))
            for idx in range(s_start, s_end)
            if idx in store.struct_extras
        ),
        struct_raw=tuple(
            (idx, store.struct_raw[idx])
            for idx in range(s_start, s_end)
            if idx in store.struct_raw
        ),
        families=tuple(store.families[f_start : f_start + store.fam_count]),
        bags=tuple(store.bags[b_start : b_start + store.bag_count]),
        extras=None if row_extras is None else tuple(row_extras.items()),
    )


def clear_removed_row(store: _ScopeStore, row: int) -> None:
    """清零指定行的热冷列与扩展槽位，准备回收行号"""
    c_start = row * store.stride
    for idx in range(c_start, c_start + store.stride):
        store.cells[idx] = 0
        store.dens[idx] = 0
        store.col_present[idx] = 0
        store.spill.pop(idx, None)
    s_start = row * store.struct_count
    for idx in range(s_start, s_start + store.struct_count):
        store.struct_present[idx] = 0
        store.struct_extras.pop(idx, None)
        store.struct_raw.pop(idx, None)
    f_start = row * store.fam_count
    for idx in range(f_start, f_start + store.fam_count):
        store.families[idx] = MISSING
    b_start = row * store.bag_count
    for idx in range(b_start, b_start + store.bag_count):
        store.bags[idx] = MISSING
    store.extras[row] = None
    store.dirty_rows.add(row)


def restore_removed_row(
    store: _ScopeStore, row: int, record: _RemovedCharRecord
) -> None:
    """按移除快照精确复原指定行的热冷列与扩展槽位"""
    c_start = row * store.stride
    c_end = c_start + store.stride
    store.cells[c_start:c_end] = record.cells
    store.dens[c_start:c_end] = record.dens
    store.col_present[c_start:c_end] = record.col_present
    for idx, sval in record.spills:
        store.spill[idx] = sval
    s_start = row * store.struct_count
    s_end = s_start + store.struct_count
    store.struct_present[s_start:s_end] = record.struct_present
    for idx, pairs in record.struct_extras:
        store.struct_extras[idx] = {k: v for k, v in pairs}
    for idx, rval in record.struct_raw:
        store.struct_raw[idx] = rval
    f_start = row * store.fam_count
    store.families[f_start : f_start + store.fam_count] = list(record.families)
    b_start = row * store.bag_count
    store.bags[b_start : b_start + store.bag_count] = list(record.bags)
    store.extras[row] = (
        None if record.extras is None else {k: v for k, v in record.extras}
    )
    store.dirty_rows.add(row)


def apply_world_scalar_undo(
    world: World, lane_tag: int, flat_index: int, old_num: int, old_den: int
) -> None:
    """应用一条 Journal int64 标量撤销记录到目标 World"""
    if lane_tag == LANE_CHAR_CELL:
        world._char_store.cells[flat_index] = old_num
        world._char_store.dens[flat_index] = old_den
        world._char_store.dirty_rows.add(flat_index // world._char_store.stride)
    elif lane_tag == LANE_GLOBAL_CELL:
        world._global_store.cells[flat_index] = old_num
        world._global_store.dens[flat_index] = old_den
        world._global_store.dirty_rows.add(0)
    elif lane_tag == LANE_CHAR_COL_PRESENT:
        world._char_store.col_present[flat_index] = old_num
        world._char_store.dirty_rows.add(flat_index // world._char_store.stride)
    elif lane_tag == LANE_GLOBAL_COL_PRESENT:
        world._global_store.col_present[flat_index] = old_num
        world._global_store.dirty_rows.add(0)
    elif lane_tag == LANE_CHAR_STRUCT_PRESENT:
        world._char_store.struct_present[flat_index] = old_num
        world._char_store.dirty_rows.add(
            flat_index // world._char_store.struct_count
        )
    elif lane_tag == LANE_GLOBAL_STRUCT_PRESENT:
        world._global_store.struct_present[flat_index] = old_num
        world._global_store.dirty_rows.add(0)
    elif lane_tag == LANE_CLOCK:
        world._clock = old_num
    elif lane_tag == LANE_SUB:
        world._sub = old_num
    else:
        raise RuntimeError(f"unknown scalar undo lane_tag {lane_tag}")


def apply_world_object_undo(
    world: World, op_tag: int, index: int, aux: object, old_value: object
) -> None:
    """应用一条 Journal 对象撤销记录到目标 World"""
    if _world_structs.apply_scope_object_undo(
        world._char_store, op_tag, index, aux, old_value
    ):
        return
    if _world_structs.apply_scope_object_undo(
        world._global_store, op_tag, index, aux, old_value
    ):
        return
    if op_tag == OBJ_ACTION:
        assert isinstance(old_value, Action)
        world._actions[index] = old_value
        world._dirty_action_rows.add(index)
    elif op_tag == OBJ_ADD_CHAR:
        assert isinstance(aux, str)
        assert isinstance(old_value, bool)
        del world._key_to_row[aux]
        world._row_to_key[index] = None
        world._actions[index] = None
        world._rank[index] = -1
        if old_value:
            world._free_rows.append(index)
        elif index == world._next_row - 1:
            world._next_row -= 1
        else:
            world._free_rows.append(index)
        world._recompute_rank()
        world._dirty_roster_keys.add(aux)
        world._char_store.dirty_rows.add(index)
        world._dirty_action_rows.add(index)
    elif op_tag == OBJ_REMOVE_CHAR:
        assert isinstance(aux, str)
        assert isinstance(old_value, _RemovedCharRecord)
        if world._free_rows and world._free_rows[-1] == index:
            world._free_rows.pop()
        elif index in world._free_rows:
            world._free_rows.remove(index)
        restore_removed_row(world._char_store, index, old_value)
        world._actions[index] = old_value.action
        world._key_to_row[aux] = index
        world._row_to_key[index] = aux
        world._recompute_rank()
        world._dirty_roster_keys.add(aux)
        world._dirty_action_rows.add(index)
    elif op_tag == OBJ_OUTBOX:
        assert isinstance(old_value, tuple)
        world._outbox = [item for item in old_value if isinstance(item, Notice)]
    elif op_tag == OBJ_CLOCK_BIG:
        assert isinstance(old_value, int)
        world._clock = old_value
    elif op_tag == OBJ_SUB_BIG:
        assert isinstance(old_value, int)
        world._sub = old_value
    else:
        raise RuntimeError(f"unknown object undo op_tag {op_tag}")


class _BufferLock:
    """World.lock_buffers 的零生成器开销上下文管理器"""

    __slots__ = ("_world",)

    def __init__(self, world: World) -> None:
        self._world = world

    def __enter__(self) -> None:
        self._world._buffer_lock_depth += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._world._buffer_lock_depth -= 1


class _ReadOnlyGuard:
    """World.read_only_guard 的零生成器开销上下文管理器"""

    __slots__ = ("_world",)

    def __init__(self, world: World) -> None:
        self._world = world

    def __enter__(self) -> ReadOnlyWorldView:
        self._world._read_only_depth += 1
        return ReadOnlyWorldView(self._world)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._world._read_only_depth -= 1


class _SpeculateGuard:
    """World.speculate 的零生成器开销上下文管理器"""

    __slots__ = ("_world", "_mark_id", "_dirty_snap")

    def __init__(self, world: World) -> None:
        self._world = world
        self._mark_id = 0
        self._dirty_snap: _DirtySnapshot | None = None

    def __enter__(self) -> World:
        self._world._require_writable()
        self._dirty_snap = snapshot_dirty(self._world)
        self._mark_id = self._world._journal.mark()
        return self._world

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            self._world._journal.rollback_to(self._mark_id, self._world)
            if self._dirty_snap is not None:
                restore_dirty(self._world, self._dirty_snap)
        finally:
            self._world.bump_epoch()


class _TransactionGuard:
    """World.transaction 的零生成器开销上下文管理器"""

    __slots__ = ("_world", "_mark_id", "_dirty_snap")

    def __init__(self, world: World) -> None:
        self._world = world
        self._mark_id = 0
        self._dirty_snap: _DirtySnapshot | None = None

    def __enter__(self) -> World:
        self._world._require_writable()
        self._dirty_snap = snapshot_dirty(self._world)
        self._mark_id = self._world._journal.mark()
        return self._world

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None:
                self._world._journal.commit_mark(self._mark_id)
            else:
                self._world._journal.rollback_to(self._mark_id, self._world)
                if self._dirty_snap is not None:
                    restore_dirty(self._world, self._dirty_snap)
        finally:
            self._world.bump_epoch()
