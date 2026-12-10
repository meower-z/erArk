"""
离线 preview / sync_snapshot 的 O(dirty) 稀疏 World 适配器
========================================================
在不复制全量角色表的前提下，把离线 GameState 包装为支持 @on_world_commit
增量读写的稀疏视图，使单角色移动等离线预览提交保持 O(dirty) 复杂度。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from Script.Kernel._world_commit import WorldCommitTable
from Script.Kernel.commit_hooks import CommitCause
from Script.Kernel.journal import SCOPE_CHARACTER, SCOPE_GLOBAL
from Script.Kernel.read_track import Slot
from Script.Kernel.schema import Schema, SchemaLayout, ScopeLayout
from Script.Kernel.state import (
    EMPTY_DATA,
    JSON,
    Action,
    Character,
    GameState,
    MapUpdate,
    StateData,
    _frozen_key,
    apply_map_updates,
    frozen,
    is_persistent_map,
    map_set,
    same_map,
)
from Script.Kernel.world import World
from Script.Kernel.world_views import freeze_cold


def _slot_id_for_table(scope_layout: ScopeLayout, table: str) -> int:
    col_id = scope_layout.column_index.get((table, None))
    if col_id is not None:
        return col_id
    col_count = len(scope_layout.columns)
    fid = scope_layout.family_index.get(table)
    if fid is not None:
        return col_count + fid
    bid = scope_layout.bag_index.get(table)
    if bid is not None:
        return col_count + len(scope_layout.families) + bid
    return -1


class _PreviewWorld:
    """面向离线 GameState 的 O(dirty) 稀疏 World 写入适配器"""

    __slots__ = (
        "_schema",
        "_layout",
        "_after",
        "_index",
        "_dirty_index_slots",
        "_char_writes",
        "_global_writes",
        "_row_to_key",
        "_key_to_row",
    )

    def __init__(self, schema: Schema, after: GameState) -> None:
        self._schema = schema
        self._layout: SchemaLayout = schema.column_layout()
        self._after = after
        self._index: StateData = after.index
        self._dirty_index_slots: set[Slot] = set()
        self._char_writes: dict[str, dict[str, JSON]] = {}
        self._global_writes: dict[str, JSON] = {}
        self._row_to_key: list[str] = []
        self._key_to_row: dict[str, int] = {}

    @property
    def layout(self) -> SchemaLayout:
        return self._layout

    @property
    def clock(self) -> int:
        return self._after.clock

    def _row_for(self, who: str) -> int:
        row = self._key_to_row.get(who)
        if row is None:
            row = len(self._row_to_key)
            self._row_to_key.append(who)
            self._key_to_row[who] = row
        return row

    def key_of(self, row: int) -> str:
        return self._row_to_key[row]

    def row_of(self, who: str) -> int:
        return self._row_for(who)

    def has_character(self, key: str) -> bool:
        return key in self._after.characters

    def character_keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._after.characters))

    def action(self, who_or_row: str | int) -> Action:
        who = (
            self._row_to_key[who_or_row]
            if isinstance(who_or_row, int)
            else who_or_row
        )
        return self._after.characters[who].action

    def has_table(self, who: str | None, key: str) -> bool:
        if who is None:
            return key in self._global_writes or key in self._after.data
        cw = self._char_writes.get(who)
        if cw is not None and key in cw:
            return True
        ch = self._after.characters.get(who)
        return ch is not None and key in ch.data

    def _default_for(self, key: str) -> JSON:
        if self._schema.has(key):
            return frozen(self._schema.table(key).default)
        return None

    def get_table(self, who: str | None, key: str) -> JSON:
        if who is None:
            if key in self._global_writes:
                return self._global_writes[key]
            if key in self._after.data:
                return self._after.data[key]
            return self._default_for(key)
        cw = self._char_writes.get(who)
        if cw is not None and key in cw:
            return cw[key]
        ch = self._after.characters.get(who)
        if ch is not None and key in ch.data:
            return ch.data[key]
        return self._default_for(key)

    def get_table_json(self, who: str | None, key: str) -> JSON:
        return self.get_table(who, key)

    def get_family(self, who: str | None, key: str) -> JSON:
        return self.get_table(who, key)

    def get_bag(self, who: str | None, key: str) -> JSON:
        return self.get_table(who, key)

    def get_struct_field(self, who: str | None, table: str, field: str) -> JSON:
        raw = self.get_table(who, table)
        if isinstance(raw, Mapping) and field in raw:
            return raw[field]
        if self._schema.has(table):
            spec = self._schema.table(table)
            if field in spec.fields:
                return frozen(spec.fields[field].default)
        return None

    def set_table(self, who: str | None, key: str, value: object) -> None:
        fixed = _frozen_key(key)
        item = freeze_cold(value)
        if who is None:
            self._global_writes[fixed] = item
        else:
            self._char_writes.setdefault(who, {})[fixed] = item

    def set_struct_field(
        self, who: str | None, table: str, field: str, value: object
    ) -> None:
        raw = self.get_table(who, table)
        base = raw if isinstance(raw, Mapping) else EMPTY_DATA
        updated = map_set(
            cast(Mapping[str, JSON], base),
            _frozen_key(field),
            freeze_cold(value),
        )
        self.set_table(who, table, updated)

    def get_index(self, key: str) -> JSON:
        return self._index.get(key)

    def set_index(self, key: str, value: JSON) -> None:
        fixed = _frozen_key(key)
        new_idx = map_set(self._index, fixed, frozen(value))
        if same_map(self._index, new_idx):
            return
        self._index = new_idx
        self._dirty_index_slots.add(("i", fixed))

    def update_index_map(self, key: str, updates: MapUpdate) -> None:
        if not updates:
            return
        fixed = _frozen_key(key)
        current = self._index.get(fixed)
        base_map = current if is_persistent_map(current) else EMPTY_DATA
        updated_map, touched, changed = apply_map_updates(base_map, updates)
        if not changed and is_persistent_map(current):
            return
        self._index = map_set(self._index, fixed, updated_map)
        if is_persistent_map(current):
            for sub in touched:
                self._dirty_index_slots.add(("is", fixed, sub))
        else:
            self._dirty_index_slots.add(("i", fixed))

    def snapshot(self) -> GameState:
        return self.materialize(None)

    def materialize(self, changed_slots: set[Slot] | None) -> GameState:
        if (
            not self._char_writes
            and not self._global_writes
            and not self._dirty_index_slots
        ):
            return self._after
        chars = self._after.characters
        if self._char_writes:
            chars_mut = chars.mutate()
            for who, writes in self._char_writes.items():
                ch = chars_mut[who]
                data_mut = ch.data.mutate()
                for key, val in writes.items():
                    data_mut[key] = val
                    if changed_slots is not None:
                        changed_slots.add(("c", who, key))
                chars_mut[who] = Character(ch.action, data_mut.finish())
            chars = chars_mut.finish()
        gdata = self._after.data
        if self._global_writes:
            gdata_mut = gdata.mutate()
            for key, val in self._global_writes.items():
                gdata_mut[key] = val
                if changed_slots is not None:
                    changed_slots.add(("g", key))
            gdata = gdata_mut.finish()
        if changed_slots is not None and self._dirty_index_slots:
            changed_slots.update(self._dirty_index_slots)
        return GameState(self._after.clock, chars, gdata, self._index)


def sync_preview_fast(
    schema: Schema,
    commit_table: WorldCommitTable,
    after: GameState,
    changed_slots: set[Slot],
    roster_touched: set[str],
    cause: CommitCause,
) -> GameState:
    """按改动槽位以 O(dirty) 派发命中的 @on_world_commit 监听器并回写离线 GameState"""
    tables: set[str] = set()
    for slot in changed_slots:
        tag = slot[0]
        if tag == "c":
            tables.add(slot[2])
        elif tag in ("g", "gs"):
            tables.add(slot[1])
    listeners = commit_table.match_tables(tables, bool(roster_touched))
    if not listeners:
        return after
    pw = _PreviewWorld(schema, after)
    char_layout = pw.layout.character
    glob_layout = pw.layout.global_
    feed_items: list[tuple[int, int, int]] = []
    for slot in changed_slots:
        tag = slot[0]
        if tag == "c":
            row = pw.row_of(slot[1])
            feed_items.append(
                (SCOPE_CHARACTER, row, _slot_id_for_table(char_layout, slot[2]))
            )
        elif tag in ("g", "gs"):
            feed_items.append(
                (SCOPE_GLOBAL, 0, _slot_id_for_table(glob_layout, slot[1]))
            )
    feed = tuple(feed_items)
    roster_set = frozenset(roster_touched)
    world_arg = cast(World, pw)
    for fn in listeners:
        fn(world_arg, feed, roster_set, cause)
    return pw.materialize(changed_slots)
