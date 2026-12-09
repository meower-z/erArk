"""
Script.Kernel._erark_rust 原生扩展的类型存根
==========================================
声明 Rust PyO3 扩展导出的 ABI 版本、持久化映射与瞬态修改器、
提交期路由表、原生状态桥接类型、内核运行时引擎（调度器、钩子表、触发器、事件表、生命周期）
及模式注册表与值冻结编解码接口。
"""

from collections.abc import (
    Callable,
    ItemsView,
    Iterable,
    Iterator,
    KeysView,
    Mapping,
    ValuesView,
)
from fractions import Fraction
from typing import Any, Self, overload

ABI_VERSION: tuple[int, int, int]

class PersistentMapMutation:
    """持久化映射的瞬态批量修改器，未改动时 finish 原样返回底表。"""

    def __len__(self) -> int: ...
    def __bool__(self) -> bool: ...
    def __contains__(self, key: object) -> bool: ...
    def __getitem__(self, key: str) -> Any: ...
    def __setitem__(self, key: str, val: Any) -> None: ...
    def set(self, key: str, val: Any) -> None: ...
    def __delitem__(self, key: str) -> None: ...
    @overload
    def get(self, key: str) -> Any: ...
    @overload
    def get[T](self, key: str, default: T) -> Any | T: ...
    @overload
    def pop(self, key: str) -> Any: ...
    @overload
    def pop[T](self, key: str, default: T) -> Any | T: ...
    def finish(self) -> PersistentMap: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: object = None,
        exc_val: object = None,
        exc_tb: object = None,
    ) -> bool: ...

class PersistentMap(Mapping[str, Any]):
    """结构共享且满足 Mapping 协议的不可变字符串键持久化映射。"""

    def __new__(
        cls, mapping: Mapping[str, Any] | PersistentMap | None = None
    ) -> PersistentMap: ...
    def __len__(self) -> int: ...
    def __bool__(self) -> bool: ...
    def __contains__(self, key: object) -> bool: ...
    def __getitem__(self, key: str) -> Any: ...
    @overload
    def get(self, key: str) -> Any: ...
    @overload
    def get[T](self, key: str, default: T) -> Any | T: ...
    def keys(self) -> KeysView[str]: ...
    def values(self) -> ValuesView[Any]: ...
    def items(self) -> ItemsView[str, Any]: ...
    def __iter__(self) -> Iterator[str]: ...
    def __eq__(self, other: object) -> bool: ...
    def __ne__(self, other: object) -> bool: ...
    def __hash__(self) -> int: ...
    def __repr__(self) -> str: ...
    def __copy__(self) -> PersistentMap: ...
    def identity_id(self) -> int: ...
    def set(self, key: str, val: Any) -> PersistentMap: ...
    def delete(self, key: str) -> PersistentMap: ...
    def mutate(self) -> PersistentMapMutation: ...
    def to_dict(self) -> dict[str, Any]: ...

class CommitRouter:
    """按模块载入序编译的键路由提交期派生索引维护路由表。"""

    def __init__(self) -> None: ...
    def add_host(
        self,
        module: str,
        callback_id: int,
        char_keys: Iterable[str] | None = None,
        global_keys: Iterable[str] | None = None,
        roster: bool = False,
    ) -> None: ...
    def load(self, plugins: Iterable[str]) -> None: ...
    def has_loaded(self) -> bool: ...
    def is_loaded(self, module: str) -> bool: ...
    def match_delta(
        self,
        char_keys: Iterable[str],
        global_keys: Iterable[str],
        roster_touched: object,
    ) -> tuple[int, ...]: ...

class RustAction:
    """Rust 不可变行动快照及不变量校验桥接类型。"""

    def __init__(
        self,
        who: str,
        action_id: str,
        action_data: Any,
        start: int,
        duration: int,
        status: str = "in_progress",
        interrupted_at: int | None = None,
        end_settled: bool = False,
    ) -> None: ...
    @property
    def who(self) -> str: ...
    @property
    def action_id(self) -> str: ...
    @property
    def action_data(self) -> Any: ...
    @property
    def start(self) -> int: ...
    @property
    def duration(self) -> int: ...
    @property
    def status(self) -> str: ...
    @property
    def interrupted_at(self) -> int | None: ...
    @property
    def end_settled(self) -> bool: ...
    @property
    def end_time(self) -> int: ...
    @property
    def elapsed(self) -> int: ...

