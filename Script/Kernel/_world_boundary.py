from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from typing import TYPE_CHECKING, Any

from Script.Kernel.journal import (
    MISSING,
    OBJ_ACTION,
    OBJ_ADD_CHAR,
    OBJ_INDEX,
    OBJ_REMOVE_CHAR,
    SCOPE_CHARACTER,
    SCOPE_GLOBAL,
)
from Script.Kernel.state import JSON, Action, GameState, StateData, with_action

if TYPE_CHECKING:
    from Script.Kernel._world_store import _ScopeStore
    from Script.Kernel.world import World
    from Script.Kernel.world_views import Slot


def _fork_store(store: _ScopeStore) -> _ScopeStore:
    branch = copy(store)
    branch.cells = store.cells[:]
    branch.col_present = store.col_present[:]
    branch.struct_present = store.struct_present[:]
    branch.spill = copy(store.spill)
    branch.struct_raw = copy(store.struct_raw)
    branch.struct_columns = {
        i: (epoch, set(slots))
        for i, (epoch, slots) in store.struct_columns.items()
    }
    branch.struct_extras = {i: copy(v) for i, v in store.struct_extras.items()}
    branch.families = store.families[:]
    branch.bags = store.bags[:]
    branch.extras = [copy(v) for v in store.extras]
    branch.dirty_rows = set(store.dirty_rows)
    branch.dirty_unindexed_by_row = {}
    branch.table_revs = {}
    return branch


def _fork(world: World) -> World:
    branch = copy(world)
    branch._detached = False
    branch._read_only_depth = 0
    branch._char_store = _fork_store(world._char_store)
    branch._global_store = _fork_store(world._global_store)
    branch._key_to_row = copy(world._key_to_row)
    branch._row_to_key = world._row_to_key[:]
    branch._actions = world._actions[:]
    branch._rank = world._rank[:]
    branch._row_int_keys = world._row_int_keys[:]
    branch._free_rows = world._free_rows[:]
    branch._dirty_action_rows = set(world._dirty_action_rows)
    branch._dirty_roster_keys = set(world._dirty_roster_keys)
    branch._pending_roster_keys = set()
    branch._dirty_index_slots = set()
    return branch


class Boundary:
    __slots__ = (
        "world",
        "clock",
        "snapshot",
        "position",
        "_old",
        "pending_action",
    )

    def __init__(self, world: World, snapshot: GameState | None = None) -> None:
        self.world = world
        self.clock = world.clock
        self.snapshot = snapshot
        self.position = world.journal.position()
        self._old: _Originals | None = None
        self.pending_action: Action | None = None

    def rebase(self) -> None:
        self.position = self.world.journal.position()
        self._old = None
        self.pending_action = None

    def freeze(self) -> GameState:
        w = self.world
        position = w.journal.position()
        if position < self.position:
            self.rebase()
            self.snapshot = None
        if self.snapshot is None:
            if position != self.position:
                w = _fork(w)
                self.world.journal.rewind_copy(self.position, w)
            self.snapshot = w.incremental_snapshot(*w._last_snapshot)
            if self.pending_action is not None:
                act = self.pending_action
                self.snapshot = with_action(self.snapshot, act.who, act)
            if w is self.world and (
                position == (0, 0) or not w.journal.has_active_marks
            ):
                w._last_snapshot = self.snapshot, w.epoch
        return self.snapshot

    def originals(self) -> _Originals:
        j = self.world.journal
        if self._old is None or self._old.generation != j.undo_generation:
            self._old = _Originals(self.position, j.undo_generation)
        self._old.extend(self.world)
        return self._old

    def has_character(self, who: str) -> bool:
        if self.snapshot is not None:
            return who in self.snapshot.characters
        return self.originals().roster.get(who, self.world.has_character(who))

    def character_keys(self) -> tuple[str, ...]:
        if self.snapshot is not None:
            return tuple(sorted(self.snapshot.characters))
        return self.originals().character_keys(self.world)

    def action(self, who: str) -> Action:
        if self.pending_action is not None and self.pending_action.who == who:
            return self.pending_action
        if self.snapshot is not None:
            return self.snapshot.characters[who].action
        old = self.originals()
        if who in old.roster:
            if not old.roster[who]:
                raise KeyError(who)
            return self.freeze().characters[who].action
        return old.action(self.world, who)

    def index_map(self) -> StateData:
        if self.snapshot is not None:
            return self.snapshot.index
        return self.originals().index(self.world)

    def index_value(self, key: str) -> JSON:
        return self.index_map().get(key)


