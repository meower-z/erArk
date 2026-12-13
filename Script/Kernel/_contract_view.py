"""
内核玩法契约实时只读边界视图与触发器严格监听视图
================================================
提供 pre-write 边界读视图 View、无 rng 且支持测试期未声明读拦截的 TriggerView，
以及触发器 WatchSet 编译辅助。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from Script.Kernel._contract_changes import (
    ReadOnlyViolationError,
    StaleViewError,
    UndeclaredWatchError,
    normalize_legacy_reads,
    validate_legacy_read,
)
from Script.Kernel._contract_fields import (
    WATCH_ACTIONS,
    WATCH_CLOCK,
    WATCH_ROSTER,
    CharacterField,
    CharacterMap,
    GlobalField,
    GlobalMap,
    IndexDef,
    WatchTarget,
)
from Script.Kernel._contract_rng import SAVE_SEED_KEY, KeyedRng
from Script.Kernel._world_boundary import (
    Boundary,
    State,
    freeze,
    read_table,
    stored,
)
from Script.Kernel.journal import MISSING
from Script.Kernel.state import EMPTY_DATA, JSON, Action
from Script.Kernel.world import World
from Script.Kernel.world_views import CLOCK, ROSTER, Slot, column_slot

_UNSET = object()


@dataclass(frozen=True, slots=True)
class WatchSet:
    """编译后的触发器监听集合，供 TriggerTracker 静态声明与测试期读拦截复用"""

    tables: frozenset[str]
    indexes: frozenset[str]
    clock: bool
    roster: bool
    actions: bool


def compile_watch(watch: Iterable[WatchTarget]) -> WatchSet:
    """将 watch 目标序列编译为结构化 WatchSet"""
    tables: set[str] = set()
    indexes: set[str] = set()
    clock = False
    roster = False
    actions = False
    for item in watch:
        if item is WATCH_CLOCK:
            clock = True
        elif item is WATCH_ROSTER:
            roster = True
        elif item is WATCH_ACTIONS:
            actions = True
        elif isinstance(item, IndexDef):
            indexes.add(item.key)
        elif isinstance(
            item, CharacterField | GlobalField | CharacterMap | GlobalMap
        ):
            tables.add(item.key)
        elif isinstance(item, str) and item:
            tables.add(item)
        else:
            raise TypeError(f"unsupported watch target {item!r}")
    return WatchSet(
        tables=frozenset(tables),
        indexes=frozenset(indexes),
        clock=clock,
        roster=roster,
        actions=actions,
    )


class BaseView:
    """契约只读视图基类：禁止任意属性写入与删除"""

    __slots__ = ()

    def __setattr__(self, name: str, value: object) -> None:
        raise ReadOnlyViolationError(
            f"{type(self).__name__} is read-only: cannot set {name!r}"
        )

    def __delattr__(self, name: str) -> None:
        raise ReadOnlyViolationError(
            f"{type(self).__name__} is read-only: cannot delete {name!r}"
        )

    @property
    def clock(self) -> int:
        raise NotImplementedError

    @property
    def sub(self) -> int:
        raise NotImplementedError

    def get(
        self, field: CharacterField | GlobalField, who: str | None = None
    ) -> JSON:
        raise NotImplementedError

    def map(
        self, map_field: CharacterMap | GlobalMap, who: str | None = None
    ) -> Mapping[str, JSON]:
        raise NotImplementedError

    def characters(self) -> tuple[str, ...]:
        raise NotImplementedError

    def has(self, who: str) -> bool:
        raise NotImplementedError

    def action(self, who: str) -> Action:
        raise NotImplementedError

    def lookup(self, index: IndexDef | str, key: object = _UNSET) -> JSON:
        raise NotImplementedError

    def read_legacy(
        self,
        key: str,
        who: str | None = None,
        *,
        default: JSON = None,
    ) -> JSON:
        raise NotImplementedError


def _read_boundary_field(
    boundary: State,
    world: World,
    field: CharacterField | GlobalField,
    who: str | None,
) -> JSON:
    if isinstance(field, CharacterField):
        if who is None:
            raise TypeError(f"CharacterField {field.key!r} requires who")
    elif who is not None:
        raise TypeError(f"GlobalField {field.key!r} does not accept who")
    if isinstance(boundary, Boundary) and boundary.snapshot is None:
        old = boundary.originals()
        if who is None or who not in old.roster:
            store = world._global_store if who is None else world._char_store
            row = 0 if who is None else world._key_to_row[who]
            slot_id = field.slot(store.layout)
            if slot_id is not None:
                return old.cell(store, row, slot_id, field.default)
            extra_key = (store.tags.obj_extra, row, field.key)
            if extra_key in old.objects:
                raw = old.objects[extra_key]
                return field.default if raw is MISSING else raw
            extras = store.extras[row]
            if extras is not None and field.key in extras:
                return extras[field.key]
            return field.default
        if not old.roster[who]:
            raise KeyError(who)
    snap = freeze(boundary)
    if who is None:
        return snap.data.get(field.key, field.default)
    return snap.characters[who].data.get(field.key, field.default)


def _read_boundary_map(
    boundary: State,
    map_field: CharacterMap | GlobalMap,
    who: str | None,
) -> Mapping[str, JSON]:
    if isinstance(map_field, CharacterMap):
        if who is None:
            raise TypeError(f"CharacterMap {map_field.key!r} requires who")
    elif who is not None:
        raise TypeError(f"GlobalMap {map_field.key!r} does not accept who")
    if who is not None:
        if isinstance(boundary, Boundary):
            if not boundary.has_character(who):
                raise KeyError(who)
        elif who not in boundary.characters:
            raise KeyError(who)
    raw = stored(boundary, who, map_field.key)
    return raw if isinstance(raw, Mapping) else EMPTY_DATA


class _KernelViewBase(BaseView):
    __slots__ = (
        "_world",
        "_boundary",
        "_epoch",
        "_sub",
        "_plugin_id",
        "_legacy_reads",
    )

    def __init__(
        self,
        world: World,
        boundary: State,
        sub: int,
        *,
        plugin_id: str = "",
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        object.__setattr__(self, "_world", world)
        object.__setattr__(self, "_boundary", boundary)
        object.__setattr__(self, "_epoch", world.epoch)
        object.__setattr__(self, "_sub", sub)
        object.__setattr__(self, "_plugin_id", plugin_id)
        object.__setattr__(
            self, "_legacy_reads", normalize_legacy_reads(legacy_reads)
        )

    def _fresh_world(self) -> World:
        w: World = self._world
        if w._detached or w.epoch != self._epoch:
            raise StaleViewError(
                f"stale View (view epoch {self._epoch} != world epoch {w.epoch})"
            )
        return w

    @property
    def clock(self) -> int:
        self._fresh_world()
        return self._boundary.clock

    @property
    def sub(self) -> int:
        self._fresh_world()
        return self._sub

    def get(
        self, field: CharacterField | GlobalField, who: str | None = None
    ) -> JSON:
        w = self._fresh_world()
        return _read_boundary_field(self._boundary, w, field, who)

    def map(
        self, map_field: CharacterMap | GlobalMap, who: str | None = None
    ) -> Mapping[str, JSON]:
        self._fresh_world()
        return _read_boundary_map(self._boundary, map_field, who)

    def characters(self) -> tuple[str, ...]:
        self._fresh_world()
        b = self._boundary
        if isinstance(b, Boundary):
            return b.character_keys()
        return tuple(sorted(b.characters))

    def has(self, who: str) -> bool:
        self._fresh_world()
        b = self._boundary
        if isinstance(b, Boundary):
            return b.has_character(who)
        return who in b.characters

    def action(self, who: str) -> Action:
        self._fresh_world()
        b = self._boundary
        if isinstance(b, Boundary):
            return b.action(who)
        return b.characters[who].action

    def lookup(self, index: IndexDef | str, key: object = _UNSET) -> JSON:
        self._fresh_world()
        idx_key = index.key if isinstance(index, IndexDef) else index
        b = self._boundary
        raw = (
            b.index_value(idx_key)
            if isinstance(b, Boundary)
            else b.index.get(idx_key)
        )
        if key is _UNSET:
            return raw
        if isinstance(raw, Mapping) and isinstance(key, str):
            return raw.get(key)
        return None

    def read_legacy(
        self,
        key: str,
        who: str | None = None,
        *,
        default: JSON = None,
    ) -> JSON:
        self._fresh_world()
        validate_legacy_read(self._plugin_id, self._legacy_reads, key, who)
        return read_table(self._boundary, who, key, default)


class View(_KernelViewBase):
    """步开始 pre-write 边界只读视图，提供键控确定性随机数 rng(tag, who)"""

    __slots__ = ()

    def __init__(
        self,
        world: World,
        boundary: State,
        *,
        sub: int = 0,
        plugin_id: str = "",
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        super().__init__(
            world,
            boundary,
            sub,
            plugin_id=plugin_id,
            legacy_reads=legacy_reads,
        )

    def rng(self, tag: str, who: str | None = None) -> KeyedRng:
        """按当前存档种子、时钟、子步、插件标识、标签与角色派生确定性随机数"""
        self._fresh_world()
        raw_seed = stored(self._boundary, None, SAVE_SEED_KEY)
        seed = raw_seed if type(raw_seed) is int else 0
        return KeyedRng.derived(
            seed, self._boundary.clock, self._sub, self._plugin_id, tag, who
        )


class TriggerView(_KernelViewBase):
    """事件触发器只读视图：无 rng 属性，记录精确读槽并可在严格模式下拦截未声明读取"""

    __slots__ = ("_reads", "_watch", "_strict_watch")

    def __init__(
        self,
        world: World,
        boundary: State,
        *,
        sub: int = 0,
        reads: set[Slot] | None = None,
        watch: WatchSet | None = None,
        strict_watch: bool = False,
        plugin_id: str = "",
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        super().__init__(
            world,
            boundary,
            sub,
            plugin_id=plugin_id,
            legacy_reads=legacy_reads,
        )
        object.__setattr__(self, "_reads", reads)
        object.__setattr__(self, "_watch", watch)
        object.__setattr__(self, "_strict_watch", strict_watch)

    def _require_watch(self, ok: bool, what: str) -> None:
        if self._strict_watch and self._watch is not None and not ok:
            raise UndeclaredWatchError(
                f"trigger read {what} not declared in watch"
            )

    @property
    def clock(self) -> int:
        val = super().clock
        w = self._watch
        self._require_watch(w is not None and w.clock, "clock")
        if self._reads is not None:
            self._reads.add(CLOCK)
        return val

    def get(
        self, field: CharacterField | GlobalField, who: str | None = None
    ) -> JSON:
        w = self._watch
        self._require_watch(
            w is not None and field.key in w.tables, f"field {field.key!r}"
        )
        val = super().get(field, who)
        if self._reads is not None:
            if who is not None:
                self._reads.add(("e", who))
            self._reads.add(column_slot(who, field.key, None))
        return val

    def map(
        self, map_field: CharacterMap | GlobalMap, who: str | None = None
    ) -> Mapping[str, JSON]:
        w = self._watch
        self._require_watch(
            w is not None and map_field.key in w.tables,
            f"map {map_field.key!r}",
        )
        val = super().map(map_field, who)
        if self._reads is not None:
            if who is not None:
                self._reads.add(("e", who))
            self._reads.add(
                ("g", map_field.key)
                if who is None
                else ("c", who, map_field.key)
            )
        return val

    def characters(self) -> tuple[str, ...]:
        w = self._watch
        self._require_watch(w is not None and w.roster, "roster")
        val = super().characters()
        if self._reads is not None:
            self._reads.add(ROSTER)
        return val

    def has(self, who: str) -> bool:
        w = self._watch
        self._require_watch(w is not None and w.roster, f"roster({who!r})")
        val = super().has(who)
        if self._reads is not None:
            self._reads.add(("e", who))
        return val

    def action(self, who: str) -> Action:
        w = self._watch
        self._require_watch(w is not None and w.actions, f"action({who!r})")
        val = super().action(who)
        if self._reads is not None:
            self._reads.add(("a", who))
        return val

    def lookup(self, index: IndexDef | str, key: object = _UNSET) -> JSON:
        idx_key = index.key if isinstance(index, IndexDef) else index
        w = self._watch
        self._require_watch(
            w is not None and idx_key in w.indexes, f"index {idx_key!r}"
        )
        val = super().lookup(index, key)
        if self._reads is not None:
            if key is _UNSET or not isinstance(key, str):
                self._reads.add(("i", idx_key))
            else:
                self._reads.add(("ip", idx_key))
                self._reads.add(("is", idx_key, key))
        return val

    def read_legacy(
        self,
        key: str,
        who: str | None = None,
        *,
        default: JSON = None,
    ) -> JSON:
        self._fresh_world()
        validate_legacy_read(self._plugin_id, self._legacy_reads, key, who)
        w = self._watch
        self._require_watch(
            w is not None and key in w.tables, f"legacy {key!r}"
        )
        val = read_table(self._boundary, who, key, default)
        if self._reads is not None:
            if who is not None:
                self._reads.add(("e", who))
            self._reads.add(("g", key) if who is None else ("c", who, key))
        return val
