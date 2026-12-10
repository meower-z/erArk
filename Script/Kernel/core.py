"""
事件内核
========
GameState 不可变，含时钟（分钟）、角色表与全局数据。数据值是 JSON 值，也可以是 Fraction。每个角色同时只有一个行动。
step() 每次结算一件事，次序见 _step。一步抛出异常时，step() 恢复这一步之前的状态，再调用钩子点 kernel.StepFailed。
插件模块按 load() 的顺序给钩子点挂输入钩子与输出钩子。效果（Effects）由 kernel.ApplyEffects 应用到状态上。
"""

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType, ModuleType
from typing import TYPE_CHECKING, Any, Literal, NoReturn, cast, overload

from Script.Kernel._native import load_native
from Script.Kernel.commit_hooks import (
    CommitCause as CommitCause,
    CommitDelta as CommitDelta,
    CommitHookTable,
    CommitMaintainer as CommitMaintainer,
    transition_snapshot as _transition_snapshot,
)
from Script.Kernel.effects import (
    AddCharacter as AddCharacter,
    Change as Change,
    Effect as Effect,
    Effects as Effects,
    HookOnly as HookOnly,
    Intercept as Intercept,
    Interrupt as Interrupt,
    Notice as Notice,
    RemoveCharacter as RemoveCharacter,
    StateChange as StateChange,
    apply_round as _apply_round,
    check_game as _check_game,
    is_effect as _is_effect,
)
from Script.Kernel.hooks import HookTable, IndexedHooks
from Script.Kernel.plugins import (
    EventTable,
    LifecycleCallback as LifecycleCallback,
    PluginLifecycle,
)
from Script.Kernel.read_track import (
    Slot,
    StateBatch as StateBatch,
    TrackedGameState,
    _collect_writes,
    _rule_frames,
    begin_rule_writes,
    end_rule_writes,
    has_rule_frames,
    record_writes,
    run_rule_all,
    unwrap_game,
    with_action as with_action,
    with_data as with_data,
    with_index as with_index,
    with_index_updates as with_index_updates,
    with_map_updates as with_map_updates,
    with_value as with_value,
)
from Script.Kernel.scheduler import ActionScheduler, finished_no_end
from Script.Kernel.state import (
    DELETE as DELETE,
    EMPTY_CHARACTERS as EMPTY_CHARACTERS,
    EMPTY_DATA as EMPTY_DATA,
    JSON as JSON,
    Action as Action,
    ActionStatus as ActionStatus,
    Character as Character,
    Characters as Characters,
    Data as Data,
    GameState as GameState,
    StateData as StateData,
    _data_only_frames,
    _record_data_only_chars,
    begin_data_only_scope,
    diff_map_keys,
    end_data_only_scope,
    frozen as frozen,
    frozen_action as _frozen_action,
    frozen_data as frozen_data,
    index_value as index_value,
    is_persistent_map,
    value as value,
)
from Script.Kernel.triggers import (
    EventScope as EventScope,
    EventSpec,
    TriggerTracker,
    eval_check as _eval_check,
    eval_event as _eval_event,
)

type Phase = Literal["idle", "pick", "settle"]


@dataclass(slots=True)
class _RunContext:
    state: GameState
    boundary: GameState
    read_view: TrackedGameState | None = None
    phase: Phase = "idle"
    dead: list[tuple[object, ...]] = field(default_factory=list)
    sub: int = 0
    unsettled: int = 0
    commit_cause: CommitCause = "direct"
    current_action: Action | None = None
    current_time_window: tuple[int, int] | None = None
    scheduler: ActionScheduler = field(default_factory=ActionScheduler)
    triggers: TriggerTracker = field(default_factory=TriggerTracker)


class DroppedChanges(RuntimeError):
    """一步里有钩子返回的效果被丢掉、没有进入这一步的结果时抛出"""


class _PickAborted(BaseException):
    pass


class EventCycle(RuntimeError):
    """两次行动开始或时间流逝之间结算的事件与收尾步数超过 CYCLE_LIMIT 时抛出"""


class HookSealed(RuntimeError):
    """试图重复封口或由非所有者模块挂接已封口钩子点时抛出"""


CYCLE_LIMIT = 2000
_rust = load_native()
_NATIVE_EFFECT_BATCH: type[Any] | None = (
    None if _rust is None else _rust.NativeEffectBatch
)
_engine: Any = None
_EMPTY = GameState(0, EMPTY_CHARACTERS, EMPTY_DATA)
_context: _RunContext
if not TYPE_CHECKING and _rust is not None:
    _context = _rust.RunContext(
        _EMPTY, _EMPTY, ActionScheduler(), TriggerTracker()
    )
else:
    _context = _RunContext(_EMPTY, _EMPTY)