class _Originals:
    __slots__ = ("position", "generation", "scalar", "objects", "roster")

    def __init__(self, position: tuple[int, int], generation: int) -> None:
        self.position = position
        self.generation = generation
        self.scalar: dict[tuple[int, int], tuple[int, int]] = {}
        self.objects: dict[tuple[int, int, object], Any] = {}
        self.roster: dict[str, bool] = {}

    def extend(self, world: World) -> None:
        journal = world.journal
        cells = journal._scalar
        start, obj = self.position
        for i in range(start, len(cells), 4):
            self.scalar.setdefault(
                (cells[i], cells[i + 1]), (cells[i + 2], cells[i + 3])
            )
        for i in range(obj, len(journal._obj)):
            tag, index, key, old = journal._obj[i]
            if tag in (OBJ_ADD_CHAR, OBJ_REMOVE_CHAR):
                self.roster.setdefault(str(key), tag == OBJ_REMOVE_CHAR)
            else:
                self.objects.setdefault((tag, index, key), old)
        self.position = journal.position()

    def cell(
        self, store: _ScopeStore, row: int, slot: int, default: JSON
    ) -> JSON:
        from Script.Kernel._world_encoding import COL_SPILLED, _decode_cell

        flat = row * store.stride + slot
        value, present = self.scalar.get(
            (store.tags.lane_cell, flat),
            (store.cells[flat], store.col_present[flat]),
        )
        if not present:
            return default
        if present == COL_SPILLED:
            old = self.objects.get(
                (store.tags.obj_spill, flat, 0), store.spill.get(flat)
            )
            return None if old is MISSING else old
        return _decode_cell(
            store.cols[slot].spec.kind,
            value,
            present,
            flat,
            store.spill,
            store._interner,
        )

    def stored(self, store: _ScopeStore, row: int, key: str) -> JSON:
        if key in store.derived_tables:
            return None
        if (slot := store.scalar_tables.get(key)) is not None:
            return self.cell(store, row, slot, None)
        if (sid := store.struct_index.get(key)) is not None:
            flat = row * store.struct_count + sid
            flag, _ = self.scalar.get(
                (store.tags.lane_struct_present, flat),
                (store.struct_present[flat], 0),
            )
            if not flag:
                return None
            return self.objects.get(
                (store.tags.obj_struct_raw, flat, 0),
                store.struct_raw.get(flat, True),
            )
        if (fid := store.layout.family_index.get(key)) is not None:
            index = row * store.fam_count + fid
            old = self.objects.get(
                (store.tags.obj_family, index, 0), store.families[index]
            )
        elif (bid := store.layout.bag_index.get(key)) is not None:
            index = row * store.bag_count + bid
            old = self.objects.get(
                (store.tags.obj_bag, index, 0), store.bags[index]
            )
        else:
            old = self.objects.get(
                (store.tags.obj_extra, row, key),
                (store.extras[row] or {}).get(key),
            )
        return None if old is MISSING else old

    def read_table(
        self, store: _ScopeStore, row: int, key: str, default: JSON
    ) -> JSON:
        if key in store.derived_tables:
            return default
        if (slot := store.scalar_tables.get(key)) is not None:
            return self.cell(store, row, slot, default)
        if (fid := store.layout.family_index.get(key)) is not None:
            index = row * store.fam_count + fid
            old = self.objects.get(
                (store.tags.obj_family, index, 0), store.families[index]
            )
            return default if old is MISSING else old
        if (bid := store.layout.bag_index.get(key)) is not None:
            index = row * store.bag_count + bid
            old = self.objects.get(
                (store.tags.obj_bag, index, 0), store.bags[index]
            )
            return default if old is MISSING else old
        extra_key = (store.tags.obj_extra, row, key)
        if extra_key in self.objects:
            old = self.objects[extra_key]
            return default if old is MISSING else old
        extras = store.extras[row]
        if extras is not None and key in extras:
            return extras[key]
        return default

    def character_keys(self, world: World) -> tuple[str, ...]:
        if not self.roster:
            return world.character_keys()
        keys = set(world.character_keys())
        for who, existed in self.roster.items():
            if existed:
                keys.add(who)
            else:
                keys.discard(who)
        return tuple(sorted(keys))

    def action(self, world: World, who: str) -> Action:
        row = world._key_to_row[who]
        act = self.objects.get((OBJ_ACTION, row, 0), world._actions[row])
        assert isinstance(act, Action)
        return act

    def index(self, world: World) -> StateData:
        return self.objects.get((OBJ_INDEX, 0, 0), world._index)


