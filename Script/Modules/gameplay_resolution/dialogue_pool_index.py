"""
口上池内部三级自适应筛选索引（dialogue_pool_index）：
提供最小声明式门控原语（AttrEq / AttrContains / Pred）及
递归聚类 -> 门控组 -> 等权子组的惰性索引构造与缓存查询。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Any, overload

from Script.Modules.gameplay_resolution.dialogue_pool_sampler import (
    PriorityLayer,
)

type WeightFn[S] = Callable[[S], float]
type RenderFn[S, R] = Callable[[S], R]
type PredicateEvalFn[S] = Callable[[S, str], bool]
type GateSortKey = tuple[int, str, str, str]
type EntryKey = tuple[str, int]
type _AttrMap[S, R] = tuple[tuple[str, dict[Hashable, _ClusterNode[S, R]]], ...]
type _KeyedEntry[S, R] = tuple[EntryKey, DialogueEntry[S, R]]
type _LinearRow[S, R] = tuple[EntryKey, WeightFn[S], DialogueEntry[S, R]]
type _SgKey = tuple[float | None, int, int, frozenset[str], bool]

_LEAF_GROUP_THRESHOLD = 16
_MISSING = object()
_UNIQUE_BOX = frozenset((set, frozenset, dict))
_FAST_BOX = frozenset((set, frozenset, dict, tuple, list))


@dataclass(frozen=True, slots=True)
class AttrEq:
    """属性等值门控：匹配 getattr(snapshot, attr) == value。"""

    attr: str
    value: Hashable

    def sort_key(self) -> GateSortKey:
        """返回确定性排序键。"""
        return (0, self.attr, type(self.value).__qualname__, repr(self.value))


@dataclass(frozen=True, slots=True)
class AttrContains:
    """属性包含门控：匹配 value in getattr(snapshot, attr)。"""

    attr: str
    value: Hashable

    def sort_key(self) -> GateSortKey:
        """返回确定性排序键。"""
        return (1, self.attr, type(self.value).__qualname__, repr(self.value))


@dataclass(frozen=True, slots=True)
class Pred:
    """命名布尔谓词门控：通过 predicate_eval 或快照 eval_predicate 求值。"""

    name: str

    def sort_key(self) -> GateSortKey:
        """返回确定性排序键。"""
        return (2, self.name, "", "")


type Gate = AttrEq | AttrContains | Pred


@dataclass(frozen=True, slots=True)
class DialogueEntry[S, R]:
    """口上池单条不可变条目，支持常权、纯函数权重、门控、分层与标签。"""

    weight: WeightFn[S] | float
    render: RenderFn[S, R]
    entry_id: str = ""
    source: str = ""
    gates: tuple[Gate, ...] = ()
    layer: int = PriorityLayer.NORMAL
    tags: frozenset[str] = frozenset()
    full_saturation: bool = False


@dataclass(frozen=True, slots=True)
class _EqualWeightSubgroup[S, R]:
    """第三级索引：同门控组内共享相同权重、分层、标签与饱和标记的等权子组。"""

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
    """第二级索引：共享完全相同门控集合的条目分组。"""

    gates: frozenset[Gate]
    subgroups: tuple[_EqualWeightSubgroup[S, R], ...]
    first_reg_index: int
    single_const_subgroup: _EqualWeightSubgroup[S, R] | None


@dataclass(frozen=True, slots=True)
class _ClusterNode[S, R]:
    """第一级索引：按零先验选择性递归划分的聚类节点。"""

    ready_groups: tuple[_GateGroup[S, R], ...]
    leaf_groups: tuple[tuple[tuple[Gate, ...], _GateGroup[S, R]], ...]
    attr_eq_clusters: _AttrMap[S, R]
    attr_contains_clusters: _AttrMap[S, R]
    pred_clusters: tuple[tuple[str, _ClusterNode[S, R]], ...]


class _SubgroupSequence[S, R](Sequence[DialogueEntry[S, R]]):
    """多个互不重叠已排序等权子组的零拷贝只读序列视图，支持 O(log k) 索引。"""

    __slots__ = ("_sgs", "_offsets", "_len")

    def __init__(self, sgs: tuple[_EqualWeightSubgroup[S, R], ...]) -> None:
        self._sgs = sgs
        self._offsets = tuple(accumulate(len(sg.entries) for sg in sgs))
        self._len = self._offsets[-1] if self._offsets else 0

    def __len__(self) -> int:
        return self._len

    @overload
    def __getitem__(self, index: int) -> DialogueEntry[S, R]: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[DialogueEntry[S, R]]: ...

    def __getitem__(
        self, index: int | slice
    ) -> DialogueEntry[S, R] | Sequence[DialogueEntry[S, R]]:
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
    by_g: dict[frozenset[Gate], list[_KeyedEntry[S, R]]] = defaultdict(list)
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


def _build_cluster_node[S, R](
    groups: list[_GateGroup[S, R]], verified: frozenset[Gate]
) -> _ClusterNode[S, R]:
    """按零先验选择性递归构造聚类节点（属性门控优先于谓词，谓词高频粗筛优先）。"""
    ready: list[_GateGroup[S, R]] = []
    rem_list: list[tuple[frozenset[Gate], _GateGroup[S, R]]] = []
    for grp in groups:
        rem = grp.gates - verified
        rem_list.append((rem, grp)) if rem else ready.append(grp)
    if not rem_list:
        return _ClusterNode(tuple(ready), (), (), (), ())
    freq = Counter(g for rem, _ in rem_list for g in rem)
    total = len(rem_list)

    def _lk(g: Gate) -> tuple[bool, int, GateSortKey]:
        return (isinstance(g, Pred), freq[g], g.sort_key())

    if total <= _LEAF_GROUP_THRESHOLD:
        leaf = tuple((tuple(sorted(r, key=_lk)), g) for r, g in rem_list)
        return _ClusterNode(tuple(ready), leaf, (), (), ())

    def _hk(g: Gate) -> tuple[int, int, GateSortKey]:
        if isinstance(g, Pred):
            return (2, -freq[g], g.sort_key())
        return (0 if freq[g] < total else 1, freq[g], g.sort_key())

    buckets: dict[Gate, list[_GateGroup[S, R]]] = defaultdict(list)
    for rem, grp in rem_list:
        buckets[min(rem, key=_hk)].append(grp)
    eq_m: dict[str, dict[Hashable, _ClusterNode[S, R]]] = defaultdict(dict)
    in_m: dict[str, dict[Hashable, _ClusterNode[S, R]]] = defaultdict(dict)
    pr_n: list[tuple[str, _ClusterNode[S, R]]] = []
    for gate, gs in sorted(
        buckets.items(), key=lambda x: (-len(x[1]), x[0].sort_key())
    ):
        child = _build_cluster_node(gs, verified | {gate})
        if isinstance(gate, AttrEq):
            eq_m[gate.attr][gate.value] = child
        elif isinstance(gate, AttrContains):
            in_m[gate.attr][gate.value] = child
        else:
            pr_n.append((gate.name, child))
    return _ClusterNode(
        tuple(ready), (), tuple(eq_m.items()), tuple(in_m.items()), tuple(pr_n)
    )


def _collect_matching_groups[S, R](
    root: _ClusterNode[S, R],
    snapshot: S,
    predicate_eval: PredicateEvalFn[S] | None,
) -> list[_GateGroup[S, R]]:
    """带单次查询属性与谓词缓存地遍历聚类树，返回全部命中门控组。"""
    attr_cache: dict[str, Any] = {}
    pred_cache: dict[str, bool] = {}

    def _get_attr(attr: str) -> Any:
        if (val := attr_cache.get(attr, _MISSING)) is _MISSING:
            val = attr_cache[attr] = getattr(snapshot, attr)
        return val

    def _eval_pred(name: str) -> bool:
        if (cached := pred_cache.get(name)) is not None:
            return cached
        if predicate_eval is not None:
            res = bool(predicate_eval(snapshot, name))
        else:
            method = getattr(snapshot, "eval_predicate", None)
            if not callable(method):
                raise TypeError(f"无法求值 Pred({name!r})：缺少谓词求值器")
            res = bool(method(name))
        pred_cache[name] = res
        return res

    def _match(g: Gate) -> bool:
        if isinstance(g, AttrEq):
            return bool(_get_attr(g.attr) == g.value)
        if isinstance(g, AttrContains):
            return bool(g.value in _get_attr(g.attr))
        return _eval_pred(g.name)

    matched: list[_GateGroup[S, R]] = []
    stack: list[_ClusterNode[S, R]] = [root]
    while stack:
        node = stack.pop()
        matched.extend(node.ready_groups)
        matched.extend(
            grp for rem, grp in node.leaf_groups if all(_match(g) for g in rem)
        )
        for attr, vmap in node.attr_eq_clusters:
            val = _get_attr(attr)
            try:
                if val == val and (child := vmap.get(val)) is not None:
                    stack.append(child)
            except TypeError:
                stack.extend(c for k, c in vmap.items() if val == k)
        for attr, vmap in node.attr_contains_clusters:
            box = _get_attr(attr)
            tb = type(box)
            if tb in _FAST_BOX and len(box) <= len(vmap):
                try:
                    it = box if tb in _UNIQUE_BOX else set(box)
                    stack.extend(
                        c for e in it if (c := vmap.get(e)) is not None
                    )
                    continue
                except TypeError:
                    pass
            stack.extend(c for k, c in vmap.items() if k in box)
        stack.extend(c for n, c in node.pred_clusters if _eval_pred(n))
    return matched