_bodies: dict[str, Callable[..., Any]] = {}
_hooks = HookTable()
_commit_hooks = CommitHookTable(
    lambda: _context.triggers.invalidate(),
    get_engine=lambda: _engine,
)
on_commit = _commit_hooks.on_commit
sync_snapshot = _commit_hooks.sync_snapshot
_event_table = EventTable(
    on_loaded_change=lambda: _context.triggers.invalidate()
)
_lifecycle = PluginLifecycle(__name__)
on_load = _lifecycle.add_load
on_unload = _lifecycle.add_unload
loaded_plugins = _lifecycle.loaded
_dispatch = _hooks.dispatch
_hook_only: set[str] = set()
_actions: set[str] = set()
_sealed: dict[str, str] = {}
_active_seals: dict[str, str] = {}


def _check_seal_owner(name: str, owner: str, module: str) -> None:
    if module != owner:
        raise HookSealed(
            f"{name} is sealed by {owner}; {module} cannot hook it"
        )


def _validate_seals(plugins: tuple[str, ...]) -> None:
    if _engine is not None:
        _engine.validate_seals(plugins)
        return
    if not _sealed:
        return
    loaded = set(plugins)
    for name, owner in _sealed.items():
        if owner not in loaded:
            continue
        offenders = sorted((_hooks.modules_for(name) & loaded) - {owner})
        if offenders:
            raise HookSealed(
                f"{name} is sealed by {owner}; "
                f"loaded module(s) {offenders} cannot hook it"
            )


def seal[*Ts, R](target: HookOnly[*Ts, R], owner: str) -> None:
    """
    把钩子点 target 封口给单一所有者模块 owner（同 owner 重复封口幂等，不同 owner 抛 HookSealed）
    owner 处于已载入插件集合时，任何其他已载入模块挂接或拦截 target 都会在载入期与运行期抛出 HookSealed
    Keyword arguments:
    target -- 钩子点句柄
    owner -- 拥有该钩子点的模块名
    """
    if not isinstance(target, HookOnly):
        raise TypeError(f"seal target must be a HookOnly, got {target!r}")
    if not isinstance(owner, str) or not owner:
        raise ValueError("seal owner must be a non-empty module name")
    if _engine is not None:
        _engine.seal(target.name, owner)
        if _hooks.is_loaded(owner):
            _active_seals[target.name] = owner
        _sealed[target.name] = owner
        return
    existing = _sealed.get(target.name)
    if existing is not None and existing != owner:
        raise HookSealed(f"{target.name} is already sealed by {existing}")
    if _hooks.is_loaded(owner):
        offenders = sorted(_hooks.loaded_modules_for(target.name) - {owner})
        if offenders:
            raise HookSealed(
                f"{target.name} is sealed by {owner}; "
                f"loaded module(s) {offenders} cannot hook it"
            )
        _active_seals[target.name] = owner
    _sealed[target.name] = owner


def unseal[*Ts, R](target: HookOnly[*Ts, R], owner: str) -> None:
    """
    解除 owner 对钩子点 target 的封口；未封口时无操作，非当前封口所有者调用时抛 HookSealed
    Keyword arguments:
    target -- 钩子点句柄
    owner -- 登记封口时的所有者模块名
    """
    if not isinstance(target, HookOnly):
        raise TypeError(f"unseal target must be a HookOnly, got {target!r}")
    if _engine is not None:
        _engine.unseal(target.name, owner)
    existing = _sealed.get(target.name)
    if existing is None:
        return
    if existing != owner:
        raise HookSealed(f"{target.name} is sealed by {existing}, not {owner}")
    _sealed.pop(target.name, None)
    _active_seals.pop(target.name, None)


def _send(name: str, args: tuple[object, ...]) -> Any:
    if _engine is not None:
        return _engine.send(name, args)
    chain = _dispatch.get(name)
    if chain is None:
        return _tracked(_bodies[name](*args))
    inputs, outputs = chain
    for order, hook in inputs:
        args = hook(*args)
        if isinstance(args, Intercept):
            return _outputs_of(outputs, args.value, order)
    return _outputs_of(outputs, _bodies[name](*args), -1)


def _outputs_of(
    outputs: IndexedHooks,
    result: object,
    after_order: int,
) -> object:
    result = _tracked(result)
    for order, hook in outputs:
        if order > after_order:
            result = _tracked(hook(result))
    return result


class Changelist(tuple["Effect", ...]):
    """钩子返回的效果元组：没有标记为已结算就被回收时，其中的效果记作被丢掉，由这一步检查"""

    def __del__(self) -> None:
        """被回收时，没有已结算的标记就把自己的效果记进这一步被丢掉的列表"""
        if not self.__dict__.get("settled"):
            _context.dead.append(tuple(self))


def _tracked(result: object) -> object:
    if not isinstance(result, tuple) or isinstance(result, Changelist):
        return result
    if result and all(_is_effect(e) for e in result):
        return Changelist(result)
    return tuple(_tracked(part) for part in result)


def _items(result: object) -> list[object]:
    if _is_effect(result):
        return [result]
    if isinstance(result, Changelist):
        result.__dict__["settled"] = True
    if isinstance(result, tuple):
        return [e for part in result for e in _items(part)]
    return []


