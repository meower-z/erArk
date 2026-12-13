"""
契约派生索引拓扑排序、增量刷新与规范一致性校验
==============================================
为 ContractRuntime 提供派生索引的依赖拓扑排序、按变更槽触发的增量/全量刷新，
以及运行态索引值与 build(view) 规范结果的逐项校验。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from Script.Kernel._contract_fields import IndexDef
from Script.Kernel._contract_view import ReadView, WatchSet, compile_watch
from Script.Kernel._world_boundary import Boundary
from Script.Kernel._world_draft_replay import same_json
from Script.Kernel.state import frozen
from Script.Kernel.world import World
from Script.Kernel.world_views import CLOCK, ROSTER, Slot


def slots_match_watch(
    slots: set[Slot] | frozenset[Slot], watch: WatchSet
) -> bool:
    """判断给定变更槽集合是否命中 WatchSet 声明的任意依赖目标"""
    for slot in slots:
        tag = slot[0]
        if slot == CLOCK and watch.clock:
            return True
        if slot == ROSTER and watch.roster:
            return True
        if tag == "a" and watch.actions:
            return True
        if tag in ("g", "gf") and len(slot) >= 2 and slot[1] in watch.tables:
            return True
        if tag in ("c", "cf") and len(slot) >= 3 and slot[2] in watch.tables:
            return True
        if (
            tag in ("i", "is", "ip")
            and len(slot) >= 2
            and slot[1] in watch.indexes
        ):
            return True
    return False


def order_indexes(
    indexes: Sequence[IndexDef],
) -> list[tuple[IndexDef, WatchSet]]:
    """将派生索引定义按索引间依赖关系做确定性拓扑排序，存在环或自依赖时报错"""
    compiled = [(idx, compile_watch(idx.sources)) for idx in indexes]
    by_key = {idx.key: pos for pos, (idx, _) in enumerate(compiled)}
    dependents: list[list[int]] = [[] for _ in compiled]
    in_deg = [0] * len(compiled)
    for pos, (idx, watch) in enumerate(compiled):
        for dep_key in watch.indexes:
            dep_pos = by_key.get(dep_key)
            if dep_pos is None:
                continue
            if dep_pos == pos:
                raise ValueError(f"derived index {idx.key!r} depends on itself")
            in_deg[pos] += 1
            dependents[dep_pos].append(pos)
    ready = [pos for pos, deg in enumerate(in_deg) if deg == 0]
    ordered: list[tuple[IndexDef, WatchSet]] = []
    while ready:
        cur = ready.pop(0)
        ordered.append(compiled[cur])
        for nxt in dependents[cur]:
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                ready.append(nxt)
                ready.sort()
    if len(ordered) != len(compiled):
        cycle = sorted(
            compiled[p][0].key for p, deg in enumerate(in_deg) if deg > 0
        )
        raise ValueError(f"cyclic derived index dependency: {', '.join(cycle)}")
    return ordered


def refresh_index_list(
    indexes: Sequence[tuple[IndexDef, WatchSet]],
    world: World,
    changed_slots: frozenset[Slot] | None = None,
    *,
    force_rebuild: bool = False,
    legacy_reads: Mapping[str, frozenset[str]] | None = None,
) -> None:
    """按拓扑序刷新派生索引列表，并向依赖索引的下游传递索引变更槽"""
    if not indexes:
        return
    active_slots: set[Slot] | None = (
        None if changed_slots is None else set(changed_slots)
    )
    for idx, watch in indexes:
        if (
            not force_rebuild
            and active_slots is not None
            and idx.key in world._index
            and not slots_match_watch(active_slots, watch)
        ):
            continue
        allowed = None if legacy_reads is None else legacy_reads.get(idx.owner)
        view = ReadView(
            world,
            Boundary(world),
            sub=world.sub,
            plugin_id=idx.owner,
            legacy_reads=allowed,
        )
        if (
            not force_rebuild
            and idx.update is not None
            and idx.key in world._index
            and active_slots is not None
        ):
            value = idx.update(
                view, world.get_index(idx.key), frozenset(active_slots)
            )
        else:
            value = idx.build(view)
        prev_map = world._index
        world.set_index(idx.key, frozen(value))
        if active_slots is not None and world._index is not prev_map:
            active_slots.add(("i", idx.key))


def verify_index_list(
    indexes: Sequence[tuple[IndexDef, WatchSet]],
    world: World,
    *,
    legacy_reads: Mapping[str, frozenset[str]] | None = None,
) -> None:
    """校验每个派生索引当前值与 build(view) 规范全量结果一致"""
    for idx, _ in indexes:
        allowed = None if legacy_reads is None else legacy_reads.get(idx.owner)
        view = ReadView(
            world,
            Boundary(world),
            sub=world.sub,
            plugin_id=idx.owner,
            legacy_reads=allowed,
        )
        expected = frozen(idx.build(view))
        actual = world.get_index(idx.key)
        if not same_json(actual, expected):
            raise AssertionError(
                f"derived index {idx.key!r} mismatch: {actual!r} != {expected!r}"
            )
