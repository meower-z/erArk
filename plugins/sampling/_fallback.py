"""
确定性随机采样纯 Python 回退实现（_fallback）：
提供与 Rust sampling crate 逐位等价的 SplitMix64 播种、Xoshiro256** 生成器与
离散加权分布累积表实现，确保双后端在相同种子与权重下输出完全一致。
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
import math

from Script.Kernel._contract_rng import Xoshiro256StarStar


def _validate_real_f64(value: object, name: str) -> float:
    """校验非布尔实数并返回 IEEE-754 float，溢出按非有限值拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite") from exc


class PySamplingRng(Xoshiro256StarStar):
    """纯 Python Xoshiro256** 伪随机数生成器，与 RustSamplingRng 逐位等价。"""

    __slots__ = ()

    def weighted_index(self, weights: Iterable[float]) -> int | None:
        """按非负有限权重抽取索引；空序列或全零权重时返回 None 且不推进状态。"""
        dist = PyWeightedDistribution(weights)
        return dist.sample_index(self)

    def __repr__(self) -> str:
        """返回生成器状态的字符串表示。"""
        return (
            f"PySamplingRng(state=({self._s0}, {self._s1}, "
            f"{self._s2}, {self._s3}))"
        )


class PyWeightedDistribution:
    """纯 Python 预编译离散加权分布累积表，与 RustWeightedDistribution 逐位等价。"""

    __slots__ = ("_cumulative", "_total_weight", "_last_positive_idx")

    def __init__(self, weights: Iterable[float]) -> None:
        """校验非负有限权重并构建前缀累积表。"""
        cumulative: list[float] = []
        total = 0.0
        last_positive_idx: int | None = None
        for idx, raw in enumerate(weights):
            w = _validate_real_f64(raw, "weight")
            if not math.isfinite(w):
                raise ValueError("weight must be finite")
            if w < 0.0:
                raise ValueError("weight must be non-negative")
            if w > 0.0:
                last_positive_idx = idx
            total += w
            cumulative.append(total)
        if not math.isfinite(total):
            raise ValueError("total weight must be finite")
        self._cumulative = cumulative
        self._total_weight = total
        self._last_positive_idx = last_positive_idx

    def __len__(self) -> int:
        """返回分布中的权重条目数量。"""
        return len(self._cumulative)

    @property
    def total_weight(self) -> float:
        """返回全部权重之和。"""
        return self._total_weight

    def select_unit(self, u: float) -> int | None:
        """使用 [0.0, 1.0) 内的给定均匀样本选择索引，永不命中零权项。"""
        unit = _validate_real_f64(u, "unit sample")
        if not math.isfinite(unit) or not (0.0 <= unit < 1.0):
            raise ValueError("unit sample must be finite and in [0.0, 1.0)")
        if self._last_positive_idx is None:
            return None
        target = unit * self._total_weight
        idx = bisect_right(self._cumulative, target)
        if idx < len(self._cumulative):
            return idx
        return self._last_positive_idx

    def sample_index(self, rng: PySamplingRng) -> int | None:
        """使用给定生成器抽取加权索引；总权重为 0 时不推进状态并返回 None。"""
        if self._last_positive_idx is None:
            return None
        target = rng.uniform_float() * self._total_weight
        idx = bisect_right(self._cumulative, target)
        if idx < len(self._cumulative):
            return idx
        return self._last_positive_idx

    def __repr__(self) -> str:
        """返回分布长度与总权重的字符串表示。"""
        return (
            f"PyWeightedDistribution(len={len(self._cumulative)}, "
            f"total_weight={self._total_weight})"
        )
