"""
工作缓冲区的增量暂态快照引擎
============================
将缓冲区暂存的名册进出、键值写入与离场遗忘增量叠加到不可变 GameState 上，
并经内核统一入口 core.sync_snapshot 同步全部已载入的 @core.on_commit 派生索引。
洁净缓冲区 O(1) 原样返回底层状态，未变脏的已缓存缓冲区 O(1) 复用暂态快照。
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol, cast

from Script.Kernel import core, read_track, state as kernel_state
from plugins.working_buffer._effects import KeySpec, PendingEntry, stored_value
from plugins.working_buffer._values import same_fast


@dataclass(slots=True)
class Pending:
    """工作缓冲区单个待提交写入条目"""

    raw: core.JSON
    value: core.JSON
    ops: list[tuple[str, core.JSON]] = field(default_factory=list)
    written: bool = False


def stage_put(
    game: core.GameState,
    offstage_key: str,
    pending: dict[tuple[str | None, str], Pending],
    revisions: dict[str, int],
    snap: "SnapshotCache",
    spec: KeySpec,
    who: str | None,
    key: str,
    frozen_new: core.JSON,
) -> None:
    """在覆盖层缓冲区内暂存一次整值写入并同步修订与脏键集合"""
    hit = pending.get((who, key)) if pending else None
    raw = stored_value(game, offstage_key, who, key) if hit is None else hit.raw
    base = raw if hit is None else hit.value
    if same_fast(frozen_new, spec.default if base is None else base):
        return
    if hit is None:
        hit = pending[(who, key)] = Pending(raw, raw)
    hit.value = frozen_new
    hit.written = True
    revisions[key] = revisions.get(key, 0) + 1
    snap.mark_key((who, key))


def stage_change(
    game: core.GameState,
    offstage_key: str,
    pending: dict[tuple[str | None, str], Pending],
    revisions: dict[str, int],
    snap: "SnapshotCache",
    spec: KeySpec,
    pick: bool,
    who: str | None,
    key: str,
    op: str,
    operand: core.JSON,
    freeze_fn: Callable[[core.JSON], core.JSON],
) -> None:
    """在覆盖层缓冲区内暂存一次规则折叠操作并同步修订与脏键集合"""
    fold = cast(Callable[[core.JSON, str, core.JSON], core.JSON], spec.fold)
    hit = pending.get((who, key)) if pending else None
    raw = stored_value(game, offstage_key, who, key) if hit is None else hit.raw
    base = raw if hit is None else hit.value
    current = spec.default if base is None else base
    folded = fold(current, op, operand)
    keeps_ops = pick or not spec.direct_commit
    unchanged = kernel_state.same_map(folded, current)
    if unchanged and not keeps_ops:
        return
    if hit is None:
        hit = pending[(who, key)] = Pending(raw, raw)
    if keeps_ops:
        hit.ops.append((op, operand))
    if unchanged:
        return
    hit.value = freeze_fn(folded)
    hit.written = True
    revisions[key] = revisions.get(key, 0) + 1
    snap.mark_key((who, key))


@dataclass(slots=True)
class SnapshotCache:
    """缓冲区独占的暂态快照缓存与增量脏集"""

    base: core.GameState | None = None
    state: core.GameState | None = None
    dirty_keys: set[tuple[str | None, str]] = field(default_factory=set)
    dirty_roster: set[str] = field(default_factory=set)
    forgotten_len: int = 0

    def mark_key(self, pair: tuple[str | None, str]) -> None:
        """记录发生写入的 (角色键或 None, 数据键)"""
        self.dirty_keys.add(pair)

    def mark_roster(self, who: str) -> None:
        """记录可见性发生变更的角色键"""
        self.dirty_roster.add(who)


class SnapshotBuffer(Protocol):
    """增量快照引擎读取并更新快照缓存字段的最小缓冲区协议"""

    @property
    def pending(self) -> Mapping[tuple[str | None, str], PendingEntry]: ...

    @property
    def forgotten(self) -> Sequence[str]: ...

    @property
    def roster_ops(self) -> Mapping[str, bool]: ...

    _snap: SnapshotCache

    def game(self) -> core.GameState: ...

    def has_character(self, who: str) -> bool: ...


def snapshot(
    buf: SnapshotBuffer,
    offstage_key: str,
    is_reverted: Callable[[str, PendingEntry], bool],
) -> core.GameState:
    """返回缓冲区暂态不可变快照；无写入与缓存时 O(1) 原样返回底层状态以保留读追踪"""
    cache = buf._snap
    if (
        cache.state is None
        and not cache.dirty_keys
        and not cache.dirty_roster
        and not buf.roster_ops
        and not buf.forgotten
    ):
        return buf.game()
    return advance_snapshot(buf, offstage_key, is_reverted)


def advance_snapshot(
    buf: SnapshotBuffer,
    offstage_key: str,
    is_reverted: Callable[[str, PendingEntry], bool],
) -> core.GameState:
    """按缓冲区脏集增量推进暂态不可变 GameState，并经 core.sync_snapshot 同步派生索引"""
    cache = buf._snap
    raw_base = read_track.unwrap_game(buf.game())
    prev = cache.state
    forgotten_len = len(buf.forgotten)
    if (
        prev is not None
        and raw_base is cache.base
        and not cache.dirty_keys
        and not cache.dirty_roster
        and forgotten_len == cache.forgotten_len
    ):
        return prev

    forgotten_set = frozenset(buf.forgotten)
    incremental = (
        prev is not None
        and raw_base is cache.base
        and forgotten_len >= cache.forgotten_len
    )
    if incremental:
        assert prev is not None
        rejoin_forgotten = bool(forgotten_set) and any(
            buf.has_character(who) and who not in prev.characters
            for who in cache.dirty_roster
        )
        has_reverted_put = any(
            (hit := buf.pending.get(pair)) is not None
            and hit.written
            and is_reverted(pair[1], hit)
            for pair in cache.dirty_keys
        )
        if rejoin_forgotten or has_reverted_put:
            incremental = False

    if incremental:
        assert prev is not None
        roster_candidates: Iterable[str] = cache.dirty_roster
        key_candidates: Iterable[tuple[str | None, str]] = cache.dirty_keys
        new_forgotten: Iterable[str] = buf.forgotten[cache.forgotten_len :]
    else:
        prev = raw_base
        roster_candidates = buf.roster_ops
        key_candidates = buf.pending
        new_forgotten = buf.forgotten

    chars_mut = prev.characters.mutate()
    chars_dirty = False
    raw_off = prev.data.get(offstage_key)
    off_base: core.StateData = (
        cast(core.StateData, raw_off)
        if isinstance(raw_off, Mapping)
        else kernel_state.EMPTY_DATA
    )
    off_batch: kernel_state.MapBatch | None = None
    off_dirty = False
    data_batch: kernel_state.MapBatch | None = None
    data_dirty = False
    changed_slots: set[read_track.Slot] = set()
    roster_touched: set[str] = set()

    def ensure_off_batch() -> kernel_state.MapBatch:
        nonlocal off_batch
        if off_batch is None:
            off_batch = kernel_state.MapBatch(off_base)
        return off_batch

    def ensure_data_batch() -> kernel_state.MapBatch:
        nonlocal data_batch
        if data_batch is None:
            data_batch = kernel_state.MapBatch(prev.data)
        return data_batch

    for who in roster_candidates:
        present = buf.has_character(who)
        in_prev = who in chars_mut
        if present and not in_prev:
            parked: core.JSON = None
            if off_batch is not None:
                if who in off_batch:
                    parked = off_batch.pop(who, None)
                    off_dirty = True
            elif who in off_base:
                parked = ensure_off_batch().pop(who, None)
                off_dirty = True
            char_data = (
                kernel_state.frozen_data(cast(Mapping[str, core.JSON], parked))
                if isinstance(parked, Mapping)
                else kernel_state.EMPTY_DATA
            )
            base_char = raw_base.characters.get(who)
            act = (
                base_char.action
                if base_char is not None
                else core.Action(
                    who,
                    core.idle.name,
                    None,
                    prev.clock,
                    0,
                    status=core.ActionStatus.FINISHED,
                    interrupted_at=None,
                    end_settled=True,
                )
            )
            chars_mut[who] = core.Character(action=act, data=char_data)
            chars_dirty = True
            roster_touched.add(who)
        elif not present and in_prev:
            old_char = chars_mut[who]
            del chars_mut[who]
            chars_dirty = True
            if who not in forgotten_set:
                ensure_off_batch()[who] = old_char.data
                off_dirty = True
            roster_touched.add(who)

    for pair in key_candidates:
        hit = buf.pending.get(pair)
        if hit is None or not hit.written:
            continue
        who, key = pair
        if is_reverted(key, hit):
            continue
        if who is None:
            ensure_data_batch()[key] = hit.value
            data_dirty = True
            changed_slots.add(("g", key))
        elif who in chars_mut:
            ch = chars_mut[who]
            chars_mut[who] = replace(
                ch, data=kernel_state.map_set(ch.data, key, hit.value)
            )
            chars_dirty = True
            changed_slots.add(("c", who, key))
        elif who not in forgotten_set:
            ob = ensure_off_batch()
            existing = ob.get(who)
            base_rec = (
                cast(Mapping[str, core.JSON], existing)
                if isinstance(existing, Mapping)
                else kernel_state.EMPTY_DATA
            )
            ob[who] = kernel_state.map_set(base_rec, key, hit.value)
            off_dirty = True

    for who in new_forgotten:
        if off_batch is not None:
            if who in off_batch:
                off_batch.pop(who, None)
                off_dirty = True
        elif who in off_base:
            ensure_off_batch().pop(who, None)
            off_dirty = True

    if off_dirty and off_batch is not None:
        ensure_data_batch()[offstage_key] = off_batch.finish()
        data_dirty = True
        changed_slots.add(("g", offstage_key))

    if not chars_dirty and not data_dirty:
        synced = prev
    else:
        new_chars = chars_mut.finish() if chars_dirty else prev.characters
        new_data = (
            data_batch.finish()
            if data_dirty and data_batch is not None
            else prev.data
        )
        raw_after = replace(prev, characters=new_chars, data=new_data)
        synced = core.sync_snapshot(
            prev, raw_after, changed_slots, roster_touched
        )

    cache.base = raw_base
    cache.state = synced
    cache.dirty_keys.clear()
    cache.dirty_roster.clear()
    cache.forgotten_len = forgotten_len
    return synced
