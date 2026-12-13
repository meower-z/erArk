"""
内核键控确定性随机数生成器（KeyedRng）
======================================
基于 (save_seed, clock, sub, plugin_id, tag, who) 通过长度前缀 blake2b 派生 64 位种子，
采用与 plugins.sampling 逐位等价的 SplitMix64 + Xoshiro256** 实现，零向上导入。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import hashlib
import struct
from typing import Any, Self

from Script.Kernel import _native

SAVE_SEED_KEY = "kernel.save_seed"

_MASK64 = (1 << 64) - 1
_U64_LIMIT = 1 << 64
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
_UNIT_FLOAT_SCALE = 1.0 / (1 << 53)


def _rotl64(x: int, k: int) -> int:
    return ((x << k) & _MASK64) | (x >> (64 - k))


def _splitmix64_step(state: int) -> tuple[int, int]:
    state = (state + 0x9E3779B97F4A7C15) & _MASK64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    return state, z ^ (z >> 31)


def _validate_u64(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < 0 or value >= _U64_LIMIT:
        raise ValueError(f"{name} must be in range [0, 2**64 - 1]")
    return int(value)


def _validate_i64(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < _I64_MIN or value > _I64_MAX:
        raise ValueError(f"{name} must be in range [-2**63, 2**63 - 1]")
    return int(value)


def derive_u64_seed(
    save_seed: int,
    clock: int,
    sub: int,
    plugin_id: str,
    tag: str,
    who: str | None,
) -> int:
    """按长度前缀规范编码派生 64 位无符号确定性种子"""
    hasher = hashlib.blake2b(digest_size=8, person=b"erArkRng")
    parts = (
        str(save_seed),
        str(clock),
        str(sub),
        plugin_id,
        tag,
        "" if who is None else f"w:{who}",
    )
    for part in parts:
        encoded = part.encode("utf-8")
        hasher.update(struct.pack("<I", len(encoded)))
        hasher.update(encoded)
    return int.from_bytes(hasher.digest(), "little", signed=False)


class Xoshiro256StarStar:
    """纯 Python SplitMix64 播种 + Xoshiro256** 伪随机数引擎，与原生实现逐位等价"""

    __slots__ = ("_s0", "_s1", "_s2", "_s3")

    def __init__(self, seed: int) -> None:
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
    def from_state(cls, state: Iterable[int]) -> Self:
        """由 4 个非全零 uint64 状态字还原生成器"""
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
        """返回当前 4 个 uint64 内部状态字"""
        return (self._s0, self._s1, self._s2, self._s3)

    def copy(self) -> Self:
        """克隆当前状态为独立生成器实例"""
        inst = type(self).__new__(type(self))
        inst._s0 = self._s0
        inst._s1 = self._s1
        inst._s2 = self._s2
        inst._s3 = self._s3
        return inst

    def next_u64(self) -> int:
        """推进状态并返回下一个 64 位无符号随机整数"""
        s0, s1, s2, s3 = self._s0, self._s1, self._s2, self._s3
        result = (_rotl64((s1 * 5) & _MASK64, 7) * 9) & _MASK64
        t = (s1 << 17) & _MASK64
        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = _rotl64(s3, 45)
        self._s0, self._s1, self._s2, self._s3 = s0, s1, s2, s3
        return result

    def uniform_float(self) -> float:
        """生成 [0.0, 1.0) 区间上的均匀 53 位精度浮点数"""
        return (self.next_u64() >> 11) * _UNIT_FLOAT_SCALE

    def rand_below(self, bound: int) -> int:
        """以无偏拒绝采样生成 [0, bound) 区间上的均匀整数"""
        b = _validate_u64(bound, "bound")
        if b == 0:
            raise ValueError("bound must be positive")
        threshold = (_U64_LIMIT - b) % b
        while True:
            r = self.next_u64()
            if r >= threshold:
                return r % b

    def randint(self, low: int, high: int) -> int:
        """生成闭区间 [low, high] 上的均匀 64 位有符号整数"""
        lo = _validate_i64(low, "low")
        hi = _validate_i64(high, "high")
        if lo > hi:
            raise ValueError("low must be less than or equal to high")
        span = hi - lo + 1
        if span == _U64_LIMIT:
            return lo + self.next_u64()
        return lo + self.rand_below(span)

    def choice_index(self, count: int) -> int | None:
        """从 0..count 均匀抽取索引；count 为 0 时不推进状态并返回 None"""
        n = _validate_u64(count, "count")
        if n == 0:
            return None
        return self.rand_below(n)


class KeyedRng:
    """按 (save_seed, clock, sub, plugin_id, tag, who) 确定性派生的隔离随机数流"""

    __slots__ = ("_seed", "_impl")

    def __init__(self, seed: int) -> None:
        self._seed = seed & _MASK64
        rust = _native.load_native()
        if rust is not None and hasattr(rust, "RustSamplingRng"):
            self._impl: Any = rust.RustSamplingRng(self._seed)
        else:
            self._impl = Xoshiro256StarStar(self._seed)

    @classmethod
    def derived(
        cls,
        save_seed: int,
        clock: int,
        sub: int,
        plugin_id: str,
        tag: str,
        who: str | None = None,
    ) -> KeyedRng:
        """从存档种子、步时刻、插件与标签派生确定性随机流"""
        return cls(derive_u64_seed(save_seed, clock, sub, plugin_id, tag, who))

    @property
    def seed(self) -> int:
        """返回派生后的 64 位无符号种子"""
        return self._seed

    def next_u64(self) -> int:
        """返回下一个 64 位无符号随机整数"""
        return int(self._impl.next_u64())

    def uniform_float(self) -> float:
        """返回 [0.0, 1.0) 上的 53 位精度均匀浮点数"""
        return float(self._impl.uniform_float())

    def rand_below(self, bound: int) -> int:
        """返回 [0, bound) 上的无偏均匀整数"""
        return int(self._impl.rand_below(bound))

    def randint(self, low: int, high: int) -> int:
        """返回闭区间 [low, high] 上的无偏均匀整数"""
        return int(self._impl.randint(low, high))

    def choice[T](self, items: Sequence[T]) -> T | None:
        """从非空序列均匀抽取一项，空序列返回 None"""
        idx = self._impl.choice_index(len(items))
        if idx is None:
            return None
        return items[int(idx)]
