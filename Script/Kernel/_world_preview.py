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
from Script.Kernel.journal import (
    MISSING,
    SCOPE_CHARACTER,
    SCOPE_GLOBAL,
    MissingType,
)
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
    map_delete,
    map_set,
    same_map,
)
from Script.Kernel.world import World
from Script.Kernel.world_views import (
    ColdValue,
    ReadOnlyWorldView,
    WorldReader,
    freeze_cold,
)


def _struct_field_slots(
    schema: Schema,
    scope_layout: ScopeLayout,
    table: str,
    before_val: object,
    after_val: object,
) -> list[int]:
    pairs = tuple(
        (fname, scope_layout.column_index[(table, fname)])
        for fname in sorted(schema.table(table).fields)
    )
    if not pairs:
        return [-1]
    if not (isinstance(before_val, Mapping) and isinstance(after_val, Mapping)):
        return [col_id for _, col_id in pairs]
    changed = [
        col_id
        for fname, col_id in pairs
        if (old_v := before_val.get(fname, MISSING))
        is not (new_v := after_val.get(fname, MISSING))
        and (
            isinstance(old_v, MissingType)
            or isinstance(new_v, MissingType)
            or type(old_v) is not type(new_v)
            or old_v != new_v
        )
    ]
    return changed if changed else [-1]


def _slot_ids_for_table(
    schema: Schema,
    scope_layout: ScopeLayout,
    table: str,
    before_val: object,
    after_val: object,
) -> list[int]:
    if (col_id := scope_layout.column_index.get((table, None))) is not None:
        return [col_id]
    col_count = len(scope_layout.columns)
    if (fid := scope_layout.family_index.get(table)) is not None:
        return [col_count + fid]
    if (bid := scope_layout.bag_index.get(table)) is not None:
        return [col_count + len(scope_layout.families) + bid]
    if schema.has(table) and schema.table(table).shape == "struct":
        return _struct_field_slots(
            schema, scope_layout, table, before_val, after_val
        )
    return [-1]


