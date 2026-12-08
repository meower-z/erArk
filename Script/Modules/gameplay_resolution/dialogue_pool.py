"""
按行为与事件归属的口上池（dialogue_pool）：启动期登记常权或纯函数条目及可选门控，
运行期对无门控独立函数池走零开销线性快路径，对门控或共享权重池惰性构建三级自适应索引
（递归聚类 -> 门控组 -> 等权子组），整子组抽样且仅对唯一中选条目执行 render。
"""

from __future__ import annotations

from collections.abc import Iterable
import random

from Script.Modules.gameplay_resolution.dialogue_pool_index import (
    DialogueEntry,
    RenderFn,
    WeightFn,
    _build_gate_groups,
    _build_linear,
    _EqualWeightSubgroup,
    _GateGroup,
    _LinearRow,
    _SubgroupSequence,
)
from Script.Modules.gameplay_resolution.dialogue_pool_sampler import (
    BalancedItem,
    BucketStats,
    PriorityLayer,
    SampledDialogue,
    TagRegistry,
    TagWeightFn,
    WeightedRng,
    compute_bucket_probabilities,
    sample_balanced_items,
    sample_linear_rows,
)
from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    Condition,
    ConditionFilter,
    ConditionSortKey,
    Pred,
    PredicateEvalFn,
)

__all__ = [
    "AttrContains",
    "AttrEq",
    "BucketStats",
    "Condition",
    "ConditionSortKey",
    "DialogueEntry",
    "DialoguePool",
    "DialogueRegistry",
    "Pred",
    "PredicateEvalFn",
    "PriorityLayer",
    "RenderFn",
    "SampledDialogue",
    "TagRegistry",
    "TagWeightFn",
    "WeightFn",
    "WeightedRng",
    "compute_bucket_probabilities",
]

type _ActiveSg[S, R] = tuple[_EqualWeightSubgroup[S, R], float]


