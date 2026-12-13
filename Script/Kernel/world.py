"""
内核列式可变世界（World）与无损 GameState 往返
==============================================
基于 Script/Kernel/schema.py 声明的列布局提供零领域知识的列式可变世界入口，
汇总连续列读写、结构体/族表/兜底表访问、事务与投机上下文保护、三条防呆护栏，
以及与不可变 GameState 位级一致的无损往返转换。
"""

from __future__ import annotations

from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager

from Script.Kernel import _world_codec, _world_structs, _world_undo
from Script.Kernel._world_base import _WorldBase
from Script.Kernel._world_encoding import (
    COL_ABSENT,
    COL_INLINE,
    COL_SPILLED,
    I64_MAX,
    I64_MIN,
    NUM_SCALE,
    VM_ABI_VERSION,
    AnyNotice,
    BufferLayout,
    EnumInterner,
    VmBufferExport,
)
from Script.Kernel.journal import (
    LANE_CHAR_CELL,
    LANE_GLOBAL_CELL,
    OBJ_INDEX,
)
from Script.Kernel.schema import Schema
from Script.Kernel.state import (
    EMPTY_DATA,
    JSON,
    GameState,
    MapUpdate,
    StateData,
    _frozen_key,
    apply_map_updates,
    frozen,
    frozen_data,
    is_persistent_map,
    map_delete,
    map_set,
    same_map,
)
from Script.Kernel.world_views import (
    ColdValue,
    ReadOnlyViolationError,
    ReadOnlyWorldView,
    Slot,
    StaleViewError,
    freeze_cold,
)

__all__ = (
    "AnyNotice",
    "BufferLayout",
    "COL_ABSENT",
    "COL_INLINE",
    "COL_SPILLED",
    "ColdValue",
    "EnumInterner",
    "I64_MAX",
    "I64_MIN",
    "NUM_SCALE",
    "ReadOnlyViolationError",
    "ReadOnlyWorldView",
    "StaleViewError",
    "VM_ABI_VERSION",
    "VmBufferExport",
    "World",
    "freeze_cold",
)


