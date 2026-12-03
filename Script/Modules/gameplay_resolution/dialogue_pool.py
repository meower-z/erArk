"""
按行为与事件归属的口上池（dialogue_pool）
=========================================
每个行为或事件结算在自身口上钩子处拥有独立的 DialoguePool。
启动阶段通过 register 向一个或多个池登记纯函数条目 (weight, render)；
运行阶段传入只读状态快照与随机源，按线性扫描重算权重、过滤零权条目，
并在命中后仅对唯一中选条目执行 render 物化文本。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import random
from typing import Protocol

type WeightFn[S] = Callable[[S], float]
""" 权重函数签名：接收只读状态快照，返回非正数表示该条目不生效。 """
type RenderFn[S, R] = Callable[[S], R]
""" 渲染函数签名：仅在条目中选时接收只读状态快照并物化文本结果。 """


class WeightedRng(Protocol):
    """支持按权重抽样与等权抽取的随机源协议。"""

    def choices[T](
        self,
        population: Sequence[T],
        weights: Sequence[float] | None = None,
        *,
        k: int = 1,
    ) -> list[T]:
        """按权重从 population 中抽取 k 个元素。"""
        ...

    def choice[T](self, seq: Sequence[T]) -> T:
        """从非空序列 seq 中等概率抽取一个元素。"""
        ...


@dataclass(frozen=True, slots=True)
class DialogueEntry[S, R]:
    """口上池中的单条不可变纯函数条目。"""

    weight: WeightFn[S]
    render: RenderFn[S, R]
    entry_id: str = ""
    source: str = ""


@dataclass(frozen=True, slots=True)
class SampledDialogue[R]:
    """一次池抽样命中的结果，包含条目编号、有效权重、已物化文本与来源标识。"""

    entry_id: str
    weight: float
    text: R
    source: str = ""


class DialoguePool[S, R]:
    """归属单个行为或事件钩子的平铺列表口上池，支持启动期登记与运行期按权抽样。"""

    __slots__ = ("_name", "_entries")

    def __init__(self, name: str) -> None:
        """
        创建绑定到指定行为或事件钩子名称的空口上池。
        Keyword arguments:
        name -- str，归属该池的行为或事件钩子标识
        """
        self._name = name
        self._entries: list[DialogueEntry[S, R]] = []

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
        weight: WeightFn[S],
        render: RenderFn[S, R],
        *,
        entry_id: str = "",
        source: str = "",
    ) -> DialogueEntry[S, R]:
        """
        向本口上池登记一条纯函数口上条目并返回条目句柄。
        Keyword arguments:
        weight -- WeightFn[S]，只读快照到权重的纯函数，返回 <= 0 视为不生效
        render -- RenderFn[S, R]，仅在条目中选时调用的纯渲染函数
        entry_id -- str，可选条目标识，用于稳定排序与诊断
        source -- str，可选登记来源标识，用于按插件或数据加载器批量清理
        Return arguments:
        DialogueEntry[S, R] -- 已登记的不可变条目对象
        """
        entry = DialogueEntry(
            weight=weight,
            render=render,
            entry_id=entry_id,
            source=source,
        )
        self._entries.append(entry)
        return entry

    def unregister(self, entry: DialogueEntry[S, R]) -> bool:
        """
        按对象身份移除单条已登记条目。
        Keyword arguments:
        entry -- DialogueEntry[S, R]，register 返回的条目句柄
        Return arguments:
        bool -- 找到并移除时返回 True，否则返回 False
        """
        for index, current in enumerate(self._entries):
            if current is entry:
                del self._entries[index]
                return True
        return False

    def unregister_source(self, source: str) -> int:
        """
        移除所有来源等于 source 的条目，保留其他插件登记的条目。
        Keyword arguments:
        source -- str，待清理的来源标识
        Return arguments:
        int -- 实际移除的条目数量
        """
        before = len(self._entries)
        self._entries = [
            entry for entry in self._entries if entry.source != source
        ]
        return before - len(self._entries)

    def clear(self) -> None:
        """清空本口上池中的全部条目。"""
        self._entries.clear()

    def sample_match(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        tiered: bool = False,
    ) -> SampledDialogue[R] | None:
        """
        线性评估全部条目权重，按权抽中一条并仅对该条目执行 render 返回完整命中结果。
        Keyword arguments:
        snapshot -- S，运行期只读状态快照
        rng -- WeightedRng | None，可选随机源，未提供时使用标准库 random
        tiered -- bool，为真时先按不同权重档加权抽档、再在档内按序等权抽取
        Return arguments:
        SampledDialogue[R] | None -- 命中时返回结果对象，无正权重条目时返回 None
        """
        entries = self._entries
        if not entries:
            return None
        if tiered:
            return self._sample_tiered(entries, snapshot, rng)
        return self._sample_proportional(entries, snapshot, rng)

    def sample(
        self,
        snapshot: S,
        rng: WeightedRng | None = None,
        *,
        tiered: bool = False,
    ) -> R | None:
        """
        线性评估权重、抽中一条并仅对中选条目执行 render，返回物化结果或 None。
        Keyword arguments:
        snapshot -- S，运行期只读状态快照
        rng -- WeightedRng | None，可选随机源，未提供时使用标准库 random
        tiered -- bool，为真时按权重档分层抽样
        Return arguments:
        R | None -- 中选条目的渲染结果，无生效条目时返回 None
        """
        match = self.sample_match(snapshot, rng, tiered=tiered)
        return None if match is None else match.text

    def _sample_proportional(
        self,
        entries: list[DialogueEntry[S, R]],
        snapshot: S,
        rng: WeightedRng | None,
    ) -> SampledDialogue[R] | None:
        """按各生效条目自身权重比例直接抽样，仅对中选条目调用 render。"""
        active_entries: list[DialogueEntry[S, R]] = []
        active_weights: list[float] = []
        for entry in entries:
            weight = entry.weight(snapshot)
            if weight > 0:
                active_entries.append(entry)
                active_weights.append(weight)
        if not active_entries:
            return None
        choices_fn = random.choices if rng is None else rng.choices
        picked = choices_fn(
            range(len(active_entries)), weights=active_weights, k=1
        )[0]
        chosen = active_entries[picked]
        return SampledDialogue(
            entry_id=chosen.entry_id,
            weight=active_weights[picked],
            text=chosen.render(snapshot),
            source=chosen.source,
        )

    def _sample_tiered(
        self,
        entries: list[DialogueEntry[S, R]],
        snapshot: S,
        rng: WeightedRng | None,
    ) -> SampledDialogue[R] | None:
        """按首次出现的不同权重分档加权抽档，再在档内按 (entry_id, idx) 稳定排序等权抽取。"""
        tiers: dict[
            float, list[tuple[tuple[str, int], DialogueEntry[S, R]]]
        ] = {}
        for idx, entry in enumerate(entries):
            weight = entry.weight(snapshot)
            if weight > 0:
                bucket = tiers.get(weight)
                if bucket is None:
                    bucket = []
                    tiers[weight] = bucket
                bucket.append(((entry.entry_id, idx), entry))
        if not tiers:
            return None
        choices_fn = random.choices if rng is None else rng.choices
        choice_fn = random.choice if rng is None else rng.choice
        tier_weights = list(tiers.keys())
        chosen_weight = choices_fn(tier_weights, weights=tier_weights, k=1)[0]
        bucket = tiers[chosen_weight]
        bucket.sort(key=lambda item: item[0])
        chosen = choice_fn(bucket)[1]
        return SampledDialogue(
            entry_id=chosen.entry_id,
            weight=chosen_weight,
            text=chosen.render(snapshot),
            source=chosen.source,
        )


class DialogueRegistry[S, R]:
    """按行为或事件钩子标识管理多个独立 DialoguePool 的注册表。"""

    __slots__ = ("_pools",)

    def __init__(self) -> None:
        """初始化空的口上池注册表。"""
        self._pools: dict[str, DialoguePool[S, R]] = {}

    def pool(self, hook_id: str) -> DialoguePool[S, R]:
        """
        获取绑定到 hook_id 的口上池，不存在时按需创建。
        Keyword arguments:
        hook_id -- str，行为或事件钩子标识
        Return arguments:
        DialoguePool[S, R] -- 对应的口上池实例
        """
        existing = self._pools.get(hook_id)
        if existing is None:
            existing = DialoguePool(hook_id)
            self._pools[hook_id] = existing
        return existing

    def get(self, hook_id: str) -> DialoguePool[S, R] | None:
        """
        只读查找绑定到 hook_id 的口上池，不存在时返回 None。
        Keyword arguments:
        hook_id -- str，行为或事件钩子标识
        Return arguments:
        DialoguePool[S, R] | None -- 已有池实例或 None
        """
        return self._pools.get(hook_id)

    def hook_ids(self) -> tuple[str, ...]:
        """返回当前已创建口上池的全部钩子标识元组。"""
        return tuple(self._pools.keys())

    def unregister_source(self, source: str) -> int:
        """
        从所有已创建的口上池中移除指定来源的条目。
        Keyword arguments:
        source -- str，待清理的来源标识
        Return arguments:
        int -- 累计移除的条目总数
        """
        removed = 0
        for current in self._pools.values():
            removed += current.unregister_source(source)
        return removed

    def clear(self) -> None:
        """清空注册表中的全部口上池。"""
        self._pools.clear()