class RustCharacter:
    """Rust 不可变角色快照桥接类型。"""

    def __init__(
        self,
        action: RustAction,
        data: Mapping[str, Any] | PersistentMap | None = None,
    ) -> None: ...
    @property
    def action(self) -> RustAction: ...
    @property
    def data(self) -> PersistentMap: ...

class RustStateBatch:
    """Rust 单步状态瞬态批量提交构建器桥接类型。"""

    def __init__(self, base: RustGameState) -> None: ...
    @property
    def dirty(self) -> bool: ...
    @property
    def data_only(self) -> bool: ...
    @property
    def roster_touched(self) -> list[str]: ...
    @property
    def changed_slots(self) -> list[tuple[str, ...]]: ...
    def action_of(self, who: str) -> RustAction: ...
    def value(self, who: str | None, key: str) -> Any: ...
    def set_value(self, who: str | None, key: str, new: Any) -> None: ...
    def update_map(
        self,
        who: str | None,
        key: str,
        updates: Mapping[str, Any],
        delete_sentinel: object,
    ) -> bool: ...
    def set_action(self, who: str, act: RustAction) -> None: ...
    def add_character(
        self,
        who: str,
        act: RustAction,
        data: Mapping[str, Any] | PersistentMap | None = None,
    ) -> None: ...
    def remove_character(self, who: str) -> None: ...
    def finish(self) -> RustGameState: ...

class RustGameState:
    """Rust 不可变游戏状态快照桥接类型。"""

    def __init__(
        self,
        clock: int,
        characters: Mapping[str, RustCharacter] | None = None,
        data: Mapping[str, Any] | PersistentMap | None = None,
        index: Mapping[str, Any] | PersistentMap | None = None,
    ) -> None: ...
    @property
    def clock(self) -> int: ...
    @property
    def data(self) -> PersistentMap: ...
    @property
    def index(self) -> PersistentMap: ...
    @property
    def characters_identity_id(self) -> int: ...
    @property
    def character_ids(self) -> list[str]: ...
    def character(self, who: str) -> RustCharacter: ...
    def contains_character(self, who: str) -> bool: ...
    def character_count(self) -> int: ...
    def value(self, who: str | None, key: str) -> Any: ...
    def index_value(self, key: str) -> Any: ...
    def with_value(
        self, who: str | None, key: str, new: Any
    ) -> RustGameState: ...
    def with_index(self, key: str, new: Any) -> RustGameState: ...
    def with_action(self, who: str, act: RustAction) -> RustGameState: ...
    def with_data(self, updates: Mapping[str, Any]) -> RustGameState: ...
    def with_map_updates(
        self,
        who: str | None,
        key: str,
        updates: Mapping[str, Any],
        delete_sentinel: object,
    ) -> RustGameState: ...
    def with_index_updates(
        self,
        key: str,
        updates: Mapping[str, Any],
        delete_sentinel: object,
    ) -> RustGameState: ...
    def with_clock(self, clock: int) -> RustGameState: ...
    def batch(self) -> RustStateBatch: ...

class SchemaRegistry:
    """领域无关的状态键模式与槽位注册表。"""

    def __init__(self) -> None: ...
    def register_key(
        self,
        name: str,
        scope: str,
        type_spec: Any,
        default: Any,
        has_rule: bool = False,
    ) -> None: ...
    def slot_of(self, scope: str, name: str) -> int | None: ...
    def validate(self, scope: str, name: str, value: Any) -> None: ...
    def default_of(self, scope: str, name: str) -> Any: ...
    def keys(self, scope: str) -> list[str]: ...

