"""
内核 World 级提交监听表、差异同步与静态依赖槽辅助
================================================
提供按模块名归属的 World 提交监听表（on_world_commit）、变更流表名解析、
兜底增量差异同步（sync_world_by_diff）与 World 原生触发器静态依赖槽展开，
全模块严格保持零领域知识。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from Script.Kernel._world_store import _ScopeStore
from Script.Kernel._world_structs import _same_cold
from Script.Kernel._world_undo import clear_pending_flush
from Script.Kernel.commit_hooks import (
    CommitCause,
    CommitHookTable,
    transition_snapshot,
)
from Script.Kernel.journal import (
    OBJ_INDEX,
    SCOPE_ACTION,
    SCOPE_CHARACTER,
    SCOPE_GLOBAL,
    SCOPE_ROSTER,
)
from Script.Kernel.read_track import CLOCK, ROSTER, UNTRACKED, Slot
from Script.Kernel.state import (
    GameState,
    StateData,
    _frozen_key,
    diff_map_keys,
    same_map,
)
from Script.Kernel.triggers import ACTIONS_ALL, EventSpec
from Script.Kernel.world import World
from Script.Kernel.world_views import column_slot

type WorldCommitListener = Callable[
    [World, tuple[tuple[int, int, int], ...], frozenset[str], CommitCause],
    None,
]


@dataclass(frozen=True, slots=True)
class _WorldCommitReg:
    fn: WorldCommitListener
    tables: frozenset[str]
    roster: bool


def _parse_world_watch(
    tables: Iterable[str], roster: bool
) -> tuple[frozenset[str], bool]:
    if isinstance(tables, str):
        raise TypeError("tables must be an iterable of str, not str")
    watched = frozenset(_frozen_key(k) for k in tables)
    watch_roster = bool(roster)
    if not watched and not watch_roster:
        raise ValueError(
            "on_world_commit requires at least one watched table or roster=True"
        )
    return watched, watch_roster


def slot_table_name(store: _ScopeStore, slot_id: int) -> str | None:
    """将 Journal 变更流的单作用域 slot_id 映射回表名，非索引槽返回 None"""
    if slot_id < 0:
        return None
    if slot_id < store.stride:
        return store.cols[slot_id].table
    fam_off = slot_id - store.stride
    if fam_off < store.fam_count:
        return store.fams[fam_off].table
    bag_off = fam_off - store.fam_count
    if bag_off < store.bag_count:
        return store.bags_meta[bag_off].table
    return None


def tables_from_feed(
    world: World,
    feed: tuple[tuple[int, int, int], ...],
    roster_touched: frozenset[str],
    extra_tables: frozenset[str],
) -> tuple[set[str], bool]:
    """从 Journal 变更流与额外表名提示中提取本轮触达的表名集合与名册变更标记"""
    tables: set[str] = set(extra_tables)
    roster_changed = bool(roster_touched)
    char_store = world._char_store
    glob_store = world._global_store
    for scope_code, row_id, slot_id in feed:
        if scope_code == SCOPE_ROSTER:
            roster_changed = True
        elif scope_code == SCOPE_CHARACTER:
            tbl = slot_table_name(char_store, slot_id)
            if tbl is not None:
                tables.add(tbl)
            else:
                row_unidx = char_store.dirty_unindexed_by_row.get(row_id)
                if row_unidx:
                    tables.update(row_unidx)
        elif scope_code == SCOPE_GLOBAL:
            tbl = slot_table_name(glob_store, slot_id)
            if tbl is not None:
                tables.add(tbl)
            else:
                row_unidx = glob_store.dirty_unindexed_by_row.get(row_id)
                if row_unidx:
                    tables.update(row_unidx)
    return tables, roster_changed


class WorldCommitTable:
    """按模块名登记 World 级提交监听器，随 core.load()/unload() 编译稀疏表索引"""

    __slots__ = (
        "_by_module",
        "_plugins",
        "_loaded",
        "_by_table",
        "_by_roster",
    )

    def __init__(self) -> None:
        """初始化空的 World 提交监听登记表与表名稀疏索引"""
        self._by_module: dict[str, list[_WorldCommitReg]] = {}
        self._plugins: tuple[str, ...] = ()
        self._loaded: tuple[WorldCommitListener, ...] = ()
        self._by_table: dict[str, tuple[int, ...]] = {}
        self._by_roster: tuple[int, ...] = ()

    def has_loaded(self) -> bool:
        """当前已载入模块中是否存在至少一个 World 提交监听器"""
        return bool(self._loaded)

    def add(
        self,
        fn: WorldCommitListener,
        *,
        tables: Iterable[str] = (),
        roster: bool = False,
    ) -> WorldCommitListener:
        """在 fn.__module__ 名下登记 World 提交监听器，模块已载入时立即重编索引"""
        watched, watch_roster = _parse_world_watch(tables, roster)
        module = fn.__module__
        self._by_module.setdefault(module, []).append(
            _WorldCommitReg(fn, watched, watch_roster)
        )
        if module in self._plugins:
            self._compile()
        return fn

    def on_world_commit(
        self,
        *,
        tables: Iterable[str] = (),
        roster: bool = False,
    ) -> Callable[[WorldCommitListener], WorldCommitListener]:
        """装饰器：登记提交期监听器，仅在提交命中监听表或名册时触发（不响应 reset_state）"""
        watched, watch_roster = _parse_world_watch(tables, roster)
        return lambda fn: self.add(fn, tables=watched, roster=watch_roster)

    def load(self, plugins: tuple[str, ...]) -> None:
        """按由内到外的插件模块序重编已载入监听器索引"""
        self._plugins = plugins
        self._compile()

    def _compile(self) -> None:
        loaded: list[WorldCommitListener] = []
        by_table: dict[str, list[int]] = {}
        by_roster: list[int] = []
        for module in self._plugins:
            regs = self._by_module.get(module)
            if not regs:
                continue
            for reg in regs:
                idx = len(loaded)
                loaded.append(reg.fn)
                for tbl in reg.tables:
                    by_table.setdefault(tbl, []).append(idx)
                if reg.roster:
                    by_roster.append(idx)
        self._loaded = tuple(loaded)
        self._by_table = {k: tuple(v) for k, v in by_table.items()}
        self._by_roster = tuple(by_roster)

    def match_tables(
        self, tables: Iterable[str], roster_changed: bool
    ) -> tuple[WorldCommitListener, ...]:
        """按表名集合与名册变更标记查找命中的已载入监听器（按载入与登记序去重）"""
        if not self._loaded:
            return ()
        matched: set[int] = set()
        for tbl in tables:
            hits = self._by_table.get(tbl)
            if hits:
                matched.update(hits)
        if roster_changed and self._by_roster:
            matched.update(self._by_roster)
        if not matched:
            return ()
        return tuple(self._loaded[idx] for idx in sorted(matched))

    def match(
        self,
        world: World,
        feed: tuple[tuple[int, int, int], ...],
        roster_touched: frozenset[str],
        extra_tables: frozenset[str] = frozenset(),
    ) -> tuple[WorldCommitListener, ...]:
        """按 Journal 变更流与名册触碰集查找命中的已载入监听器（按载入与登记序去重）"""
        if not self._loaded:
            return ()
        tables, roster_changed = tables_from_feed(
            world, feed, roster_touched, extra_tables
        )
        return self.match_tables(tables, roster_changed)

    def dispatch(
        self,
        world: World,
        feed: tuple[tuple[int, int, int], ...],
        roster_touched: frozenset[str],
        cause: CommitCause,
        extra_tables: frozenset[str] = frozenset(),
    ) -> bool:
        """依次派发命中的已载入 World 提交监听器，返回是否至少执行了一个监听器"""
        listeners = self.match(world, feed, roster_touched, extra_tables)
        if not listeners:
            return False
        for fn in listeners:
            fn(world, feed, roster_touched, cause)
        return True


def _sync_world_index(world: World, index: StateData) -> None:
    if same_map(world._index, index):
        return
    if world._journal.mark_depth > 0:
        world._journal.record_object(OBJ_INDEX, 0, 0, world._index)
    world._index = index
    world._index_written = True


def sync_world_by_diff(
    world: World, before: GameState, after: GameState
) -> tuple[set[str], set[str]]:
    """当自定义规则绕过槽追踪时，对前后 GameState 做持久化映射差分并就地同步至 World"""
    diff_roster: set[str] = set()
    diff_tables: set[str] = set()
    if after.clock != before.clock:
        world.set_clock(after.clock)
    if not same_map(before.data, after.data):
        for key in diff_map_keys(before.data, after.data):
            diff_tables.add(key)
            if key in after.data:
                world.set_table(None, key, after.data[key])
            else:
                world.delete_table(None, key)
    if not same_map(before.characters, after.characters):
        for who in sorted(diff_map_keys(before.characters, after.characters)):
            old_c = before.characters.get(who)
            new_c = after.characters.get(who)
            if new_c is None:
                diff_roster.add(who)
                if world.has_character(who):
                    world.remove_character(who)
            elif old_c is None or not world.has_character(who):
                diff_roster.add(who)
                world.add_character(who, new_c.action)
                for k, v in new_c.data.items():
                    diff_tables.add(k)
                    world.set_table(who, k, v)
            else:
                if new_c.action != old_c.action:
                    world.set_action(who, new_c.action)
                if not same_map(old_c.data, new_c.data):
                    for k in diff_map_keys(old_c.data, new_c.data):
                        diff_tables.add(k)
                        if k in new_c.data:
                            world.set_table(who, k, new_c.data[k])
                        else:
                            world.delete_table(who, k)
    _sync_world_index(world, after.index)
    return diff_roster, diff_tables


def apply_slots_to_world(
    world: World,
    after: GameState,
    touched: set[str],
    changed_slots: set[Slot],
    roster_touched: set[str],
) -> None:
    """按单轮追踪写入槽与名册变动将 after 的增量就地同步至实时 World"""
    for who in sorted(roster_touched):
        ch = after.characters.get(who)
        if ch is None:
            if world.has_character(who):
                world.remove_character(who)
        else:
            if world.has_character(who):
                world.remove_character(who)
            world.add_character(who, ch.action)
            for k, v in ch.data.items():
                world.set_table(who, k, v)
    action_whos: set[str] = set(touched)
    seen_global: set[str] = set()
    for slot in changed_slots:
        tag = slot[0]
        if tag == "c":
            who, key = slot[1], slot[2]
            if who in roster_touched:
                continue
            ch = after.characters.get(who)
            if ch is None:
                continue
            if key in ch.data:
                world.set_table(who, key, ch.data[key])
            else:
                world.delete_table(who, key)
        elif tag == "g" or tag == "gs":
            key = slot[1]
            if key in seen_global:
                continue
            seen_global.add(key)
            if key in after.data:
                world.set_table(None, key, after.data[key])
            else:
                world.delete_table(None, key)
        elif tag == "a":
            action_whos.add(slot[1])
    for who in action_whos:
        if who in roster_touched:
            continue
        ch = after.characters.get(who)
        if ch is None:
            if world.has_character(who):
                world.remove_character(who)
        elif not world.has_character(who):
            world.add_character(who, ch.action)
            for k, v in ch.data.items():
                world.set_table(who, k, v)
        elif world.action(who) != ch.action:
            world.set_action(who, ch.action)
    _sync_world_index(world, after.index)


def _active_key(world: World, row: int) -> str | None:
    return world._row_to_key[row] if 0 <= row < world._next_row else None


def collect_field_slots(
    world: World, before: GameState, feed: tuple[tuple[int, int, int], ...]
) -> set[Slot]:
    fields: set[Slot] = set()
    for scope, row, slot_id in feed:
        if scope == SCOPE_CHARACTER:
            who = _active_key(world, row)
            if who is None or who not in before.characters:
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
            data = before.data if who is None else before.characters[who].data
            raw = data.get(col.table)
            old = store.col_defaults[slot_id]
            if isinstance(raw, Mapping):
                old = raw.get(col.field, old)
            if _same_cold(old, store.get_col(row, slot_id)):
                continue
        fields.add(column_slot(who, col.table, col.field))
    return fields


def collect_feed_slots(
    world: World,
    feed: tuple[tuple[int, int, int], ...],
    char_unindexed: Mapping[int, frozenset[str]],
    glob_unindexed: frozenset[str],
    roster_keys: set[str],
) -> tuple[set[Slot], set[str]]:
    """将 Journal 变更流按逐行非索引表解码为触发器改动槽集合与调度器触碰角色集合"""
    changed_slots: set[Slot] = set()
    action_touched: set[str] = set(roster_keys)
    for scope, row, slot_id in feed:
        if scope == SCOPE_GLOBAL:
            who = None
            tbl = slot_table_name(world._global_store, slot_id)
            keys = (tbl,) if tbl is not None else glob_unindexed
        elif scope in (SCOPE_CHARACTER, SCOPE_ACTION):
            who = _active_key(world, row)
            if who is None:
                continue
            if scope == SCOPE_ACTION:
                action_touched.add(who)
                changed_slots.add(("a", who))
                continue
            tbl = slot_table_name(world._char_store, slot_id)
            keys = (tbl,) if tbl is not None else char_unindexed.get(row, ())
        else:
            continue
        for key in keys:
            changed_slots.add(column_slot(who, key, None))
    return changed_slots, action_touched


def apply_commit_hooks_to_world(
    commit_hooks: CommitHookTable | None,
    world: World,
    before: GameState,
    after: GameState,
    changed_slots: set[Slot],
    roster_keys: set[str],
    action_touched: set[str],
    extra_tables: set[str],
    evicted: bool,
    cause: CommitCause,
) -> tuple[GameState, bool, bool, tuple[tuple[int, int, int], ...]]:
    """运行已载入的 @on_commit 维护钩子，将改动回写至 World 并返回维护器产生的变更流"""
    if commit_hooks is None or not commit_hooks.has_loaded():
        return after, evicted, evicted, ()
    pre_commit = after
    after, sched_rebuild, trig_rebuild = transition_snapshot(
        commit_hooks,
        before,
        pre_commit,
        changed_slots,
        roster_keys,
        needs_rebuild=evicted,
        trig_needs_rebuild=evicted,
        track_sched=True,
        track_writes=True,
        cause=cause,
    )
    maintainer_feed: tuple[tuple[int, int, int], ...] = ()
    if (
        pre_commit.clock != after.clock
        or not same_map(pre_commit.characters, after.characters)
        or not same_map(pre_commit.data, after.data)
    ):
        diff_roster, diff_tables = sync_world_by_diff(world, pre_commit, after)
        roster_keys.update(diff_roster)
        action_touched.update(diff_roster)
        extra_tables.update(diff_tables)
        maintainer_feed = world.journal.drain_feed()
        clear_pending_flush(world)
    elif not same_map(pre_commit.index, after.index):
        _sync_world_index(world, after.index)
    return after, sched_rebuild, trig_rebuild, maintainer_feed


def static_slots_for_spec(
    spec: EventSpec, who: str | None, world: World
) -> set[Slot]:
    """将 EventSpec 声明的静态依赖展开为 TriggerTracker 槽位集合"""
    if (
        not spec.read_tables
        and not spec.read_clock
        and not spec.read_actions
        and not spec.read_roster
    ):
        return {UNTRACKED}
    reads: set[Slot] = set()
    if spec.read_clock:
        reads.add(CLOCK)
    if spec.read_roster:
        reads.add(ROSTER)
    if spec.read_actions:
        reads.add(ACTIONS_ALL if who is None else ("a", who))
    schema = world.schema
    for tbl in spec.read_tables:
        if schema.has(tbl):
            scope = schema.table(tbl).scope
            if scope == "global":
                reads.add(("g", tbl))
            elif who is not None:
                reads.add(("c", who, tbl))
            else:
                reads.add(("ct", tbl))
        else:
            reads.add(("g", tbl))
            if who is not None:
                reads.add(("c", who, tbl))
            else:
                reads.add(("ct", tbl))
    return reads
