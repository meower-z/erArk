"""
内核玩法契约有序折叠、冲突检测与兼容期过期读检测器
==================================================
按确定性拓扑插件序（同级按 plugin_id）提交一批不可变 Change：
- 同一标量槽的重复 set 或 set/add 混写抛 ConflictingWrites 并原子回滚；
- 同一标量槽的多条 add 按序逐次累加并逐次按声明边界夹紧；
- 同一映射子键的重复 put/delete 抛 ConflictingWrites 并原子回滚；
- Emit 负载收集后仅在事务与步提交成功后派发；
- 测试期过期读检测器在兼容期拦截遗留路径读取未提交插件变更字段。
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from fractions import Fraction

from Script.Kernel._contract_changes import (
    Change,
    ConflictingWrites,
    Emit,
    FieldAdd,
    FieldSet,
    InterruptChange,
    MapDelete,
    MapPut,
    NumericBound,
    StaleReadError,
)
from Script.Kernel._contract_fields import (
    clamp_numeric,
    validate_column_value,
)
from Script.Kernel.state import ActionStatus
from Script.Kernel.world import World
from Script.Kernel.world_views import Slot, column_slot

_stale_read_enabled: bool = False
_pending_targets: set[tuple[str | None, str]] = set()


def set_stale_read_check(enabled: bool) -> None:
    """开启或关闭兼容期遗留代码过期读检测"""
    global _stale_read_enabled
    _stale_read_enabled = bool(enabled)


def stale_read_enabled() -> bool:
    """返回当前是否开启兼容期过期读检测"""
    return _stale_read_enabled


@contextmanager
def stale_read_guard(enabled: bool = True) -> Generator[None]:
    """在作用域内临时切换过期读检测开关并在退出时恢复"""
    prev = _stale_read_enabled
    set_stale_read_check(enabled)
    try:
        yield
    finally:
        set_stale_read_check(prev)


def mark_pending_changes(changes: Sequence[Change]) -> None:
    """记录本步待提交变更触达的 (who, table_key) 集合供过期读检测使用"""
    for change in changes:
        if isinstance(change, FieldSet | FieldAdd):
            _pending_targets.add((change.who, change.field.key))
        elif isinstance(change, MapPut | MapDelete):
            _pending_targets.add((change.who, change.map_field.key))


def clear_pending_targets() -> None:
    """清空本步待提交变更目标集合"""
    _pending_targets.clear()


def check_stale_read(who: str | None, key: str) -> None:
    """若测试期检测已开启且 (who, key) 存在本步未提交插件变更，则抛出 StaleReadError"""
    if _stale_read_enabled and (who, key) in _pending_targets:
        raise StaleReadError(
            f"legacy read of ({who!r}, {key!r}) while plugin changes are pending"
        )


def _order_changes(
    changes: Sequence[Change], plugin_order: Mapping[str, int]
) -> list[Change]:
    fallback = len(plugin_order)
    indexed = list(enumerate(changes))
    indexed.sort(
        key=lambda pair: (
            plugin_order.get(pair[1].owner, fallback),
            pair[1].owner,
            pair[0],
        )
    )
    return [item for _, item in indexed]


def _read_scalar_base(world: World, change: FieldAdd) -> NumericBound:
    who = change.who
    field = change.field
    if who is not None and not world.has_character(who):
        raise RuntimeError(f"{who} is not in the game")
    if world.has_table(who, field.key):
        raw = world.get_table(who, field.key)
    else:
        raw = field.default
    if type(raw) is bool or not isinstance(raw, int | float | Fraction):
        raise TypeError(
            f"field {field.key!r} holds non-numeric base value {raw!r}"
        )
    return raw


def commit_changes(
    world: World,
    changes: Sequence[Change],
    plugin_order: Mapping[str, int],
    *,
    emit_sink: list[Emit] | None = None,
) -> tuple[tuple[Emit, ...], frozenset[Slot]]:
    """按拓扑序原子提交一批契约变更，冲突或越界时完整回滚，返回 (Emit 元组, 变更槽集合)"""
    if not changes:
        return (), frozenset()
    ordered = _order_changes(changes, plugin_order)
    scalar_sets: dict[tuple[str | None, str], FieldSet] = {}
    scalar_adds: dict[tuple[str | None, str], list[FieldAdd]] = {}
    map_writes: dict[tuple[str | None, str, str], MapPut | MapDelete] = {}
    interrupts: list[InterruptChange] = []
    emits: list[Emit] = []

    for change in ordered:
        if isinstance(change, FieldSet):
            target = (change.who, change.field.key)
            if target in scalar_sets or target in scalar_adds:
                raise ConflictingWrites(
                    f"conflicting write to field {change.field.key!r} for {change.who!r}"
                )
            scalar_sets[target] = change
        elif isinstance(change, FieldAdd):
            target = (change.who, change.field.key)
            if target in scalar_sets:
                raise ConflictingWrites(
                    f"conflicting set and add to field {change.field.key!r} for {change.who!r}"
                )
            scalar_adds.setdefault(target, []).append(change)
        elif isinstance(change, MapPut | MapDelete):
            mtarget = (change.who, change.map_field.key, change.subkey)
            if mtarget in map_writes:
                raise ConflictingWrites(
                    f"conflicting map write to {change.map_field.key!r}[{change.subkey!r}] for {change.who!r}"
                )
            map_writes[mtarget] = change
        elif isinstance(change, InterruptChange):
            interrupts.append(change)
        elif isinstance(change, Emit):
            emits.append(change)
        else:
            raise TypeError(f"unsupported change object {change!r}")

    changed_slots: set[Slot] = set()
    with world.transaction() as w:
        for (who, key), set_op in scalar_sets.items():
            if who is not None and not w.has_character(who):
                raise RuntimeError(f"{who} is not in the game")
            checked = validate_column_value(
                set_op.field.column,
                set_op.value,
                min_value=set_op.field.min_value,
                max_value=set_op.field.max_value,
            )
            w.set_table(who, key, checked)
            changed_slots.add(column_slot(who, key, None))

        for (who, key), add_ops in scalar_adds.items():
            first = add_ops[0]
            current = _read_scalar_base(w, first)
            field = first.field
            for op in add_ops:
                current = clamp_numeric(
                    current + op.delta, field.min_value, field.max_value
                )
            w.set_table(who, key, current)
            changed_slots.add(column_slot(who, key, None))

        for (who, key, subkey), map_op in map_writes.items():
            if who is not None and not w.has_character(who):
                raise RuntimeError(f"{who} is not in the game")
            if isinstance(map_op, MapPut):
                checked = validate_column_value(
                    map_op.map_field.value_column, map_op.value
                )
                w.set_family_entry(who, key, subkey, checked)
            else:
                w.delete_family_entry(who, key, subkey)
            changed_slots.add(("g", key) if who is None else ("c", who, key))

        for intr in interrupts:
            if not w.has_character(intr.who):
                raise RuntimeError(f"{intr.who} is not in the game")
            act = w.action(intr.who)
            if (
                act.status is ActionStatus.IN_PROGRESS
                and act.start <= w.clock < act.start + act.duration
            ):
                w.set_action(
                    intr.who,
                    replace(
                        act,
                        status=ActionStatus.INTERRUPTED,
                        interrupted_at=w.clock,
                    ),
                )
                changed_slots.add(("a", intr.who))

    if emit_sink is not None and emits:
        emit_sink.extend(emits)
    return tuple(emits), frozenset(changed_slots)