class Export[*Ts, R](HookOnly[*Ts, R]):
    """可以直接调用的钩子点句柄：调用时依次经过输入钩子、本体与输出钩子"""

    def __call__(self, *args: *Ts) -> R:
        """经各模块的钩子调用这个钩子点，钩子点登记为只由内核循环调用时报错"""
        if self.name in _hook_only:
            raise RuntimeError(f"{self.name} is called only by the kernel loop")
        return _send(self.name, args)


def export[*Ts, R](
    name: str,
    *,
    native_id: str | None = None,
) -> Callable[[Callable[[*Ts], R]], Export[*Ts, R]]:
    """装饰器：把函数登记为钩子点 name 的本体，返回可以直接调用的句柄 Export"""

    def register(fn: Callable[[*Ts], R]) -> Export[*Ts, R]:
        _bodies[name] = fn
        if _engine is not None and native_id is not None:
            _engine.bind_native_body(name, fn, native_id=native_id)
        return Export(name)

    return register


def hook_only[*Ts, R](
    name: str,
    *,
    native_id: str | None = None,
) -> Callable[[Callable[[*Ts], R]], HookOnly[*Ts, R]]:
    """装饰器：把函数登记为只由内核循环调用的钩子点 name，返回句柄 HookOnly"""

    def register(fn: Callable[[*Ts], R]) -> HookOnly[*Ts, R]:
        _bodies[name] = fn
        _hook_only.add(name)
        if _engine is not None and native_id is not None:
            _engine.bind_native_body(name, fn, native_id=native_id)
        return HookOnly(name)

    return register


def _loop_calls[*Ts, R](fn: HookOnly[*Ts, R], *args: *Ts) -> R:
    if _context.phase != "settle":
        prev_action = _context.current_action
        prev_window = _context.current_time_window
        try:
            return _send(fn.name, tuple(args))
        finally:
            _context.current_action = prev_action
            _context.current_time_window = prev_window
    return _send(fn.name, tuple(args))


type InputHook[*Ts, R] = Callable[[*Ts], tuple[*Ts] | Intercept[R]]
type OutputHook[R] = Callable[[R], R]


def _add_hook[F: Callable[..., Any]](
    add: Callable[[str, F], F],
    name: str,
    fn: F,
    *,
    is_input: bool,
    native_id: str | None = None,
) -> F:
    if _engine is not None:
        if is_input:
            _engine.add_input(fn.__module__, name, fn, native_id=native_id)
        else:
            _engine.add_output(fn.__module__, name, fn, native_id=native_id)
    else:
        owner = _active_seals.get(name)
        if owner is not None and _hooks.is_loaded(fn.__module__):
            _check_seal_owner(name, owner, fn.__module__)
    add(name, fn)
    if _hooks.is_loaded(fn.__module__):
        _context.triggers.invalidate()
    return fn


def input_hook[*Ts, R](
    target: HookOnly[*Ts, R],
    *,
    native_id: str | None = None,
) -> Callable[[InputHook[*Ts, R]], InputHook[*Ts, R]]:
    """
    装饰器：把函数登记为 target 的输入钩子，钩子属于函数所在的模块
    调用 target 时，各模块的输入钩子按加载顺序从后往前运行，同一模块内后登记的先运行
    输入钩子收到参数，返回新的参数元组；返回 Intercept 时跳过本体与更里层的钩子
    Keyword arguments:
    target -- 钩子点的句柄
    native_id -- 可选原生 Rust 回调标识，原生扩展可用时跳过 Python 边界直接执行
    Return arguments:
    Callable -- 装饰器
    """
    return lambda fn: _add_hook(
        _hooks.add_input,
        target.name,
        fn,
        is_input=True,
        native_id=native_id,
    )


def output_hook[*Ts, R](
    target: HookOnly[*Ts, R],
    *,
    native_id: str | None = None,
) -> Callable[[OutputHook[R]], OutputHook[R]]:
    """
    装饰器：把函数登记为 target 的输出钩子，钩子属于函数所在的模块
    调用 target 时，结果从里往外经过输入一侧已走过的模块：先加载的先运行，同一模块内按登记顺序
    输出钩子收到结果，返回新的结果
    Keyword arguments:
    target -- 钩子点的句柄
    native_id -- 可选原生 Rust 回调标识，原生扩展可用时跳过 Python 边界直接执行
    Return arguments:
    Callable -- 装饰器
    """
    return lambda fn: _add_hook(
        _hooks.add_output,
        target.name,
        fn,
        is_input=False,
        native_id=native_id,
    )


def state() -> GameState:
    """
    这一步开始时的游戏状态（时间流逝步骤中在时钟推进到 clamped_end 后更新为推进后的状态），
    这一步里的效果改动到这一步结束才看得到；Reset 钩子运行时是换入的状态
    Return arguments:
    GameState -- 游戏状态
    """
    view = _context.read_view
    if view is not None:
        view.mark_untracked()
    return _context.boundary


