"""
按行为与事件归属的口上池（dialogue_pool）：启动期登记常权或纯函数条目及可选门控，
运行期惰性构建三级自适应筛选索引（递归聚类 -> 门控组 -> 等权子组），
以整子组抽样避免展开条目，仅对唯一中选条目执行 render。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from itertools import accumulate
import random
from typing import Any, Protocol, overload

type WeightFn[S] = Callable[[S], float]
type RenderFn[S, R] = Callable[[S], R]
type PredicateEvalFn[S] = Callable[[S, str], bool]
type GateSortKey = tuple[int, str, str, str]
type _EntryKey = tuple[str, int]
type _AttrMap[S, R] = tuple[tuple[str, dict[Hashable, _ClusterNode[S, R]]], ...]
type _ActiveSg[S, R] = tuple[_EqualWeightSubgroup[S, R], float]
type _KeyedEntry[S, R] = tuple[_EntryKey, DialogueEntry[S, R]]
type _SgKey = tuple[float | None, int]

_LEAF_GROUP_THRESHOLD = 16
_MISSING = object()
_UNIQUE_BOX = (set, frozenset, dict)
_FAST_BOX = (set, frozenset, dict, tuple, list)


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


class WeightedRng(Protocol):
    """支持按权重抽样与等权抽取的随机源协议。"""

    def choices[T](
        self,
        population: Sequence[T],
        weights: Sequence[float] | None = None,
        *,
        k: int = 1,
    ) -> list[T]: ...

    def choice[T](self, seq: Sequence[T]) -> T: ...


@dataclass(frozen=True, slots=True)
class DialogueEntry[S, R]:
    """口上池单条不可变条目，支持常权、纯函数权重与可选门控。"""

    weight: WeightFn[S] | float
    render: RenderFn[S, R]
    entry_id: str = ""
    source: str = ""
    gates: tuple[Gate, ...] = ()


@dataclass(frozen=True, slots=True)
class SampledDialogue[R]:
    """一次池抽样命中结果，含条目编号、有效权重、渲染文本与来源标识。"""

    entry_id: str
    weight: float
    text: R
    source: str = ""


@dataclass(frozen=True, slots=True)
class _EqualWeightSubgroup[S, R]:
    """第三级索引：同门控组内共享相同正数常权或同一权重函数对象的等权子组。"""

    weight: WeightFn[S] | float
    entries: tuple[DialogueEntry[S, R], ...]
    keys: tuple[_EntryKey, ...]
    min_key: _EntryKey
    max_key: _EntryKey
    first_reg_index: int


@dataclass(frozen=True, slots=True)
class _GateGroup[S, R]:
    """第二级索引：共享完全相同门控集合的条目分组。"""

    gates: frozenset[Gate]
    subgroups: tuple[_EqualWeightSubgroup[S, R], ...]
    first_reg_index: int
    single_const_subgroup: _EqualWeightSubgroup[S, R] | None


@dataclass(frozen=True, slots=True)
class _ClusterNode[S, R]:
    """第一级索引：按最具选择性的剩余门控递归划分的聚类节点。"""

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
                buckets[(None, id(e.weight))].append((key, e))
            elif e.weight > 0.0:
                buckets[(e.weight, 0)].append((key, e))
        if not buckets:
            continue
        sgs: list[_EqualWeightSubgroup[S, R]] = []
        for keyed in buckets.values():
            keyed.sort(key=lambda item: item[0])
            ks, es = zip(*keyed, strict=True)
            sgs.append(
                _EqualWeightSubgroup(
                    es[0].weight, es, ks, ks[0], ks[-1], min(k[1] for k in ks)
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
    """按零先验选择性递归构造聚类节点，每组仅入单一子桶且必终止。"""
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

    def _hk(g: Gate) -> tuple[bool, int, GateSortKey]:
        return (isinstance(g, Pred) or freq[g] == total, freq[g], g.sort_key())

    buckets: dict[Gate, list[_GateGroup[S, R]]] = defaultdict(list)
    for rem, grp in rem_list:
        buckets[min(rem, key=_hk)].append(grp)
    eq_m: dict[str, dict[Hashable, _ClusterNode[S, R]]] = defaultdict(dict)
    in_m: dict[str, dict[Hashable, _ClusterNode[S, R]]] = defaultdict(dict)
    pr_n: list[tuple[str, _ClusterNode[S, R]]] = []
    for gate, gs in sorted(buckets.items(), key=lambda x: x[0].sort_key()):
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
                child = vmap.get(val)
            except TypeError:
                child = next((c for k, c in vmap.items() if val == k), None)
            if child is not None:
                stack.append(child)
        for attr, vmap in node.attr_contains_clusters:
            box = _get_attr(attr)
            if isinstance(box, _FAST_BOX) and len(box) <= len(vmap):
                try:
                    it = box if isinstance(box, _UNIQUE_BOX) else set(box)
                    stack.extend(
                        c for e in it if (c := vmap.get(e)) is not None
                    )
                    continue
                except TypeError:
                    pass
            stack.extend(c for k, c in vmap.items() if k in box)
        stack.extend(c for n, c in node.pred_clusters if _eval_pred(n))
    return matched


class DialoguePool[S, R]:
    """归属单个行为或事件钩子的口上池，内置惰性三级筛选索引与整子组抽样。"""

    __slots__ = ("_name", "_entries", "_predicate_eval", "_index")

    def __init__(
        self, name: str, *, predicate_eval: PredicateEvalFn[S] | None = None
    ) -> None:
        """创建绑定到钩子名称的空口上池，可选提供命名谓词求值器。"""
        self._name = name
        self._entries: list[DialogueEntry[S, R]] = []
        self._predicate_eval = predicate_eval
        self._index: _ClusterNode[S, R] | None = None

    @property
    def name(self) -> str:
        """返回该口上池绑定的行为或事件钩子标识。"""
        return self._name

    @property
    def entries(self) -> tuple[DialogueEntry[S, R], ...]:
        """返回当前已登记条目的只读元组快照。"""
        return tuple(self._entries)

    def __len__(self) -> int:
        """返回当前池中已登记条目总数。"""
        return len(self._entries)

    def register(
        self,
        weight: WeightFn[S] | float | int,
        render: RenderFn[S, R],
        *,
        entry_id: str = "",
        source: str = "",
        gates: Iterable[Gate] = (),
    ) -> DialogueEntry[S, R]:
        """登记口上条目并返回句柄，规范化整数权重与门控并使索引失效。"""
        w: WeightFn[S] | float = (
            float(weight) if isinstance(weight, (int, float)) else weight
        )
        g: tuple[Gate, ...] = ()
        if gates:
            g = tuple(sorted(set(gates), key=lambda x: x.sort_key()))
        entry = DialogueEntry(w, render, entry_id, source, g)
        self._entries.append(entry)
        self._index = None
        return entry

    def unregister(self, entry: DialogueEntry[S, R]) -> bool:
        """按对象身份移除单条条目，移除成功时使内部索引失效。"""
        for idx, cur in enumerate(self._entries):
            if cur is entry:
                del self._entries[idx]
                self._index = None
                return True
        return False

    def unregister_source(self, source: str) -> int:
        """移除来源等于 source 的全部条目，有变更时使索引失效并返回移除数。"""
        kept = [e for e in self._entries if e.source != source]
        if removed := len(self._entries) - len(kept):
            self._entries = kept
            self._index = None
        return removed

    def clear(self) -> None:
        """清空本口上池全部条目并重置内部索引。"""
        self._entries.clear()
        self._index = None

    def _evaluate_active(self, snapshot: S) -> list[_ActiveSg[S, R]]:
        """按需构建索引、筛选命中组并评估各子组正权重，按登记序返回。"""
        if self._index is None:
            self._index = _build_cluster_node(
                _build_gate_groups(self._entries), frozenset()
            )
        active: list[_ActiveSg[S, R]] = []
        for grp in _collect_matching_groups(
            self._index, snapshot, self._predicate_eval
        ):
            s = grp.single_const_subgroup
            if s is not None and isinstance(s.weight, float):
                active.append((s, s.weight))
                continue
            for sg in grp.subgroups:
                sw = sg.weight
                w = sw if isinstance(sw, float) else float(sw(snapshot))
                if w > 0.0:
                    active.append((sg, w))
        if len(active) > 1:
            active.sort(key=lambda item: item[0].first_reg_index)
        return active

    def sample_match(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        tiered: bool = False,
    ) -> SampledDialogue[R] | None:
        """通过自适应索引与整子组抽样命中一条口上，仅对中选条目执行 render。"""
        if not self._entries or not (active := self._evaluate_active(snapshot)):
            return None
        choices = random.choices if rng is None else rng.choices
        choice = random.choice if rng is None else rng.choice
        if not tiered:
            ws = [w * len(sg.entries) for sg, w in active]
            sg, chosen_w = choices(active, weights=ws, k=1)[0]
            es = sg.entries
            chosen = es[0] if len(es) == 1 else choice(es)
        else:
            tiers: dict[float, list[_EqualWeightSubgroup[S, R]]] = {}
            for sg, w in active:
                tiers.setdefault(w, []).append(sg)
            tw = list(tiers.keys())
            chosen_w = choices(tw, weights=tw, k=1)[0]
            sgs = tiers[chosen_w]
            if len(sgs) == 1:
                chosen = choice(sgs[0].entries)
            else:
                sgs.sort(key=lambda sg: sg.min_key)
                if all(
                    sgs[i - 1].max_key <= sgs[i].min_key
                    for i in range(1, len(sgs))
                ):
                    chosen = choice(_SubgroupSequence(tuple(sgs)))
                else:
                    pairs = [
                        p
                        for sg in sgs
                        for p in zip(sg.keys, sg.entries, strict=True)
                    ]
                    chosen = choice(sorted(pairs, key=lambda x: x[0]))[1]
        return SampledDialogue(
            chosen.entry_id, chosen_w, chosen.render(snapshot), chosen.source
        )

    def sample(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        tiered: bool = False,
    ) -> R | None:
        """抽中一条生效口上并仅对中选条目执行 render，返回物化结果或 None。"""
        m = self.sample_match(snapshot, rng, tiered=tiered)
        return None if m is None else m.text


class DialogueRegistry[S, R]:
    """按行为或事件钩子标识管理多个独立 DialoguePool 的注册表。"""

    __slots__ = ("_pools", "_predicate_eval")

    def __init__(
        self, *, predicate_eval: PredicateEvalFn[S] | None = None
    ) -> None:
        """初始化空的口上池注册表，并将可选谓词求值器透传给新建池。"""
        self._pools: dict[str, DialoguePool[S, R]] = {}
        self._predicate_eval = predicate_eval

    def pool(self, hook_id: str) -> DialoguePool[S, R]:
        """获取绑定到 hook_id 的口上池，不存在时按需创建。"""
        if (p := self._pools.get(hook_id)) is None:
            p = self._pools[hook_id] = DialoguePool(
                hook_id, predicate_eval=self._predicate_eval
            )
        return p

    def get(self, hook_id: str) -> DialoguePool[S, R] | None:
        """只读查找绑定到 hook_id 的口上池，不存在时返回 None。"""
        return self._pools.get(hook_id)

    def hook_ids(self) -> tuple[str, ...]:
        """返回当前已创建口上池的全部钩子标识元组。"""
        return tuple(self._pools.keys())

    def unregister_source(self, source: str) -> int:
        """从全部口上池移除指定来源的条目并返回累计移除数。"""
        return sum(p.unregister_source(source) for p in self._pools.values())

    def clear(self) -> None:
        """清空注册表中的全部口上池。"""
        self._pools.clear()
