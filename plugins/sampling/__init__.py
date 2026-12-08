"""
随机采样插件公开入口（plugins.sampling）：
提供领域无关的确定性伪随机数生成器 SamplingRng 与离散加权分布 WeightedDistribution，
原生扩展可用时委托给 Rust sampling crate，缺失时回退至逐位等价的纯 Python 实现。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from Script.Kernel._native import load_native
from plugins.sampling._fallback import PySamplingRng, PyWeightedDistribution

_rust = load_native()


class SamplingRng:
    """确定性伪随机数生成器（SplitMix64 播种 + Xoshiro256**），Rust 与 Python 逐位一致。"""

    __slots__ = ("_impl", "_is_native")

    def __init__(self, seed: int = 0) -> None:
        """使用 64 位无符号整数种子初始化确定性随机数生成器。"""
        if _rust is not None:
            self._impl: Any = _rust.RustSamplingRng(seed)
            self._is_native = True
        else:
            self._impl = PySamplingRng(seed)
            self._is_native = False

    @classmethod
    def _wrap(cls, impl: Any, is_native: bool) -> SamplingRng:
        """由底层后端对象构造门面包装实例。"""
        inst = cls.__new__(cls)
        inst._impl = impl
        inst._is_native = is_native
        return inst

    @classmethod
    def from_state(cls, state: Iterable[int]) -> SamplingRng:
        """从 4 个非全零 uint64 状态字还原生成器。"""
        if _rust is not None:
            return cls._wrap(_rust.RustSamplingRng.from_state(state), True)
        return cls._wrap(PySamplingRng.from_state(state), False)

    @property
    def state(self) -> tuple[int, int, int, int]:
        """返回当前 4 个 uint64 内部状态字，可用于确定性存档与复现。"""
        return self._impl.state

    def copy(self) -> SamplingRng:
        """返回当前状态下的独立副本。"""
        return SamplingRng._wrap(self._impl.copy(), self._is_native)

    def next_u64(self) -> int:
        """推进状态并返回下一个 [0, 2**64 - 1] 随机整数。"""
        return self._impl.next_u64()

    def uniform_float(self) -> float:
        """返回 [0.0, 1.0) 区间上的均匀 53 位精度浮点数。"""
        return self._impl.uniform_float()

    def rand_below(self, bound: int) -> int:
        """返回 [0, bound) 区间上的无偏均匀整数。"""
        return self._impl.rand_below(bound)

    def randint(self, low: int, high: int) -> int:
        """返回闭区间 [low, high] 上的无偏均匀 64 位有符号整数。"""
        return self._impl.randint(low, high)

    def choice_index(self, count: int) -> int | None:
        """从 0..count 均匀抽取索引；count 为 0 时返回 None 且不推进状态。"""
        return self._impl.choice_index(count)

    def choice[T](self, items: Sequence[T]) -> T | None:
        """从非空序列均匀抽取元素；空序列返回 None 且不推进状态。"""
        idx = self.choice_index(len(items))
        if idx is None:
            return None
        return items[idx]

    def weighted_index(self, weights: Iterable[float]) -> int | None:
        """按非负有限权重抽取索引；空或全零权重返回 None 且不推进状态。"""
        return self._impl.weighted_index(weights)

    def weighted_choice[T](
        self, items: Sequence[T], weights: Sequence[float]
    ) -> T | None:
        """按权重从等长序列抽取元素；长度不等抛 ValueError，空或全零返回 None。"""
        if len(items) != len(weights):
            raise ValueError(
                f"items length ({len(items)}) does not match "
                f"weights length ({len(weights)})"
            )
        idx = self.weighted_index(weights)
        if idx is None:
            return None
        return items[idx]

    def __eq__(self, other: object) -> bool:
        """按内部 256 位状态比较两个 SamplingRng 是否相等。"""
        if isinstance(other, SamplingRng):
            return self.state == other.state
        return NotImplemented

    def __repr__(self) -> str:
        """返回生成器状态的可读表示。"""
        return f"SamplingRng(state={self.state!r})"


class WeightedDistribution:
    """预编译离散加权分布累积表，校验非负有限权重并支持 O(log n) 重复采样。"""

    __slots__ = ("_impl", "_is_native")

    def __init__(self, weights: Iterable[float]) -> None:
        """校验全部权重（拒绝负值、NaN、无穷与总权重溢出）并构建累积表。"""
        if _rust is not None:
            self._impl: Any = _rust.RustWeightedDistribution(weights)
            self._is_native = True
        else:
            self._impl = PyWeightedDistribution(weights)
            self._is_native = False

    def __len__(self) -> int:
        """返回分布中的权重条目数量。"""
        return len(self._impl)

    @property
    def total_weight(self) -> float:
        """返回全部权重之和；空分布或全零权重时为 0.0。"""
        return self._impl.total_weight

    def sample_index(self, rng: SamplingRng) -> int | None:
        """按预编译分布抽取索引；总权重为 0 时返回 None 且不推进 rng 状态。"""
        if not isinstance(rng, SamplingRng):
            raise TypeError("rng must be a SamplingRng")
        if self._is_native == rng._is_native:
            return self._impl.sample_index(rng._impl)
        if self._impl.total_weight == 0.0:
            return None
        return self._impl.select_unit(rng.uniform_float())

    def sample_item[T](self, rng: SamplingRng, items: Sequence[T]) -> T | None:
        """按预编译分布从等长序列抽取元素；长度不等抛 ValueError。"""
        if not isinstance(rng, SamplingRng):
            raise TypeError("rng must be a SamplingRng")
        if len(items) != len(self):
            raise ValueError(
                f"items length ({len(items)}) does not match "
                f"weights length ({len(self)})"
            )
        idx = self.sample_index(rng)
        if idx is None:
            return None
        return items[idx]

    def __repr__(self) -> str:
        """返回分布长度与总权重的可读表示。"""
        return (
            f"WeightedDistribution(len={len(self)}, "
            f"total_weight={self.total_weight!r})"
        )


def weighted_index(rng: SamplingRng, weights: Iterable[float]) -> int | None:
    """按非负有限权重抽取索引；空或全零权重返回 None 且不推进 rng 状态。"""
    if not isinstance(rng, SamplingRng):
        raise TypeError("rng must be a SamplingRng")
    return rng.weighted_index(weights)


def weighted_choice[T](
    rng: SamplingRng, items: Sequence[T], weights: Sequence[float]
) -> T | None:
    """按权重从等长序列抽取元素；长度不等抛 ValueError，空或全零返回 None。"""
    if not isinstance(rng, SamplingRng):
        raise TypeError("rng must be a SamplingRng")
    return rng.weighted_choice(items, weights)


def choice[T](rng: SamplingRng, items: Sequence[T]) -> T | None:
    """从序列均匀抽取元素；空序列返回 None 且不推进 rng 状态。"""
    if not isinstance(rng, SamplingRng):
        raise TypeError("rng must be a SamplingRng")
    return rng.choice(items)


__all__ = [
    "SamplingRng",
    "WeightedDistribution",
    "choice",
    "weighted_choice",
    "weighted_index",
]
