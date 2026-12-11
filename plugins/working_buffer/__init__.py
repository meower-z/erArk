"""
事务工作缓冲区插件
==================
在纯函数内核与持久化数据结构之上提供工作段内的命令式状态缓冲读写、增量暂态快照与提交效果折算；
离场资格校验与身份表判定通过通用策略钩子由外部领域按需注册，本身不依赖任何业务模块。
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from plugins.working_buffer import (
    _effects as _we,
    _snapshot as _ws,
    _values as _wv,
    _world_live as _wl,
)

type StateView = core.GameState | core.ReadOnlyWorldView | core.World

same = _wv.same
_frozen = core.frozen

OFFSTAGE = "roster.offstage"
""" 不在 GameState.characters 里的角色的数据：角色键到持久化数据表 """
ROSTER_REVISION = "roster.active"
""" 在编成员变更时递增的缓冲区修订键名 """

type Fold = Callable[[core.JSON, str, core.JSON], core.JSON]
""" 规则的一次操作：(旧值, 操作名, 操作数) -> 新值 """
type EligibilityGuard = Callable[[str], None]
""" 校验待加入角色键的资格钩子 """
type IdentityReader = Callable[
    [Callable[[str | None, str], core.JSON]], core.JSON
]
""" 通过缓冲读回调获取当前身份映射的钩子 """
type IdentityChecker = Callable[[str, core.GameState], bool]
""" 判断离场角色键在给定状态中是否仍具身份的钩子 """

_eligibility_guard: EligibilityGuard | None = None
_read_identity: IdentityReader | None = None
_has_identity: IdentityChecker | None = None


def set_eligibility_guard(guard: EligibilityGuard | None) -> None:
    """登记或清空待加入名册角色的资格校验钩子；为 None 时不做额外校验"""
    global _eligibility_guard
    _eligibility_guard = guard


def set_identity_hooks(
    *,
    read_identity: IdentityReader | None = None,
    has_identity: IdentityChecker | None = None,
) -> None:
    """登记或清空离场数据停放与对齐所需的身份表读写钩子"""
    global _read_identity, _has_identity
    _read_identity = read_identity
    _has_identity = has_identity


def identity_checker() -> IdentityChecker | None:
    """返回当前登记的离场身份判定钩子，未登记时返回 None"""
    return _has_identity


@dataclass(frozen=True, slots=True)
class _Key:
    default: core.JSON
    fold: Fold | None
    direct_commit: bool = False


_defaults: dict[str, core.JSON] = {}
""" 平铺的键默认值表，与 _keys 同步维护以消除读路径二次属性访问 """
_keys: dict[str, _Key] = _we.KeyTable(_defaults)


def register(
    key: str,
    default: core.JSON,
    fold: Fold | None = None,
    *,
    direct_commit: bool = False,
) -> None:
    """登记键并冻结默认值；给 fold 时只能 change，否则只能 put；重复登记或无 fold 开 direct_commit 报 RuntimeError"""
    if key in _keys or key == OFFSTAGE:
        raise RuntimeError(f"{key} is registered twice")
    if direct_commit and fold is None:
        raise RuntimeError(f"{key} has no fold")
    _keys[key] = _Key(_frozen(default), fold, direct_commit)


def fold_all(key: str, old: core.JSON, ops: Sequence[core.JSON]) -> core.JSON:
    """把一串 (操作名, 操作数) 依次折叠到 old 上，当前值为 None 时按登记默认值参与折叠，返回新值"""
    spec = _keys[key]
    if spec.fold is None:
        raise RuntimeError(f"{key} has no fold")
    value = old
    for op in ops:
        name, operand = cast(tuple[str, core.JSON], op)
        current = spec.default if value is None else value
        folded = spec.fold(current, name, operand)
        if not kernel_state.same_map(folded, current):
            value = folded
    return value


direct_rule = _we.direct_rule


@direct_rule
def apply_folded(game: core.GameState, change: core.Change) -> core.GameState:
    """规则套用缓冲区发出的 Change：commit 校验旧值直写，ops 回退到 fold_all，返回更新后的 GameState"""
    return _wv.apply_folded_change(game, change, fold_all)


_Pending = _ws.Pending


def _is_live_read(buf: "_Buffer") -> bool:
    return (
        buf is _step
        and not _stack
        and not core.has_read_view()
        and core.world_read_view() is None
        and not (buf.pending or buf.roster_ops or buf.forgotten)
    )


def _is_live_write(buf: "_Buffer") -> bool:
    return (
        buf is _step
        and not _stack
        and not (buf.pending or buf.roster_ops or buf.forgotten)
        and not core.has_event_hooks(core.apply_effects.name, __name__)
        and core.world().journal.mark_depth > 0
    )


@dataclass(slots=True)
class _Buffer:
    base: StateView | None
    pick: bool = False
    pending: dict[tuple[str | None, str], _ws.Pending] = field(
        default_factory=dict
    )
    forgotten: list[str] = field(default_factory=list)
    roster_ops: dict[str, bool] = field(default_factory=dict)
    interrupts: dict[str, None] = field(default_factory=dict)
    acting: str | None = None
    revisions: dict[str, int] = field(default_factory=dict)
    _snap: _ws.SnapshotCache = field(default_factory=_ws.SnapshotCache)
    live: _wl.LiveTracker = field(default_factory=_wl.LiveTracker)

    def _world_reader(self) -> core.WorldReader | None:
        if isinstance(self.base, core.WorldReader):
            return self.base
        if self.base is not None:
            return None
        if self is _step and not _stack:
            if (wv := core.world_read_view()) is not None:
                return wv
            if not core.has_read_view():
                return core.world()
        return None

    def game(self) -> core.GameState:
        if self.base is not None:
            return (
                cast(Any, self.base).snapshot()
                if isinstance(self.base, core.WorldReader)
                else self.base
            )
        return core.read_state() if core.has_read_view() else core.live_state()

    def snapshot(self) -> core.GameState:
        """返回叠加本缓冲区暂存写入与名册变更并经内核同步派生索引后的不可变 GameState"""
        if _is_live_read(self):
            return core.live_state()
        return _ws.snapshot(self, OFFSTAGE, _is_reverted_put)

    def has_character(self, who: str) -> bool:
        staged = self.roster_ops.get(who)
        if staged is not None:
            return staged
        if (reader := self._world_reader()) is not None:
            return cast(Any, reader).has_character(who)
        return who in self.game().characters

    def character_keys(self) -> Iterable[str]:
        if not self.roster_ops and (reader := self._world_reader()) is not None:
            return cast(Any, reader).character_keys()
        return _wv.merged_character_keys(
            self.game().characters, self.roster_ops
        )

    def stage_character(self, who: str, joining: bool) -> None:
        if _is_live_write(self):
            self.live.stage_character(
                OFFSTAGE,
                ROSTER_REVISION,
                who,
                joining,
                self.revisions,
                _read_identity,
                _eligibility_guard,
            )
            return
        _ws.demote_live_buffer(self, OFFSTAGE, _keys, _frozen)
        if _wv.stage_roster_op(
            self.roster_ops, self.game().characters, who, joining
        ):
            self.revisions[ROSTER_REVISION] = (
                self.revisions.get(ROSTER_REVISION, 0) + 1
            )
            self._snap.mark_roster(who)

    def stage_forget(self, who: str) -> None:
        if _is_live_write(self):
            self.live.stage_forget(OFFSTAGE, who)
            return
        _ws.demote_live_buffer(self, OFFSTAGE, _keys, _frozen)
        self.forgotten.append(who)

    def read(self, who: str | None, key: str) -> core.JSON:
        if self.pending and (hit := self.pending.get((who, key))) is not None:
            return hit.value
        if (reader := self._world_reader()) is not None:
            return _wl.world_stored_value(reader, OFFSTAGE, who, key)
        return _we.stored_value(self.game(), OFFSTAGE, who, key)

    def put(self, who: str | None, key: str, new: core.JSON) -> None:
        spec = _keys[key]
        if spec.fold is not None:
            raise RuntimeError(f"{key} changes only by its rule")
        frozen_new = _frozen(new)
        if _is_live_write(self):
            self.live.put(OFFSTAGE, spec, who, key, frozen_new, self.revisions)
            return
        _ws.stage_put_on(
            self, OFFSTAGE, _keys, spec, who, key, frozen_new, _frozen
        )

    def change(
        self, who: str | None, key: str, op: str, operand: core.JSON
    ) -> None:
        spec = _keys[key]
        if spec.fold is None:
            raise RuntimeError(f"{key} has no fold")
        if (
            spec.direct_commit
            and _we.can_direct_commit(key)
            and _is_live_write(self)
        ):
            self.live.change(
                OFFSTAGE, spec, who, key, op, operand, self.revisions
            )
            return
        _ws.stage_change_on(
            self, OFFSTAGE, _keys, spec, who, key, op, operand, _frozen
        )

    def interrupt(self, who: str) -> None:
        self.interrupts[who] = None

    def carried(self) -> tuple[core.JSON, ...]:
        return _we.carried_entries(
            self.pending,
            self.roster_ops,
            self.forgotten,
            lambda key: _keys[key].fold is not None,
            lambda key, hit: _we.entry_changed(_defaults, key, hit),
        )

    def _check_eligible(self, who: str) -> None:
        guard = _eligibility_guard
        if guard is None:
            return
        pushed = _reading() is not self
        if pushed:
            _stack.append(self)
        try:
            guard(who)
        finally:
            if pushed:
                _stack.remove(self)

    def _identity_for_buffer(self) -> core.JSON:
        return None if _read_identity is None else _read_identity(self.read)

    def effects(self, given: core.Effects = ()) -> core.Effects:
        return _we.build_effects(
            self.game(),
            OFFSTAGE,
            given,
            self.pending,
            self.roster_ops,
            self.forgotten,
            self.interrupts,
            self.acting,
            lambda key: _keys[key],
            None if _read_identity is None else self._identity_for_buffer,
            None if _eligibility_guard is None else self._check_eligible,
        )


_stack: list[_Buffer] = []
_step = _Buffer(None)


def active() -> bool:
    """当前是否处于可写 GameState 数据的步、挑选或缓冲区内"""
    return bool(_stack) or core.in_settlement()


def _active() -> _Buffer:
    if _stack:
        return _stack[-1]
    if core.in_settlement():
        return _step
    raise RuntimeError(
        "GameState data is written outside a step, a pick or a Reset"
    )


def _reading() -> _Buffer:
    if _stack:
        return _stack[-1]
    return _step


def revision(*keys: str) -> tuple[object, StateView, tuple[int, ...]]:
    """返回当前读取缓冲区的版本标识 (缓冲区, 基准状态, 各键累计写入次数)"""
    buffer = _stack[-1] if _stack else _step
    base = buffer.base
    game: StateView = core.read_state() if base is None else base
    revs = buffer.revisions
    if not revs:
        return (buffer, game, (0,) * len(keys))
    return (buffer, game, tuple(revs.get(k, 0) for k in keys))


def snapshot() -> core.GameState:
    """返回当前读取缓冲区对应的不可变 GameState 快照（洁净时 O(1) 原样返回底层状态）"""
    return _reading().snapshot()


def is_live_path() -> bool:
    """当前是否处于无草稿/离线覆盖层、无旧式暂存且非传统触发器读追踪的实时 World 路径"""
    return _is_live_read(_step)


def get(who: str | None, key: str, game: StateView | None = None) -> core.JSON:
    """读一项数据（game 缺省读当前缓冲区或实时 World，不在花名册读 roster.offstage，缺失返回默认值）"""
    if game is None:
        value = _reading().read(who, key)
    elif isinstance(game, core.WorldReader):
        value = _wl.world_stored_value(game, OFFSTAGE, who, key)
    else:
        value = _we.stored_value(game, OFFSTAGE, who, key)
    return _defaults[key] if value is None else value


def get_field(
    who: str | None,
    key: str,
    field: str,
    default: core.JSON,
    game: StateView | None = None,
) -> core.JSON:
    """读取结构体表的单个字段（实时 World / 只读视图走列式直读，缺失或离场回退整表默认值）"""
    return _ws.read_struct_field(
        _reading(), OFFSTAGE, who, key, field, default, game, get
    )


def put(who: str | None, key: str, new: core.JSON) -> None:
    """冻结新值后整值替换一项数据写入当前缓冲区；新值与当前有效值在 O(1) 内相同时短路不写，规则拥有的键报 RuntimeError"""
    _active().put(who, key, new)


def change(who: str | None, key: str, op: str, operand: core.JSON) -> None:
    """给规则拥有的一项数据记一次操作，按 fold 更新并冻结写入当前缓冲区"""
    _active().change(who, key, op, operand)


def has_character(who: str, game: StateView | None = None) -> bool:
    """角色是否在 GameState.characters 里（含当前缓冲区暂存的进出变更）"""
    if game is not None:
        if isinstance(game, core.WorldReader):
            return cast(Any, game).has_character(who)
        return who in game.characters
    return _reading().has_character(who)


def character_keys(game: StateView | None = None) -> Iterable[str]:
    """返回 GameState.characters 中当前可见的角色键（含当前缓冲区暂存的进出变更）"""
    if game is not None:
        if isinstance(game, core.WorldReader):
            return cast(Any, game).character_keys()
        return game.characters
    return _reading().character_keys()


def add_character(who: str) -> None:
    """在当前缓冲区暂存角色加入，套用效果时生成 AddCharacter"""
    _active().stage_character(who, True)


def remove_character(who: str) -> None:
    """在当前缓冲区暂存角色离开，套用效果时生成 RemoveCharacter 并停放数据"""
    _active().stage_character(who, False)


def interrupt(who: int | str) -> None:
    """在当前活跃缓冲区按 O(1) 去重暂存打断请求，套用效果时由本步统一发出 Interrupt"""
    _active().interrupt(str(who))


def pending_interrupts() -> tuple[str, ...]:
    """只读返回当前读取缓冲区内待提交打断的角色键元组（按排入顺序去重）"""
    staged = _reading().interrupts
    return tuple(staged) if staged else ()


def pending_values(key: str) -> Mapping[str | None, core.JSON]:
    """只读返回当前读取缓冲区内指定键的待提交写入快照（角色键或 None -> 新值）"""
    buffer = _reading()
    return buffer.live.pending_values(buffer.revisions, buffer.pending, key)


def pending_roster() -> Mapping[str, bool]:
    """只读返回当前读取缓冲区内暂存的角色进出名册快照（True 加入，False 离开）"""
    buffer = _reading()
    return buffer.live.pending_roster(buffer.roster_ops)


def forget(cid: int) -> None:
    """记下从身份表移除的角色 id，换成效果时丢掉其停放在 roster.offstage 的数据"""
    _active().stage_forget(str(cid))


@contextmanager
def based_on(game: StateView) -> Iterator[_Buffer]:
    """以 game 为底开一个缓冲区，with 块内读写均对着它，调用方用 effects() 取效果"""
    buffer = _Buffer(game)
    _stack.append(buffer)
    try:
        yield buffer
    finally:
        _stack.remove(buffer)


def picking() -> bool:
    """存在打开的玩家选择缓冲区时为 True"""
    return any(buffer.pick for buffer in _stack)


def open_pick() -> _Buffer:
    """开玩家选择的缓冲区，选择结束时交给 close_pick"""
    buffer = _Buffer(None, pick=True)
    _stack.append(buffer)
    return buffer


def _is_reverted_put(key: str, hit: _we.PendingEntry) -> bool:
    return _we.is_reverted_absent_put(hit, _keys[key])


def has_effective_write(buffer: _Buffer) -> bool:
    """判断缓冲区是否存在实际写入、名册进出或离场遗忘，净空写返回 False"""
    return _we.buffer_has_effective_write(
        buffer.pending, buffer.roster_ops, buffer.forgotten, _defaults
    )


def finish_pick(
    buffer: _Buffer,
) -> tuple[tuple[core.JSON, ...], tuple[str, ...]]:
    """关上选择的缓冲区并返回 (随行动携带的写入元组, 去重保序的打断角色键元组)；已被丢掉时返回空"""
    if buffer not in _stack:
        return ((), ())
    _stack.remove(buffer)
    return (buffer.carried(), tuple(buffer.interrupts))


def close_pick(buffer: _Buffer) -> tuple[core.JSON, ...]:
    """关上选择的缓冲区并返回随行动携带的写入、角色进出与遗忘条目；已被丢掉时返回空元组"""
    return finish_pick(buffer)[0]


def replay(
    carried: Sequence[core.JSON], interrupts: Sequence[str] = ()
) -> None:
    """行动开始时把选择里的写入、角色进出、遗忘与打断重放到当前缓冲区，基线不符时报 RuntimeError"""
    _we.replay_carried(_active(), carried, interrupts)


def _clear() -> None:
    global _step
    _step = _Buffer(None)


@core.input_hook(core.start_action)
def note_actor(act: core.Action) -> tuple[core.Action]:
    """记下正在开始行动的角色：这一步里给该角色排入的打断作废"""
    _active().acting = act.who
    return (act,)


@core.input_hook(core.apply_effects)
def flush(effects: core.Effects) -> tuple[core.Effects]:
    """每步唯一一次套用效果之前，把缓冲区里的写入、角色进出与打断换成效果并搬动离场数据"""
    buffer = _step
    _clear()
    return (_ws.flush_step_buffer(buffer, OFFSTAGE, effects, _keys, _frozen),)


@core.input_hook(core.step_failed)
def drop_on_failure() -> tuple[()]:
    """一步出错时（kernel.StepFailed）丢掉这一步缓冲区里的写入"""
    _clear()
    return ()


@core.output_hook(core.reset)
def drop_on_reset(game: core.GameState) -> core.GameState:
    """换了 GameState 后（kernel.Reset 输出钩子）丢掉这一步与玩家选择的缓冲区并原样返回"""
    _clear()
    _stack[:] = [buffer for buffer in _stack if not buffer.pick]
    return game


def reconcile(game: core.GameState) -> core.GameState:
    """Reset 步骤用：把 roster.offstage 里在编角色数据搬入角色数据并按身份钩子处理离场项"""
    return _we.reconcile_offstage(game, OFFSTAGE, _has_identity)