class _PreviewWorld(WorldReader):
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
        self._after, self._index = after, after.index
        self._dirty_index_slots: set[Slot] = set()
        self._char_writes: dict[str, dict[str, JSON | MissingType]] = {}
        self._global_writes: dict[str, JSON | MissingType] = {}
        self._row_to_key: list[str] = []
        self._key_to_row: dict[str, int] = {}

    @property
    def schema(self) -> Schema:
        return self._schema

    @property
    def layout(self) -> SchemaLayout:
        return self._layout

    @property
    def clock(self) -> int:
        return self._after.clock

    sub = 0
    epoch = 0

    def _require_char(self, who: str) -> Character:
        return self._after.characters[who]

    def _scope_layout(self, who: str | None) -> ScopeLayout:
        return self._layout.global_ if who is None else self._layout.character

    def key_of(self, row: int) -> str:
        return self._row_to_key[row]

    def row_of(self, key: str) -> int:
        self._require_char(key)
        row = self._key_to_row.get(key)
        if row is None:
            row = len(self._row_to_key)
            self._row_to_key.append(key)
            self._key_to_row[key] = row
        return row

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

    def read_only_view(
        self, *, reads: set[Slot] | None = None
    ) -> ReadOnlyWorldView:
        return ReadOnlyWorldView(self, reads=reads)

    def _is_derived(self, key: str) -> bool:
        return self._schema.has(key) and self._schema.table(key).derived

    def _apply_writes(
        self,
        base: StateData,
        writes: Mapping[str, JSON | MissingType],
        who: str | None,
        changed_slots: set[Slot] | None,
    ) -> tuple[StateData, bool]:
        mut, dirty = base.mutate(), False
        for key, val in writes.items():
            if self._is_derived(key):
                continue
            if isinstance(val, MissingType):
                if key not in mut:
                    continue
                del mut[key]
            else:
                mut[key] = val
            dirty = True
            if changed_slots is not None:
                changed_slots.add(
                    ("g", key) if who is None else ("c", who, key)
                )
        return (mut.finish(), True) if dirty else (base, False)

    def character_data(self, who: str) -> StateData:
        ch = self._require_char(who)
        writes = self._char_writes.get(who)
        if not writes:
            return ch.data
        return self._apply_writes(ch.data, writes, who, None)[0]

    def _stored_table(self, who: str | None, key: str) -> JSON | MissingType:
        if who is None:
            return self._global_writes.get(
                key, self._after.data.get(key, MISSING)
            )
        ch = self._require_char(who)
        cw = self._char_writes.get(who)
        return (
            cw[key]
            if cw is not None and key in cw
            else ch.data.get(key, MISSING)
        )

    def has_table(self, who: str | None, key: str) -> bool:
        return not isinstance(self._stored_table(who, key), MissingType)

    def get_table(self, who: str | None, key: str) -> JSON:
        stored = self._stored_table(who, key)
        if not isinstance(stored, MissingType):
            return stored
        if self._schema.has(key):
            return frozen(self._schema.table(key).default)
        return None

    def _col_slot(
        self, who: str | None, slot_id: int
    ) -> tuple[str, str | None]:
        cols = self._scope_layout(who).columns
        if slot_id < 0 or slot_id >= len(cols):
            raise IndexError(f"column slot {slot_id} out of range")
        return cols[slot_id].table, cols[slot_id].field

    def _read_col(self, who: str | None, slot_id: int) -> ColdValue:
        t, f = self._col_slot(who, slot_id)
        if f is None:
            return self.get_table(who, t)
        return self.get_struct_field(who, t, f)

    def _write_col(self, who: str | None, slot_id: int, value: object) -> None:
        t, f = self._col_slot(who, slot_id)
        if f is None:
            self.set_table(who, t, value)
        else:
            self.set_struct_field(who, t, f, value)

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        return self._read_col(self.key_of(row), slot_id)

    def set_col(self, row: int, slot_id: int, value: object) -> None:
        self._write_col(self.key_of(row), slot_id, value)

    def get_global_col(self, slot_id: int) -> ColdValue:
        return self._read_col(None, slot_id)

    def set_global_col(self, slot_id: int, value: object) -> None:
        self._write_col(None, slot_id, value)

    def _check_indexed(self, who: str | None, key: str, is_bag: bool) -> None:
        if who is not None:
            self._require_char(who)
        layout = self._scope_layout(who)
        if key not in (layout.bag_index if is_bag else layout.family_index):
            raise KeyError(key)

    def get_family(self, who: str | None, key: str) -> JSON:
        self._check_indexed(who, key, False)
        return self.get_table(who, key)

    def set_family(self, who: str | None, key: str, value: object) -> None:
        self._check_indexed(who, key, False)
        self.set_table(who, key, value)

    def set_family_entry(
        self, who: str | None, key: str, subkey: str, value: object
    ) -> None:
        self._check_indexed(who, key, False)
        cur = self.get_table(who, key)
        base: Mapping[str, JSON] = (
            cast(Mapping[str, JSON], cur)
            if isinstance(cur, Mapping)
            else EMPTY_DATA
        )
        self.set_table(who, key, map_set(base, subkey, freeze_cold(value)))

    def delete_family_entry(
        self, who: str | None, key: str, subkey: str
    ) -> None:
        self._check_indexed(who, key, False)
        cur = self.get_table(who, key)
        if isinstance(cur, Mapping) and subkey in cur:
            updated = map_delete(cast(Mapping[str, JSON], cur), subkey)
            self.set_table(who, key, updated)

    def get_bag(self, who: str | None, key: str) -> JSON:
        self._check_indexed(who, key, True)
        return self.get_table(who, key)

    def set_bag(self, who: str | None, key: str, value: object) -> None:
        self._check_indexed(who, key, True)
        self.set_table(who, key, value)

    def _require_struct(self, who: str | None, table: str, field: str) -> None:
        if who is not None:
            self._require_char(who)
        scope = "global" if who is None else "character"
        if not self._schema.has(table):
            raise KeyError((table, field))
        spec = self._schema.table(table)
        if spec.shape != "struct" or spec.scope != scope:
            raise KeyError((table, field))

    def get_struct_field(self, who: str | None, table: str, field: str) -> JSON:
        self._require_struct(who, table, field)
        raw = self._stored_table(who, table)
        if isinstance(raw, Mapping) and field in raw:
            return raw[field]
        spec = self._schema.table(table)
        if field in spec.fields:
            return frozen(spec.fields[field].default)
        raise KeyError((table, field))

    def _write_table(
        self, who: str | None, key: str, item: JSON | MissingType
    ) -> None:
        if who is not None:
            self._require_char(who)
        fixed = _frozen_key(key)
        if who is None:
            self._global_writes[fixed] = item
        else:
            self._char_writes.setdefault(who, {})[fixed] = item

    def set_table(self, who: str | None, key: str, value: object) -> None:
        self._write_table(who, key, freeze_cold(value))

    def delete_table(self, who: str | None, key: str) -> None:
        self._write_table(who, key, MISSING)

    def set_struct_field(
        self, who: str | None, table: str, field: str, value: object
    ) -> None:
        self._require_struct(who, table, field)
        raw = self._stored_table(who, table)
        base: Mapping[str, JSON] = (
            cast(Mapping[str, JSON], raw)
            if isinstance(raw, Mapping)
            else EMPTY_DATA
        )
        updated = map_set(base, _frozen_key(field), freeze_cold(value))
        self.set_table(who, table, updated)

    def delete_struct_field(
        self, who: str | None, table: str, field: str
    ) -> None:
        self._require_struct(who, table, field)
        raw = self._stored_table(who, table)
        if isinstance(raw, Mapping) and field in raw:
            updated = map_delete(
                cast(Mapping[str, JSON], raw), _frozen_key(field)
            )
            self.set_table(who, table, updated)

    def get_index(self, key: str) -> JSON:
        return self._index.get(key)

    def set_index(self, key: str, value: JSON) -> None:
        fixed = _frozen_key(key)
        new_idx = map_set(self._index, fixed, frozen(value))
        if not same_map(self._index, new_idx):
            self._index = new_idx
            self._dirty_index_slots.add(("i", fixed))

    def update_index_map(self, key: str, updates: MapUpdate) -> None:
        if not updates:
            return
        fixed = _frozen_key(key)
        cur = self._index.get(fixed)
        base = cur if is_persistent_map(cur) else EMPTY_DATA
        updated, touched, changed = apply_map_updates(base, updates)
        if not changed and is_persistent_map(cur):
            return
        self._index = map_set(self._index, fixed, updated)
        if is_persistent_map(cur):
            self._dirty_index_slots.update(("is", fixed, s) for s in touched)
        else:
            self._dirty_index_slots.add(("i", fixed))

    def snapshot(self) -> GameState:
        return self.materialize(None)

    def materialize(self, changed_slots: set[Slot] | None) -> GameState:
        if not (
            self._char_writes or self._global_writes or self._dirty_index_slots
        ):
            return self._after
        chars = self._after.characters
        if self._char_writes:
            chars_mut, chars_dirty = chars.mutate(), False
            for who, writes in self._char_writes.items():
                ch = chars_mut[who]
                new_data, row_dirty = self._apply_writes(
                    ch.data, writes, who, changed_slots
                )
                if row_dirty:
                    chars_mut[who] = Character(ch.action, new_data)
                    chars_dirty = True
            if chars_dirty:
                chars = chars_mut.finish()
        gdata = self._after.data
        if self._global_writes:
            gdata, _ = self._apply_writes(
                gdata, self._global_writes, None, changed_slots
            )
        if changed_slots is not None and self._dirty_index_slots:
            changed_slots.update(self._dirty_index_slots)
        return GameState(self._after.clock, chars, gdata, self._index)


