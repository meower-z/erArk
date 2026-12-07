"""
gameplay_resolution 的工作集：旧的命令式代码经它读写 GameState 里的数据
=======================================================================
领域模块用 register 登记自己的键。代码用 get 读，用 put（整值替换）或 change（交给规则的一次操作）写。
写入记在当前的缓冲区里。同一缓冲区里之后的 get 读得到这些写入，GameState 本身不变。缓冲区有三种：
- 一步结算中（core.in_settlement）是这一步的缓冲区，kernel.ApplyEffects 的输入钩子 flush 把它换成效果。
- 玩家选择块里（player_pick.drafting）是选择的缓冲区。finish_pick 交回的写入与打断随定下的行动走，
  行动开始时 replay 把它们放进那一步的缓冲区。
- based_on(game) 里是以 game 为底的缓冲区（Reset 的每一步）。调用方把它的 effects() 套到结果上。
在别处写入或打断报 RuntimeError，干员选行动时也一样。
角色在 GameState.characters 里时，这个角色的键存在角色数据里；
不在时，键存在全局键 roster.offstage 里这个角色的一项下。
角色加入或离开花名册时，flush 把这个角色的数据搬过去，并同步丢弃待离开角色的打断。
缓冲区换成效果时只对本缓冲区停放、搬动或遗忘的角色用 same 比较新旧值。
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from Script.Kernel import core
from Script.Modules.gameplay_resolution.derived_registry import (
    DerivedRebuilder as DerivedRebuilder,
    derived_keys as derived_keys,
    rebuild_derived as rebuild_derived,
    register_derived as register_derived,
)
from Script.Modules.gameplay_resolution import (
    working_effects as _we,
    working_values as _wv,
)

same = _wv.same
_frozen = core.frozen

OFFSTAGE = "roster.offstage"
""" 不在 GameState.characters 里的角色的数据：角色键到持久化数据表 """
ROSTER_REVISION = "roster.active"
""" 在编成员变更时递增的缓冲区修订键名 """

type Fold = Callable[[core.JSON, str, core.JSON], core.JSON]
""" 规则的一次操作：(旧值, 操作名, 操作数) -> 新值 """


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
    """
    登记一个键并冻结默认值后存入。给了 fold 时这个键由规则拥有，只能 change。没有 fold 时只能 put
    Keyword arguments:
    key -- 键名，登记过的键或 roster.offstage 报 RuntimeError
    default -- 没有这一项时读到的值
    fold -- 规则的一次操作：(旧值, 操作名, 操作数) -> 新值
    direct_commit -- 为 True 时缓冲区直接提交折叠后的不可变值，无 fold 时报 RuntimeError
    """
    if key in _keys or key == OFFSTAGE:
        raise RuntimeError(f"{key} is registered twice")
    if direct_commit and fold is None:
        raise RuntimeError(f"{key} has no fold")
    _keys[key] = _Key(_frozen(default), fold, direct_commit)


def fold_all(key: str, old: core.JSON, ops: Sequence[core.JSON]) -> core.JSON:
    """
    把一串操作依次套到 old 上，每步当前值为 None 时按登记的默认值参与折叠，无变化时保持原值。规则与缓冲区都用它
    Keyword arguments:
    key -- 键名，登记时没有 fold 的键报 RuntimeError
    old -- 当前存的值
    ops -- (操作名, 操作数) 的序列
    Return arguments:
    JSON -- 新值
    """
    spec = _keys[key]
    if spec.fold is None:
        raise RuntimeError(f"{key} has no fold")
    value = old
    for op in ops:
        op_pair: Any = op
        name, operand = op_pair
        current = spec.default if value is None else value
        folded = spec.fold(current, name, operand)
        if folded is not current:
            value = folded
    return value


def apply_folded(game: core.GameState, change: core.Change) -> core.GameState:
    """
    规则套用缓冲区发出的 Change：commit 时校验旧值并直接写入，ops 时回退到 fold_all
    Keyword arguments:
    game -- 当前 GameState
    change -- 缓冲区或外部发出的 Change 效果
    Return arguments:
    core.GameState -- 更新后的 GameState
    """
    return _wv.apply_folded_change(game, change, fold_all)


def _stored(game: core.GameState, who: str | None, key: str) -> core.JSON:
    """直接从 GameState 读取全局、在编角色或离场角色的原始存值"""
    if who is None:
        return game.data.get(key)
    char = game.characters.get(who)
    if char is not None:
        return char.data.get(key)
    return _we.stored_offstage(game, OFFSTAGE, who, key)


@dataclass(slots=True)
class _Pending:
    raw: core.JSON
    value: core.JSON
    ops: list[tuple[str, core.JSON]] = field(default_factory=list)
    written: bool = False


@dataclass(slots=True)
class _Buffer:
    base: core.GameState | None
    pick: bool = False
    pending: dict[tuple[str | None, str], _Pending] = field(
        default_factory=dict
    )
    forgotten: list[str] = field(default_factory=list)
    roster_ops: dict[str, bool] = field(default_factory=dict)
    interrupts: dict[str, None] = field(default_factory=dict)
    acting: str | None = None
    revisions: dict[str, int] = field(default_factory=dict)

    def game(self) -> core.GameState:
        return core.read_state() if self.base is None else self.base

    def has_character(self, who: str) -> bool:
        staged = self.roster_ops.get(who)
        return (who in self.game().characters) if staged is None else staged

    def character_keys(self) -> Iterable[str]:
        return _wv.merged_character_keys(
            self.game().characters, self.roster_ops
        )

    def stage_character(self, who: str, joining: bool) -> None:
        if _wv.stage_roster_op(
            self.roster_ops, self.game().characters, who, joining
        ):
            self.revisions[ROSTER_REVISION] = (
                self.revisions.get(ROSTER_REVISION, 0) + 1
            )

    def read(self, who: str | None, key: str) -> core.JSON:
        pending = self.pending
        if pending:
            hit = pending.get((who, key))
            if hit is not None:
                return hit.value
        base = self.base
        return _stored(core.read_state() if base is None else base, who, key)

    def put(self, who: str | None, key: str, new: core.JSON) -> None:
        spec = _keys[key]
        if spec.fold is not None:
            raise RuntimeError(f"{key} changes only by its rule")
        frozen_new = _frozen(new)
        pending = self.pending
        hit = pending.get((who, key)) if pending else None
        raw = _stored(self.game(), who, key) if hit is None else hit.raw
        base = raw if hit is None else hit.value
        current = spec.default if base is None else base
        if _wv.same_fast(frozen_new, current):
            return
        if hit is None:
            hit = pending[(who, key)] = _Pending(raw, raw)
        hit.value = frozen_new
        hit.written = True
        self.revisions[key] = self.revisions.get(key, 0) + 1

    def change(
        self, who: str | None, key: str, op: str, operand: core.JSON
    ) -> None:
        spec = _keys[key]
        if spec.fold is None:
            raise RuntimeError(f"{key} has no fold")
        pending = self.pending
        hit = pending.get((who, key)) if pending else None
        raw = _stored(self.game(), who, key) if hit is None else hit.raw
        base = raw if hit is None else hit.value
        current = spec.default if base is None else base
        folded = spec.fold(current, op, operand)
        keeps_ops = self.pick or not spec.direct_commit
        unchanged = folded is current
        if unchanged and not keeps_ops:
            return
        if hit is None:
            hit = pending[(who, key)] = _Pending(raw, raw)
        if keeps_ops:
            hit.ops.append((op, operand))
        if unchanged:
            return
        hit.value = _frozen(folded)
        hit.written = True
        self.revisions[key] = self.revisions.get(key, 0) + 1

    def interrupt(self, who: str) -> None:
        self.interrupts[who] = None

    def carried(self) -> tuple[core.JSON, ...]:
        return _we.carried_entries(
            self.pending,
            self.roster_ops,
            self.forgotten,
            lambda key: _keys[key].fold is not None,
            _entry_changed,
        )

    def _check_eligible(self, cid: int) -> None:
        from Script.Modules.domains import roster

        pushed = _reading() is not self
        if pushed:
            _stack.append(self)
        try:
            roster.require_eligible(cid)
        finally:
            if pushed:
                _stack.remove(self)

    def _read_identity(self) -> core.JSON:
        from Script.Modules.domains import identity

        return self.read(None, identity.KEY)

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
            self._read_identity,
            self._check_eligible,
        )


_stack: list[_Buffer] = []
_step = _Buffer(None)
_EMPTY_PENDING_VALUES: Mapping[str | None, core.JSON] = MappingProxyType({})
_EMPTY_PENDING_ROSTER: Mapping[str, bool] = MappingProxyType({})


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


def revision(*keys: str) -> tuple[object, core.GameState, tuple[int, ...]]:
    """返回当前读取缓冲区的版本标识 (缓冲区, 基准 GameState, 各键累计写入次数)"""
    buffer = _stack[-1] if _stack else _step
    base = buffer.base
    game = core.read_state() if base is None else base
    revs = buffer.revisions
    if not revs:
        return (buffer, game, (0,) * len(keys))
    return (
        buffer,
        game,
        tuple(revs.get(k, 0) for k in keys),
    )


def get(
    who: str | None, key: str, game: core.GameState | None = None
) -> core.JSON:
    """读一项数据（game 缺省读当前缓冲区，不在花名册读 roster.offstage，缺失返回默认值）"""
    if game is None:
        buf = _stack[-1] if _stack else _step
        pending = buf.pending
        if pending:
            hit = pending.get((who, key))
            if hit is not None:
                val = hit.value
                return _defaults[key] if val is None else val
        base = buf.base
        game = core.read_state() if base is None else base
    if who is None:
        value = game.data.get(key)
    else:
        char = game.characters.get(who)
        if char is not None:
            value = char.data.get(key)
        else:
            value = _we.stored_offstage(game, OFFSTAGE, who, key)
    return _defaults[key] if value is None else value


def put(who: str | None, key: str, new: core.JSON) -> None:
    """冻结新值后整值替换一项数据写入当前缓冲区；新值与当前有效值在 O(1) 内相同时短路不写，规则拥有的键报 RuntimeError"""
    _active().put(who, key, new)


def change(who: str | None, key: str, op: str, operand: core.JSON) -> None:
    """给规则拥有的一项数据记一次操作，按 fold 更新并冻结写入当前缓冲区"""
    _active().change(who, key, op, operand)


def has_character(who: str, game: core.GameState | None = None) -> bool:
    """角色是否在 GameState.characters 里（含当前缓冲区暂存的进出变更）"""
    if game is not None:
        return who in game.characters
    return _reading().has_character(who)


def character_keys(game: core.GameState | None = None) -> Iterable[str]:
    """返回 GameState.characters 中当前可见的角色键（含当前缓冲区暂存的进出变更）"""
    if game is not None:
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
    if key not in buffer.revisions or not buffer.pending:
        return _EMPTY_PENDING_VALUES
    out = {
        who: hit.value
        for (who, pending_key), hit in buffer.pending.items()
        if pending_key == key and hit.written
    }
    return MappingProxyType(out) if out else _EMPTY_PENDING_VALUES


def pending_roster() -> Mapping[str, bool]:
    """只读返回当前读取缓冲区内暂存的角色进出名册快照（True 加入，False 离开）"""
    ops = _reading().roster_ops
    if not ops:
        return _EMPTY_PENDING_ROSTER
    return MappingProxyType({who: on for who, on in ops.items()})


def forget(cid: int) -> None:
    """记下从身份表移除的角色 id，换成效果时丢掉其停放在 roster.offstage 的数据"""
    _active().forgotten.append(str(cid))


@contextmanager
def based_on(game: core.GameState) -> Iterator[_Buffer]:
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


def _entry_changed(key: str, hit: _we.PendingEntry) -> bool:
    return _we.entry_changed(_defaults, key, hit)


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
    return (buffer.effects(effects),)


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
    """Reset 步骤用：把 roster.offstage 里在编角色数据搬入角色数据并丢弃无身份角色数据"""
    return _wv.reconcile_offstage(game, OFFSTAGE)