_state_epoch: int = 0


def state_epoch() -> int:
    """返回随内核提交、重置与步进单调递增的整数代次，供无强引用缓存防指针复用。"""
    return _state_epoch


def read_state() -> GameState:
    """供工作集读取当前状态；处于事件触发器求值期间返回自动读追踪视图"""
    view: Any = _context.read_view
    return _context.boundary if view is None else view


def _swap_read_view(
    view: TrackedGameState | None,
) -> TrackedGameState | None:
    prev = _context.read_view
    _context.read_view = view
    return prev


def instant() -> tuple[int, int]:
    """返回当前时刻 (分钟, 这一分钟里的第几步)"""
    return (_context.boundary.clock, _context.sub)


def in_settlement() -> bool:
    """是否在结算阶段：一步的结算部分或 reset_state 运行中"""
    return _context.phase == "settle"


def current_action() -> Action | None:
    """返回当前正在结算开始或结束的行动；不在行动结算期时返回 None"""
    return _context.current_action


def current_time_window() -> tuple[int, int] | None:
    """返回当前正在结算的时间流逝区间 (start, clamped_end)；不在时间流逝结算期时返回 None"""
    return _context.current_time_window


class Start(HookOnly[Action, Effects]):
    """行动的句柄：钩子点的参数是行动，结果是行动开始时的效果"""


def action(
    name: str,
    *,
    native_id: str | None = None,
) -> Callable[[Callable[[Action], Effects]], Start]:
    """
    装饰器：把函数登记为行动 name 的开始函数，返回行动的句柄 Start
    开始函数收到的行动的 action_id 不是 name 时报错
    Keyword arguments:
    name -- 行动名
    native_id -- 可选原生 Rust 回调标识
    Return arguments:
    Callable -- 装饰器
    """

    def register(fn: Callable[[Action], Effects]) -> Start:
        def checked(act: Action) -> Effects:
            if act.action_id != name:
                raise RuntimeError(f"{name} got an action of {act.action_id}")
            return fn(act)

        hook_only(name, native_id=native_id)(checked)
        _actions.add(name)
        return Start(name)

    return register


def new_action(fn: Start, who: str, duration: int, data: JSON = None) -> Action:
    """
    建一个从当前分钟开始的行动
    Keyword arguments:
    fn -- 行动的句柄
    who -- 角色键
    duration -- 持续的分钟数
    data -- 行动的数据
    Return arguments:
    Action -- 新行动
    """
    return Action(who, fn.name, data, _context.state.clock, duration)


class End(HookOnly[Action, Effects]):
    """行动结束函数的句柄：参数是结束的行动，结果是收尾的效果"""


_ends: set[str] = set()


def action_end(start: Start) -> Callable[[Callable[[Action], Effects]], End]:
    """
    装饰器：把函数登记为行动 start 的结束函数（钩子点 "<行动名>.end"）
    行动用完时间（结束或被打断）后，内核在这一分钟的事件之后、任何角色选行动之前运行它一次
    行动没有登记或已有结束函数时报错
    Keyword arguments:
    start -- 行动的句柄
    Return arguments:
    Callable -- 装饰器
    """

    def register(fn: Callable[[Action], Effects]) -> End:
        if start.name not in _actions:
            raise RuntimeError(f"{start.name} is not a registered action")
        if start.name in _ends:
            raise RuntimeError(f"{start.name} already has an end")
        hook_only(f"{start.name}.end")(fn)
        _ends.add(start.name)
        _context.scheduler.invalidate()
        _context.triggers.invalidate()
        return End(f"{start.name}.end")

    return register


def has_end(act: Action) -> bool:
    """返回行动 act 的种类是否登记了结束函数"""
    return act.action_id in _ends


@action("kernel.Idle")
def idle(act: Action) -> Effects:
    """kernel.Idle 行动的开始：什么也不做"""
    return ()


@hook_only("kernel.PickNextAction")
def pick_next_action(who: str) -> Action:
    """
    钩子点 kernel.PickNextAction：给行动已结束的角色选下一个行动
    本体选持续 1 分钟的 kernel.Idle，插件用钩子换掉
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Action -- 选出的行动
    """
    return new_action(idle, who, 1)


def _set_action(who: str, act: Action) -> None:
    before = _context.state
    _context.state = with_action(before, who, act)
    _context.scheduler.on_action_change(before, _context.state, who, act, _ends)
    _context.triggers.on_action_change(before, _context.state, who)


@hook_only("kernel.StartAction")
def start_action(act: Action) -> Effects:
    """
    钩子点 kernel.StartAction：开始一个行动
    行动的开始改为当前分钟，数据冻结后写进角色，再运行这个行动的开始函数。行动没有登记时报错
    Keyword arguments:
    act -- 要开始的行动
    Return arguments:
    Effects -- 开始函数返回的效果
    """
    if act.action_id not in _actions:
        raise RuntimeError(f"{act.action_id} is not a registered action")
    if act.status is not ActionStatus.IN_PROGRESS:
        raise RuntimeError(f"{act.action_id} cannot start with {act.status}")
    act = _frozen_action(replace(act, start=_context.state.clock))
    _context.current_action = act
    _set_action(act.who, act)
    return _send(act.action_id, (act,))