class ActionSchedulerCore:
    """Rust 三最小堆版本号懒删除离散事件行动调度引擎。"""

    def __init__(self) -> None: ...
    @property
    def clock(self) -> int: ...
    def __len__(self) -> int: ...
    def future_len(self) -> int: ...
    def ready_end_len(self) -> int: ...
    def ready_pick_len(self) -> int: ...
    def future_entries(self) -> list[tuple[int, str, int]]: ...
    def ready_end_entries(self) -> list[tuple[str, int]]: ...
    def ready_pick_entries(self) -> list[tuple[str, int]]: ...
    def invalidate(self) -> None: ...
    def rebuild(
        self,
        clock: int,
        ends: Iterable[str],
        actions: Iterable[tuple[str, str, int, bool, bool]],
    ) -> None: ...
    def peek_ready_end(self) -> str | None: ...
    def peek_ready_pick(self) -> str | None: ...
    def next_end(self) -> int | None: ...
    def on_action_change(
        self,
        who: str,
        action_id: str | None = None,
        end_time: int = 0,
        end_settled: bool = False,
        is_in_progress: bool = False,
    ) -> None: ...
    def on_clock_change(self, new_clock: int) -> list[str]: ...
    def apply_delta(
        self,
        changed_actions: Iterable[tuple[str, str, int, bool, bool]],
        removed_whos: Iterable[str],
        new_clock: int | None = None,
    ) -> list[str]: ...

class HookIndex:
    """Rust 稀疏钩子按插件载入序编译索引表。"""

    def __init__(self) -> None: ...
    def add_input(self, module: str, name: str, cb_id: int) -> bool: ...
    def add_output(self, module: str, name: str, cb_id: int) -> bool: ...
    def load(self, plugins: Iterable[str]) -> dict[
        str,
        tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]],
    ]: ...
    def get(
        self, name: str
    ) -> (
        tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]] | None
    ): ...
    def is_loaded(self, module: str) -> bool: ...

class TriggerTrackerCore:
    """Rust 三表惰性自动读追踪事件触发器核心引擎。"""

    def __init__(self) -> None: ...
    def invalidate(self) -> None: ...
    def rebuild_configured(
        self,
        configs: Iterable[tuple[str, str] | tuple[str, str, int]],
        whos: Iterable[str],
        external_keys: Iterable[tuple[int, str, Any]] | None = None,
    ) -> None: ...
    def set_external_sort_key(
        self, event_idx: int, who: str, key: Any
    ) -> None: ...
    def update_deps(
        self,
        event_idx: int,
        who: str | None,
        new_slots: Iterable[tuple[str, ...]],
    ) -> None: ...
    def enqueue_always(self) -> None: ...
    def pop_candidate(self) -> tuple[int, str | None] | None: ...
    def on_clock_change(self) -> None: ...
    def on_action_change(
        self,
        who: str,
        prev_exists: bool = True,
        next_exists: bool = True,
    ) -> None: ...
    def apply_delta_roster(
        self,
        changed_slots: Iterable[tuple[str, ...]],
        roster_changes: Iterable[tuple[str, bool, bool]],
        clock_changed: bool = False,
    ) -> None: ...
    def after_fire(
        self,
        event_idx: int,
        who: str | None,
        still_firing: bool,
        post_reads: Iterable[tuple[str, ...]],
    ) -> None: ...
    def snapshot_deps(
        self,
    ) -> dict[tuple[int, str | None], set[tuple[str, ...]]]: ...
    def snapshot_subs(
        self,
    ) -> dict[tuple[str, ...], set[tuple[int, str | None]]]: ...
    def snapshot_sub_slots(self) -> dict[str, set[tuple[str, ...]]]: ...
    def snapshot_candidates(self) -> set[tuple[int, str | None]]: ...

class EventTableCore:
    """Rust 按模块索引的活跃事件编译表。"""

    def __init__(self) -> None: ...
    def add(self, name: str, module: str, priority: int = 0) -> bool: ...
    def load(self, plugins: Iterable[str]) -> list[str]: ...
    def is_loaded(self, module: str) -> bool: ...
    def active(self) -> list[str]: ...

class PluginLifecycleCore:
    """Rust 插件生命周期转换规划、重入护栏与回滚状态机。"""

    def __init__(self, core_module: str) -> None: ...
    @property
    def in_transition(self) -> bool: ...
    def loaded(self) -> tuple[str, ...]: ...
    def begin_transition(
        self, target: Iterable[str]
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]: ...
    def set_retained(self) -> None: ...
    def set_target(self) -> None: ...
    def finish_transition(self) -> None: ...

