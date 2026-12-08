"""
口上池内部条目分组与序列视图（dialogue_pool_index）：
负责口上条目数据结构、无门控线性快路径构建、门控组与等权子组归并，
底层条件聚类与缓存匹配统一委托给 plugins.condition_filter 插件。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import overload

from Script.Modules.gameplay_resolution.dialogue_pool_sampler import (
    PriorityLayer,
)
from plugins.condition_filter import Condition

type WeightFn[S] = Callable[[S], float]
type RenderFn[S, R] = Callable[[S], R]
type EntryKey = tuple[str, int]
type _KeyedEntry[S, R] = tuple[EntryKey, DialogueEntry[S, R]]
type _LinearRow[S, R] = tuple[EntryKey, WeightFn[S], DialogueEntry[S, R]]
type _SgKey = tuple[float | None, int, int, frozenset[str], bool]


@dataclass(frozen=True, slots=True)
class DialogueEntry[S, R]:
    """口上池单条不可变条目，支持常权、纯函数权重、门控、分层与标签。"""

    weight: WeightFn[S] | float
    render: RenderFn[S, R]
    entry_id: str = ""
    source: str = ""
    gates: tuple[Condition, ...] = ()
    layer: int = PriorityLayer.NORMAL
    tags: frozenset[str] = frozenset()
    full_saturation: bool = False


@dataclass(frozen=True, slots=True)
class _EqualWeightSubgroup[S, R]:
    """同门控组内共享相同权重、分层、标签与饱和标记的等权子组。"""

    weight: WeightFn[S] | float
    entries: tuple[DialogueEntry[S, R], ...]
    keys: tuple[EntryKey, ...]
    min_key: EntryKey
    max_key: EntryKey
    first_reg_index: int
    layer: int
    tags: frozenset[str]
    full_saturation: bool


@dataclass(frozen=True, slots=True)
class _GateGroup[S, R]:
    """共享完全相同门控集合的口上条目分组。"""

    gates: frozenset[Condition]
    subgroups: tuple[_EqualWeightSubgroup[S, R], ...]
    first_reg_index: int
    single_const_subgroup: _EqualWeightSubgroup[S, R] | None


class _SubgroupSequence[S, R](Sequence[DialogueEntry[S, R]]):
    """多个互不重叠已排序等权子组的零拷贝只读序列视图，支持 O(log k) 索引。"""

    __slots__ = ("_sgs", "_offsets", "_len")

    def __init__(self, sgs: tuple[_EqualWeightSubgroup[S, R], ...]) -> None:
        """按子组累计长度预计算偏移表。"""
        self._sgs = sgs
        self._offsets = tuple(accumulate(len(sg.entries) for sg in sgs))
        self._len = self._offsets[-1] if self._offsets else 0

    def __len__(self) -> int:
        """返回跨全部子组的条目总长度。"""
        return self._len

    @overload
    def __getitem__(self, index: int) -> DialogueEntry[S, R]: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[DialogueEntry[S, R]]: ...

    def __getitem__(
        self, index: int | slice
    ) -> DialogueEntry[S, R] | Sequence[DialogueEntry[S, R]]:
        """按整数下标或切片只读访问对应条目。"""
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self._len))]
        idx = index + self._len if index < 0 else index
        if not (0 <= idx < self._len):
            raise IndexError(index)
        sg_i = bisect_right(self._offsets, idx)
        prev = self._offsets[sg_i - 1] if sg_i else 0
        return self._sgs[sg_i].entries[idx - prev]


def _build_linear[S, R](
    entries: list[DialogueEntry[S, R]],
) -> tuple[_LinearRow[S, R], ...] | None:
    """全无门控且各条目使用独立可调用权重时返回零开销线性快路径表。"""
    seen: set[int] = set()
    rows: list[_LinearRow[S, R]] = []
    for idx, e in enumerate(entries):
        if e.gates or isinstance(e.weight, float):
            return None
        wid = id(e.weight)
        if wid in seen:
            return None
        seen.add(wid)
        rows.append(((e.entry_id, idx), e.weight, e))
    return tuple(rows)


def _build_gate_groups[S, R](
    entries: list[DialogueEntry[S, R]],
) -> list[_GateGroup[S, R]]:
    """按门控集合分组，组内合并等权子组并剔除常数非正权条目。"""
    by_g: dict[frozenset[Condition], list[_KeyedEntry[S, R]]] = defaultdict(
        list
    )
    for idx, e in enumerate(entries):
        by_g[frozenset(e.gates)].append(((e.entry_id, idx), e))
    groups: list[_GateGroup[S, R]] = []
    for gate_set, items in by_g.items():
        buckets: dict[_SgKey, list[_KeyedEntry[S, R]]] = defaultdict(list)
        for key, e in items:
            if not isinstance(e.weight, float):
                sg_key: _SgKey = (
                    None,
                    id(e.weight),
                    e.layer,
                    e.tags,
                    e.full_saturation,
                )
                buckets[sg_key].append((key, e))
            elif e.weight > 0.0:
                sg_key = (
                    e.weight,
                    0,
                    e.layer,
                    e.tags,
                    e.full_saturation,
                )
                buckets[sg_key].append((key, e))
        if not buckets:
            continue
        sgs: list[_EqualWeightSubgroup[S, R]] = []
        for keyed in buckets.values():
            keyed.sort(key=lambda item: item[0])
            ks, es = zip(*keyed, strict=True)
            e0 = es[0]
            sgs.append(
                _EqualWeightSubgroup(
                    e0.weight,
                    es,
                    ks,
                    ks[0],
                    ks[-1],
                    min(k[1] for k in ks),
                    e0.layer,
                    e0.tags,
                    e0.full_saturation,
                )
            )
        sgs.sort(key=lambda sg: sg.first_reg_index)
        sg0 = sgs[0]
        s = sg0 if len(sgs) == 1 and isinstance(sg0.weight, float) else None
        groups.append(_GateGroup(gate_set, tuple(sgs), sg0.first_reg_index, s))
    groups.sort(key=lambda grp: grp.first_reg_index)
    return groups
