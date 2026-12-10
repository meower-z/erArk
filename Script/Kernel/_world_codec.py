"""
内核列式世界与不可变 GameState 的无损编解码器
=============================================
负责将 _ScopeStore 单行物化为不可变 StateData，以及在列式 World 与
不可变 GameState 之间执行语义位级一致的双向无损转换（不含派生索引 index）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from Script.Kernel._world_encoding import BufferLayout, _cold_to_json
from Script.Kernel._world_store import _ScopeStore
from Script.Kernel.journal import MissingType
from Script.Kernel.schema import Schema, default_schema
from Script.Kernel.state import (
    EMPTY_CHARACTERS,
    EMPTY_DATA,
    JSON,
    Character,
    GameState,
    StateData,
    frozen_data,
    same_map,
)

if TYPE_CHECKING:
    from Script.Kernel._world_base import _WorldBase
    from Script.Kernel.world import World


def export_buffer_views(
    world: _WorldBase,
) -> tuple[memoryview, memoryview, memoryview, memoryview, BufferLayout]:
    """导出四条连续 array('q') 列缓冲的只读零拷贝 memoryview 及布局元数据"""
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
        memoryview(cs.dens).toreadonly(),
        memoryview(gs.cells).toreadonly(),
        memoryview(gs.dens).toreadonly(),
        meta,
    )


def get_table_json(store: _ScopeStore, row: int, key: str) -> JSON:
    """读取单行指定表的持久化 JSON 视图，并在未发生变更期间复用同一持久化对象"""
    row_cache = store.json_cache.get(row)
    if row_cache is not None and key in row_cache:
        return row_cache[key]
    val = _cold_to_json(store.get_table(row, key))
    if row_cache is None:
        store.json_cache[row] = {key: val}
    else:
        row_cache[key] = val
    return val


def build_row_data(store: _ScopeStore, row: int) -> StateData:
    """将单行全部非派生且显式存在的表与扩展键物化为不可变 StateData"""
    out: dict[str, JSON] = {}
    base = row * store.stride
    for key, slot_id in store.scalar_tables.items():
        if store.cols[slot_id].derived:
            continue
        flat = base + slot_id
        if store.col_present[flat]:
            out[key] = get_table_json(store, row, key)
    st_base = row * store.struct_count
    for meta in store.structs:
        if meta.derived:
            continue
        if not store.struct_present[st_base + meta.id]:
            continue
        out[meta.key] = get_table_json(store, row, meta.key)
    fam_base = row * store.fam_count
    for fslot in store.fams:
        if fslot.derived:
            continue
        if not isinstance(store.families[fam_base + fslot.id], MissingType):
            out[fslot.table] = get_table_json(store, row, fslot.table)
    bag_base = row * store.bag_count
    for bslot in store.bags_meta:
        if bslot.derived:
            continue
        if not isinstance(store.bags[bag_base + bslot.id], MissingType):
            out[bslot.table] = get_table_json(store, row, bslot.table)
    extras = store.extras[row]
    if extras is not None:
        for ek in extras:
            out[ek] = get_table_json(store, row, ek)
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
        row = world.add_character(who, ch.action)
        if ch.data:
            row_cache: dict[str, JSON] = {}
            for key, val in ch.data.items():
                world.set_table(who, key, val)
                row_cache[key] = val
            world._char_store.json_cache[row] = row_cache
    if game.data:
        glob_cache: dict[str, JSON] = {}
        for key, val in game.data.items():
            world.set_table(None, key, val)
            glob_cache[key] = val
        world._global_store.json_cache[0] = glob_cache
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
