"""
内核列式可变世界（World）与无损 GameState 往返
==============================================
基于 Script/Kernel/schema.py 声明的列布局提供零领域知识的列式可变世界入口，
汇总连续列读写、结构体/族表/兜底表访问、事务与投机上下文保护、三条防呆护栏，
以及与不可变 GameState 位级一致的无损往返转换。
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager

from Script.Kernel import _world_codec, _world_structs, _world_undo
from Script.Kernel._world_base import _WorldBase
from Script.Kernel._world_encoding import (
    I64_MAX,
    I64_MIN,
    AnyNotice,
    BufferLayout,
    EnumInterner,
)
from Script.Kernel.schema import Schema
from Script.Kernel.state import GameState, _frozen_key
from Script.Kernel.world_views import (
    ColdValue,
    ReadOnlyViolationError,
    ReadOnlyWorldView,
    StaleViewError,
    freeze_cold,
)

__all__ = (
    "AnyNotice",
    "BufferLayout",
    "ColdValue",
    "EnumInterner",
    "I64_MAX",
    "I64_MIN",
    "ReadOnlyViolationError",
    "ReadOnlyWorldView",
    "StaleViewError",
    "World",
    "freeze_cold",
)


class World(_WorldBase):
    """由 Schema 驱动的零领域知识列式可变世界，支持事务回滚、投机执行与零拷贝缓冲"""

    __slots__ = ()

    @contextmanager
    def lock_buffers(self) -> Generator[None]:
        """锁定行缓冲容量，在退出前禁止一切触发底层数组重分配的操作"""
        self._buffer_lock_depth += 1
        try:
            yield
        finally:
            self._buffer_lock_depth -= 1

    def read_only_view(self) -> ReadOnlyWorldView:
        """创建绑定当前 epoch 的只读世界视图"""
        return ReadOnlyWorldView(self)

    @contextmanager
    def read_only_guard(self) -> Generator[ReadOnlyWorldView]:
        """进入只读保护锁并产出 ReadOnlyWorldView，期间任何写操作均抛 ReadOnlyViolationError"""
        self._read_only_depth += 1
        try:
            yield ReadOnlyWorldView(self)
        finally:
            self._read_only_depth -= 1

    @contextmanager
    def speculate(self) -> Generator[World]:
        """压入投机标记；无论正常退出或异常退出，一律完整回滚并递增 epoch"""
        self._require_writable()
        dirty_snap = _world_undo.snapshot_dirty(self)
        mark_id = self._journal.mark()
        try:
            yield self
        finally:
            try:
                feed_replayed = self._journal.mark_has_drained_feed(mark_id)
                self._journal.rollback_to(mark_id, self)
                _world_undo.restore_dirty(
                    self, dirty_snap, feed_replayed=feed_replayed
                )
            finally:
                self.bump_epoch()

    @contextmanager
    def transaction(self) -> Generator[World]:
        """压入事务标记；正常退出提交并递增 epoch，异常退出完整回滚并递增 epoch"""
        self._require_writable()
        dirty_snap = _world_undo.snapshot_dirty(self)
        mark_id = self._journal.mark()
        try:
            yield self
        except BaseException:
            try:
                feed_replayed = self._journal.mark_has_drained_feed(mark_id)
                self._journal.rollback_to(mark_id, self)
                _world_undo.restore_dirty(
                    self, dirty_snap, feed_replayed=feed_replayed
                )
            finally:
                self.bump_epoch()
            raise
        try:
            self._journal.commit_mark(mark_id)
        finally:
            self.bump_epoch()

    def has_col(self, row: int, slot_id: int) -> bool:
        """判断指定角色列槽位当前是否显式存在"""
        self._check_active_row(row)
        return self._char_store.has_col(row, slot_id)

    def has_global_col(self, slot_id: int) -> bool:
        """判断指定全局列槽位当前是否显式存在"""
        return self._global_store.has_col(0, slot_id)

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        """按 (row, slot_id) 读取角色列值，缺失时返回深冻结列默认值"""
        self._check_active_row(row)
        return self._char_store.get_col(row, slot_id)

    def set_col(self, row: int, slot_id: int, value: object) -> None:
        """按 (row, slot_id) 写入角色列值并记录撤销与变更流"""
        self._require_writable()
        self._check_active_row(row)
        self._char_store.set_col(row, slot_id, value)

    def set_col_rat(self, row: int, slot_id: int, num: int, den: int) -> None:
        """以零 Fraction 分配的方式向角色 NUM 列写入约分有理数 num/den"""
        self._require_writable()
        self._check_active_row(row)
        self._char_store.set_col_rat(row, slot_id, num, den)

    def delete_col(self, row: int, slot_id: int) -> None:
        """清除角色列的显式存在标记与存储值并记录撤销与变更流"""
        self._require_writable()
        self._check_active_row(row)
        self._char_store.delete_col(row, slot_id)

    def get_global_col(self, slot_id: int) -> ColdValue:
        """按 slot_id 读取全局列值，缺失时返回深冻结列默认值"""
        return self._global_store.get_col(0, slot_id)

    def set_global_col(self, slot_id: int, value: object) -> None:
        """按 slot_id 写入全局列值并记录撤销与变更流"""
        self._require_writable()
        self._global_store.set_col(0, slot_id, value)

    def set_global_col_rat(self, slot_id: int, num: int, den: int) -> None:
        """以零 Fraction 分配的方式向全局 NUM 列写入约分有理数 num/den"""
        self._require_writable()
        self._global_store.set_col_rat(0, slot_id, num, den)

    def delete_global_col(self, slot_id: int) -> None:
        """清除全局列的显式存在标记与存储值并记录撤销与变更流"""
        self._require_writable()
        self._global_store.delete_col(0, slot_id)

    def get_struct_field(
        self, who: str | None, table: str, field: str
    ) -> ColdValue:
        """读取角色或全局结构体表的单个字段值"""
        store, row = self._scope_target(who)
        return _world_structs.get_struct_field(store, row, table, field)

    def set_struct_field(
        self, who: str | None, table: str, field: str, value: object
    ) -> None:
        """写入角色或全局结构体表的单个字段并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        _world_structs.set_struct_field(store, row, table, field, value)

    def delete_struct_field(
        self, who: str | None, table: str, field: str
    ) -> None:
        """清除角色或全局结构体表的单个字段"""
        self._require_writable()
        store, row = self._scope_target(who)
        _world_structs.delete_struct_field(store, row, table, field)

    def get_family(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局族表的深冻结不可变视图"""
        store, row = self._scope_target(who)
        return store.get_family(row, key)

    def set_family(self, who: str | None, key: str, value: object) -> None:
        """整体写入角色或全局族表（自动深冻结）并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_family(row, key, value)

    def set_family_entry(
        self, who: str | None, key: str, subkey: str, value: object
    ) -> None:
        """更新角色或全局族表的单个子键并维持不可变 MappingProxyType 视图"""
        self._require_writable()
        store, row = self._scope_target(who)
        current = store.get_family(row, key)
        updated: dict[str, ColdValue] = {}
        if isinstance(current, Mapping):
            for k, v in current.items():
                updated[k] = v
        updated[_frozen_key(subkey)] = freeze_cold(value)
        store.set_family(row, key, updated)

    def delete_family_entry(
        self, who: str | None, key: str, subkey: str
    ) -> None:
        """删除角色或全局族表的单个子键"""
        self._require_writable()
        store, row = self._scope_target(who)
        current = store.get_family(row, key)
        if not isinstance(current, Mapping) or subkey not in current:
            return
        updated: dict[str, ColdValue] = {
            k: v for k, v in current.items() if k != subkey
        }
        store.set_family(row, key, updated)

    def get_bag(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局兜底表的深冻结值"""
        store, row = self._scope_target(who)
        return store.get_bag(row, key)

    def set_bag(self, who: str | None, key: str, value: object) -> None:
        """写入角色或全局兜底表（自动深冻结）并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_bag(row, key, value)

    def get_table(self, who: str | None, key: str) -> ColdValue:
        """统一读取角色或全局任意表（标量、结构体、族表、兜底表或未声明扩展键）"""
        store, row = self._scope_target(who)
        return store.get_table(row, key)

    def set_table(self, who: str | None, key: str, value: object) -> None:
        """统一写入角色或全局任意表（含标量、结构体、族表、兜底表及未声明扩展键）"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_table(row, key, value)

    def delete_table(self, who: str | None, key: str) -> None:
        """移除角色或全局任意表（置为缺失态），支持事务与投机回滚"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.delete_table(row, key)

    def apply_scalar_undo(
        self, lane_tag: int, flat_index: int, old_num: int, old_den: int
    ) -> None:
        """Journal 回滚回调：应用一条 int64 标量撤销记录"""
        self._require_writable()
        _world_undo.apply_world_scalar_undo(
            self, lane_tag, flat_index, old_num, old_den
        )

    def apply_object_undo(
        self, op_tag: int, index: int, aux: object, old_value: object
    ) -> None:
        """Journal 回滚回调：应用一条对象撤销记录"""
        self._require_writable()
        _world_undo.apply_world_object_undo(self, op_tag, index, aux, old_value)

    @classmethod
    def from_game_state(
        cls, game: GameState, schema: Schema | None = None
    ) -> World:
        """从不可变 GameState 无损构建列式 World（保留全部键存在性、精确标量与扩展键）"""
        return _world_codec.world_from_game_state(cls, game, schema)

    def to_game_state(self) -> GameState:
        """将当前列式世界物化为语义位级一致的不可变 GameState（不含派生索引 index）"""
        return _world_codec.world_to_game_state(self)

    def snapshot(self) -> GameState:
        """物化一份不可变 GameState 快照（to_game_state 的语义别名）"""
        return _world_codec.world_to_game_state(self)

    def incremental_snapshot(
        self, prev_state: GameState | None, prev_epoch: int
    ) -> GameState:
        """按脏行增量物化不可变 GameState 快照，仅重建自 prev_epoch 起变动的行与全局表"""
        return _world_codec.world_incremental_snapshot(
            self, prev_state, prev_epoch
        )