@hook_only("kernel.EndAction")
def end_action(act: Action) -> Effects:
    """
    钩子点 kernel.EndAction：行动结束时调用这个行动登记的结束函数，插件可以在这里钩住所有行动的结束
    Keyword arguments:
    act -- 结束的行动，status 为 FINISHED 或 INTERRUPTED，保留原 duration
    Return arguments:
    Effects -- 结束函数返回的效果
    """
    _context.current_action = act
    return _send(f"{act.action_id}.end", (act,))


@hook_only("kernel.ClampTimeElapse")
def clamp_time_elapse(start: int, end: int) -> int:
    """
    钩子点 kernel.ClampTimeElapse：没有事件、也没有角色要选行动时，在推进时钟前夹紧目标终点
    本体原样返回 end；钩子可将终点缩短至 [start, end] 内的更早截止分钟
    Keyword arguments:
    start -- 当前分钟
    end -- 最早结束的行动的结束分钟
    Return arguments:
    int -- 夹紧后的终点分钟（须满足 start <= clamped_end <= end）
    """
    return end


@hook_only("kernel.TimeElapse")
def time_elapse(start: int, end: int) -> Effects:
    """
    钩子点 kernel.TimeElapse：时钟推进到夹紧后的 [start, end] 后运行，产出该时段连续演化效果
    本体不产生效果
    Keyword arguments:
    start -- 流逝前的分钟
    end -- 夹紧后的终点分钟
    Return arguments:
    Effects -- 推进中产生的效果
    """
    _context.current_time_window = (start, end)
    return ()


type Rule = Callable[[GameState, Change], GameState]
_owners: dict[str, str] = {}


def rule(
    key: str,
    *,
    native_id: str | None = None,
) -> Callable[[Rule], HookOnly[GameState, Change, GameState]]:
    """
    装饰器：把函数登记为数据项 key 的所有者规则，规则收到状态与 Change，返回新状态
    每个 key 只归一个模块，另一个模块再登记时报错。装饰后得到钩子点 "apply <key>" 的句柄
    Keyword arguments:
    key -- 数据项名
    native_id -- 可选原生 Rust 回调标识
    Return arguments:
    Callable -- 装饰器
    """

    def register(fn: Rule) -> HookOnly[GameState, Change, GameState]:
        if _owners.setdefault(key, fn.__module__) != fn.__module__:
            raise RuntimeError(f"{key} is owned by {_owners[key]}")
        return hook_only(f"apply {key}", native_id=native_id)(fn)

    return register


def _round_tracked(
    game: GameState,
    effects: Effects,
    track: bool = False,
    cause: CommitCause = "direct",
) -> tuple[GameState, set[str], bool, set[Slot], set[str], bool]:
    if _engine is not None:
        return cast(
            tuple[GameState, set[str], bool, set[Slot], set[str], bool],
            _engine.apply_round(
                game, effects, _owners, track=track, cause=cause
            ),
        )
    return _apply_round(
        game,
        effects,
        _owners,
        idle.name,
        _send,
        track,
        _commit_hooks,
        cause=cause,
    )


def preview(game: GameState, effects: Effects) -> GameState:
    """
    算出效果应用后的状态，不改内核的状态，也不发通知
    Keyword arguments:
    game -- 起点状态
    effects -- 效果
    Return arguments:
    GameState -- 应用后的状态
    """
    raw = unwrap_game(game)
    track = has_rule_frames()
    after, _, _, changed_slots, roster_touched, trig_rebuilt = _round_tracked(
        raw, effects, track=track, cause="direct"
    )
    if track and not trig_rebuilt and not roster_touched:
        record_writes(raw, after, changed_slots)
    return after


def _apply_effects(effects: Effects, cause: CommitCause) -> None:
    prev = _context.commit_cause
    _context.commit_cause = cause
    try:
        _loop_calls(apply_effects, effects)
    finally:
        _context.commit_cause = prev


@hook_only("kernel.ApplyEffects")
def apply_effects(effects: Effects) -> bool:
    """
    钩子点 kernel.ApplyEffects：把效果应用到内核当前的状态上，再依次发出其中的通知
    Keyword arguments:
    effects -- 效果
    Return arguments:
    bool -- 本体返回 True
    """
    global _state_epoch
    before = _context.state
    cause = _context.commit_cause
    _context.commit_cause = "direct"
    try:
        after, touched, needs_rebuild, changed, roster, trig_rebuild = (
            _round_tracked(before, effects, track=True, cause=cause)
        )
        _context.state = after
        _state_epoch += 1
        _context.scheduler.apply_delta(
            before, after, touched, needs_rebuild, _ends
        )
        _context.triggers.apply_delta(
            before, after, changed, roster, trig_rebuild
        )
        if (
            _NATIVE_EFFECT_BATCH is None
            or not isinstance(effects, _NATIVE_EFFECT_BATCH)
            or effects.has_notices
        ):
            for e in effects:
                if isinstance(e, Notice):
                    _loop_calls(e.port, *e.args)
    finally:
        _context.commit_cause = cause
    return True


