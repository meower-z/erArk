"""
内核列式世界与不可变 GameState 的无损编解码器
=============================================
负责将 _ScopeStore 单行物化为不可变 StateData，以及在列式 World 与
不可变 GameState 之间执行语义位级一致的双向无损转换（不含派生索引 index）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from Script.Kernel._world_encoding import _cold_to_json, _decode_cell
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
)

if TYPE_CHECKING:
    from Script.Kernel.world import World


def build_row_data(store: _ScopeStore, row: int) -> StateData:
    """将单行全部非派生且显式存在的表与扩展键物化为不可变 StateData"""
    out: dict[str, JSON] = {}
    base = row * store.stride
    for key, slot_id in store.scalar_tables.items():
        if store.cols[slot_id].derived:
            continue
        flat = base + slot_id
        if store.col_present[flat]:
            val = _decode_cell(
                store.cols[slot_id].spec.kind,
                store.cells[flat],
                store.dens[flat],
                flat,
                store.spill,
                store._interner,
            )
            out[key] = _cold_to_json(val)
    st_base = row * store.struct_count
    for meta in store.structs:
        if meta.derived:
            continue
        flat_st = st_base + meta.id
        if not store.struct_present[flat_st]:
            continue
        if flat_st in store.struct_raw:
            out[meta.key] = _cold_to_json(store.struct_raw[flat_st])
            continue
        fields_out: dict[str, JSON] = {}
        for fname, slot_id in meta.field_slots:
            flat = base + slot_id
            if store.col_present[flat]:
                val = _decode_cell(
                    store.cols[slot_id].spec.kind,
                    store.cells[flat],
                    store.dens[flat],
                    flat,
                    store.spill,
                    store._interner,
                )
                fields_out[fname] = _cold_to_json(val)
        st_extras = store.struct_extras.get(flat_st)
        if st_extras is not None:
            for ek, ev in st_extras.items():
                fields_out[ek] = _cold_to_json(ev)
        out[meta.key] = frozen_data(fields_out) if fields_out else EMPTY_DATA
    fam_base = row * store.fam_count
    for fslot in store.fams:
        if fslot.derived:
            continue
        fval = store.families[fam_base + fslot.id]
        if not isinstance(fval, MissingType):
            out[fslot.table] = _cold_to_json(fval)
    bag_base = row * store.bag_count
    for bslot in store.bags_meta:
        if bslot.derived:
            continue
        bval = store.bags[bag_base + bslot.id]
        if not isinstance(bval, MissingType):
            out[bslot.table] = _cold_to_json(bval)
    extras = store.extras[row]
    if extras is not None:
        for ek, ev in extras.items():
            out[ek] = _cold_to_json(ev)
    return frozen_data(out) if out else EMPTY_DATA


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
    world._journal.clear()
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
