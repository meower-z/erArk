"""
内核键控确定性随机数生成器（KeyedRng）
======================================
基于 (save_seed, clock, sub, plugin_id, tag, who) 通过长度前缀 blake2b 派生 64 位种子，
采用与 plugins.sampling 逐位等价的 SplitMix64 + Xoshiro256** 实现，零向上导入。
"""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
import struct
from typing import Any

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


class _PyXoshiro:
    __slots__ = ("_s0", "_s1", "_s2", "_s3")

    def __init__(self, seed: int) -> None:
        sm = seed & _MASK64
        sm, s0 = _splitmix64_step(sm)
        sm, s1 = _splitmix64_step(sm)
        sm, s2 = _splitmix64_step(sm)
        _, s3 = _splitmix64_step(sm)
        self._s0 = s0
        self._s1 = s1
        self._s2 = s2
        self._s3 = s3

    def next_u64(self) -> int:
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
        return (self.next_u64() >> 11) * _UNIT_FLOAT_SCALE

    def rand_below(self, bound: int) -> int:
        if type(bound) is not int or bound <= 0 or bound >= _U64_LIMIT:
            raise ValueError("bound must be an int in [1, 2**64 - 1]")
        threshold = (_U64_LIMIT - bound) % bound
        while True:
            r = self.next_u64()
            if r >= threshold:
                return r % bound

    def randint(self, low: int, high: int) -> int:
        if type(low) is not int or type(high) is not int:
            raise TypeError("low and high must be exact ints")
        if low < _I64_MIN or high > _I64_MAX or low > high:
            raise ValueError("invalid randint range")
        span = high - low + 1
        if span == _U64_LIMIT:
            return low + self.next_u64()
        return low + self.rand_below(span)

    def choice_index(self, count: int) -> int | None:
        if type(count) is not int or count < 0:
            raise ValueError("count must be a non-negative int")
        if count == 0:
            return None
        return self.rand_below(count)


class KeyedRng:
    """按 (save_seed, clock, sub, plugin_id, tag, who) 确定性派生的隔离随机数流"""

    __slots__ = ("_seed", "_impl")

    def __init__(self, seed: int) -> None:
        self._seed = seed & _MASK64
        rust = _native.load_native()
        if rust is not None and hasattr(rust, "RustSamplingRng"):
            self._impl: Any = rust.RustSamplingRng(self._seed)
        else:
            self._impl = _PyXoshiro(self._seed)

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
