"""
工作缓冲区实时 World 直连读写与步收口辅助
========================================
在无草稿/离线覆盖层的实时步结算路径上，将读写、名册进出与离场停放直接路由至
core.world() / core.read_only_world() 与 Journal 事务，全模块严格保持零领域知识。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from plugins.working_buffer._effects import (
    EMPTY_PENDING_VALUES,
    KeySpec,
    PendingEntry,
    pending_roster_view,
    pending_values_view,
)
from plugins.working_buffer._values import same_fast

type IdentityReader = Callable[
    [Callable[[str | None, str], core.JSON]], core.JSON
]


def has_state_effects(given: core.Effects) -> bool:
    """判断给定效果序列是否包含会修改状态或名册的显式效果"""
    return any(
        isinstance(
            e,
            (
                core.StateChange,
                core.Change,
                core.AddCharacter,
                core.RemoveCharacter,
            ),
        )
        for e in given
    )


def world_struct_field(
    view: core.WorldReader,
    offstage_key: str,
    who: str | None,
    key: str,
    field_name: str,
    default: core.JSON,
) -> core.JSON:
    """从实时 World 或只读视图按列直读结构体单字段，角色离场时回退离场表"""
    w = cast(Any, view)
    if who is None or w.has_character(who):
        return cast(core.JSON, w.get_struct_field(who, key, field_name))
    stored = world_stored_value(view, offstage_key, who, key)
    return (
        cast(core.JSON, stored.get(field_name, default))
        if isinstance(stored, Mapping)
        else default
    )


def world_stored_value(
    view: core.WorldReader,
    offstage_key: str,
    who: str | None,
    key: str,
) -> core.JSON:
    """直接从实时 World 或只读视图读取全局、在编角色或离场角色的持久化存值"""
    w = cast(Any, view)
    if who is None:
        return w.get_table(None, key) if w.has_table(None, key) else None
    if w.has_character(who):
        return w.get_table(who, key) if w.has_table(who, key) else None
    offstage = (
        w.get_table(None, offstage_key)
        if w.has_table(None, offstage_key)
        else None
    )
    if not isinstance(offstage, Mapping):
        return None
    entry = offstage.get(who)
    return (
        cast(core.JSON, entry.get(key)) if isinstance(entry, Mapping) else None
    )


def _offstage_has_key(
    w: core.World, offstage_key: str, who: str, key: str
) -> tuple[bool, core.JSON]:
    if not w.has_table(None, offstage_key):
        return False, None
    offstage = w.get_table(None, offstage_key)
    if not isinstance(offstage, Mapping):
        return False, None
    entry = offstage.get(who)
    if not isinstance(entry, Mapping) or key not in entry:
        return False, None
    return True, cast(core.JSON, entry[key])


def _offstage_set_key(
    w: core.World, offstage_key: str, who: str, key: str, value: core.JSON
) -> None:
    raw = (
        w.get_table(None, offstage_key)
        if w.has_table(None, offstage_key)
        else None
    )
    off_map = (
        cast(Mapping[str, core.JSON], raw)
        if isinstance(raw, Mapping)
        else kernel_state.EMPTY_DATA
    )
    existing = off_map.get(who)
    char_map = (
        cast(Mapping[str, core.JSON], existing)
        if isinstance(existing, Mapping)
        else kernel_state.EMPTY_DATA
    )
    w.set_table(
        None,
        offstage_key,
        kernel_state.map_set(
            off_map, who, kernel_state.map_set(char_map, key, value)
        ),
    )


def _offstage_delete_key(
    w: core.World, offstage_key: str, who: str, key: str
) -> None:
    if not w.has_table(None, offstage_key):
        return
    raw = w.get_table(None, offstage_key)
    if not isinstance(raw, Mapping) or who not in raw:
        return
    entry = raw[who]
    if not isinstance(entry, Mapping) or key not in entry:
        return
    updated_char = kernel_state.map_delete(
        cast(Mapping[str, core.JSON], entry), key
    )
    off_map = cast(Mapping[str, core.JSON], raw)
    updated_off = (
        kernel_state.map_set(off_map, who, updated_char)
        if updated_char
        else kernel_state.map_delete(off_map, who)
    )
    w.set_table(None, offstage_key, updated_off)


def _offstage_pop_char(
    w: core.World, offstage_key: str, who: str
) -> Mapping[str, core.JSON] | None:
    if not w.has_table(None, offstage_key):
        return None
    raw = w.get_table(None, offstage_key)
    if not isinstance(raw, Mapping) or who not in raw:
        return None
    parked = raw[who]
    w.set_table(
        None,
        offstage_key,
        kernel_state.map_delete(cast(Mapping[str, core.JSON], raw), who),
    )
    return (
        cast(Mapping[str, core.JSON], parked)
        if isinstance(parked, Mapping)
        else None
    )


def _offstage_park_char(
    w: core.World, offstage_key: str, who: str, data: core.StateData
) -> None:
    raw = (
        w.get_table(None, offstage_key)
        if w.has_table(None, offstage_key)
        else None
    )
    off_map = (
        cast(Mapping[str, core.JSON], raw)
        if isinstance(raw, Mapping)
        else kernel_state.EMPTY_DATA
    )
    w.set_table(None, offstage_key, kernel_state.map_set(off_map, who, data))


def _has_identity_live(
    w: core.World,
    offstage_key: str,
    who: str,
    read_identity: IdentityReader | None,
) -> bool:
    if read_identity is None:
        return True
    ident = read_identity(
        lambda tw, tk: world_stored_value(w, offstage_key, tw, tk)
    )
    return isinstance(ident, Mapping) and who in ident


@dataclass(slots=True)
class LiveTracker:
    """记录单步直写 World 的轻量修订、值快照、缺键基线、遗忘集与可回退操作日志"""

    values: dict[tuple[str | None, str], core.JSON] = field(
        default_factory=dict
    )
    baselines: dict[tuple[str | None, str], tuple[bool, core.JSON]] = field(
        default_factory=dict
    )
    roster: dict[str, bool] = field(default_factory=dict)
    forgotten: set[str] = field(default_factory=set)
    ops: list[tuple[object, ...]] = field(default_factory=list)
    touched_keys: set[tuple[str | None, str]] = field(default_factory=set)
    base_state: core.GameState | None = None
    had_external_feed: bool = False
    offstage_touched: bool = False
    dirty: bool = False

    def _begin(self, w: core.World) -> None:
        if not self.dirty:
            self.base_state = core.live_state()
            self.had_external_feed = w.journal.pending_feed_count > 0
            self.dirty = True

    def put(
        self,
        offstage_key: str,
        spec: KeySpec,
        who: str | None,
        key: str,
        frozen_new: core.JSON,
        revisions: dict[str, int],
    ) -> None:
        """向实时 World 直接整值写入并同步修订、基线与待提交值表"""
        w = core.world()
        active_or_global = who is None or w.has_character(who)
        if not active_or_global and who in self.forgotten:
            return
        if active_or_global:
            has_existing = w.has_table(who, key)
            raw = w.get_table(who, key) if has_existing else None
        else:
            has_existing, raw = _offstage_has_key(w, offstage_key, who, key)
        current = spec.default if raw is None else raw
        if same_fast(frozen_new, current):
            return
        self._begin(w)
        pair = (who, key)
        baseline = self.baselines.get(pair)
        if baseline is None:
            baseline = self.baselines[pair] = (has_existing, raw)
        reverted = not baseline[0] and same_fast(frozen_new, spec.default)
        if active_or_global:
            if reverted:
                w.delete_table(who, key)
            else:
                w.set_table(who, key, frozen_new)
        else:
            self.offstage_touched = True
            if reverted:
                _offstage_delete_key(w, offstage_key, who, key)
            else:
                _offstage_set_key(w, offstage_key, who, key, frozen_new)
        self.touched_keys.add(pair)
        self.ops.append(("put", who, key, frozen_new))
        revisions[key] = revisions.get(key, 0) + 1
        if reverted:
            self.values.pop(pair, None)
        else:
            self.values[pair] = frozen_new

    def change(
        self,
        offstage_key: str,
        spec: KeySpec,
        who: str | None,
        key: str,
        op: str,
        operand: core.JSON,
        revisions: dict[str, int],
    ) -> None:
        """向实时 World 直接折叠写入规则键并同步修订与待提交值表"""
        w = core.world()
        fold = cast(Callable[[core.JSON, str, core.JSON], core.JSON], spec.fold)
        active_or_global = who is None or w.has_character(who)
        if not active_or_global and who in self.forgotten:
            return
        if active_or_global:
            raw = w.get_table(who, key) if w.has_table(who, key) else None
        else:
            _, raw = _offstage_has_key(w, offstage_key, who, key)
        current = spec.default if raw is None else raw
        folded = fold(current, op, operand)
        if kernel_state.same_map(folded, current):
            return
        self._begin(w)
        frozen_val = core.frozen(folded)
        if active_or_global:
            w.set_table(who, key, frozen_val)
        else:
            self.offstage_touched = True
            _offstage_set_key(w, offstage_key, who, key, frozen_val)
        pair = (who, key)
        self.touched_keys.add(pair)
        self.ops.append(("change", who, key, op, operand))
        revisions[key] = revisions.get(key, 0) + 1
        self.values[pair] = frozen_val

    def stage_character(
        self,
        offstage_key: str,
        roster_rev_key: str,
        who: str,
        joining: bool,
        revisions: dict[str, int],
        read_identity: IdentityReader | None,
        check_eligible: Callable[[str], None] | None,
    ) -> None:
        """在实时 World 上直接执行角色入编或离编并搬动离场停放数据"""
        w = core.world()
        if joining:
            if check_eligible is not None:
                check_eligible(who)
            if w.has_character(who):
                return
            self._begin(w)
            self.forgotten.discard(who)
            act = core.Action(
                who,
                core.idle.name,
                None,
                w.clock,
                0,
                core.ActionStatus.FINISHED,
                None,
                True,
            )
            w.add_character(who, act)
            parked = _offstage_pop_char(w, offstage_key, who)
            if parked is not None:
                self.offstage_touched = True
                for key, val in parked.items():
                    w.set_table(who, key, val)
            self.roster[who] = True
            self.ops.append(("char", who, True))
            revisions[roster_rev_key] = revisions.get(roster_rev_key, 0) + 1
            return
        if not w.has_character(who):
            return
        self._begin(w)
        kept = w.character_data(who)
        if (
            kept
            and who not in self.forgotten
            and _has_identity_live(w, offstage_key, who, read_identity)
        ):
            self.offstage_touched = True
            _offstage_park_char(w, offstage_key, who, kept)
        w.remove_character(who)
        self.roster[who] = False
        self.ops.append(("char", who, False))
        revisions[roster_rev_key] = revisions.get(roster_rev_key, 0) + 1

    def stage_forget(self, offstage_key: str, who: str) -> None:
        """记录角色已遗忘，驱逐离场停放数据并清理该角色的待提交缓存"""
        w = core.world()
        self._begin(w)
        self.forgotten.add(who)
        self.ops.append(("forget", who))
        if _offstage_pop_char(w, offstage_key, who) is not None:
            self.offstage_touched = True
        for pair in [p for p in self.values if p[0] == who]:
            del self.values[pair]
        for pair in [p for p in self.baselines if p[0] == who]:
            del self.baselines[pair]

    def rollback_to_base(
        self, offstage_key: str
    ) -> tuple[core.GameState, list[tuple[object, ...]]]:
        """将实时 World 上由本追踪器产生的变更回滚至基线状态，返回 (基线, 操作序列)"""
        base = self.base_state
        assert base is not None
        w = core.world()
        for who in self.roster:
            base_ch = base.characters.get(who)
            if base_ch is None:
                if w.has_character(who):
                    w.remove_character(who)
            else:
                if w.has_character(who):
                    w.remove_character(who)
                w.add_character(who, base_ch.action)
                for key, val in base_ch.data.items():
                    w.set_table(who, key, val)
        for who, key in self.touched_keys:
            if who is None:
                if key in base.data:
                    w.set_table(None, key, base.data[key])
                else:
                    w.delete_table(None, key)
            elif who not in self.roster and w.has_character(who):
                base_ch = base.characters.get(who)
                if base_ch is not None and key in base_ch.data:
                    w.set_table(who, key, base_ch.data[key])
                else:
                    w.delete_table(who, key)
        if self.offstage_touched:
            if offstage_key in base.data:
                w.set_table(None, offstage_key, base.data[offstage_key])
            else:
                w.delete_table(None, offstage_key)
        core.sync_world_derived()
        if not self.had_external_feed and w.journal.mark_depth == 1:
            w.journal.clear_feed()
        ops = list(self.ops)
        self.values.clear()
        self.baselines.clear()
        self.roster.clear()
        self.forgotten.clear()
        self.ops.clear()
        self.touched_keys.clear()
        self.base_state = None
        self.had_external_feed = False
        self.offstage_touched = False
        self.dirty = False
        return base, ops

    def flush(
        self,
        given: core.Effects,
        interrupts: Mapping[str, None],
        acting: str | None,
    ) -> core.Effects:
        """收口直写 World 步骤的无状态变更给定效果与打断请求"""
        w = core.world()
        if not interrupts:
            return tuple(given)
        already = {e.who for e in given if isinstance(e, core.Interrupt)}
        extra = tuple(
            core.Interrupt(who)
            for who in interrupts
            if w.has_character(who) and who != acting and who not in already
        )
        return (*given, *extra) if extra else tuple(given)

    def pending_values(
        self,
        revisions: Mapping[str, int],
        pending: Mapping[tuple[str | None, str], PendingEntry],
        key: str,
    ) -> Mapping[str | None, core.JSON]:
        """合并直写值表与覆盖层暂存表，返回指定键的只读待提交写入快照"""
        if self.values and key in revisions:
            out = {
                who: val for (who, pk), val in self.values.items() if pk == key
            }
            if pending:
                out.update(pending_values_view(revisions, pending, key))
            return MappingProxyType(out) if out else EMPTY_PENDING_VALUES
        return pending_values_view(revisions, pending, key)

    def pending_roster(
        self, roster_ops: Mapping[str, bool]
    ) -> Mapping[str, bool]:
        """返回直写或覆盖层名册变更的只读快照"""
        if self.roster and not roster_ops:
            return MappingProxyType(dict(self.roster))
        return pending_roster_view(roster_ops)