class World(_WorldBase):
    """由 Schema 驱动的零领域知识列式可变世界，支持事务回滚、投机执行与零拷贝缓冲"""

    __slots__ = ("__weakref__",)

    @property
    def rank(self) -> memoryview:
        """返回各角色行在当前活跃名册中的只读字典序排名视图（非活跃行为 -1）"""
        return memoryview(self._rank).toreadonly()

    @property
    def row_int_keys(self) -> memoryview:
        """返回各角色行解析后的 ASCII 十进制整数键只读视图（非整数或非活跃为 I64_MIN）"""
        return memoryview(self._row_int_keys).toreadonly()

    @property
    def roster_epoch(self) -> int:
        """返回角色增删或名册回滚时单调递增的名册代际号"""
        return self._roster_epoch

    def table_rev(self, table: str) -> int:
        """返回指定表名在角色与全局作用域累计写入次数的单调和"""
        return self._char_store.table_revs.get(
            table, 0
        ) + self._global_store.table_revs.get(table, 0)

    def table_revisions(self, tables: Iterable[str]) -> tuple[int, ...]:
        """按顺序返回多个表名的当前单调写计数元组"""
        char_revs = self._char_store.table_revs
        glob_revs = self._global_store.table_revs
        return tuple(
            char_revs.get(table, 0) + glob_revs.get(table, 0)
            for table in tables
        )

    def reserve(self, capacity: int) -> None:
        """提前预留至少 capacity 行的连续列缓冲，避免在 lock_buffers 期间触发扩容"""
        self._require_writable()
        if type(capacity) is not int or capacity < 0:
            raise ValueError("capacity must be a non-negative int")
        if capacity > self._capacity:
            self._grow_capacity(capacity)

    def buffer_views(
        self,
    ) -> tuple[memoryview, memoryview, BufferLayout]:
        """导出两条连续 array('q') 列缓冲的只读零拷贝 memoryview 及布局元数据"""
        self._require_writable()
        if self._journal.mark_depth > 0:
            raise RuntimeError(
                "cannot export buffer_views while a journal mark is active"
            )
        return _world_codec.export_buffer_views(self)

    def vm_buffer_export(self, *, writable: bool = False) -> VmBufferExport:
        """导出供原生 VM 零拷贝借用的列式世界缓冲与布局描述符（默认全只读；writable=True 需可写且持有 lock_buffers）"""
        return _world_codec.export_vm_buffers(self, writable=writable)

    @contextmanager
    def lock_buffers(self) -> Generator[None]:
        """锁定行缓冲容量，在退出前禁止一切触发底层数组重分配的操作"""
        self._buffer_lock_depth += 1
        try:
            yield
        finally:
            self._buffer_lock_depth -= 1

    def read_only_view(
        self, *, reads: set[Slot] | None = None
    ) -> ReadOnlyWorldView:
        """创建绑定当前 epoch 的只读世界视图（可选记录触达的状态槽供触发器追踪）"""
        return ReadOnlyWorldView(self, reads=reads)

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
        with self._transaction(speculative=True):
            yield self

    @contextmanager
    def transaction(self) -> Generator[World]:
        """事务成功时提交，异常时回滚。"""
        with self._transaction(speculative=False):
            yield self

    @contextmanager
    def _transaction(self, *, speculative: bool) -> Generator[None]:
        """回滚时将已对外可见的索引键与普通字段一同交给下一次同步。"""
        self._require_writable()
        dirty_snap = _world_undo.snapshot_dirty(self)
        mark_id = self._journal.mark()
        parent = self._published_index_slots
        published: set[Slot] = set()
        self._published_index_slots = published
        commit = False
        try:
            yield
            commit = not speculative
        finally:
            self._published_index_slots = parent
            try:
                if commit:
                    self._journal.commit_mark(mark_id)
                else:
                    replay = self._journal.mark_has_drained_feed(mark_id)
                    self._journal.rollback_to(mark_id, self)
                    _world_undo.restore_dirty(
                        self, dirty_snap, feed_replayed=replay
                    )
                    if published:
                        self._dirty_index_slots.update(published)
                if parent is not None:
                    parent.update(published)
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

    def _struct_is_empty(self, who: str | None, table: str) -> bool:
        store, row = self._scope_target(who)
        sid = store.struct_index[table]
        flat = row * store.struct_count + sid
        return (
            store.struct_present[flat] == 1
            and flat not in store.struct_raw
            and not store.struct_extras.get(flat)
            and not _world_structs.present_columns(store, row, sid)
        )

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
        """以 O(log |Family|) 更新角色或全局族表的单个子键并维持不可变持久化映射视图"""
        self._require_writable()
        store, row = self._scope_target(who)
        current = store.get_family(row, key)
        base = current if isinstance(current, Mapping) else EMPTY_DATA
        store.set_family(row, key, map_set(base, subkey, freeze_cold(value)))

    def delete_family_entry(
        self, who: str | None, key: str, subkey: str
    ) -> None:
        """以 O(log |Family|) 删除角色或全局族表的单个子键"""
        self._require_writable()
        store, row = self._scope_target(who)
        current = store.get_family(row, key)
        if not isinstance(current, Mapping) or subkey not in current:
            return
        store.set_family(row, key, map_delete(current, subkey))

    def get_bag(self, who: str | None, key: str) -> ColdValue:
        """读取角色或全局兜底表的深冻结值"""
        store, row = self._scope_target(who)
        return store.get_bag(row, key)

    def set_bag(self, who: str | None, key: str, value: object) -> None:
        """写入角色或全局兜底表（自动深冻结）并记录撤销与变更流"""
        self._require_writable()
        store, row = self._scope_target(who)
        store.set_bag(row, key, value)

    def has_table(self, who: str | None, key: str) -> bool:
        """判断角色或全局任意表当前是否显式存在（不含仅由默认值兜底的缺失表）"""
        store, row = self._scope_target(who)
        return store.has_table(row, key)

    def character_data(self, who: str) -> StateData:
        """物化单个活跃角色的持久化数据映射（不含派生表）"""
        return _world_codec.build_row_data(self._char_store, self.row_of(who))

    def global_data(self) -> StateData:
        """物化全局持久化数据映射（不含派生表）"""
        return _world_codec.build_row_data(self._global_store, 0)

    def get_index(self, key: str) -> JSON:
        """读取运行态派生索引表中的指定键，缺失时返回 None"""
        return self._index.get(key)

    def index_keys(self) -> tuple[str, ...]:
        """返回运行态派生索引表当前包含的全部键名"""
        return tuple(self._index)

    def parked_plugins(self) -> StateData:
        """返回当前停放的禁用插件存档命名空间只读映射"""
        return self._parked_plugins

    def set_parked_plugins(self, parked: Mapping[str, JSON]) -> None:
        """设置当前停放的禁用插件存档命名空间（深冻结保存）"""
        self._require_writable()
        self._parked_plugins = frozen_data(parked)

    def delete_index(self, key: str) -> None:
        """删除运行态派生索引表中的指定键，记录撤销日志并标记索引写槽"""
        self._require_writable()
        fixed_key = _frozen_key(key)
        if fixed_key not in self._index:
            return
        old_idx = self._index
        if self._journal.recording:
            self._journal.record_object(OBJ_INDEX, 0, 0, old_idx)
        self._index = map_delete(old_idx, fixed_key)
        self._index_written = True
        self._dirty_index_slots.add(("i", fixed_key))

    def clear_dirty(self) -> None:
        """清空当前世界的待回流脏行与索引写槽标记"""
        self._clear_dirty()

    def set_index(self, key: str, value: JSON) -> None:
        """写入运行态派生索引表中的指定键，记录撤销日志并标记索引写槽"""
        self._require_writable()
        fixed_key = _frozen_key(key)
        item = frozen(value)
        old_idx = self._index
        new_idx = map_set(old_idx, fixed_key, item)
        if same_map(old_idx, new_idx):
            return
        if self._journal.recording:
            self._journal.record_object(OBJ_INDEX, 0, 0, old_idx)
        self._index = new_idx
        self._index_written = True
        self._dirty_index_slots.add(("i", fixed_key))

    def update_index_map(self, key: str, updates: MapUpdate) -> None:
        """以 O(k log M) 增量更新派生索引表中的单个持久化子映射，并标记细粒度索引写槽"""
        self._require_writable()
        if not updates:
            return
        fixed_key = _frozen_key(key)
        current = self._index.get(fixed_key)
        base_map = current if is_persistent_map(current) else EMPTY_DATA
        updated_map, touched, changed = apply_map_updates(base_map, updates)
        if not changed and is_persistent_map(current):
            return
        old_idx = self._index
        if self._journal.recording:
            self._journal.record_object(OBJ_INDEX, 0, 0, old_idx)
        self._index = map_set(old_idx, fixed_key, updated_map)
        self._index_written = True
        if is_persistent_map(current):
            for sub in touched:
                self._dirty_index_slots.add(("is", fixed_key, sub))
        else:
            self._dirty_index_slots.add(("i", fixed_key))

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
        self, lane_tag: int, flat_index: int, old_cell: int, old_present: int
    ) -> None:
        """Journal 回滚回调：应用一条 int64 标量与存在标记撤销记录"""
        self._require_writable()
        _world_undo.apply_world_scalar_undo(
            self, lane_tag, flat_index, old_cell, old_present
        )
        if lane_tag == LANE_CHAR_CELL:
            cs = self._char_store
            cs.bump_table_rev(cs.cols[flat_index % cs.stride].table)
        elif lane_tag == LANE_GLOBAL_CELL:
            gs = self._global_store
            gs.bump_table_rev(gs.cols[flat_index % gs.stride].table)

    def apply_object_undo(
        self, op_tag: int, index: int, aux: object, old_value: object
    ) -> None:
        """Journal 回滚回调：应用一条对象撤销记录"""
        self._require_writable()
        _world_undo.apply_world_object_undo(self, op_tag, index, aux, old_value)
        if not self._char_store.bump_object_undo_rev(op_tag, index):
            self._global_store.bump_object_undo_rev(op_tag, index)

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

    def snapshot_with_index(self) -> GameState:
        """物化不可变 GameState 快照并携带当前运行态派生索引"""
        snap = _world_codec.world_to_game_state(self)
        if self._index_written or self._index:
            return GameState(
                snap.clock, snap.characters, snap.data, self._index
            )
        return snap

    def incremental_snapshot(
        self, prev_state: GameState | None, prev_epoch: int
    ) -> GameState:
        """按脏行增量物化不可变 GameState 快照，仅重建自 prev_epoch 起变动的行与全局表"""
        return _world_codec.world_incremental_snapshot(
            self, prev_state, prev_epoch
        )