def sync_preview_fast(
    schema: Schema,
    commit_table: WorldCommitTable,
    before: GameState,
    after: GameState,
    changed_slots: set[Slot],
    roster_touched: set[str],
    cause: CommitCause,
) -> GameState:
    """按改动槽位以 O(dirty) 派发命中的 @on_world_commit 监听器并回写离线 GameState"""
    tables = {
        slot[2] if slot[0] == "c" else slot[1]
        for slot in changed_slots
        if slot[0] in ("c", "g", "gs")
    }
    listeners = commit_table.match_tables(tables, bool(roster_touched))
    if not listeners:
        return after
    pw = _PreviewWorld(schema, after)
    char_layout, glob_layout = pw.layout.character, pw.layout.global_
    feed_items: list[tuple[int, int, int]] = []
    for slot in changed_slots:
        if slot[0] == "c":
            who, tbl = slot[1], slot[2]
            if who not in after.characters:
                continue
            row = pw.row_of(who)
            old_ch = before.characters.get(who)
            old_v = MISSING if old_ch is None else old_ch.data.get(tbl, MISSING)
            new_v = after.characters[who].data.get(tbl, MISSING)
            feed_items.extend(
                (SCOPE_CHARACTER, row, sid)
                for sid in _slot_ids_for_table(
                    schema, char_layout, tbl, old_v, new_v
                )
            )
        elif slot[0] in ("g", "gs"):
            tbl = slot[1]
            old_v = before.data.get(tbl, MISSING)
            new_v = after.data.get(tbl, MISSING)
            feed_items.extend(
                (SCOPE_GLOBAL, 0, sid)
                for sid in _slot_ids_for_table(
                    schema, glob_layout, tbl, old_v, new_v
                )
            )
    feed, roster_set = tuple(feed_items), frozenset(roster_touched)
    for fn in listeners:
        fn(cast(World, pw), feed, roster_set, cause)
    return pw.materialize(changed_slots)