@hook_only("kernel.Reset")
def reset(new: GameState, why: Data) -> GameState:
    """钩子点 kernel.Reset：换入整个游戏状态时修整换入的状态，本体原样返回"""
    return new


def reset_state(new: GameState, why: Mapping[str, JSON] = EMPTY_DATA) -> None:
    """
    换掉整个游戏状态（读档、新周目、新游戏），结算中调用时报错
    Reset 钩子运行时，state() 与它的时钟就是换入的状态。结果经检查并冻结后成为当前状态，这一分钟的步数归 0
    出错时（包括钩子改了时钟）恢复原来的状态并抛出。在选行动时调用时，这一步就此结束
    Keyword arguments:
    new -- 换入的状态
    why -- 换入的原因，交给 Reset 钩子
    """
    global _state_epoch
    if _lifecycle.in_transition:
        raise RuntimeError("reset_state() inside a lifecycle callback")
    if _context.phase == "settle":
        raise RuntimeError("reset_state is forbidden during settlement")
    in_pick, _context.phase = _context.phase == "pick", "settle"
    before = _context.state, _context.boundary
    before_action = _context.current_action
    before_window = _context.current_time_window
    _context.current_action = None
    _context.current_time_window = None
    try:
        incoming = _check_game(new, _actions)
        _context.state = _context.boundary = incoming
        _state_epoch += 1
        game = _check_game(
            _loop_calls(reset, incoming, frozen_data(why)), _actions
        )
        if game.clock != incoming.clock:
            raise RuntimeError("a Reset hook changed the clock")
    except BaseException:
        _context.state, _context.boundary = before
        _state_epoch += 1
        _context.current_action = before_action
        _context.current_time_window = before_window
        raise
    finally:
        _context.phase = "pick" if in_pick else "idle"
    _context.current_action = None
    _context.current_time_window = None
    _context.state = _context.boundary = game
    _state_epoch += 1
    _context.scheduler.rebuild(game, _ends)
    _context.triggers.invalidate()
    _context.sub = 0
    _context.unsettled = 0
    if in_pick:
        # A BaseException passes the plugins' `except Exception` up to step()
        raise _PickAborted


def _resolve[*Ts, R](fn: HookOnly[*Ts, R], *args: *Ts) -> R:
    if _engine is not None:
        return cast(R, _engine.resolve(fn.name, tuple(args)))
    _context.dead = []
    result = _loop_calls(fn, *args)
    final = {id(e) for e in _items(result)}
    for items in _context.dead:
        for e in items:
            if id(e) not in final:
                raise DroppedChanges(f"{e} was returned and then dropped")
    return result


class Event[D](HookOnly[D, Effects]):
    """事件的句柄：钩子点的参数是触发函数交回的数据，结果是事件的效果"""


type Trigger[D] = Callable[[GameState], D | None]
type ProtagonistTrigger[D] = Callable[[GameState, str], D | None]
_events: list[str] = _event_table.active
_event_specs: dict[str, EventSpec] = _event_table.specs


class EventStillTrue(RuntimeError):
    """事件的效果应用之后，它的触发函数仍交回同样的数据时抛出"""


@overload
def event[D](
    name: str,
    trigger: Trigger[D],
    *,
    scope: Literal["global"] = "global",
    priority: int = 0,
    native_id: str | None = None,
    trigger_native_id: str | None = None,
) -> Callable[[Callable[[D], Effects]], Event[D]]: ...


@overload
def event[D](
    name: str,
    trigger: ProtagonistTrigger[D],
    *,
    scope: Literal["per-protagonist"],
    order_key: Callable[[str], Any] | None = None,
    priority: int = 0,
    native_id: str | None = None,
    trigger_native_id: str | None = None,
) -> Callable[[Callable[[D], Effects]], Event[D]]: ...


