from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from Script.Kernel._contract_errors import (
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
    read_table,
)
from Script.Kernel.state import EMPTY_DATA, JSON, Action, frozen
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


def check_scope(
    field: CharacterField | GlobalField | CharacterMap | GlobalMap,
    who: str | None,
) -> None:
    if field.scope == "character":
        if type(who) is not str or not who:
            raise TypeError(f"{field.key!r} requires who")
    elif who is not None:
        raise TypeError(f"{field.key!r} does not accept who")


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
        boundary: State | None = None,
        *,
        sub: int | None = None,
        plugin_id: str = "",
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        object.__setattr__(self, "_world", world)
        object.__setattr__(self, "_boundary", boundary)
        object.__setattr__(self, "_epoch", world.epoch)
        object.__setattr__(self, "_sub", world.sub if sub is None else sub)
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
        return self._fresh_world().clock

    @property
    def sub(self) -> int:
        self._fresh_world()
        return self._sub

    def get(
        self, field: CharacterField | GlobalField, who: str | None = None
    ) -> JSON:
        w = self._fresh_world()
        check_scope(field, who)
        if w.has_table(who, field.key):
            return w.get_table(who, field.key)
        return field.default

    def map(
        self, map_field: CharacterMap | GlobalMap, who: str | None = None
    ) -> Mapping[str, JSON]:
        check_scope(map_field, who)
        raw = self._fresh_world().get_table(who, map_field.key)
        return raw if isinstance(raw, Mapping) else EMPTY_DATA

    def characters(self) -> tuple[str, ...]:
        return self._fresh_world().character_keys()

    def has(self, who: str) -> bool:
        return self._fresh_world().has_character(who)

    def action(self, who: str) -> Action:
        return self._fresh_world().action(who)

    def lookup(self, index: IndexDef | str, key: object = _UNSET) -> JSON:
        world = self._fresh_world()
        idx_key = index.key if isinstance(index, IndexDef) else index
        raw = world.get_index(idx_key)
        if world.journal.pending_feed_count:
            from Script.Kernel._contract_runtime import RUNTIME

            definition = (
                RUNTIME.index(index) if isinstance(index, str) else index
            )
            if definition is not None:
                view = ReadView(world).read_for_plugin(definition.owner)
                raw = frozen(definition.build(view))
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
        boundary = self._boundary or Boundary(self._world)
        return read_table(boundary, who, key, default)


class ReadView(_KernelViewBase):
    __slots__ = ()

    def read_for_plugin(self, plugin_id: str) -> ReadView:
        from Script.Kernel._contract_runtime import RUNTIME

        return ReadView(
            self._fresh_world(),
            self._boundary,
            sub=self._sub,
            plugin_id=plugin_id,
            legacy_reads=RUNTIME.legacy_reads_of(plugin_id),
        )

    def rng(self, tag: str, who: str | None = None) -> KeyedRng:
        """按当前存档种子、时钟、子步、插件标识、标签与角色派生确定性随机数"""
        world = self._fresh_world()
        raw_seed = world.get_table(None, SAVE_SEED_KEY)
        seed = raw_seed if type(raw_seed) is int else 0
        return KeyedRng.derived(
            seed, world.clock, self._sub, self._plugin_id, tag, who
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
            sub=sub,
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
        val = super().read_legacy(key, who, default=default)
        w = self._watch
        self._require_watch(
            w is not None and key in w.tables, f"legacy {key!r}"
        )
        if self._reads is not None:
            if who is not None:
                self._reads.add(("e", who))
            self._reads.add(("g", key) if who is None else ("c", who, key))
        return val
