"""
事件内核
========
GameState 不可变，含时钟（分钟）、角色表与全局数据。数据值是 JSON 值，也可以是 Fraction。每个角色同时只有一个行动。
step() 每次结算一件事，次序见 _step；步内抛出异常直接向上传播，不做步内回滚。
插件模块按 load() 的顺序给钩子点挂输入钩子与输出钩子。效果（Effects）由 kernel.ApplyEffects 应用到状态上。
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import ModuleType
from typing import Any, Literal, NoReturn, cast, overload

from Script.Kernel import _contract_runtime as _cr
from Script.Kernel import _world_draft as _wd, _world_reset as _wr
from Script.Kernel._world_legacy import commit_round as _commit_round
from Script.Kernel._world_boundary import State, freeze, has_character, stored
from Script.Kernel._world_commit import (
    CommitCause as CommitCause,
    sync_world_by_diff as sync_world_by_diff,
)
from Script.Kernel._world_draft import PickDraft as PickDraft
from Script.Kernel._world_runtime import (
    WorldCommitListener as WorldCommitListener,
    WorldCommitTable,
    WorldRuntime,
)
from Script.Kernel.effects import (
    AddCharacter as AddCharacter,
    Effect as Effect,
    Effects as Effects,
    HookOnly as HookOnly,
    Intercept as Intercept,
    Interrupt as Interrupt,
    Notice as Notice,
    RemoveCharacter as RemoveCharacter,
    StateChange as StateChange,
    apply_round as _apply_round,
    apply_world_effects as _apply_world_effects,
    is_effect as _is_effect,
)
from Script.Kernel.hooks import (
    HookSealed as HookSealed,
    HookTable,
    IndexedHooks,
    SealTable,
)
from Script.Kernel.journal import Journal as Journal
from Script.Kernel.plugins import (
    EventTable,
    LifecycleCallback as LifecycleCallback,
    PluginLifecycle,
)
from Script.Kernel.scheduler import ActionScheduler, finished_no_end
from Script.Kernel.schema import default_schema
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
    frozen as frozen,
    frozen_action as _frozen_action,
    frozen_data as frozen_data,
    index_value as index_value,
    value as value,
    with_action as with_action,
    with_data as with_data,
    with_index as with_index,
    with_index_updates as with_index_updates,
    with_map_updates as with_map_updates,
    with_value as with_value,
)
from Script.Kernel.state_batch import StateBatch as StateBatch
from Script.Kernel.triggers import (
    EventScope as EventScope,
    EventSpec,
    TriggerTracker,
    eval_event as _eval_event,
)
from Script.Kernel.world import World as World
from Script.Kernel.world_views import (
    ReadOnlyViolationError as ReadOnlyViolationError,
    ReadOnlyWorldView as ReadOnlyWorldView,
    Slot,
    StaleViewError as StaleViewError,
    WorldReader as WorldReader,
)


class DroppedChanges(RuntimeError):
    """一步里有钩子返回的效果被丢掉、没有进入这一步的结果时抛出"""


class _PickAborted(BaseException):
    pass


class EventCycle(RuntimeError):
    """两次行动开始或时间流逝之间结算的事件与收尾步数超过 CYCLE_LIMIT 时抛出"""


type Phase = Literal["idle", "pick", "settle"]


@dataclass(slots=True)
class _RunContext:
    state: State
    boundary: State
    phase: Phase = "idle"
    dead: list[tuple[object, ...]] = field(default_factory=list)
    sub: int = 0
    unsettled: int = 0
    commit_cause: CommitCause = "direct"
    current_action: Action | None = None
    current_time_window: tuple[int, int] | None = None
    scheduler: ActionScheduler = field(default_factory=ActionScheduler)
    triggers: TriggerTracker = field(default_factory=TriggerTracker)


CYCLE_LIMIT = 2000
_EMPTY = GameState(0, EMPTY_CHARACTERS, EMPTY_DATA)
_context = _RunContext(_EMPTY, _EMPTY)
_bodies: dict[str, Callable[..., Any]] = {}
_hooks = HookTable()
_world_commit_hooks = WorldCommitTable()
on_world_commit = _world_commit_hooks.on_world_commit
_world_rt = WorldRuntime(default_schema(), _world_commit_hooks)
sync_world_derived = _world_rt.sync_derived_live
world_read_view = _world_rt.active_world_view
in_pick_draft = _wd.in_pick_draft
same_json = _wd.same_json
_event_table = EventTable(
    on_loaded_change=lambda: _context.triggers.invalidate()
)
_lifecycle = PluginLifecycle(__name__)
on_load = _lifecycle.add_load
loaded_plugins = _lifecycle.loaded
_dispatch = _hooks.dispatch
_hook_only: set[str] = set()
_actions: set[str] = set()
_ends: set[str] = set()


def _invalidate_runtime() -> None:
    _context.scheduler.invalidate()
    _context.triggers.invalidate()
    if _context.phase == "idle":
        _world_rt.flush_if_idle(_context, _ends)
        if _world_rt._world is not None:
            snap = freeze(_context.state)
            _context.state = _context.boundary = snap
            _world_rt.commit_reset(snap, None, lazy=True)


def _register_action(name: str, fn: Callable[..., Any]) -> None:
    def checked(act: Action) -> Any:
        if act.action_id != name:
            raise RuntimeError(f"{name} got an action of {act.action_id}")
        return fn(act)

    _bodies[name] = checked
    _hook_only.add(name)
    _actions.add(name)


def _register_end(name: str, fn: Callable[..., Any]) -> None:
    if name not in _actions:
        raise RuntimeError(f"{name} is not a registered action")
    if name in _ends:
        raise RuntimeError(f"{name} already has an end")
    _bodies[f"{name}.end"] = fn
    _hook_only.add(f"{name}.end")
    _ends.add(name)
    _invalidate_runtime()


def _remove_body(name: str) -> None:
    _bodies.pop(name, None)
    _hook_only.discard(name)


def _remove_action(name: str) -> None:
    had_end = name in _ends
    _actions.discard(name)
    _ends.discard(name)
    _remove_body(name)
    _remove_body(f"{name}.end")
    if had_end:
        _invalidate_runtime()


_seals = SealTable(_hooks)
_sealed: dict[str, str] = _seals.sealed
_active_seals: dict[str, str] = _seals.active


def seal[*Ts, R](target: HookOnly[*Ts, R], owner: str) -> None:
    """
    把钩子点 target 封口给单一所有者模块 owner（同 owner 重复封口幂等，不同 owner 抛 HookSealed）
    owner 处于已载入插件集合时，任何其他已载入模块挂接或拦截 target 都会在载入期与运行期抛出 HookSealed
    """
    if not isinstance(target, HookOnly):
        raise TypeError(f"seal target must be a HookOnly, got {target!r}")
    if not isinstance(owner, str) or not owner:
        raise ValueError("seal owner must be a non-empty module name")
    _seals.seal(target.name, owner)


def unseal[*Ts, R](target: HookOnly[*Ts, R], owner: str) -> None:
    """解除 owner 对钩子点 target 的封口；未封口时无操作，非当前封口所有者调用时抛 HookSealed"""
    if not isinstance(target, HookOnly):
        raise TypeError(f"unseal target must be a HookOnly, got {target!r}")
    _seals.unseal(target.name, owner)


def _send(name: str, args: tuple[object, ...]) -> Any:
    body = _bodies.get(name)
    if body is None:
        raise RuntimeError(f"{name} is not active")
    chain = _dispatch.get(name)
    if chain is None:
        return _tracked(body(*args))
    inputs, outputs = chain
    for order, hook in inputs:
        args = hook(*args)
        if isinstance(args, Intercept):
            return _outputs_of(outputs, args.value, order)
    return _outputs_of(outputs, body(*args), -1)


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
) -> Callable[[Callable[[*Ts], R]], Export[*Ts, R]]:
    """装饰器：把函数登记为钩子点 name 的本体，返回可以直接调用的句柄 Export"""

    def register(fn: Callable[[*Ts], R]) -> Export[*Ts, R]:
        _bodies[name] = fn
        _hook_only.discard(name)
        return Export(name)

    return register


def hook_only[*Ts, R](
    name: str,
) -> Callable[[Callable[[*Ts], R]], HookOnly[*Ts, R]]:
    """装饰器：把函数登记为只由内核循环调用的钩子点 name，返回句柄 HookOnly"""

    def register(fn: Callable[[*Ts], R]) -> HookOnly[*Ts, R]:
        _bodies[name] = fn
        _hook_only.add(name)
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
) -> F:
    _seals.check_owner(name, fn.__module__)
    add(name, fn)
    if _hooks.is_loaded(fn.__module__):
        _context.triggers.invalidate()
    return fn


def input_hook[*Ts, R](
    target: HookOnly[*Ts, R],
) -> Callable[[InputHook[*Ts, R]], InputHook[*Ts, R]]:
    """
    装饰器：把函数登记为 target 的输入钩子，钩子属于函数所在的模块
    调用 target 时，各模块的输入钩子按加载顺序从后往前运行，同一模块内后登记的先运行
    输入钩子收到参数，返回新的参数元组；返回 Intercept 时跳过本体与更里层的钩子
    Keyword arguments:
    target -- 钩子点的句柄
    Return arguments:
    Callable -- 装饰器
    """
    return lambda fn: _add_hook(_hooks.add_input, target.name, fn)


def output_hook[*Ts, R](
    target: HookOnly[*Ts, R],
) -> Callable[[OutputHook[R]], OutputHook[R]]:
    """
    装饰器：把函数登记为 target 的输出钩子，钩子属于函数所在的模块
    调用 target 时，结果从里往外经过输入一侧已走过的模块：先加载的先运行，同一模块内按登记顺序
    输出钩子收到结果，返回新的结果
    Keyword arguments:
    target -- 钩子点的句柄
    Return arguments:
    Callable -- 装饰器
    """
    return lambda fn: _add_hook(_hooks.add_output, target.name, fn)


def state() -> GameState:
    """
    这一步开始时的游戏状态（时间流逝步骤中在时钟推进到 clamped_end 后更新为推进后的状态），
    这一步里的效果改动到这一步结束才看得到；Reset 钩子运行时是换入的状态
    Return arguments:
    GameState -- 游戏状态
    """
    if (view := _world_rt.active_world_view()) is not None:
        view.mark_untracked()
    else:
        _world_rt.flush_if_idle(_context, _ends)
    return freeze(_context.boundary)


def _read_boundary() -> State:
    _world_rt.flush_if_idle(_context, _ends)
    return _context.boundary


def boundary_has_character(who: str) -> bool:
    return has_character(_read_boundary(), who)


def boundary_missing(who: str | None, key: str) -> bool:
    return stored(_read_boundary(), who, key, presence_only=True) is None


def boundary_value(who: str | None, key: str) -> JSON:
    return stored(_read_boundary(), who, key)


def world() -> World:
    """返回与当前内核状态同步的实时列式 World；只读阶段处于 read_only_guard 写保护之下"""
    if (view := _world_rt.active_world_view()) is not None:
        view.mark_untracked()
    return _world_rt.ensure_world(_context.state, sub=_context.sub)


def read_only_world() -> ReadOnlyWorldView:
    """返回绑定当前 epoch 的零写方法只读世界视图，步提交、回滚、重置或时钟推进后立即失效"""
    return world().read_only_view()


def clock() -> int:
    """读取当前时钟（分钟）"""
    if (view := _world_rt.active_world_view()) is not None:
        return view.clock
    return _read_boundary().clock


def instant() -> tuple[int, int]:
    """返回当前时刻 (分钟, 这一分钟里的第几步)"""
    return (clock(), _context.sub)


def live_state() -> GameState:
    """同步派生索引并返回反映实时 World 尚未回流写入的当前不可变 GameState"""
    return _world_rt.live_state(_context)


def has_event_hooks(name: str, exclude_module: str | None = None) -> bool:
    """判断钩子点 name 上是否存在（排除 exclude_module 后的）已载入输入或输出钩子"""
    if exclude_module is None:
        return name in _dispatch
    return bool(_hooks.loaded_modules_for(name) - {exclude_module})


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
) -> Callable[[Callable[[Action], Effects]], Start]:
    """装饰器：把函数登记为行动 name 的开始函数，返回行动句柄 Start；action_id 不符时报错"""

    def register(fn: Callable[[Action], Effects]) -> Start:
        _register_action(name, fn)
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


def action_end(
    start: Start,
) -> Callable[[Callable[[Action], Effects]], End]:
    """装饰器：把函数登记为行动 start 的结束函数（"<行动名>.end"）；未登记或重复登记时报错"""

    def register(fn: Callable[[Action], Effects]) -> End:
        _register_end(start.name, fn)
        return End(f"{start.name}.end")

    return register


def has_end(act: Action) -> bool:
    """返回行动 act 的种类是否登记了结束函数"""
    return act.action_id in _ends


def active_actions() -> frozenset[str]:
    """返回当前活跃行动名只读集合"""
    return frozenset(_actions)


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
    _world_rt.set_action(_context, who, act, _ends)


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
    if act.action_id not in _ends:
        raise RuntimeError(f"{act.action_id} has no active end")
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


type _RoundResult = tuple[GameState, set[str], set[Slot], set[str]]


def _round_tracked(
    game: GameState,
    effects: Effects,
    track: bool = False,
) -> _RoundResult:
    return _apply_round(game, effects, idle.name, track)


def preview(game: GameState, effects: Effects) -> GameState:
    """
    算出效果应用后的状态，不改内核的状态，也不发通知
    Keyword arguments:
    game -- 起点状态
    effects -- 效果
    Return arguments:
    GameState -- 应用后的状态
    """
    need_track = _world_commit_hooks.has_loaded()
    after, _, changed, roster = _round_tracked(game, effects, track=need_track)
    return _world_rt.sync_world_preview(game, after, changed, roster, "direct")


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
    cause = _context.commit_cause
    _context.commit_cause = "direct"
    try:
        _world_rt.flush_direct_writes(_context, _ends, cause)
        current = _context.state
        if effects and _apply_world_effects(current, effects, idle.name):
            _world_rt.flush_direct_writes(_context, _ends, cause)
        elif effects:
            before = freeze(current)
            result = _round_tracked(before, effects, track=True)
            _commit_round(_world_rt, _context, before, result, cause, _ends)
        for e in effects:
            if isinstance(e, Notice):
                _loop_calls(e.port, *e.args)
        _world_rt.flush_direct_writes(_context, _ends, "direct")
    finally:
        _context.commit_cause = cause
    return True


def begin_pick_draft() -> PickDraft:
    """在当前 World 上开启 Journal 投机选择草稿帧，返回草稿令牌供 end_pick_draft 回滚提取"""
    _world_rt.flush_if_idle(_context, _ends)
    return _wd.begin_pick_draft(world(), _world_rt)


def end_pick_draft(
    draft: PickDraft,
) -> tuple[tuple[JSON, ...], tuple[str, ...]]:
    """提取选择草稿的最小携带增量与打断元组，并无条件回滚 World 至草稿前状态"""
    return _wd.end_pick_draft(draft, _world_rt)


def replay_pick_draft(
    carried: Sequence[JSON], interrupts: Sequence[str] = ()
) -> None:
    """将选择草稿增量与打断原子重放至当前可写 World，基线不符时回滚并抛 RuntimeError"""
    emits = _wd.replay(world(), carried, interrupts, idle.name, interrupt)
    _cr.RUNTIME.queue_emits(emits)


def interrupt(who: str) -> None:
    """直接将角色当前进行中的行动标记为 INTERRUPTED；选择草稿期记入草稿，正在开始的本人忽略"""
    _wd.interrupt_world(world(), who, _context.current_action)


@hook_only("kernel.Reset")
def reset(new: GameState, why: Data) -> GameState:
    """钩子点 kernel.Reset：换入整个游戏状态时修整换入的状态，本体原样返回或同步 World 改动"""
    return _wr.reset_hook_body(new, _world_rt)


_reset_host = _wr.ResetHost(
    _context,
    _world_rt,
    _lifecycle,
    _actions,
    _ends,
    _loop_calls,
    reset,
    _PickAborted,
)


def reset_world(incoming: World, why: Mapping[str, JSON] = EMPTY_DATA) -> None:
    """原子换入整个列式 World 并执行 Reset 钩子；出错或钩子改时钟时恢复原 World，选行动期抛 _PickAborted"""
    _wr.run_reset_world(_reset_host, incoming, why)


def reset_state(new: GameState, why: Mapping[str, JSON] = EMPTY_DATA) -> None:
    """换掉整个游戏状态（读档、新周目、新游戏），经统一 World 路径原子执行 Reset 钩子"""
    _wr.run_reset_state(_reset_host, new, why)


def _resolve[*Ts, R](fn: HookOnly[*Ts, R], *args: *Ts) -> R:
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


type Trigger[D] = Callable[[ReadOnlyWorldView], D | None]
type ProtagonistTrigger[D] = Callable[[ReadOnlyWorldView, str], D | None]
_events: Sequence[str] = _event_table.active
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
    read_tables: tuple[str, ...] = (),
    read_clock: bool = False,
    read_actions: bool = False,
    read_roster: bool = False,
) -> Callable[[Callable[[D], Effects]], Event[D]]: ...


@overload
def event[D](
    name: str,
    trigger: ProtagonistTrigger[D],
    *,
    scope: Literal["per-protagonist"],
    order_key: Callable[[str], Any] | None = None,
    priority: int = 0,
    read_tables: tuple[str, ...] = (),
    read_clock: bool = False,
    read_actions: bool = False,
    read_roster: bool = False,
) -> Callable[[Callable[[D], Effects]], Event[D]]: ...


def event[D](
    name: str,
    trigger: Trigger[D] | ProtagonistTrigger[D],
    *,
    scope: EventScope = "global",
    order_key: Callable[[str], Any] | None = None,
    priority: int = 0,
    read_tables: tuple[str, ...] = (),
    read_clock: bool = False,
    read_actions: bool = False,
    read_roster: bool = False,
) -> Callable[[Callable[[D], Effects]], Event[D]]:
    """
    把函数登记为事件 name 的处理函数，trigger 接收 ReadOnlyWorldView 并返回数据（成立）或 None。
    静态 priority 越大越先结算，同优先级先后无保证；支持静态依赖声明。
    事件须遵守纯度契约：
    (a) 触发只读状态不抽随机数
    (b) 结算后不再交回同数据，否则抛 EventStillTrue
    (c) 处理只改状态，不写文件/存档/交互
    (d) 随机数只定结果大小，不定是否触发
    scope 为 "global" 或 "per-protagonist"，后者可配 order_key。
    """
    spec = EventSpec(
        name,
        scope,
        order_key,
        priority,
        trigger=cast(Callable[..., Any], trigger),
        read_tables=read_tables,
        read_clock=read_clock,
        read_actions=read_actions,
        read_roster=read_roster,
    )

    def register(fn: Callable[[D], Effects]) -> Event[D]:
        mod = fn.__module__
        raw_trig = cast(Callable[..., Any], trigger)
        _bodies[f"{name}.trigger"] = raw_trig
        _hook_only.add(f"{name}.trigger")
        _bodies[name] = fn
        _hook_only.add(name)
        _event_table.add(name, mod, spec)
        return Event(name)

    return register


def trigger[D](ev: Event[D]) -> HookOnly[*tuple[Any, ...], D | None]:
    """返回事件触发函数的钩子点句柄 "<事件名>.trigger" """
    return HookOnly(f"{ev.name}.trigger")


def _eval_trigger_check(
    spec: EventSpec, who: str | None, game: State
) -> tuple[object, set[Slot]]:
    hooked = (
        spec.trigger is None
        or f"{spec.name}.trigger" in _dispatch
        or _bodies.get(f"{spec.name}.trigger") is not spec.trigger
    )
    return _world_rt.eval_world_trigger(
        spec, who, game, _context.sub, _send if hooked else None
    )


def _trigger(name: str, game: GameState | WorldReader) -> object:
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
    if spec.scope == "per-protagonist" and not has_character(
        post_game, check_id[1]
    ):
        return True
    post_data, post_reads = _eval_trigger_check(spec, check_id[1], post_game)
    if post_data == data:
        raise EventStillTrue(f"{spec.name} for {data} is still true")
    _context.triggers.after_fire(
        check_id, spec, post_game, post_data, post_reads
    )
    return True


def _step() -> int:
    """
    每步按序结算一项：1) 成立的事件；2) 最早需收尾的角色（跑 end_action 并标记 end_settled）；
    3) 最早可行动的角色（选并开始新行动）；4) TimeElapse 到最早未收尾行动的 end_time。
    平手按角色键字典序，连续事件/收尾超过 CYCLE_LIMIT 抛 EventCycle。
    """
    before_clock = _context.state.clock
    _context.phase = "settle"
    if _fire_event() or _end_one():
        _context.unsettled += 1
        if _context.unsettled > CYCLE_LIMIT:
            raise EventCycle(
                f"两次行动开始或时间流逝之间结算了超过 {CYCLE_LIMIT} 步事件或收尾"
            )
        return before_clock
    _context.unsettled = 0
    game = _context.state
    ready_who = _context.scheduler.peek_ready_pick(game, _ends)
    if ready_who is not None:
        _context.phase = "pick"
        act = _world_rt.call_read_only(
            game, _context.sub, _resolve, pick_next_action, ready_who
        )
        _context.phase = "settle"
        if not isinstance(act, Action) or act.who != ready_who:
            raise RuntimeError(f"{ready_who}'s pick returned {act!r}")
        _context.current_action = act
        try:
            _apply_effects(_resolve(start_action, act), "action_start")
            _finish_no_end(ready_who)
        finally:
            _context.current_action = None
        return before_clock
    next_end = _context.scheduler.next_end(game, _ends)
    clamped_end = _world_rt.call_read_only(
        game, _context.sub, _resolve, clamp_time_elapse, game.clock, next_end
    )
    if type(clamped_end) is not int or not (
        game.clock <= clamped_end <= next_end
    ):
        raise RuntimeError(
            f"clamp_time_elapse returned {clamped_end!r}, "
            f"expected int in [{game.clock}, {next_end}]"
        )
    _world_rt.advance_clock(_context, clamped_end, _ends)
    _context.current_time_window = (game.clock, clamped_end)
    try:
        elapsed = _resolve(time_elapse, game.clock, clamped_end)
        _apply_effects(elapsed, "time_elapse")
    finally:
        _context.current_time_window = None
    return clamped_end


def _finish_no_end(who: str) -> None:
    done = finished_no_end(_context.state, who, _ends)
    if done is not None:
        _set_action(who, done)


def _end_one() -> bool:
    game = _context.state
    ready_who = _context.scheduler.peek_ready_end(game, _ends)
    if ready_who is None:
        return False
    act = world().action(ready_who)
    if act.status is not ActionStatus.INTERRUPTED:
        act = replace(act, status=ActionStatus.FINISHED)
    _context.current_action = act
    try:
        effects = _resolve(end_action, act)
        if world().has_character(ready_who):
            _set_action(ready_who, replace(act, end_settled=True))
        _apply_effects(effects, "action_end")
    finally:
        _context.current_action = None
    return True


def _activate_plugins(plugins: tuple[str, ...]) -> None:
    _hooks.load(plugins)
    _world_commit_hooks.load(plugins)
    _event_table.load(plugins)
    _seals.activate(plugins)
    _context.triggers.invalidate()
    _context.scheduler.invalidate()


def _require_idle(op: str) -> None:
    if _context.phase != "idle":
        raise RuntimeError(f"{op}() inside a step")
    if _lifecycle.in_transition:
        raise RuntimeError(f"{op}() inside a lifecycle callback")


def load(load_order: Sequence[ModuleType]) -> None:
    """定下插件模块的顺序（内核排第一），在一步或生命周期回调内调用时报错"""
    _require_idle("load")
    plugins = (__name__, *(m.__name__ for m in load_order))
    _seals.validate(plugins)
    _lifecycle.load(plugins, _activate_plugins)


def step() -> None:
    """走一步（见 _step），在一步或生命周期回调内调用时报错；步内异常直接向上抛出"""
    _require_idle("step")
    _world_rt.flush_if_idle(_context, _ends)
    before = _world_rt.begin_step(_context)
    w = before.world
    committed = False
    try:
        step_clock = _step()
        _world_rt.flush_direct_writes(_context, _ends, "direct")
        _context.sub = (
            0 if _context.state.clock != step_clock else _context.sub + 1
        )
        _world_rt.commit_step(w, _context.state, _context.sub)
        committed = True
    except _PickAborted:
        pass
    finally:
        if not committed:
            _cr.RUNTIME.clear_pending()
        _context.phase = "idle"
        _context.boundary = _context.state
    if committed:
        _cr.RUNTIME.after_step_commit()


def run(game: GameState, load_order: Sequence[ModuleType]) -> NoReturn:
    """定下插件顺序、换入初始状态，然后一直走下去，不返回"""
    load(load_order)
    reset_state(game)
    while True:
        step()