class KernelEngine:
    """Rust 托管内核步进引擎，支持 Native/Host 混合钩子派发、效果应用、封口校验与四阶段步进循环。"""

    def __init__(self, bindings: dict[str, Any]) -> None: ...
    def bind_native_body(
        self,
        name: str,
        body_fn: Callable[..., Any],
        native_id: str | None = None,
    ) -> bool: ...
    def bind_native_trigger(
        self,
        event_name: str,
        trigger_fn: Callable[..., Any],
        native_id: str | None = None,
    ) -> bool: ...
    def add_input(
        self,
        module: str,
        name: str,
        callback: Callable[..., Any],
        native_id: str | None = None,
    ) -> bool: ...
    def add_output(
        self,
        module: str,
        name: str,
        callback: Callable[..., Any],
        native_id: str | None = None,
    ) -> bool: ...
    def add_commit_maintainer(
        self,
        module: str,
        callback: Callable[..., Any],
        char_keys: Iterable[str] | None = None,
        global_keys: Iterable[str] | None = None,
        roster: bool = False,
        native_id: str | None = None,
    ) -> bool: ...
    def seal(self, name: str, owner: str) -> None: ...
    def unseal(self, name: str, owner: str) -> None: ...
    def validate_seals(self, plugins: Iterable[str]) -> None: ...
    def activate_plugins(self, plugins: Iterable[str]) -> None: ...
    def has_active_hooks(self, name: str) -> bool: ...
    def send(self, name: str, args: tuple[Any, ...]) -> Any: ...
    def resolve(self, name: str, args: tuple[Any, ...]) -> Any: ...
    def apply_round(
        self,
        game: Any,
        effects: Iterable[Any],
        owners: Mapping[str, str],
        track: bool = False,
        cause: str = "direct",
    ) -> tuple[Any, set[str], bool, set[tuple[str, ...]], set[str], bool]: ...
    def sync_snapshot(
        self,
        before: Any,
        after: Any,
        changed_slots: set[tuple[str, ...]],
        roster_touched: set[str],
        cause: str = "direct",
    ) -> Any: ...
    def step(self) -> None: ...
    def stats(self) -> dict[str, int]: ...
    def reset_stats(self) -> None: ...
    @staticmethod
    def supported_native_ids() -> dict[str, tuple[str, ...]]: ...

class NativeEffectBatch:
    """Rust 原生不可变效果批次，在内核热路径内零拷贝传递并仅在 Python 观察时惰性物化。"""

    @property
    def has_notices(self) -> bool: ...
    def __len__(self) -> int: ...
    def __bool__(self) -> bool: ...
    def __iter__(self) -> Iterator[Any]: ...
    def __getitem__(self, index: int | slice) -> Any: ...
    def __eq__(self, other: object) -> bool: ...
    def __repr__(self) -> str: ...

class RustConditionFilter:
    """Rust 零先验选择性递归聚类条件筛选索引。"""

    def __init__(
        self,
        specs: Iterable[tuple[int, str, int, tuple[int, str, str, str]]],
        values: Iterable[Any],
        items: Iterable[tuple[Iterable[int], int]],
        payloads: Iterable[Any],
    ) -> None: ...
    def __len__(self) -> int: ...
    def match(
        self,
        snapshot: Any,
        predicate_eval: Callable[[Any, str], bool] | None = None,
        *,
        attr_cache: dict[str, Any] | None = None,
        pred_cache: dict[str, bool] | None = None,
    ) -> list[Any]: ...

class RustBoolExpr:
    """Rust 纯只读声明式布尔条件表达式。"""

    @staticmethod
    def from_spec(spec: tuple[Any, ...]) -> RustBoolExpr: ...
    def eval(
        self,
        snapshot: Any,
        bool_eval: Callable[[Any, str], bool] | None = None,
        formula_eval: Callable[[Any, str], int | Fraction] | None = None,
        attr_cache: dict[str, Any] | None = None,
        bool_cache: dict[str, bool] | None = None,
        formula_cache: dict[str, int | Fraction] | None = None,
    ) -> bool: ...
    def extract_conditions(
        self,
    ) -> tuple[
        tuple[tuple[int, str, Any], ...],
        tuple[tuple[Any, ...], RustBoolExpr] | None,
    ]: ...

class RustFormulaExpr:
    """Rust 纯只读精确有理数公式表达式。"""

    @staticmethod
    def from_spec(spec: tuple[Any, ...]) -> RustFormulaExpr: ...
    def eval(
        self,
        snapshot: Any,
        bool_eval: Callable[[Any, str], bool] | None = None,
        formula_eval: Callable[[Any, str], int | Fraction] | None = None,
        attr_cache: dict[str, Any] | None = None,
        bool_cache: dict[str, bool] | None = None,
        formula_cache: dict[str, int | Fraction] | None = None,
    ) -> Fraction: ...