class DialoguePool[S, R]:
    """归属单个行为或事件钩子的口上池，内置惰性三级筛选索引与整子组抽样。"""

    __slots__ = (
        "_name",
        "_entries",
        "_predicate_eval",
        "_tag_registry",
        "_index",
        "_linear",
    )

    def __init__(
        self,
        name: str,
        *,
        predicate_eval: PredicateEvalFn[S] | None = None,
        tag_registry: TagRegistry[S] | None = None,
    ) -> None:
        """创建绑定到钩子名称的空口上池，可选提供命名谓词求值器与标签注册表。"""
        self._name = name
        self._entries: list[DialogueEntry[S, R]] = []
        self._predicate_eval = predicate_eval
        self._tag_registry = (
            TagRegistry() if tag_registry is None else tag_registry
        )
        self._index: ConditionFilter[_GateGroup[S, R]] | None = None
        self._linear: tuple[_LinearRow[S, R], ...] | None = None

    @property
    def tag_registry(self) -> TagRegistry[S]:
        """返回本池绑定的标签权重注册表（由 DialogueRegistry 创建的池共享同一实例）。"""
        return self._tag_registry

    def register_tag(
        self, tag: str, weight: TagWeightFn[S] | float | int
    ) -> None:
        """向当前绑定的标签注册表登记或更新标签倍率（共享注册表时影响同表全部池）。"""
        self._tag_registry.register(tag, weight)

    def unregister_tag(self, tag: str) -> bool:
        """从当前绑定的标签注册表移除标签（共享注册表时影响同表全部池）并返回是否存在。"""
        return self._tag_registry.unregister(tag)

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
        gates: Iterable[Condition] = (),
        layer: int = PriorityLayer.NORMAL,
        tags: Iterable[str] = (),
        full_saturation: bool = False,
    ) -> DialogueEntry[S, R]:
        """登记口上条目并返回句柄，规范化权重、门控与标签并使索引失效。"""
        w: WeightFn[S] | float = (
            float(weight) if isinstance(weight, (int, float)) else weight
        )
        g: tuple[Condition, ...] = ()
        if gates:
            g = tuple(sorted(set(gates), key=lambda x: x.sort_key()))
        t = tags if isinstance(tags, frozenset) else frozenset(tags)
        entry = DialogueEntry(
            w, render, entry_id, source, g, layer, t, full_saturation
        )
        self._entries.append(entry)
        self._index = self._linear = None
        return entry

    def unregister(self, entry: DialogueEntry[S, R]) -> bool:
        """按对象身份移除单条条目，移除成功时使内部索引失效。"""
        for idx, cur in enumerate(self._entries):
            if cur is entry:
                del self._entries[idx]
                self._index = self._linear = None
                return True
        return False

    def unregister_source(self, source: str) -> int:
        """移除来源等于 source 的全部条目，有变更时使索引失效并返回移除数。"""
        kept = [e for e in self._entries if e.source != source]
        if removed := len(self._entries) - len(kept):
            self._entries = kept
            self._index = self._linear = None
        return removed

    def clear(self) -> None:
        """清空本口上池全部条目并重置内部索引。"""
        self._entries.clear()
        self._index = self._linear = None

    def _evaluate_active(
        self, index: ConditionFilter[_GateGroup[S, R]], snapshot: S
    ) -> list[_ActiveSg[S, R]]:
        """筛选命中组并评估各子组正权重，按登记序返回。"""
        active: list[_ActiveSg[S, R]] = []
        for grp in index.match(snapshot, self._predicate_eval):
            s = grp.single_const_subgroup
            if s is not None and isinstance(s.weight, float):
                active.append((s, s.weight))
                continue
            for sg in grp.subgroups:
                sw = sg.weight
                w = sw if isinstance(sw, float) else sw(snapshot)
                if w > 0.0:
                    active.append((sg, w))
        if len(active) > 1:
            active.sort(key=lambda item: item[0].first_reg_index)
        return active

    def _ensure_plan(self) -> None:
        """惰性构建无门控线性快路径表或三级自适应门控索引。"""
        if self._index is None and self._linear is None:
            if (lin := _build_linear(self._entries)) is not None:
                self._linear = lin
            else:
                self._index = ConditionFilter.build(
                    (grp.gates, grp)
                    for grp in _build_gate_groups(self._entries)
                )

    def sample_match(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        tiered: bool = False,
    ) -> SampledDialogue[R] | None:
        """通过自适应索引与整子组抽样命中一条口上，仅对中选条目执行 render。"""
        if not self._entries:
            return None
        self._ensure_plan()
        if self._linear is not None:
            return sample_linear_rows(self._linear, snapshot, rng, tiered)
        if self._index is None or not (
            active := self._evaluate_active(self._index, snapshot)
        ):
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

    def sample_balanced_match(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        max_single_prob: float = 0.5,
    ) -> SampledDialogue[R] | None:
        """按优先级分层、多标签分桶与最小熵饱和上限抽样命中一条口上。"""
        if not self._entries:
            return None
        self._ensure_plan()
        items: list[BalancedItem[S, R]]
        if self._linear is not None:
            items = [
                BalancedItem((e,), w, e.layer, e.tags, e.full_saturation)
                for _, fn, e in self._linear
                if (w := fn(snapshot)) > 0.0
            ]
        elif self._index is not None:
            items = [
                BalancedItem(
                    sg.entries, w, sg.layer, sg.tags, sg.full_saturation
                )
                for sg, w in self._evaluate_active(self._index, snapshot)
            ]
        else:
            return None
        return sample_balanced_items(
            items,
            snapshot,
            self._tag_registry,
            rng,
            max_single_prob=max_single_prob,
        )

    def sample_balanced(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        max_single_prob: float = 0.5,
    ) -> R | None:
        """按平衡多标签模型抽中一条生效口上并仅对中选条目执行 render。"""
        m = self.sample_balanced_match(
            snapshot, rng, max_single_prob=max_single_prob
        )
        return None if m is None else m.text


class DialogueRegistry[S, R]:
    """按行为或事件钩子标识管理多个独立 DialoguePool 的注册表。"""

    __slots__ = ("_pools", "_predicate_eval", "_tag_registry")

    def __init__(
        self,
        *,
        predicate_eval: PredicateEvalFn[S] | None = None,
        tag_registry: TagRegistry[S] | None = None,
    ) -> None:
        """初始化空的口上池注册表，并将谓词求值器与共享标签注册表透传给新建池。"""
        self._pools: dict[str, DialoguePool[S, R]] = {}
        self._predicate_eval = predicate_eval
        self._tag_registry = (
            TagRegistry() if tag_registry is None else tag_registry
        )

    @property
    def tag_registry(self) -> TagRegistry[S]:
        """返回注册表持有的共享标签权重注册表。"""
        return self._tag_registry

    def register_tag(
        self, tag: str, weight: TagWeightFn[S] | float | int
    ) -> None:
        """在共享标签注册表中登记或更新标签倍率。"""
        self._tag_registry.register(tag, weight)

    def unregister_tag(self, tag: str) -> bool:
        """从共享标签注册表移除标签并返回是否存在。"""
        return self._tag_registry.unregister(tag)

    def pool(self, hook_id: str) -> DialoguePool[S, R]:
        """获取绑定到 hook_id 的口上池，不存在时按需创建。"""
        if (p := self._pools.get(hook_id)) is None:
            p = self._pools[hook_id] = DialoguePool(
                hook_id,
                predicate_eval=self._predicate_eval,
                tag_registry=self._tag_registry,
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
