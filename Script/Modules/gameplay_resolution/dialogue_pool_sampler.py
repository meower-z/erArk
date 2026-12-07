"""
口上池多标签分桶与最小熵饱和度平衡抽样器（dialogue_pool_sampler）：
提供领域无关的优先级分层、动态标签权重注册表与 50% 硬单句饱和上限的
注水溢出概率解析及平衡抽样执行。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import IntEnum
import random
from typing import Protocol

__all__ = [
    "BalancedItem",
    "BucketStats",
    "PriorityLayer",
    "SampledDialogue",
    "TagRegistry",
    "TagWeightFn",
    "WeightedRng",
    "compute_bucket_probabilities",
    "sample_balanced_items",
    "sample_linear_rows",
]

type TagWeightFn[S] = Callable[[S], float | None]
type _LinearKey = tuple[str, int]


class PriorityLayer(IntEnum):
    """领域无关的口上优先级分层，高非空层对低层严格截断。"""

    FALLBACK = 0
    NORMAL = 1
    INTERCEPT = 2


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
class SampledDialogue[R]:
    """一次池抽样命中结果，含条目编号、有效权重、渲染文本与来源标识。"""

    entry_id: str
    weight: float
    text: R
    source: str = ""


class _EntryLike[S, R](Protocol):
    """平衡抽样器读取条目元信息与惰性渲染所需的最小协议。"""

    @property
    def entry_id(self) -> str: ...

    @property
    def source(self) -> str: ...

    @property
    def render(self) -> Callable[[S], R]: ...


@dataclass(frozen=True, slots=True)
class BalancedItem[S, R]:
    """传入平衡抽样器的单个激活候选单元（单条或等权子组）。"""

    entries: tuple[_EntryLike[S, R], ...]
    leaf_weight: float
    layer: int
    tags: frozenset[str]
    full_saturation: bool


@dataclass(frozen=True, slots=True)
class BucketStats:
    """单个标签组合桶的目标倍率与桶内叶权重统计。"""

    target_weight: float
    total_leaf_weight: float
    max_static_weight: float


class TagRegistry[S]:
    """动态标签权重注册表，支持常数倍率与按快照求值的回调。"""

    __slots__ = ("_tags",)

    def __init__(self) -> None:
        """初始化空的标签权重注册表。"""
        self._tags: dict[str, TagWeightFn[S] | float] = {}

    def register(self, tag: str, weight: TagWeightFn[S] | float | int) -> None:
        """登记或覆盖标签权重，整数与浮点数规范化为浮点常权。"""
        self._tags[tag] = (
            float(weight) if isinstance(weight, (int, float)) else weight
        )

    def unregister(self, tag: str) -> bool:
        """移除已登记标签并返回是否存在。"""
        return self._tags.pop(tag, None) is not None

    def clear(self) -> None:
        """清空全部已登记标签。"""
        self._tags.clear()

    def resolve(
        self, tag: str, snapshot: S, cache: dict[str, float | None]
    ) -> float | None:
        """解析标签在当前快照下的有效倍率并在单次抽样内记忆化缓存。"""
        if tag in cache:
            return cache[tag]
        spec = self._tags.get(tag)
        if spec is None:
            val: float | None = None
        elif isinstance(spec, float):
            val = spec
        else:
            raw = spec(snapshot)
            val = None if raw is None else float(raw)
        cache[tag] = val
        return val


def compute_bucket_probabilities(
    buckets: Sequence[BucketStats], max_single_prob: float = 0.5
) -> tuple[float, ...]:
    """按最小熵等效条目数上限与注水溢出算法解析各标签桶的精确抽样概率。"""
    n = len(buckets)
    if n == 0:
        return ()
    if n == 1:
        return (1.0,)
    if max_single_prob <= 0.0:
        raise ValueError("max_single_prob 必须大于 0")

    weights = [b.target_weight for b in buckets]
    if max_single_prob >= 1.0:
        tot = sum(weights)
        if tot <= 0.0:
            return tuple(1.0 / n for _ in range(n))
        return tuple(w / tot for w in weights)

    caps = [
        (
            1.0
            if b.max_static_weight <= 0.0
            else min(
                1.0,
                max_single_prob * (b.total_leaf_weight / b.max_static_weight),
            )
        )
        for b in buckets
    ]
    alloc = [0.0] * n
    active = list(range(n))
    rem = 1.0
    while active and rem > 1e-12:
        tot_w = sum(weights[i] for i in active)
        if tot_w <= 0.0:
            break
        newly_capped = [
            i for i in active if rem * weights[i] / tot_w >= caps[i]
        ]
        if not newly_capped:
            for i in active:
                alloc[i] = rem * weights[i] / tot_w
            rem = 0.0
            break
        for i in newly_capped:
            alloc[i] = caps[i]
            rem -= caps[i]
        rem = max(0.0, rem)
        capped_set = set(newly_capped)
        active = [i for i in active if i not in capped_set]

    if rem > 0.0:
        orig_tot = sum(weights)
        if orig_tot > 0.0:
            for i in range(n):
                alloc[i] += rem * weights[i] / orig_tot
        else:
            share = rem / n
            for i in range(n):
                alloc[i] += share
    return tuple(alloc)


def _pick_from_items[S, R](
    items: Sequence[BalancedItem[S, R]],
    snapshot: S,
    rng: WeightedRng | None,
) -> SampledDialogue[R]:
    """在同桶或拦截层内按叶权重乘以子组规模抽选并仅对中选条目执行渲染。"""
    choices = random.choices if rng is None else rng.choices
    choice = random.choice if rng is None else rng.choice
    if len(items) == 1:
        chosen_item = items[0]
    else:
        ws = [it.leaf_weight * len(it.entries) for it in items]
        chosen_item = choices(items, weights=ws, k=1)[0]
    es = chosen_item.entries
    chosen = es[0] if len(es) == 1 else choice(es)
    return SampledDialogue(
        chosen.entry_id,
        chosen_item.leaf_weight,
        chosen.render(snapshot),
        chosen.source,
    )


def sample_balanced_items[S, R](
    items: Sequence[BalancedItem[S, R]],
    snapshot: S,
    tag_registry: TagRegistry[S],
    rng: WeightedRng | None = None,
    *,
    max_single_prob: float = 0.5,
) -> SampledDialogue[R] | None:
    """对候选单元执行标签禁用过滤、最高层截断与最小熵分桶平衡抽样。"""
    if not items:
        return None
    if max_single_prob <= 0.0:
        raise ValueError("max_single_prob 必须大于 0")

    tag_cache: dict[str, float | None] = {}
    by_layer: dict[int, list[BalancedItem[S, R]]] = {}
    for it in items:
        by_layer.setdefault(it.layer, []).append(it)

    for layer in sorted(by_layer.keys(), reverse=True):
        layer_items = by_layer[layer]
        kept: list[tuple[BalancedItem[S, R], frozenset[str], float]] = []
        for it in layer_items:
            if not it.tags:
                kept.append((it, frozenset(), 1.0))
                continue
            active_tags: list[str] = []
            prod = 1.0
            disabled = False
            for tag in sorted(it.tags):
                val = tag_registry.resolve(tag, snapshot, tag_cache)
                if val is None:
                    continue
                if val <= 0.0:
                    disabled = True
                    break
                active_tags.append(tag)
                prod *= val
            if not disabled:
                kept.append((it, frozenset(active_tags), prod))
        if not kept:
            continue

        layer_cap = 1.0 if layer >= PriorityLayer.INTERCEPT else max_single_prob

        bucket_items: dict[frozenset[str], list[BalancedItem[S, R]]] = {}
        bucket_target: dict[frozenset[str], float] = {}
        bucket_total: dict[frozenset[str], float] = {}
        bucket_max_static: dict[frozenset[str], float] = {}
        for it, bkey, prod in kept:
            if bkey not in bucket_items:
                bucket_items[bkey] = [it]
                bucket_target[bkey] = prod
                bucket_total[bkey] = it.leaf_weight * len(it.entries)
                bucket_max_static[bkey] = (
                    0.0 if it.full_saturation else it.leaf_weight
                )
            else:
                bucket_items[bkey].append(it)
                bucket_total[bkey] += it.leaf_weight * len(it.entries)
                if (
                    not it.full_saturation
                    and it.leaf_weight > bucket_max_static[bkey]
                ):
                    bucket_max_static[bkey] = it.leaf_weight

        ordered_keys = sorted(
            bucket_items.keys(), key=lambda k: tuple(sorted(k))
        )
        if len(ordered_keys) == 1:
            chosen_key = ordered_keys[0]
        else:
            stats = [
                BucketStats(
                    bucket_target[k], bucket_total[k], bucket_max_static[k]
                )
                for k in ordered_keys
            ]
            probs = compute_bucket_probabilities(
                stats, max_single_prob=layer_cap
            )
            choices = random.choices if rng is None else rng.choices
            chosen_key = choices(ordered_keys, weights=probs, k=1)[0]
        return _pick_from_items(bucket_items[chosen_key], snapshot, rng)

    return None


def sample_linear_rows[S, R](
    rows: Sequence[tuple[_LinearKey, Callable[[S], float], _EntryLike[S, R]]],
    snapshot: S,
    rng: WeightedRng | None,
    tiered: bool,
) -> SampledDialogue[R] | None:
    """无门控独立函数池的直接线性抽样快路径，与原扫描保持零额外开销。"""
    choices = random.choices if rng is None else rng.choices
    if not tiered:
        ae: list[_EntryLike[S, R]] = []
        aw: list[float] = []
        for _, fn, e in rows:
            if (w := fn(snapshot)) > 0:
                ae.append(e)
                aw.append(w)
        if not ae:
            return None
        i = choices(range(len(ae)), weights=aw, k=1)[0]
        chosen, chosen_w = ae[i], aw[i]
    else:
        tiers: dict[float, list[tuple[_LinearKey, _EntryLike[S, R]]]] = {}
        for k, fn, e in rows:
            if (w := fn(snapshot)) > 0:
                if (bucket := tiers.get(w)) is None:
                    tiers[w] = [(k, e)]
                else:
                    bucket.append((k, e))
        if not tiers:
            return None
        choice = random.choice if rng is None else rng.choice
        tw = list(tiers.keys())
        chosen_w = choices(tw, weights=tw, k=1)[0]
        bucket = tiers[chosen_w]
        bucket.sort(key=lambda item: item[0])
        chosen = choice(bucket)[1]
    return SampledDialogue(
        chosen.entry_id, chosen_w, chosen.render(snapshot), chosen.source
    )