class RustCompiledHook:
    """Rust 动态注册的按需编译原生内核钩子句柄。"""

    @property
    def native_id(self) -> str | None: ...
    @property
    def active(self) -> bool: ...
    def unregister(self) -> bool: ...

class RustCharacterPredicate:
    """Rust 编译的角色布尔谓词求值器，支持单角色与批量匹配。"""

    @staticmethod
    def compile(
        expr: RustBoolExpr | tuple[Any, ...], name: str | None = None
    ) -> RustCharacterPredicate: ...
    @property
    def name(self) -> str | None: ...
    def evaluate(self, game: Any, who: str) -> bool: ...
    def evaluate_all(self, game: Any) -> tuple[str, ...]: ...

def expr_register_action_end_hook(
    rules: Iterable[tuple[Any, ...]],
    action_ids: Iterable[str] | None = None,
    name: str | None = None,
) -> RustCompiledHook: ...
def expr_register_time_elapse_hook(
    rules: Iterable[tuple[Any, ...]],
    name: str | None = None,
) -> RustCompiledHook: ...

class RustSymbolQuery:
    """单次只读符号求值会话，在重复求值间共享角色与符号记忆化缓存。"""

    def eval_bool(self, expr: RustBoolExpr) -> bool: ...
    def eval_formula(self, expr: RustFormulaExpr) -> Fraction: ...
    def resolve(self, symbol_ref: str) -> Any: ...
    def resolve_bool(self, symbol_ref: str) -> bool: ...
    def resolve_number(self, symbol_ref: str) -> Fraction: ...
    def resolve_role(self, role: str) -> str | None: ...
    def eval_union(self, name: str) -> bool: ...
    def eval_adjuster(self, name: str) -> Fraction: ...
    def stats(self) -> tuple[int, int, int, int]: ...
    def callback_counts(self) -> dict[str, int]: ...

