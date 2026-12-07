"""
通用声明式条件自适应筛选引擎（_filter）：
提供领域无关的声明式条件原语（AttrEq / AttrContains / Pred）与
零先验选择性递归聚类筛选索引 ConditionFilter，支持单次查询属性与谓词记忆化缓存。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from typing import Any

from Script.Kernel._native import load_native

_rust = load_native()

type PredicateEvalFn[S] = Callable[[S, str], bool]
type ConditionSortKey = tuple[int, str, str, str]
type _AttrMap[T] = tuple[tuple[str, dict[Hashable, _ClusterNode[T]]], ...]
type _GroupedItem[T] = tuple[frozenset[Condition], tuple[T, ...]]

_LEAF_GROUP_THRESHOLD = 16
_MISSING = object()
_UNIQUE_BOX = frozenset((set, frozenset, dict))
_FAST_BOX = frozenset((set, frozenset, dict, tuple, list))


@dataclass(frozen=True, slots=True)
class AttrEq:
    """属性等值条件：匹配 getattr(snapshot, attr) == value。"""

    attr: str
    value: Hashable

    def sort_key(self) -> ConditionSortKey:
        """返回确定性排序键。"""
        return (0, self.attr, type(self.value).__qualname__, repr(self.value))


@dataclass(frozen=True, slots=True)
class AttrContains:
    """属性包含条件：匹配 value in getattr(snapshot, attr)。"""

    attr: str
    value: Hashable

    def sort_key(self) -> ConditionSortKey:
        """返回确定性排序键。"""
        return (1, self.attr, type(self.value).__qualname__, repr(self.value))


@dataclass(frozen=True, slots=True)
class Pred:
    """命名布尔谓词条件：通过 predicate_eval 或快照 eval_predicate 求值。"""

    name: str

    def sort_key(self) -> ConditionSortKey:
        """返回确定性排序键。"""
        return (2, self.name, "", "")


type Condition = AttrEq | AttrContains | Pred


@dataclass(frozen=True, slots=True)
class _ClusterNode[T]:
    """按零先验选择性递归划分的内部聚类节点。"""

    ready: tuple[T, ...]
    leaves: tuple[tuple[tuple[Condition, ...], tuple[T, ...]], ...]
    attr_eq_clusters: _AttrMap[T]
    attr_contains_clusters: _AttrMap[T]
    pred_clusters: tuple[tuple[str, _ClusterNode[T]], ...]


def _build_cluster_node[T](groups: list[_GroupedItem[T]]) -> _ClusterNode[T]:
    """按零先验选择性递归构造聚类节点（属性条件优先于谓词，谓词高频粗筛优先）。"""
    ready: list[T] = []
    rem_list: list[_GroupedItem[T]] = []
    for rem, payloads in groups:
        if rem:
            rem_list.append((rem, payloads))
        else:
            ready.extend(payloads)
    if not rem_list:
        return _ClusterNode(tuple(ready), (), (), (), ())
    freq = Counter(c for rem, _ in rem_list for c in rem)
    total = len(rem_list)

    def _leaf_key(c: Condition) -> tuple[bool, int, ConditionSortKey]:
        return (isinstance(c, Pred), freq[c], c.sort_key())

    if total <= _LEAF_GROUP_THRESHOLD:
        leaves = tuple(
            (tuple(sorted(rem, key=_leaf_key)), payloads)
            for rem, payloads in rem_list
        )
        return _ClusterNode(tuple(ready), leaves, (), (), ())

    def _head_key(c: Condition) -> tuple[int, int, ConditionSortKey]:
        if isinstance(c, Pred):
            return (2, -freq[c], c.sort_key())
        return (0 if freq[c] < total else 1, freq[c], c.sort_key())

    buckets: dict[Condition, list[_GroupedItem[T]]] = defaultdict(list)
    for rem, payloads in rem_list:
        chosen = min(rem, key=_head_key)
        buckets[chosen].append((rem - {chosen}, payloads))
    eq_map: dict[str, dict[Hashable, _ClusterNode[T]]] = defaultdict(dict)
    in_map: dict[str, dict[Hashable, _ClusterNode[T]]] = defaultdict(dict)
    pred_nodes: list[tuple[str, _ClusterNode[T]]] = []
    for cond, bucket_groups in sorted(
        buckets.items(), key=lambda x: (-len(x[1]), x[0].sort_key())
    ):
        child = _build_cluster_node(bucket_groups)
        if isinstance(cond, AttrEq):
            eq_map[cond.attr][cond.value] = child
        elif isinstance(cond, AttrContains):
            in_map[cond.attr][cond.value] = child
        else:
            pred_nodes.append((cond.name, child))
    return _ClusterNode(
        tuple(ready),
        (),
        tuple(eq_map.items()),
        tuple(in_map.items()),
        tuple(pred_nodes),
    )


def _build_rust_filter[T](
    rust_mod: Any, items: Iterable[tuple[Iterable[Condition], T]]
) -> tuple[Any, int]:
    """将条件条目编码为规格表并构建 Rust 聚类筛选索引。"""
    cond_ids: dict[Condition, int] = {}
    specs: list[tuple[int, str, int, ConditionSortKey]] = []
    values: list[Any] = []
    encoded_items: list[tuple[list[int], int]] = []
    payloads: list[T] = []
    for conditions, payload in items:
        pid = len(payloads)
        payloads.append(payload)
        cids: list[int] = []
        for cond in conditions:
            cid = cond_ids.get(cond)
            if cid is None:
                cid = len(specs)
                cond_ids[cond] = cid
                if isinstance(cond, Pred):
                    specs.append((2, cond.name, 0, cond.sort_key()))
                else:
                    vid = len(values)
                    values.append(cond.value)
                    kind = 0 if isinstance(cond, AttrEq) else 1
                    specs.append((kind, cond.attr, vid, cond.sort_key()))
            cids.append(cid)
        encoded_items.append((cids, pid))
    if not payloads:
        return (None, 0)
    return (
        rust_mod.RustConditionFilter(specs, values, encoded_items, payloads),
        len(payloads),
    )


class ConditionFilter[T]:
    """领域无关的声明式条件自适应筛选索引。"""

    __slots__ = ("_root", "_rust_filter", "_size")

    def __init__(
        self,
        root: _ClusterNode[T] | None,
        size: int,
        rust_filter: Any = None,
    ) -> None:
        """使用已构建的聚类根节点或原生筛选器与载荷总数初始化筛选索引。"""
        self._root = root
        self._rust_filter = rust_filter
        self._size = size

    @classmethod
    def build(
        cls, items: Iterable[tuple[Iterable[Condition], T]]
    ) -> ConditionFilter[T]:
        """按条件集合合并载荷并构建自适应递归聚类筛选索引。"""
        if _rust is not None:
            rust_filter, size = _build_rust_filter(_rust, items)
            if size == 0:
                return cls(_ClusterNode((), (), (), (), ()), 0)
            return cls(None, size, rust_filter=rust_filter)
        grouped: dict[frozenset[Condition], list[T]] = defaultdict(list)
        size = 0
        for conditions, payload in items:
            cond_set = (
                conditions
                if isinstance(conditions, frozenset)
                else frozenset(conditions)
            )
            grouped[cond_set].append(payload)
            size += 1
        if size == 0:
            return cls(_ClusterNode((), (), (), (), ()), 0)
        groups: list[_GroupedItem[T]] = [
            (cond_set, tuple(payloads))
            for cond_set, payloads in grouped.items()
        ]
        return cls(_build_cluster_node(groups), size)

    def __len__(self) -> int:
        """返回索引内已登记载荷的总数量。"""
        if self._rust_filter is not None:
            return int(len(self._rust_filter))
        return self._size

    def match[S](
        self,
        snapshot: S,
        predicate_eval: PredicateEvalFn[S] | None = None,
        *,
        attr_cache: dict[str, Any] | None = None,
        pred_cache: dict[str, bool] | None = None,
    ) -> list[T]:
        """带单次查询属性与谓词缓存地遍历聚类树，返回全部命中载荷。"""
        if self._size == 0:
            return []
        if self._rust_filter is not None:
            return self._rust_filter.match(
                snapshot,
                predicate_eval,
                attr_cache=attr_cache,
                pred_cache=pred_cache,
            )
        assert self._root is not None
        a_cache: dict[str, Any] = {} if attr_cache is None else attr_cache
        p_cache: dict[str, bool] = {} if pred_cache is None else pred_cache

        def _get_attr(attr: str) -> Any:
            if (val := a_cache.get(attr, _MISSING)) is _MISSING:
                val = a_cache[attr] = getattr(snapshot, attr)
            return val

        def _eval_pred(name: str) -> bool:
            if (cached := p_cache.get(name)) is not None:
                return cached
            if predicate_eval is not None:
                res = bool(predicate_eval(snapshot, name))
            else:
                method = getattr(snapshot, "eval_predicate", None)
                if not callable(method):
                    raise TypeError(f"无法求值 Pred({name!r})：缺少谓词求值器")
                res = bool(method(name))
            p_cache[name] = res
            return res

        def _match_cond(cond: Condition) -> bool:
            if isinstance(cond, AttrEq):
                return bool(_get_attr(cond.attr) == cond.value)
            if isinstance(cond, AttrContains):
                return bool(cond.value in _get_attr(cond.attr))
            return _eval_pred(cond.name)

        matched: list[T] = []
        stack: list[_ClusterNode[T]] = [self._root]
        while stack:
            node = stack.pop()
            if node.ready:
                matched.extend(node.ready)
            for rem, payloads in node.leaves:
                if all(_match_cond(c) for c in rem):
                    matched.extend(payloads)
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