def event[D](
    name: str,
    trigger: Trigger[D] | ProtagonistTrigger[D],
    *,
    scope: EventScope = "global",
    order_key: Callable[[str], Any] | None = None,
    priority: int = 0,
    native_id: str | None = None,
    trigger_native_id: str | None = None,
) -> Callable[[Callable[[D], Effects]], Event[D]]:
    """
    把函数登记为事件 name 的处理函数，trigger 返回数据（成立）或 None。
    静态 priority 越大越先结算，同优先级先后无保证。事件须遵守纯度契约：
    (a) 触发只读状态不抽随机数
    (b) 结算后不再交回同数据，否则抛 EventStillTrue
    (c) 处理只改状态，不写文件/存档/交互
    (d) 随机数只定结果大小，不定是否触发
    Keyword arguments:
    name -- 事件名
    trigger -- global 收 (state,)，per-protagonist 收 (state, who)
    scope -- "global" 或 "per-protagonist"
    order_key -- per-protagonist 平手排序键
    priority -- 静态整数优先级（缺省 0）
    native_id / trigger_native_id -- 可选原生回调标识
    """
    spec = EventSpec(name, scope, order_key, priority)

    def register(fn: Callable[[D], Effects]) -> Event[D]:
        hook_only(f"{name}.trigger")(cast(Callable[..., Any], trigger))
        hook_only(name, native_id=native_id)(fn)
        if _engine is not None and trigger_native_id is not None:
            _engine.bind_native_trigger(
                name,
                cast(Callable[..., Any], trigger),
                native_id=trigger_native_id,
            )
        _event_table.add(name, fn.__module__, spec)
        return Event(name)

    return register


def trigger[D](ev: Event[D]) -> HookOnly[*tuple[Any, ...], D | None]:
    """返回事件触发函数的钩子点句柄 "<事件名>.trigger" """
    return HookOnly(f"{ev.name}.trigger")


def _eval_trigger_check(
    spec: EventSpec, who: str | None, game: GameState
) -> tuple[object, set[Slot]]:
    return _eval_check(spec, who, game, _send, _swap_read_view)


def _trigger(name: str, game: GameState) -> object:
    return _eval_event(name, _event_specs.get(name), game, _send)


def _fire_event() -> bool:
    found = _context.triggers.next_firing(
        _context.state, _events, _event_specs, _eval_trigger_check
    )
    if found is None:
        return False
    check_id, spec, data = found
    _apply_effects(_resolve(Event[object](spec.name), data), "event")
    post_game = _context.state
    if (
        spec.scope == "per-protagonist"
        and check_id[1] not in post_game.characters
    ):
        return True
    post_data, post_reads = _eval_trigger_check(spec, check_id[1], post_game)
    if post_data == data:
        raise EventStillTrue(f"{spec.name} for {data} is still true")
    _context.triggers.after_fire(
        check_id, spec, post_game, post_data, post_reads
    )
    return True


def _step() -> None:
    """
    每步按序结算一项：1) 成立的事件；2) 最早需收尾的角色（跑 end_action 并标记 end_settled）；
    3) 最早可行动的角色（选并开始新行动）；4) TimeElapse 到最早未收尾行动的 end_time。
    平手按角色键字典序，连续事件/收尾超过 CYCLE_LIMIT 抛 EventCycle。
    """
    _context.phase = "settle"
    if _fire_event() or _end_one():
        _context.unsettled += 1
        if _context.unsettled > CYCLE_LIMIT:
            raise EventCycle(
                f"两次行动开始或时间流逝之间结算了超过 {CYCLE_LIMIT} 步事件或收尾"
            )
        return
    _context.unsettled = 0
    game = _context.state
    ready_who = _context.scheduler.peek_ready_pick(game, _ends)
    if ready_who is not None:
        _context.phase = "pick"
        act = _resolve(pick_next_action, ready_who)
        _context.phase = "settle"
        if not isinstance(act, Action) or act.who != ready_who:
            raise RuntimeError(f"{ready_who}'s pick returned {act!r}")
        _context.current_action = act
        try:
            _apply_effects(_resolve(start_action, act), "action_start")
            _finish_no_end(ready_who)
        finally:
            _context.current_action = None
        return
    next_end = _context.scheduler.next_end(game, _ends)
    clamped_end = _resolve(clamp_time_elapse, game.clock, next_end)
    if type(clamped_end) is not int or not (
        game.clock <= clamped_end <= next_end
    ):
        raise RuntimeError(
            f"clamp_time_elapse returned {clamped_end!r}, "
            f"expected int in [{game.clock}, {next_end}]"
        )
    before_elapse = _context.state
    after_clock = replace(before_elapse, clock=clamped_end)
    _context.state, expired = _context.scheduler.on_clock_change(
        before_elapse, after_clock, _ends
    )
    _context.triggers.on_clock_change(before_elapse, _context.state)
    for who in expired:
        _context.triggers.on_action_change(_context.state, _context.state, who)
    _context.boundary = _context.state
    _context.current_time_window = (game.clock, clamped_end)
    try:
        elapsed = _resolve(time_elapse, game.clock, clamped_end)
        _apply_effects(elapsed, "time_elapse")
    finally:
        _context.current_time_window = None


def _finish_no_end(who: str) -> None:
    done = finished_no_end(_context.state, who, _ends)
    if done is not None:
        _set_action(who, done)


def _end_one() -> bool:
    game = _context.state
    ready_who = _context.scheduler.peek_ready_end(game, _ends)
    if ready_who is None:
        return False
    act = game.characters[ready_who].action
    if act.status is not ActionStatus.INTERRUPTED:
        act = replace(act, status=ActionStatus.FINISHED)
    _context.current_action = act
    try:
        effects = _resolve(end_action, act)
        _set_action(ready_who, replace(act, end_settled=True))
        _apply_effects(effects, "action_end")
    finally:
        _context.current_action = None
    return True


