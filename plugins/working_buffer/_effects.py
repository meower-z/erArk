"""
工作缓冲区的效果组装、打断去重、离场对齐与选择重放
==================================================
将缓冲区内暂存的键值写入、名册进出、离场遗忘与打断请求统一组装为内核效果，
编码/重放选择携带条目，并在 Reset 时按身份判定回调对齐离场表。
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Protocol, cast

from Script.Kernel import core, state as kernel_state
from plugins.working_buffer._values import (
    carried_roster_ops,
    ensure_empty_offstage,
    offstage_map,
    same_fast,
    settle_offstage,
)

EMPTY_PENDING_VALUES: Mapping[str | None, core.JSON] = MappingProxyType({})
EMPTY_PENDING_ROSTER: Mapping[str, bool] = MappingProxyType({})
_direct_rules: set[object] = set()


def direct_rule[F](fn: F) -> F:
    """标记规则函数等价于标准 apply_folded 直写语义，允许无钩子时直写实时 World"""
    _direct_rules.add(fn)
    return fn


def can_direct_commit(key: str) -> bool:
    """判断规则键是否无挂接钩子且规则本体已标记为标准直写语义"""
    return (
        not core.has_event_hooks(f"apply {key}")
        and core.rule_body(key) in _direct_rules
    )


def stored_offstage(
    game: core.GameState, offstage_key: str, who: str, key: str
) -> core.JSON:
    """从全局离场表读取离场角色的单个键，缺失时返回 None"""
    offstage: Any = game.data.get(offstage_key)
    if not offstage:
        return None
    entry = offstage.get(who)
    return None if entry is None else entry.get(key)


def stored_value(
    game: core.GameState, offstage_key: str, who: str | None, key: str
) -> core.JSON:
    """直接从 GameState 读取全局、在编角色或离场角色的原始存值"""
    if who is None:
        return game.data.get(key)
    char = game.characters.get(who)
    if char is not None:
        return char.data.get(key)
    return stored_offstage(game, offstage_key, who, key)


def pending_values_view(
    revisions: Mapping[str, int],
    pending: Mapping[tuple[str | None, str], "PendingEntry"],
    key: str,
) -> Mapping[str | None, core.JSON]:
    """构建指定键的只读待提交写入快照"""
    if key not in revisions or not pending:
        return EMPTY_PENDING_VALUES
    out = {
        who: hit.value
        for (who, pending_key), hit in pending.items()
        if pending_key == key and hit.written
    }
    return MappingProxyType(out) if out else EMPTY_PENDING_VALUES


def pending_roster_view(ops: Mapping[str, bool]) -> Mapping[str, bool]:
    """构建暂存角色进出名册的只读快照"""
    if not ops:
        return EMPTY_PENDING_ROSTER
    return MappingProxyType({who: on for who, on in ops.items()})


def entry_changed(
    defaults: Mapping[str, core.JSON], key: str, hit: "PendingEntry"
) -> bool:
    """O(1) 判断待提交条目相对基线逻辑值（缺失按默认值计）是否存在有效变化"""
    if not hit.written:
        return False
    baseline = defaults[key] if hit.raw is None else hit.raw
    return not same_fast(hit.value, baseline)


def buffer_has_effective_write(
    pending: Mapping[tuple[str | None, str], "PendingEntry"],
    roster_ops: Mapping[str, bool],
    forgotten: Sequence[str],
    defaults: Mapping[str, core.JSON],
) -> bool:
    """判断缓冲区是否存在实际写入、名册进出或离场遗忘，过滤净空写"""
    return bool(
        roster_ops
        or forgotten
        or any(
            entry_changed(defaults, key, hit)
            for (_, key), hit in pending.items()
        )
    )


class KeyTable[K: "KeySpec"](dict[str, K]):
    """同步维护键规格表与平铺默认值表，保证直接修改或 patch 键表时默认值表一致"""

    def __init__(self, defaults: dict[str, core.JSON]) -> None:
        super().__init__()
        self._defaults = defaults

    def __setitem__(self, key: str, value: K) -> None:
        super().__setitem__(key, value)
        self._defaults[key] = value.default

    def __delitem__(self, key: str) -> None:
        super().__delitem__(key)
        self._defaults.pop(key, None)

    def pop(self, key: str, *args: Any) -> Any:
        self._defaults.pop(key, None)
        return super().pop(key, *args)

    def popitem(self) -> tuple[str, K]:
        key, spec = super().popitem()
        self._defaults.pop(key, None)
        return key, spec

    def setdefault(self, key: str, default: Any = None) -> Any:
        if key not in self:
            super().__setitem__(key, default)
            self._defaults[key] = default.default
            return default
        return self[key]

    def clear(self) -> None:
        super().clear()
        self._defaults.clear()

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update(*args, **kwargs)
        self._defaults.clear()
        for key, spec in self.items():
            self._defaults[key] = spec.default

    def __ior__(self, other: Any) -> "KeyTable[K]":
        result = super().__ior__(other)
        self._defaults.clear()
        for key, spec in self.items():
            self._defaults[key] = spec.default
        return result


class PendingEntry(Protocol):
    """单个待提交写入条目的最小只读协议"""

    raw: core.JSON
    value: core.JSON
    ops: list[tuple[str, core.JSON]]
    written: bool


class KeySpec(Protocol):
    """已登记键规格的最小只读协议"""

    @property
    def default(self) -> core.JSON: ...

    @property
    def fold(self) -> object | None: ...

    @property
    def direct_commit(self) -> bool: ...


class ReplayTarget(Protocol):
    """接受选择重放写入与打断的缓冲区协议"""

    def has_character(self, who: str) -> bool: ...

    def stage_character(self, who: str, joining: bool) -> None: ...

    def stage_forget(self, who: str) -> None: ...

    def read(self, who: str | None, key: str) -> core.JSON: ...

    def put(self, who: str | None, key: str, new: core.JSON) -> None: ...

    def change(
        self, who: str | None, key: str, op: str, operand: core.JSON
    ) -> None: ...

    def interrupt(self, who: str) -> None: ...


def collect_interrupts(
    game: core.GameState,
    given: core.Effects,
    roster_ops: Mapping[str, bool],
    interrupts: Mapping[str, None],
    acting: str | None,
) -> tuple[core.Interrupt, ...]:
    """
    在 O(|given| + |interrupts|) 时间内把缓冲区暂存的打断过滤为内核 Interrupt 效果，保持排入顺序。
    不在 game.characters、本步移除（given 的 RemoveCharacter 或暂存离开）、等于 acting
    或已在 given 中出现过的角色一律丢弃
    Keyword arguments:
    game -- 基准 GameState
    given -- 本步已给出的效果
    roster_ops -- 缓冲区暂存的角色进出映射
    interrupts -- 缓冲区按排入顺序去重后的待打断角色键映射
    acting -- 本步正在开始行动的角色键，无则为 None
    Return arguments:
    tuple[core.Interrupt, ...] -- 补齐的打断效果元组
    """
    if not interrupts:
        return ()
    already: set[str] = set()
    removed: set[str] = set()
    for effect in given:
        if isinstance(effect, core.Interrupt):
            already.add(effect.who)
        elif isinstance(effect, core.RemoveCharacter):
            removed.add(effect.who)
    known = game.characters
    out: list[core.Interrupt] = []
    for who in interrupts:
        if (
            who not in known
            or who == acting
            or who in already
            or who in removed
            or roster_ops.get(who) is False
        ):
            continue
        out.append(core.Interrupt(who))
    return tuple(out)


def carried_entries(
    pending: Mapping[tuple[str | None, str], PendingEntry],
    roster_ops: Mapping[str, bool],
    forgotten: Sequence[str],
    has_fold: Callable[[str], bool],
    is_effective: Callable[[str, PendingEntry], bool],
) -> tuple[core.JSON, ...]:
    """
    把选择缓冲区里的键值写入、角色进出与离场遗忘编码为随行动携带的 JSON 条目元组；
    跳过与基线值在 O(1) 内等价的整值替换条目，避免携带无净变化的空写入
    Keyword arguments:
    pending -- (角色键或 None, 数据键) 到待提交写入条目的映射
    roster_ops -- 暂存的角色进出映射
    forgotten -- 本缓冲区记下的待遗忘角色键序列
    has_fold -- 判断键是否由规则拥有（有 fold）的回调
    is_effective -- 判断待提交条目相对基线是否存在有效变化的回调
    Return arguments:
    tuple[core.JSON, ...] -- 可冻结并随行动携带的条目元组
    """
    out: list[core.JSON] = []
    for (who, key), hit in pending.items():
        if not has_fold(key):
            if is_effective(key, hit):
                out.append(
                    {"who": who, "key": key, "old": hit.raw, "new": hit.value}
                )
        else:
            out.extend(
                {"who": who, "key": key, "op": op, "operand": operand}
                for op, operand in hit.ops
            )
    out.extend(carried_roster_ops(roster_ops))
    out.extend({"forget": who} for who in forgotten)
    return tuple(out)


def is_reverted_absent_put(hit: PendingEntry, spec: KeySpec) -> bool:
    """判断缺键普通 put 条目是否已写回默认值，无须向离场表或状态发效果"""
    return (
        spec.fold is None
        and hit.raw is None
        and same_fast(hit.value, spec.default)
    )


def build_effects(
    game: core.GameState,
    offstage_key: str,
    given: core.Effects,
    pending: Mapping[tuple[str | None, str], PendingEntry],
    roster_ops: Mapping[str, bool],
    forgotten: Iterable[str],
    interrupts: Mapping[str, None],
    acting: str | None,
    lookup_key: Callable[[str], KeySpec],
    read_identity: Callable[[], core.JSON] | None,
    check_eligible: Callable[[str], object] | None,
) -> core.Effects:
    """
    把缓冲区里的暂存写入、角色进出、离场遗忘与打断请求合并到 given 上，返回最终效果元组
    Keyword arguments:
    game -- 基准 GameState
    offstage_key -- 离场表在全局数据中的键名
    given -- 本步已给出的效果
    pending -- 待提交键值写入映射
    roster_ops -- 暂存角色进出映射
    forgotten -- 待遗忘角色键序列
    interrupts -- 按排入顺序去重后的待打断角色键映射
    acting -- 本步正在开始行动的角色键
    lookup_key -- 按键名查询已登记键规格的回调
    read_identity -- 读取当前身份表的回调；为 None 时默认保留离场数据
    check_eligible -- 校验待加入角色键资格的回调；为 None 时跳过校验
    Return arguments:
    core.Effects -- 合并后的完整效果元组
    """
    moved: set[str] = set()
    rewritten: core.Effects | list[core.Effect] = given
    offstage_change: core.Effect | None = None
    needs_offstage = bool(
        forgotten
        or roster_ops
        or any(
            isinstance(e, core.AddCharacter | core.RemoveCharacter)
            for e in given
        )
        or any(
            who is not None
            and hit.written
            and who not in game.characters
            and not is_reverted_absent_put(hit, lookup_key(key))
            for (who, key), hit in pending.items()
        )
    )
    if needs_offstage:
        pending_items = tuple(
            (who, key, hit.value)
            for (who, key), hit in pending.items()
            if hit.written and not is_reverted_absent_put(hit, lookup_key(key))
        )
        rewritten, moved, offstage_change = settle_offstage(
            game,
            offstage_key,
            given,
            roster_ops,
            pending_items,
            forgotten,
            read_identity,
            check_eligible,
        )
    elif not pending and not interrupts:
        return tuple(given)
    out: list[core.Effect] = []
    given_targets: set[tuple[str | None, str]] | None = None
    for (who, key), hit in pending.items():
        if who in moved or (who is not None and who not in game.characters):
            continue
        spec = lookup_key(key)
        baseline = (
            spec.default if spec.fold is None and hit.raw is None else hit.raw
        )
        if same_fast(hit.value, baseline):
            if not given:
                continue
            if given_targets is None:
                given_targets = {
                    (e.who, e.key)
                    for e in given
                    if isinstance(e, core.StateChange | core.Change)
                }
            if (who, key) not in given_targets:
                continue
        if spec.fold is None:
            if hit.written:
                out.append(core.StateChange(who, key, hit.raw, hit.value))
        elif spec.direct_commit:
            if hit.written:
                out.append(
                    core.Change(who, key, "commit", (hit.raw, hit.value))
                )
        else:
            out.append(core.Change(who, key, "ops", tuple(hit.ops)))
    if offstage_change is not None:
        out.append(offstage_change)
    extra_interrupts = collect_interrupts(
        game, given, roster_ops, interrupts, acting
    )
    if extra_interrupts:
        out.extend(extra_interrupts)
    if not out and rewritten is given:
        return tuple(given)
    return (*rewritten, *out)


def replay_carried(
    buffer: ReplayTarget,
    carried: Sequence[core.JSON],
    interrupts: Sequence[str] = (),
) -> None:
    """
    行动开始时把选择里的写入、角色进出、遗忘与打断重放到目标缓冲区，基线不符时报 RuntimeError
    Keyword arguments:
    buffer -- 当前活跃的工作集缓冲区
    carried -- 选择期间编码的写入、进出与遗忘条目序列
    interrupts -- 选择期间暂存的打断角色键序列
    """
    for item in carried:
        entry = cast(Mapping[str, core.JSON], item)
        if "join" in entry:
            who = str(entry["join"])
            if buffer.has_character(who):
                raise RuntimeError(f"{who} join does not follow the pick")
            buffer.stage_character(who, True)
            continue
        if "leave" in entry:
            who = str(entry["leave"])
            if not buffer.has_character(who):
                raise RuntimeError(f"{who} leave does not follow the pick")
            buffer.stage_character(who, False)
            continue
        if "forget" in entry:
            buffer.stage_forget(str(entry["forget"]))
            continue
        who, key = cast(str | None, entry["who"]), str(entry["key"])
        if "op" in entry:
            buffer.change(who, key, str(entry["op"]), entry["operand"])
            continue
        if buffer.read(who, key) != entry["old"]:
            raise RuntimeError(f"{key} of {who} does not follow the pick")
        buffer.put(who, key, entry["new"])
    for who in interrupts:
        buffer.interrupt(str(who))


def reconcile_offstage(
    game: core.GameState,
    offstage_key: str,
    has_identity: Callable[[str, core.GameState], bool] | None = None,
) -> core.GameState:
    """
    Reset 用：把离场表里已在编的角色数据搬入角色数据，并按身份回调保留或丢弃其余离场项；
    未登记身份回调时默认保留全部未在编离场项
    Keyword arguments:
    game -- 待对齐的 GameState
    offstage_key -- 离场表在全局数据中的键名
    has_identity -- 判断离场角色是否仍具身份的回调，缺省为 None
    Return arguments:
    core.GameState -- 对齐后的 GameState
    """
    stored = core.value(game, None, offstage_key)
    raw = offstage_map(stored)
    if not raw:
        return ensure_empty_offstage(game, offstage_key, stored)
    batch = core.StateBatch(game)
    offstage_mut = kernel_state.MapBatch()
    for who, data in raw.items():
        if who in game.characters:
            held = game.characters[who].data
            if set(held) & set(data):
                raise RuntimeError(f"{who}'s data is in two places")
            for key, value in data.items():
                batch.set_value(who, key, value)
        elif has_identity is None or has_identity(who, game):
            offstage_mut[who] = data
    batch.set_value(None, offstage_key, offstage_mut.finish())
    return batch.finish()
