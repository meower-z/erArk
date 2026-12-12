"""
内核列式世界与不可变 GameState 的无损编解码器
=============================================
负责将 _ScopeStore 单行物化为不可变 StateData，以及在列式 World 与
不可变 GameState 之间执行语义位级一致的双向无损转换（不含派生索引 index）。
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from Script.Kernel._world_encoding import (
    NUM_SCALE,
    VM_ABI_VERSION,
    BufferLayout,
    VmBufferExport,
)
from Script.Kernel._world_store import _ScopeStore
from Script.Kernel.journal import MissingType
from Script.Kernel.read_track import Slot
from Script.Kernel.schema import Schema, default_schema
from Script.Kernel.state import (
    EMPTY_CHARACTERS,
    EMPTY_DATA,
    JSON,
    Character,
    GameState,
    MapBatch,
    StateData,
    frozen_data,
    same_map,
)
from Script.Kernel.world_views import StaleViewError

if TYPE_CHECKING:
    from Script.Kernel._world_base import _WorldBase
    from Script.Kernel.world import World


def export_buffer_views(
    world: _WorldBase,
) -> tuple[memoryview, memoryview, BufferLayout]:
    """导出两条连续 array('q') 列缓冲的只读零拷贝 memoryview 及布局元数据"""
    cs = world._char_store
    gs = world._global_store
    meta = BufferLayout(
        char_stride=cs.stride,
        global_stride=gs.stride,
        row_count=len(world._key_to_row),
        row_limit=world._next_row,
        capacity=world._capacity,
        itemsize=cs.cells.itemsize,
        char_col_offsets=world._layout.character.column_index,
        global_col_offsets=world._layout.global_.column_index,
    )
    return (
        memoryview(cs.cells).toreadonly(),
        memoryview(gs.cells).toreadonly(),
        meta,
    )


def _buf_view(buf: array[int] | bytearray, writable: bool) -> memoryview:
    if writable:
        return memoryview(buf)
    return memoryview(buf).toreadonly()


@dataclass(frozen=True, slots=True)
class _GuardedVmBufferExport(VmBufferExport):
    """持有 World 只读锁与缓冲锁直至 release 的零拷贝导出描述符"""

    _world: _WorldBase = field(repr=False, compare=False)
    _writable: bool = field(repr=False, compare=False)
    _released: bool = field(default=False, repr=False, compare=False)

    def release(self) -> None:
        try:
            VmBufferExport.release(self)
        finally:
            if not self._released:
                object.__setattr__(self, "_released", True)
                if self._writable:
                    self._world._char_store.buffer_epoch += 1
                    self._world._global_store.buffer_epoch += 1
                self._world._read_only_depth -= 1
                self._world._buffer_lock_depth -= 1

    def __del__(self) -> None:
        if not getattr(self, "_released", True):
            self.release()


def export_vm_buffers(
    world: _WorldBase, *, writable: bool = False
) -> VmBufferExport:
    """导出供原生 VM 零拷贝借用的列缓冲与元数据，持有期间自动加只读与缓冲锁直至 release"""
    if world._detached:
        raise StaleViewError(
            "World handle is detached: call core.world() for the active World"
        )
    if writable:
        world._require_writable()
        if world._buffer_lock_depth <= 0:
            raise RuntimeError(
                "vm_buffer_export(writable=True) requires lock_buffers()"
            )
    cs = world._char_store
    gs = world._global_store
    exp = _GuardedVmBufferExport(
        abi_version=VM_ABI_VERSION,
        layout_hash=world._layout_hash,
        num_scale=NUM_SCALE,
        char_stride=cs.stride,
        char_struct_count=cs.struct_count,
        global_stride=gs.stride,
        global_struct_count=gs.struct_count,
        row_count=len(world._key_to_row),
        row_limit=world._next_row,
        capacity=world._capacity,
        clock=world._clock,
        sub=world._sub,
        epoch=world._epoch,
        roster_epoch=world._roster_epoch,
        feed_generation=world._journal.feed_generation,
        char_cells=_buf_view(cs.cells, writable),
        char_col_present=_buf_view(cs.col_present, writable),
        char_struct_present=_buf_view(cs.struct_present, writable),
        global_cells=_buf_view(gs.cells, writable),
        global_col_present=_buf_view(gs.col_present, writable),
        global_struct_present=_buf_view(gs.struct_present, writable),
        rank=memoryview(world._rank).toreadonly(),
        row_int_keys=memoryview(world._row_int_keys).toreadonly(),
        journal_feed=world._journal.raw_feed,
        _world=world,
        _writable=writable,
    )
    if writable:
        cs.buffer_epoch += 1
        gs.buffer_epoch += 1
    world._read_only_depth += 1
    world._buffer_lock_depth += 1
    return exp


def build_row_data(store: _ScopeStore, row: int) -> StateData:
    """将单行全部非派生且显式存在的表与扩展键物化为不可变 StateData"""
    out: dict[str, JSON] = {}
    base = row * store.stride
    for key, slot_id in store.scalar_tables.items():
        if store.cols[slot_id].derived:
            continue
        flat = base + slot_id
        if store.col_present[flat]:
            out[key] = store.get_table(row, key)
    st_base = row * store.struct_count
    for meta in store.structs:
        if meta.derived:
            continue
        if not store.struct_present[st_base + meta.id]:
            continue
        out[meta.key] = store.get_table(row, meta.key)
    fam_base = row * store.fam_count
    for fslot in store.fams:
        if fslot.derived:
            continue
        if not isinstance(store.families[fam_base + fslot.id], MissingType):
            out[fslot.table] = store.get_table(row, fslot.table)
    bag_base = row * store.bag_count
    for bslot in store.bags_meta:
        if bslot.derived:
            continue
        if not isinstance(store.bags[bag_base + bslot.id], MissingType):
            out[bslot.table] = store.get_table(row, bslot.table)
    extras = store.extras[row]
    if extras is not None:
        for ek in extras:
            out[ek] = store.get_table(row, ek)
    return frozen_data(out)


def world_from_game_state(
    world_cls: type[World], game: GameState, schema: Schema | None = None
) -> World:
    """从不可变 GameState 无损构建列式 World（保留全部键存在性、精确标量与扩展键）"""
    resolved = default_schema() if schema is None else schema
    world = world_cls(
        resolved,
        clock=game.clock,
        sub=0,
        initial_capacity=max(len(game.characters), 16),
    )
    for who in sorted(game.characters):
        ch = game.characters[who]
        world.add_character(who, ch.action)
        for key, val in ch.data.items():
            world.set_table(who, key, val)
    for key, val in game.data.items():
        world.set_table(None, key, val)
    world._index = game.index
    world._index_written = bool(game.index)
    world._journal.clear()
    world._clear_dirty()
    return world


def world_to_game_state(world: World) -> GameState:
    """将当前列式世界物化为语义位级一致的不可变 GameState（不含派生索引 index）"""
    chars_mut = EMPTY_CHARACTERS.mutate()
    for who in world.character_keys():
        row = world._key_to_row[who]
        act = world._actions[row]
        assert act is not None
        chars_mut[who] = Character(act, build_row_data(world._char_store, row))
    return GameState(
        world._clock,
        chars_mut.finish(),
        build_row_data(world._global_store, 0),
        EMPTY_DATA,
    )


def world_incremental_snapshot(
    world: World, prev_state: GameState | None, prev_epoch: int
) -> GameState:
    """仅重新物化自 prev_epoch 以来发生变更的角色行与全局存储，携带 World 或 prev_state 的派生索引"""
    index = (
        world._index
        if world._index_written
        else (EMPTY_DATA if prev_state is None else prev_state.index)
    )
    if (
        prev_state is None
        or prev_epoch < world._dirty_base_epoch
        or prev_epoch > world._epoch
    ):
        full = world_to_game_state(world)
        if index is EMPTY_DATA:
            return full
        return GameState(full.clock, full.characters, full.data, index)

    data_rows: set[int] = set(world._char_store.dirty_rows)
    action_rows: set[int] = set(world._dirty_action_rows)
    roster_keys: set[str] = set(world._dirty_roster_keys)
    for ep, h_data, h_action, h_roster in world._dirty_history:
        if ep >= prev_epoch:
            data_rows.update(h_data)
            action_rows.update(h_action)
            roster_keys.update(h_roster)

    global_dirty = (
        bool(world._global_store.dirty_rows)
        or world._global_dirty_epoch >= prev_epoch
    )
    clock_changed = world._clock != prev_state.clock
    index_changed = not same_map(prev_state.index, index)
    if (
        not data_rows
        and not action_rows
        and not roster_keys
        and not global_dirty
    ):
        if not clock_changed and not index_changed:
            return prev_state
        return GameState(
            world._clock, prev_state.characters, prev_state.data, index
        )

    chars = prev_state.characters
    if data_rows or action_rows or roster_keys:
        chars_mut = chars.mutate()
        rebuilt_keys: set[str] = set()
        key_to_row = world._key_to_row
        row_to_key = world._row_to_key
        actions = world._actions
        char_store = world._char_store
        next_row = world._next_row
        for key in roster_keys:
            row = key_to_row.get(key)
            if row is None:
                if key in chars_mut:
                    del chars_mut[key]
            else:
                act = actions[row]
                assert act is not None
                chars_mut[key] = Character(act, build_row_data(char_store, row))
            rebuilt_keys.add(key)
        for row in data_rows:
            if row >= next_row:
                continue
            key = row_to_key[row]
            if key is None or key in rebuilt_keys:
                continue
            act = actions[row]
            assert act is not None
            chars_mut[key] = Character(act, build_row_data(char_store, row))
            rebuilt_keys.add(key)
        for row in action_rows:
            if row >= next_row:
                continue
            key = row_to_key[row]
            if key is None or key in rebuilt_keys:
                continue
            act = actions[row]
            assert act is not None
            prev_ch = chars.get(key)
            if prev_ch is None:
                chars_mut[key] = Character(act, build_row_data(char_store, row))
            else:
                chars_mut[key] = Character(act, prev_ch.data)
            rebuilt_keys.add(key)
        chars = chars_mut.finish()

    global_data = (
        build_row_data(world._global_store, 0)
        if global_dirty
        else prev_state.data
    )
    return GameState(world._clock, chars, global_data, index)


def _patch_row_tables(
    store: _ScopeStore, row: int, prev: StateData, tables: list[str]
) -> StateData:
    batch = MapBatch(prev)
    for tbl in tables:
        if store.has_table(row, tbl):
            batch[tbl] = store.get_table(row, tbl)
        else:
            batch.pop(tbl, None)
    return batch.finish()


def world_snapshot_from_slots(
    world: World,
    prev_state: GameState,
    changed_slots: set[Slot],
    roster_keys: set[str],
    action_touched: set[str],
) -> GameState:
    """按本轮变更槽集合以 O(changed_tables log |T|) 增量物化 GameState 快照"""
    index = world._index if world._index_written else prev_state.index
    char_store = world._char_store
    glob_store = world._global_store
    char_derived = char_store.derived_tables
    glob_derived = glob_store.derived_tables
    char_tables: dict[str, list[str]] = {}
    glob_tables: list[str] = []
    for slot in changed_slots:
        tag = slot[0]
        if tag == "c":
            who, tbl = slot[1], slot[2]
            if who in roster_keys or tbl in char_derived:
                continue
            bucket = char_tables.get(who)
            if bucket is None:
                char_tables[who] = [tbl]
            else:
                bucket.append(tbl)
        elif tag == "g":
            tbl = slot[1]
            if tbl not in glob_derived:
                glob_tables.append(tbl)

    clock_changed = world._clock != prev_state.clock
    index_changed = not same_map(prev_state.index, index)
    if (
        not char_tables
        and not glob_tables
        and not roster_keys
        and not action_touched
    ):
        if not clock_changed and not index_changed:
            return prev_state
        return GameState(
            world._clock, prev_state.characters, prev_state.data, index
        )

    chars = prev_state.characters
    if char_tables or roster_keys or action_touched:
        chars_mut = chars.mutate()
        key_to_row = world._key_to_row
        actions = world._actions
        for who in roster_keys:
            row = key_to_row.get(who)
            if row is None:
                if who in chars_mut:
                    del chars_mut[who]
            else:
                act = actions[row]
                assert act is not None
                chars_mut[who] = Character(act, build_row_data(char_store, row))
        for who, tbls in char_tables.items():
            row = key_to_row.get(who)
            if row is None:
                continue
            act = actions[row]
            assert act is not None
            prev_ch = chars.get(who)
            data = (
                build_row_data(char_store, row)
                if prev_ch is None
                else _patch_row_tables(char_store, row, prev_ch.data, tbls)
            )
            chars_mut[who] = Character(act, data)
        for who in action_touched:
            if who in roster_keys or who in char_tables:
                continue
            row = key_to_row.get(who)
            if row is None:
                continue
            act = actions[row]
            assert act is not None
            prev_ch = chars.get(who)
            if prev_ch is None:
                chars_mut[who] = Character(act, build_row_data(char_store, row))
            else:
                chars_mut[who] = Character(act, prev_ch.data)
        chars = chars_mut.finish()

    global_data = (
        _patch_row_tables(glob_store, 0, prev_state.data, glob_tables)
        if glob_tables
        else prev_state.data
    )
    return GameState(world._clock, chars, global_data, index)
