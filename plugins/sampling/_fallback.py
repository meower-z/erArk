"""
确定性随机采样纯 Python 回退实现（_fallback）：
提供与 Rust sampling crate 逐位等价的 SplitMix64 播种、Xoshiro256** 生成器与
离散加权分布累积表实现，确保双后端在相同种子与权重下输出完全一致。
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
import math

_MASK64 = (1 << 64) - 1
_U64_LIMIT = 1 << 64
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
_UNIT_FLOAT_SCALE = 1.0 / (1 << 53)


def _rotl64(x: int, k: int) -> int:
    """对 64 位无符号整数执行循环左移。"""
    return ((x << k) & _MASK64) | (x >> (64 - k))


def _splitmix64_step(state: int) -> tuple[int, int]:
    """执行一步 SplitMix64 状态推进并返回 (新状态, 输出值)。"""
    state = (state + 0x9E3779B97F4A7C15) & _MASK64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    return state, z ^ (z >> 31)


def _validate_u64(value: object, name: str) -> int:
    """校验非布尔整数处于 [0, 2**64 - 1] 范围内。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < 0 or value >= _U64_LIMIT:
        raise ValueError(f"{name} must be in range [0, 2**64 - 1]")
    return int(value)


def _validate_i64(value: object, name: str) -> int:
    """校验非布尔整数处于 [-2**63, 2**63 - 1] 范围内。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < _I64_MIN or value > _I64_MAX:
        raise ValueError(f"{name} must be in range [-2**63, 2**63 - 1]")
    return int(value)


def _validate_real_f64(value: object, name: str) -> float:
    """校验非布尔实数并返回 IEEE-754 float，溢出按非有限值拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite") from exc


class PySamplingRng:
    """纯 Python Xoshiro256** 伪随机数生成器，与 RustSamplingRng 逐位等价。"""

    __slots__ = ("_s0", "_s1", "_s2", "_s3")

    def __init__(self, seed: int) -> None:
        """使用 SplitMix64 从 64 位无符号整数种子初始化 256 位状态。"""
        sm = _validate_u64(seed, "seed")
        sm, s0 = _splitmix64_step(sm)
        sm, s1 = _splitmix64_step(sm)
        sm, s2 = _splitmix64_step(sm)
        _, s3 = _splitmix64_step(sm)
        self._s0 = s0
        self._s1 = s1
        self._s2 = s2
        self._s3 = s3

    @classmethod
    def from_state(cls, state: Iterable[int]) -> PySamplingRng:
        """由 4 个非全零 uint64 状态字还原生成器。"""
        words: list[int] = []
        for item in state:
            if len(words) == 4:
                raise ValueError(
                    "rng state must contain exactly 4 uint64 words"
                )
            words.append(_validate_u64(item, "state word"))
        if len(words) != 4:
            raise ValueError("rng state must contain exactly 4 uint64 words")
        if words[0] == 0 and words[1] == 0 and words[2] == 0 and words[3] == 0:
            raise ValueError("rng state must not be all zeros")
        inst = cls.__new__(cls)
        inst._s0 = words[0]
        inst._s1 = words[1]
        inst._s2 = words[2]
        inst._s3 = words[3]
        return inst

    @property
    def state(self) -> tuple[int, int, int, int]:
        """返回当前 4 个 uint64 内部状态字。"""
        return (self._s0, self._s1, self._s2, self._s3)

    def copy(self) -> PySamplingRng:
        """克隆当前状态为独立生成器实例。"""
        inst = PySamplingRng.__new__(PySamplingRng)
        inst._s0 = self._s0
        inst._s1 = self._s1
        inst._s2 = self._s2
        inst._s3 = self._s3
        return inst

    def next_u64(self) -> int:
        """推进状态并返回下一个 64 位无符号随机整数。"""
        s0 = self._s0
        s1 = self._s1
        s2 = self._s2
        s3 = self._s3
        result = (_rotl64((s1 * 5) & _MASK64, 7) * 9) & _MASK64
        t = (s1 << 17) & _MASK64

        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = _rotl64(s3, 45)

        self._s0 = s0
        self._s1 = s1
        self._s2 = s2
        self._s3 = s3
        return result

    def uniform_float(self) -> float:
        """生成 [0.0, 1.0) 区间上的均匀分布 53 位精度浮点数。"""
        return (self.next_u64() >> 11) * _UNIT_FLOAT_SCALE

    def rand_below(self, bound: int) -> int:
        """以无偏拒绝采样生成 [0, bound) 区间上的均匀整数。"""
        b = _validate_u64(bound, "bound")
        if b == 0:
            raise ValueError("bound must be positive")
        threshold = (_U64_LIMIT - b) % b
        while True:
            r = self.next_u64()
            if r >= threshold:
                return r % b

    def randint(self, low: int, high: int) -> int:
        """生成闭区间 [low, high] 上的均匀 64 位有符号整数。"""
        lo = _validate_i64(low, "low")
        hi = _validate_i64(high, "high")
        if lo > hi:
            raise ValueError("low must be less than or equal to high")
        span = hi - lo + 1
        if span == _U64_LIMIT:
            return lo + self.next_u64()
        return lo + self.rand_below(span)

    def choice_index(self, count: int) -> int | None:
        """从 0..count 均匀抽取索引；count 为 0 时不推进状态并返回 None。"""
        n = _validate_u64(count, "count")
        if n == 0:
            return None
        return self.rand_below(n)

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