type State = GameState | Boundary


def freeze(state: State) -> GameState:
    return state.freeze() if isinstance(state, Boundary) else state


def has_character(state: State, who: str | None) -> bool:
    if who is None:
        return False
    if isinstance(state, Boundary):
        return state.has_character(who)
    return who in state.characters


def stored(
    state: State, who: str | None, key: str, *, presence_only: bool = False
) -> JSON:
    if isinstance(state, Boundary):
        if state.snapshot is None:
            old = state.originals()
            world = state.world
            if who not in old.roster:
                store, row = world._scope_target(who)
                if presence_only or key not in store.struct_index:
                    return old.stored(store, row, key)
        state = state.freeze()
    return (
        state.data.get(key)
        if who is None
        else state.characters[who].data.get(key)
    )


def read_table(
    state: State, who: str | None, key: str, default: JSON = None
) -> JSON:
    if isinstance(state, Boundary):
        if who is not None and not state.has_character(who):
            raise KeyError(who)
        if state.snapshot is None:
            old = state.originals()
            world = state.world
            if who is None or who not in old.roster:
                store, row = world._scope_target(who)
                if (sid := store.struct_index.get(key)) is not None:
                    flat = row * store.struct_count + sid
                    flag, _ = old.scalar.get(
                        (store.tags.lane_struct_present, flat),
                        (store.struct_present[flat], 0),
                    )
                    if not flag:
                        return default
                else:
                    return old.read_table(store, row, key, default)
        state = state.freeze()
    elif who is not None and who not in state.characters:
        raise KeyError(who)
    data = state.data if who is None else state.characters[who].data
    return data.get(key, default)


def collect_field_slots(
    world: World, before: State, feed: tuple[tuple[int, int, int], ...]
) -> set[Slot]:
    from Script.Kernel._world_structs import _same_cold
    from Script.Kernel.world_views import column_slot

    fields: set[Slot] = set()
    for scope, row, slot_id in feed:
        if scope == SCOPE_CHARACTER:
            who = world._row_to_key[row] if 0 <= row < world._next_row else None
            if who is None or not has_character(before, who):
                continue
            store = world._char_store
        elif scope == SCOPE_GLOBAL:
            who = None
            store = world._global_store
        else:
            continue
        if not 0 <= slot_id < store.stride:
            continue
        col = store.cols[slot_id]
        if col.field is None:
            continue
        if not col.derived:
            old = store.col_defaults[slot_id]
            if (
                isinstance(before, Boundary)
                and before.snapshot is None
                and who not in before.originals().roster
            ):
                old = before.originals().cell(store, row, slot_id, old)
            else:
                game = freeze(before)
                data = game.data if who is None else game.characters[who].data
                raw = data.get(col.table)
                if isinstance(raw, Mapping):
                    old = raw.get(col.field, old)
            if _same_cold(old, store.get_col(row, slot_id)):
                continue
        fields.add(column_slot(who, col.table, col.field))
    return fields
