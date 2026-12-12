"""
内核提交期派生维护钩子表与执行器
================================
提供按定义模块归属的提交期派生维护钩子（on_commit）：插件载入（core.load）时把已载入模块的
维护函数预编译为按监听角色键、监听全局键与名册变动索引的稀疏表，未载入模块绝不运行。
单轮效果应用（apply_round）末尾按本轮变更摘要（CommitDelta）仅调用命中的维护函数各一次，
并将其经标准接口产生的细/粗写入槽合并进本轮改动槽供触发器与嵌套 preview 使用。
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from Script.Kernel._native import load_native
from Script.Kernel._world_boundary import State, freeze
from Script.Kernel.read_track import (
    Slot,
    _collect_writes,
    begin_rule_writes,
    end_rule_writes,
    unwrap_game,
)
from Script.Kernel.state import (
    GameState,
    _frozen_key,
    begin_data_only_scope,
    diff_map_keys,
    end_data_only_scope,
    map_identity,
    same_map,
)

_rust = load_native()


type CommitCause = Literal[
    "action_start",
    "action_end",
    "event",
    "time_elapse",
    "direct",
]


@dataclass(frozen=True, slots=True)
class CommitDelta:
    """单轮效果应用后交给派生维护钩子的不可变变更摘要"""

    char_keys: Mapping[str, frozenset[str]]
    """ 本轮改动的角色数据键到受影响角色键集合的只读映射 """
    global_keys: frozenset[str]
    """ 本轮改动的顶层全局数据键集合 """
    roster_touched: frozenset[str]
    """ 本轮经 AddCharacter / RemoveCharacter 触碰的角色键集合 """
    cause: CommitCause = "direct"
    """ 触发本轮提交的内核来源（action_start / action_end / event / time_elapse / direct） """


type CommitMaintainer = Callable[[GameState, GameState, CommitDelta], GameState]


@dataclass(frozen=True, slots=True)
class _Registration:
    fn: CommitMaintainer
    char_keys: frozenset[str]
    global_keys: frozenset[str]
    roster: bool


def _parse_watch(
    char_keys: Iterable[str],
    global_keys: Iterable[str],
    roster: bool,
) -> tuple[frozenset[str], frozenset[str], bool]:
    if isinstance(char_keys, str) or isinstance(global_keys, str):
        raise TypeError(
            "char_keys and global_keys must be iterables of str, not str"
        )
    ck = frozenset(_frozen_key(k) for k in char_keys)
    gk = frozenset(_frozen_key(k) for k in global_keys)
    watch_roster = bool(roster)
    if not ck and not gk and not watch_roster:
        raise ValueError(
            "on_commit requires at least one watched key or roster=True"
        )
    return ck, gk, watch_roster


class CommitHookTable:
    """按模块名登记提交期派生维护钩子，载入模块顺序后预编译稀疏监听索引"""

    def __init__(
        self,
        on_loaded_change: Callable[[], None] | None = None,
        get_engine: Callable[[], Any] | None = None,
    ) -> None:
        """初始化空的维护钩子登记表与稀疏监听索引"""
        self._by_module: dict[str, list[_Registration]] = {}
        self._plugins: tuple[str, ...] = ()
        self._loaded: tuple[CommitMaintainer, ...] = ()
        self._by_char_key: dict[str, tuple[int, ...]] = {}
        self._by_global_key: dict[str, tuple[int, ...]] = {}
        self._by_roster: tuple[int, ...] = ()
        self._router: Any = None if _rust is None else _rust.CommitRouter()
        self._callbacks: list[CommitMaintainer] = []
        self._on_loaded_change = on_loaded_change
        self._get_engine = get_engine

    def has_loaded(self) -> bool:
        """当前已载入模块中是否存在至少一个提交期维护钩子"""
        if self._router is not None:
            return bool(self._router.has_loaded())
        return bool(self._loaded)

    def is_loaded(self, module: str) -> bool:
        """模块名是否处于当前载入列表中"""
        if self._router is not None:
            return bool(self._router.is_loaded(module))
        return module in self._plugins

    def add(
        self,
        fn: CommitMaintainer,
        *,
        char_keys: Iterable[str] = (),
        global_keys: Iterable[str] = (),
        roster: bool = False,
        native_id: str | None = None,
    ) -> CommitMaintainer:
        """在 fn.__module__ 名下登记提交期派生维护钩子，模块已载入时立刻重编索引"""
        ck, gk, watch_roster = _parse_watch(char_keys, global_keys, roster)
        module = fn.__module__
        self._by_module.setdefault(module, []).append(
            _Registration(fn, ck, gk, watch_roster)
        )
        engine = None if self._get_engine is None else self._get_engine()
        if engine is not None:
            engine.add_commit_maintainer(
                module,
                fn,
                char_keys=ck,
                global_keys=gk,
                roster=watch_roster,
                native_id=native_id,
            )
        if self._router is not None:
            callback_id = len(self._callbacks)
            self._callbacks.append(fn)
            self._router.add_host(
                module,
                callback_id,
                char_keys=ck,
                global_keys=gk,
                roster=watch_roster,
            )
            if self._router.is_loaded(module) and self._on_loaded_change:
                self._on_loaded_change()
            return fn
        if module in self._plugins:
            self._compile()
            if self._on_loaded_change is not None:
                self._on_loaded_change()
        return fn

    def on_commit(
        self,
        *,
        char_keys: Iterable[str] = (),
        global_keys: Iterable[str] = (),
        roster: bool = False,
        native_id: str | None = None,
    ) -> Callable[[CommitMaintainer], CommitMaintainer]:
        """装饰器：登记提交期派生维护钩子，监听指定角色键、全局键或名册增删"""
        ck, gk, watch_roster = _parse_watch(char_keys, global_keys, roster)
        return lambda fn: self.add(
            fn,
            char_keys=ck,
            global_keys=gk,
            roster=watch_roster,
            native_id=native_id,
        )

    def load(self, plugins: tuple[str, ...]) -> None:
        """按由内到外的模块名顺序重编稀疏监听索引，只收录已载入模块的维护钩子"""
        self._plugins = plugins
        if self._router is not None:
            self._router.load(plugins)
            return
        self._compile()

    def _compile(self) -> None:
        loaded: list[CommitMaintainer] = []
        by_char: dict[str, list[int]] = {}
        by_global: dict[str, list[int]] = {}
        by_roster: list[int] = []
        for module in self._plugins:
            regs = self._by_module.get(module)
            if not regs:
                continue
            for reg in regs:
                idx = len(loaded)
                loaded.append(reg.fn)
                for key in reg.char_keys:
                    by_char.setdefault(key, []).append(idx)
                for key in reg.global_keys:
                    by_global.setdefault(key, []).append(idx)
                if reg.roster:
                    by_roster.append(idx)
        self._loaded = tuple(loaded)
        self._by_char_key = {k: tuple(v) for k, v in by_char.items()}
        self._by_global_key = {k: tuple(v) for k, v in by_global.items()}
        self._by_roster = tuple(by_roster)

    def match(self, delta: CommitDelta) -> tuple[CommitMaintainer, ...]:
        """按本轮变更摘要查稀疏索引，返回按载入与登记序去重后的命中维护函数"""
        if self._router is not None:
            if not self._router.has_loaded():
                return ()
            ids = self._router.match_delta(
                delta.char_keys, delta.global_keys, delta.roster_touched
            )
            if not ids:
                return ()
            return tuple(self._callbacks[idx] for idx in ids)
        if not self._loaded:
            return ()
        matched: set[int] = set()
        for key in delta.char_keys:
            hits = self._by_char_key.get(key)
            if hits:
                matched.update(hits)
        for key in delta.global_keys:
            hits = self._by_global_key.get(key)
            if hits:
                matched.update(hits)
        if delta.roster_touched and self._by_roster:
            matched.update(self._by_roster)
        if not matched:
            return ()
        if len(matched) == 1:
            return (self._loaded[next(iter(matched))],)
        return tuple(self._loaded[idx] for idx in sorted(matched))

    def sync_snapshot(
        self,
        before: GameState,
        after: GameState,
        changed_slots: set[Slot],
        roster_touched: set[str],
        *,
        cause: CommitCause = "direct",
    ) -> GameState:
        """统一快照提交入口：解包前后状态并按改动槽与名册增量执行已载入的派生维护钩子"""
        engine = None if self._get_engine is None else self._get_engine()
        if engine is not None and self._router is not None:
            return engine.sync_snapshot(
                unwrap_game(before),
                unwrap_game(after),
                changed_slots,
                roster_touched,
                cause=cause,
            )
        synced, _, _ = transition_snapshot(
            self,
            unwrap_game(before),
            unwrap_game(after),
            changed_slots,
            roster_touched,
            cause=cause,
        )
        return synced


def build_delta(
    before: State,
    after: State,
    changed_slots: set[Slot],
    roster_touched: set[str],
    scan_fallback: bool,
    *,
    cause: CommitCause = "direct",
) -> CommitDelta:
    """从本轮追踪写入槽与名册触碰集构造不可变 CommitDelta，绕过规则时回退比对状态差异"""
    char_map: dict[str, set[str]] = {}
    global_set: set[str] = set()
    roster_set: set[str] = set(roster_touched)
    for slot in changed_slots:
        tag = slot[0]
        if tag == "c":
            char_map.setdefault(slot[2], set()).add(slot[1])
        elif tag in ("g", "gs"):
            global_set.add(slot[1])
    if scan_fallback:
        before, after = freeze(before), freeze(after)
        before_chars = before.characters
        after_chars = after.characters
        if not same_map(before_chars, after_chars):
            roster_set.update(set(before_chars) ^ set(after_chars))
            for who, after_c in after_chars.items():
                before_c = before_chars.get(who)
                if before_c is None or same_map(before_c.data, after_c.data):
                    continue
                for key in diff_map_keys(before_c.data, after_c.data):
                    char_map.setdefault(key, set()).add(who)
        if not same_map(before.data, after.data):
            global_set.update(diff_map_keys(before.data, after.data))
    frozen_chars: Mapping[str, frozenset[str]] = MappingProxyType(
        {key: frozenset(whos) for key, whos in char_map.items()}
    )
    return CommitDelta(
        frozen_chars, frozenset(global_set), frozenset(roster_set), cause=cause
    )


def run_maintainers[S: State](
    table: CommitHookTable,
    before: State,
    after: S,
    changed_slots: set[Slot],
    roster_touched: set[str],
    needs_rebuild: bool,
    trig_needs_rebuild: bool,
    track_sched: bool,
    track_writes: bool,
    *,
    cause: CommitCause = "direct",
) -> tuple[S | GameState, bool, bool]:
    """在效果轮次末尾依次运行命中的已载入派生维护钩子，并把其写入槽合并进 changed_slots"""
    if not table.has_loaded():
        return after, needs_rebuild, trig_needs_rebuild
    delta = build_delta(
        before,
        after,
        changed_slots,
        roster_touched,
        trig_needs_rebuild,
        cause=cause,
    )
    maintainers = table.match(delta)
    if not maintainers:
        return after, needs_rebuild, trig_needs_rebuild
    before = freeze(before)
    current = freeze(after)
    for fn in maintainers:
        data_frame = (
            begin_data_only_scope(current.characters)
            if track_sched and not needs_rebuild
            else None
        )
        wframe = (
            begin_rule_writes(current)
            if track_writes and not trig_needs_rebuild
            else None
        )
        try:
            nxt = fn(before, current, delta)
        finally:
            if wframe is not None:
                end_rule_writes(wframe)
            if data_frame is not None:
                end_data_only_scope(data_frame)
        if not isinstance(nxt, GameState):
            raise RuntimeError(f"on_commit hook {fn!r} returned {nxt!r}")
        if nxt.clock != current.clock:
            raise RuntimeError(f"on_commit hook {fn!r} changed the clock")
        if (
            data_frame is not None
            and not same_map(nxt.characters, current.characters)
            and map_identity(nxt.characters) not in data_frame
        ):
            needs_rebuild = True
        if wframe is not None:
            hit = wframe.get(id(nxt))
            if hit is None:
                trig_needs_rebuild = True
            else:
                changed_slots.update(_collect_writes(hit[1]))
        current = nxt
    return current, needs_rebuild, trig_needs_rebuild


def transition_snapshot[S: State](
    table: CommitHookTable | None,
    before: State,
    after: S,
    changed_slots: set[Slot],
    roster_touched: set[str],
    *,
    needs_rebuild: bool = False,
    trig_needs_rebuild: bool = False,
    track_sched: bool = False,
    track_writes: bool = False,
    cause: CommitCause = "direct",
) -> tuple[S | GameState, bool, bool]:
    """统一快照提交入口：按改动槽与名册增量执行已载入派生维护钩子并同步写槽与调度标记"""
    if table is None or not table.has_loaded():
        return after, needs_rebuild, trig_needs_rebuild
    return run_maintainers(
        table,
        before,
        after,
        changed_slots,
        roster_touched,
        needs_rebuild,
        trig_needs_rebuild,
        track_sched,
        track_writes,
        cause=cause,
    )
