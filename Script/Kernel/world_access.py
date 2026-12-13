from __future__ import annotations

from collections.abc import Mapping

from Script.Kernel import _world_structs, core
from Script.Kernel._contract_commit import check_stale_read
from Script.Kernel.journal import MISSING, MissingType
from Script.Kernel.schema import ScopeLayout
from Script.Kernel.state import EMPTY_DATA, JSON, map_delete, map_set
from Script.Kernel.world import World

type StateView = core.GameState | core.ReadOnlyWorldView | core.World
""" 领域只读接口接受的统一状态视图（实时 World、只读世界视图或冷快照 GameState） """


def reader(game: StateView | None = None) -> StateView:
    """解析当前只读视图：优先显式传入对象，其次活跃 World 触发器视图，否则返回 core.world()"""
    if game is not None:
        return game
    if (view := core.world_read_view()) is not None:
        return view
    context = core._context
    return core._world_rt.ensure_world(context.state, sub=context.sub)


def stored_value(world: World, who: str | None, key: str) -> JSON | MissingType:
    check_stale_read(who, key)
    if who is None:
        store, row = world._global_store, 0
    else:
        store = world._char_store
        if (row := world._key_to_row.get(who)) is None:
            return MISSING
    if (fid := store.layout.family_index.get(key)) is not None:
        value = store.families[row * store.fam_count + fid]
        return None if isinstance(value, MissingType) else value
    if (slot := store.scalar_tables.get(key)) is not None:
        if not store.col_present[row * store.stride + slot]:
            return None
        return store.get_col(row, slot)
    if (sid := store.struct_index.get(key)) is not None:
        if not store.struct_present[row * store.struct_count + sid]:
            return None
        return _world_structs.get_struct_view(store, row, sid)
    if (bid := store.layout.bag_index.get(key)) is not None:
        value = store.bags[row * store.bag_count + bid]
        return None if isinstance(value, MissingType) else value
    extras = store.extras[row]
    return None if extras is None else extras.get(key)


def get_field(
    world: World, who: str | None, key: str, field: str, default: JSON
) -> JSON | MissingType:
    check_stale_read(who, key)
    if who is None:
        store, row = world._global_store, 0
    else:
        store = world._char_store
        if (row := world._key_to_row.get(who)) is None:
            return MISSING
    try:
        return _world_structs.get_struct_field(store, row, key, field)
    except KeyError:
        return default


class Field:
    __slots__ = ("key", "name", "default", "_bound")

    def __init__(self, key: str, name: str, default: JSON = None) -> None:
        self.key = key
        self.name = name
        self.default = default
        self._bound: tuple[ScopeLayout | None, int | None] = (None, None)

    def slot(self, layout: ScopeLayout) -> int | None:
        bound, slot = self._bound
        if bound is not layout:
            slot = layout.column_index.get((self.key, self.name))
            self._bound = layout, slot
        return slot

    def read(self, world: World, who: str) -> JSON | MissingType:
        check_stale_read(who, self.key)
        store = world._char_store
        row = world._key_to_row.get(who)
        if row is None or (slot := self.slot(store.layout)) is None:
            return MISSING
        try:
            return store.get_col(row, slot)
        except KeyError:
            return self.default


def update_field(
    world: World,
    who: str | None,
    key: str,
    field: str | Field,
    value: JSON,
) -> bool:
    if who is None:
        store, row = world._global_store, 0
    else:
        store = world._char_store
        if (row := world._key_to_row.get(who)) is None:
            return False
    if isinstance(field, Field):
        if key != field.key:
            return False
        slot = field.slot(store.layout)
    else:
        slot = store.layout.column_index.get((key, field))
    if slot is None:
        return False
    sid = store.col_to_struct[slot]
    if not store.struct_present[row * store.struct_count + sid]:
        return False
    try:
        if core.same_json(store.get_col(row, slot), value):
            return True
    except KeyError:
        pass
    world._require_writable()
    store.set_col(row, slot, value)
    return True


class Family:
    __slots__ = ("key", "_bound")

    def __init__(self, key: str) -> None:
        self.key = key
        self._bound: tuple[ScopeLayout | None, int | None] = (None, None)

    def slot(self, layout: ScopeLayout) -> int | None:
        bound, slot = self._bound
        if bound is not layout:
            slot = layout.family_index.get(self.key)
            self._bound = layout, slot
        return slot

    def read(self, world: World, who: str) -> JSON | MissingType:
        check_stale_read(who, self.key)
        store = world._char_store
        row = world._key_to_row.get(who)
        if row is None or (slot := self.slot(store.layout)) is None:
            return MISSING
        value = store.families[row * store.fam_count + slot]
        return None if isinstance(value, MissingType) else value

    def update(
        self, world: World, who: str, subkey: str, value: JSON | MissingType
    ) -> bool:
        store = world._char_store
        row = world._key_to_row.get(who)
        if row is None or (slot := self.slot(store.layout)) is None:
            return False
        world._require_writable()
        current = store.families[row * store.fam_count + slot]
        present = not isinstance(current, MissingType)
        if isinstance(current, MissingType):
            current = store.fam_defaults[slot]
        base = current if isinstance(current, Mapping) else EMPTY_DATA
        if isinstance(value, MissingType):
            if subkey not in base:
                return True
            result = map_delete(base, subkey)
        else:
            if (
                present
                and subkey in base
                and core.same_json(base[subkey], value)
            ):
                return True
            result = map_set(base, subkey, value)
        store.set_family_at(row, slot, result)
        return True