def _activate_plugins(plugins: tuple[str, ...]) -> None:
    _hooks.load(plugins)
    _commit_hooks.load(plugins)
    _event_table.load(plugins)
    if _engine is not None:
        _engine.activate_plugins(plugins)
    loaded = set(plugins)
    _active_seals.clear()
    _active_seals.update(
        {name: owner for name, owner in _sealed.items() if owner in loaded}
    )
    _context.triggers.invalidate()
    _context.scheduler.invalidate()


def load(load_order: Sequence[ModuleType]) -> None:
    """定下插件模块的顺序（内核排第一），在一步或生命周期回调内调用时报错"""
    if _context.phase != "idle":
        raise RuntimeError("load() inside a step")
    if _lifecycle.in_transition:
        raise RuntimeError("load() inside a lifecycle callback")
    plugins = (__name__, *(m.__name__ for m in load_order))
    _validate_seals(plugins)
    _lifecycle.transition(plugins, _activate_plugins)


def unload() -> None:
    """卸载全部插件并回到仅含内核的状态，在一步或生命周期回调内调用时报错"""
    if _context.phase != "idle":
        raise RuntimeError("unload() inside a step")
    if _lifecycle.in_transition:
        raise RuntimeError("unload() inside a lifecycle callback")
    _lifecycle.transition((__name__,), _activate_plugins)


@hook_only("kernel.StepFailed")
def step_failed() -> None:
    """钩子点 kernel.StepFailed，本体什么也不做。一步抛出异常、状态恢复之后，step() 调用它"""


def step() -> None:
    """走一步（见 _step），在一步或生命周期回调内调用时报错。一步抛出异常时恢复这一步之前的状态，调用 kernel.StepFailed，再抛出"""
    global _state_epoch
    if _engine is not None:
        try:
            _engine.step()
        finally:
            _state_epoch += 1
        return
    if _context.phase != "idle":
        raise RuntimeError("step() inside a step")
    if _lifecycle.in_transition:
        raise RuntimeError("step() inside a lifecycle callback")
    before = _context.boundary = _context.state
    try:
        _step()
        moved = _context.state.clock != before.clock
        _context.sub = 0 if moved else _context.sub + 1
    except _PickAborted:
        pass
    except BaseException:
        _context.state = _context.boundary = before
        _state_epoch += 1
        _context.scheduler.invalidate()
        _context.triggers.invalidate()
        _loop_calls(step_failed)
        raise
    finally:
        _context.phase = "idle"
        _context.boundary = _context.state
        _state_epoch += 1


def _build_rust_engine() -> Any:
    if _rust is None:
        return None
    engine = _rust.KernelEngine(
        {
            "core_module": sys.modules[__name__],
            "context": _context,
            "bodies": _bodies,
            "actions": _actions,
            "lifecycle": _lifecycle,
            "orig_fire_event": _fire_event,
            "GameState": GameState,
            "Character": Character,
            "Action": Action,
            "IN_PROGRESS": ActionStatus.IN_PROGRESS,
            "FINISHED": ActionStatus.FINISHED,
            "INTERRUPTED": ActionStatus.INTERRUPTED,
            "StateChange": StateChange,
            "Change": Change,
            "Interrupt": Interrupt,
            "AddCharacter": AddCharacter,
            "RemoveCharacter": RemoveCharacter,
            "Notice": Notice,
            "Intercept": Intercept,
            "CommitDelta": CommitDelta,
            "Changelist": Changelist,
            "DroppedChanges": DroppedChanges,
            "EventCycle": EventCycle,
            "EventStillTrue": EventStillTrue,
            "HookSealed": HookSealed,
            "_PickAborted": _PickAborted,
            "run_rule_all": run_rule_all,
            "begin_data_only_scope": begin_data_only_scope,
            "end_data_only_scope": end_data_only_scope,
            "data_only_frames": _data_only_frames,
            "record_data_only_chars": _record_data_only_chars,
            "begin_rule_writes": begin_rule_writes,
            "end_rule_writes": end_rule_writes,
            "rule_frames": _rule_frames,
            "record_writes": record_writes,
            "_collect_writes": _collect_writes,
            "frozen": frozen,
            "is_persistent_map": is_persistent_map,
            "diff_map_keys": diff_map_keys,
            "Mapping": Mapping,
            "MappingProxyType": MappingProxyType,
            "_eval_trigger_check": _eval_trigger_check,
            "transition_snapshot": _transition_snapshot,
            "_send": _send,
            "idle_name": idle.name,
            "cycle_limit": CYCLE_LIMIT,
        }
    )
    return engine


_engine = _build_rust_engine()


def run(game: GameState, load_order: Sequence[ModuleType]) -> NoReturn:
    """定下插件顺序、换入初始状态，然后一直走下去，不返回"""
    load(load_order)
    reset_state(game)
    while True:
        step()