class RustSymbolEngine:
    """已编译表达式符号引擎，负责常量折叠、开放联合、调节槽位与只读会话创建。"""

    def __init__(
        self,
        manifest_decls: (
            Iterable[tuple[str, str, bool, Any, str | None]] | None
        ) = None,
        roles: Iterable[tuple[str, tuple[Any, ...], bool]] | None = None,
        symbols: (
            Iterable[tuple[str, str, str, Any, tuple[Any, ...], str | None]]
            | None
        ) = None,
        fallbacks: Mapping[str, Any] | None = None,
        unions: (
            Iterable[tuple[str, Iterable[tuple[RustBoolExpr, int, str | None]]]]
            | None
        ) = None,
        adjusters: (
            Iterable[
                tuple[
                    str,
                    str | None,
                    Iterable[
                        tuple[RustFormulaExpr, str | None, int, str | None]
                    ],
                ]
            ]
            | None
        ) = None,
        bool_callbacks: (
            Mapping[str, Callable[[Any, str | None], bool]] | None
        ) = None,
        formula_callbacks: (
            Mapping[str, Callable[[Any, str | None], int | Fraction]] | None
        ) = None,
        value_callbacks: (
            Mapping[str, Callable[[Any, str | None], Any]] | None
        ) = None,
        role_callbacks: Mapping[str, Callable[[Any], str | None]] | None = None,
    ) -> None: ...
    def fold_bool(
        self,
        expr: RustBoolExpr,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> tuple[tuple[Any, ...], RustBoolExpr]: ...
    def fold_formula(
        self,
        expr: RustFormulaExpr,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> tuple[tuple[Any, ...], RustFormulaExpr]: ...
    def compile_union(
        self,
        name: str,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> tuple[tuple[Any, ...], RustBoolExpr]: ...
    def compile_adjuster(
        self,
        name: str,
        mode: str | None = None,
        fallbacks: Mapping[str, Any] | None = None,
    ) -> tuple[tuple[Any, ...], RustFormulaExpr]: ...
    def query(
        self,
        game_state: Any,
        roles: Mapping[str, str | None] | None = None,
    ) -> RustSymbolQuery: ...

class RustSamplingRng:
    """Rust 确定性伪随机数生成器（SplitMix64 播种 + Xoshiro256**）。"""

    def __init__(self, seed: int) -> None: ...
    @classmethod
    def from_state(cls, state: Iterable[int]) -> RustSamplingRng: ...
    @property
    def state(self) -> tuple[int, int, int, int]: ...
    def copy(self) -> RustSamplingRng: ...
    def next_u64(self) -> int: ...
    def uniform_float(self) -> float: ...
    def rand_below(self, bound: int) -> int: ...
    def randint(self, low: int, high: int) -> int: ...
    def choice_index(self, count: int) -> int | None: ...
    def weighted_index(self, weights: Iterable[float]) -> int | None: ...

class RustWeightedDistribution:
    """Rust 预编译离散加权分布累积表，支持 O(log n) 确定性采样。"""

    def __init__(self, weights: Iterable[float]) -> None: ...
    def __len__(self) -> int: ...
    @property
    def total_weight(self) -> float: ...
    def sample_index(self, rng: RustSamplingRng) -> int | None: ...
    def select_unit(self, u: float) -> int | None: ...

class RustSeasonalCalendar:
    """Rust 可配置 N 季月 × D 日季节历法运算引擎。"""

    def __init__(
        self,
        season_months: Iterable[int],
        days_per_season: int,
        anchor_year: int,
        anchor_month: int,
        anchor_day: int,
        anchor_weekday: int,
    ) -> None: ...
    def to_elapsed_parts(
        self,
        year: int,
        month: int,
        day: int,
        hour: int,
        minute: int,
        second: int,
        microsecond: int,
    ) -> tuple[int, int, int]: ...
    def from_elapsed_parts(
        self, days: int, seconds: int, microseconds: int
    ) -> tuple[int, int, int, int, int, int, int]: ...
    def from_minutes(
        self, total_minutes: int
    ) -> tuple[int, int, int, int, int]: ...
    def to_minutes(
        self,
        year: int,
        month: int,
        day: int,
        hour: int,
        minute: int,
        second: int,
        microsecond: int,
    ) -> int: ...
    def weekday(self, year: int, month: int, day: int) -> int: ...

class RustPlayerContextIndex:
    """Rust 不可变主角同房增量索引快照对象。"""

    @staticmethod
    def empty() -> RustPlayerContextIndex: ...
    @staticmethod
    def build(
        protagonist: str | None,
        location: str | None,
        entries: Iterable[tuple[str, str | None]],
    ) -> RustPlayerContextIndex: ...
    @staticmethod
    def from_room_bucket(
        protagonist: str,
        location: str,
        bucket: Iterable[str],
    ) -> RustPlayerContextIndex: ...
    @staticmethod
    def from_persistent_map(
        map: PersistentMap,
    ) -> RustPlayerContextIndex | None: ...
    def to_persistent_map(self) -> PersistentMap: ...
    def apply_delta(
        self,
        transitions: Iterable[tuple[str, bool]],
    ) -> RustPlayerContextIndex: ...
    @property
    def protagonist(self) -> str | None: ...
    @property
    def location(self) -> str | None: ...
    def same_room_characters(
        self,
        include_protagonist: bool = False,
    ) -> tuple[str, ...]: ...
    def in_same_room(self, who: str) -> bool: ...
    def default_room_target(self) -> str | None: ...
    def can_see(self, who: str) -> bool: ...

def clock_timers_next_stop(table: Any, now: int) -> int | None: ...
def clock_timers_clamp(table: Any, start: int, end: int) -> int: ...
def character_location_build_index(
    pairs: Iterable[tuple[str, str]],
) -> PersistentMap: ...
def character_location_apply_delta(
    current: PersistentMap,
    transitions: Iterable[tuple[str, str | None, str | None]],
    delete_sentinel: object,
) -> dict[str, Any]: ...
def player_context_build_index(
    protagonist: str | None,
    location: str | None,
    entries: Iterable[tuple[str, str | None]],
) -> PersistentMap: ...
def player_context_build_from_bucket(
    protagonist: str,
    location: str,
    bucket: Iterable[str],
) -> PersistentMap: ...
def player_context_apply_delta(
    current: PersistentMap,
    transitions: Iterable[tuple[str, bool]],
    delete_sentinel: object,
) -> dict[str, Any]: ...
def cas_sort_character_keys(keys: Iterable[str]) -> tuple[str, ...]: ...
def cas_apply_active_delta(
    base: Iterable[str],
    added: Iterable[str],
    removed: Iterable[str],
) -> tuple[str, ...]: ...
def cas_update_archived_field(
    char_data: Mapping[str, Any] | PersistentMap,
    who: str,
    key: str,
    old: Any,
    new: Any,
) -> PersistentMap: ...
def cas_check_single_location(
    active_keys: Iterable[str],
    offstage: Mapping[str, Any] | PersistentMap | None,
) -> None: ...
def dijkstra_shortest_paths(
    graph: dict[str, dict[str, int]], start: str
) -> list[tuple[str, int | None, list[str], list[int]]]: ...
def action_history_on_end_action(
    state: RustGameState, action: RustAction
) -> RustGameState: ...
def action_history_record_state(
    state: RustGameState, action: RustAction
) -> RustGameState: ...
def action_history_append_from_data(
    char_data: PersistentMap,
    action_id: str,
    action_data: Any,
    start: int,
    duration: int,
    status: str,
    interrupted_at: int | None = None,
) -> tuple[PersistentMap, ...]: ...
def action_history_recent_state(
    state: RustGameState, who: str
) -> tuple[tuple[str, Any, int, int, str, int | None], ...]: ...
def action_history_recent_from_data(
    char_data: PersistentMap,
) -> tuple[tuple[str, Any, int, int, str, int | None], ...]: ...
def action_history_last_state(
    state: RustGameState, who: str
) -> tuple[str, Any, int, int, str, int | None] | None: ...
def action_history_last_from_data(
    char_data: PersistentMap,
) -> tuple[str, Any, int, int, str, int | None] | None: ...
def action_history_last_id_state(
    state: RustGameState, who: str
) -> str | None: ...
def action_history_last_id_from_data(
    char_data: PersistentMap,
) -> str | None: ...
def action_history_recent_ids_state(
    state: RustGameState, who: str
) -> tuple[str, ...]: ...
def action_history_recent_ids_from_data(
    char_data: PersistentMap,
) -> tuple[str, ...]: ...
def action_history_has_recent_state(
    state: RustGameState, who: str, action_id: str
) -> bool: ...
def action_history_has_recent_in_data(
    char_data: PersistentMap, action_id: str
) -> bool: ...
def action_history_count_recent_state(
    state: RustGameState, who: str, action_id: str
) -> int: ...
def action_history_count_recent_in_data(
    char_data: PersistentMap, action_id: str
) -> int: ...
def action_history_plugin_info() -> dict[str, Any]: ...
def action_state_deltas_validate_key(key: str) -> str:
    """校验行动状态变动白名单键，拒绝空键与 action_state_deltas.* 自排斥保留键。"""

def action_state_deltas_numeric_delta(
    before: Any, after: Any
) -> int | float | Fraction | None:
    """计算前后数值差量，严格排除布尔与非有限浮点，不支持时返回 None。"""

def action_state_deltas_merge_commit_maps(
    existing_window: PersistentMap | None,
    char_batches: Iterable[
        tuple[
            str,
            Iterable[tuple[str, PersistentMap | None, PersistentMap | None]],
        ]
    ],
    before_global: PersistentMap | None = None,
    after_global: PersistentMap | None = None,
    touched_global_keys: Iterable[str] | None = None,
) -> tuple[bool, PersistentMap | None]:
    """按触达白名单键计算差量并合并至现有窗口，无改动时返回 (False, None)。"""

def action_state_deltas_diff_maps(
    char_entries: Iterable[
        tuple[str, PersistentMap | None, PersistentMap | None]
    ],
    char_whitelist: Iterable[str],
    before_global: PersistentMap | None = None,
    after_global: PersistentMap | None = None,
    global_whitelist: Iterable[str] | None = None,
) -> PersistentMap | None:
    """基于指针短路对角色与全局持久化映射执行白名单差量对比。"""

def action_state_deltas_filter_window(
    window: PersistentMap,
    visible_chars: Iterable[str],
    include_globals: bool = True,
) -> PersistentMap | None:
    """按可见角色集合与全局开关过滤变动窗口，过滤为空时返回 None。"""

def action_state_deltas_diff_commit_state(
    before: RustGameState,
    after: RustGameState,
    char_keys_touched: (
        Mapping[str, Iterable[str]] | Iterable[tuple[str, Iterable[str]]]
    ),
    global_keys_touched: Iterable[str],
    char_whitelist: Iterable[str],
    global_whitelist: Iterable[str],
    roster_touched: Iterable[str] | None = None,
) -> PersistentMap | None:
    """仅遍历 CommitDelta 触达白名单键与名册变动计算原生 RustGameState 差量窗口。"""

def action_state_deltas_apply_commit_state(
    before: RustGameState,
    after: RustGameState,
    char_keys_touched: (
        Mapping[str, Iterable[str]] | Iterable[tuple[str, Iterable[str]]]
    ),
    global_keys_touched: Iterable[str],
    char_whitelist: Iterable[str],
    global_whitelist: Iterable[str],
    roster_touched: Iterable[str] | None = None,
) -> RustGameState:
    """将原生 RustGameState 提交期白名单差量合并写回或清理窗口键。"""

def action_state_deltas_plugin_info() -> dict[str, Any]:
    """返回 action_state_deltas Rust 插件清单与常量元数据。"""

def interaction_target_build_targeted_by(
    pairs: Iterable[tuple[str, str]],
) -> PersistentMap: ...
def interaction_target_apply_targeted_by_delta(
    current: PersistentMap,
    transitions: Iterable[tuple[str, str | None, str | None]],
    delete_sentinel: object,
) -> dict[str, Any]: ...
def interaction_target_build_holding(
    pairs: Iterable[tuple[str, Iterable[str]]],
) -> PersistentMap: ...
def interaction_target_apply_holding_delta(
    current: PersistentMap,
    transitions: Iterable[tuple[str, Iterable[str], Iterable[str]]],
    delete_sentinel: object,
) -> dict[str, Any]: ...
def interaction_target_holders_add(
    current: Iterable[str], initiator: str
) -> tuple[str, ...]: ...
def interaction_target_holders_remove(
    current: Iterable[str], initiator: str
) -> tuple[str, ...]: ...
def interaction_target_holders_remove_many(
    current: Iterable[str], initiators: Iterable[str]
) -> tuple[str, ...]: ...
def interaction_target_compute_hold_duration(
    clock: int, holder_end_times: Iterable[int]
) -> int: ...
def interaction_target_clear_pending() -> None: ...

class WalkingRoutingTable:
    """不可变全点对步行路由表（Rust 原生后端），支持 O(1) 下一跳与最短距离查询。"""

    def __init__(
        self,
        adjacency: dict[str, dict[str, int]],
        version: int = 1,
    ) -> None: ...
    @property
    def version(self) -> int: ...
    @property
    def node_count(self) -> int: ...
    @property
    def edge_count(self) -> int: ...
    def locations(self) -> tuple[str, ...]: ...
    def has_location(self, loc: str) -> bool: ...
    def has_edge(self, from_loc: str, next_loc: str) -> bool: ...
    def neighbors(self, loc: str) -> tuple[str, ...]: ...
    def next_hop(self, from_loc: str, to_loc: str) -> str | None: ...
    def hop_duration(self, from_loc: str, next_loc: str) -> int: ...
    def total_distance(self, from_loc: str, to_loc: str) -> int | None: ...
    def route(self, from_loc: str, to_loc: str) -> tuple[str, ...] | None: ...

def walking_movement_plugin_info() -> dict[str, Any]:
    """返回 walking_movement Rust 插件常量与后端元数据。"""

def walking_movement_set_active_table(
    table: WalkingRoutingTable | None = None,
    python_fallback: bool = False,
) -> None: ...
def walking_movement_clear_pending() -> None: ...
def walking_movement_continuation_action_fast(
    engine: KernelEngine,
    game: Any,
    who_obj: Any,
    fallback_sentinel: Any,
) -> Any: ...
def walking_movement_make_walk_action_fast(
    engine: KernelEngine,
    game: Any,
    who_obj: Any,
    to_loc_obj: Any,
    destination: Any = None,
    duration: Any = None,
    fallback_sentinel: Any = None,
) -> Any: ...
def apply_map_updates(
    current: Any,
    updates: Mapping[str, Any],
    delete_sentinel: object,
) -> tuple[PersistentMap, tuple[str, ...], bool]: ...
def diff_map_keys(
    before: PersistentMap, after: PersistentMap
) -> tuple[str, ...]: ...
def backend_info() -> dict[str, str]: ...
def freeze_value(obj: Any) -> Any: ...
def encode_json_value(obj: Any) -> str: ...
def decode_json_value(raw_json: str, tagged: bool = True) -> Any: ...
