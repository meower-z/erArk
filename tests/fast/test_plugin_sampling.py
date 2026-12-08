"""
随机采样插件（plugins.sampling）快速测试与双后端一致性测试
========================================================
覆盖确定性伪随机数生成器 SamplingRng 与离散加权分布 WeightedDistribution 在
Rust 原生扩展与纯 Python 回退实现下的逐位等价性、状态存档复现、零权不命中、
统计收敛与全部非法输入边界校验。
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from unittest import mock

import plugins.sampling as sampling_mod
from plugins.sampling import (
    SamplingRng,
    WeightedDistribution,
    choice,
    weighted_choice,
    weighted_index,
)
from tests.fast.base import FastTestCase

_U64_MAX = (1 << 64) - 1
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


def _backend_ctx(use_rust: bool) -> Any:
    """按参数返回启用原生扩展或强制纯 Python 回退的上下文管理器。"""
    if use_rust:
        return nullcontext()
    return mock.patch.object(sampling_mod, "_rust", None)


class SamplingPluginTest(FastTestCase):
    """验证 plugins.sampling 在 Rust 与纯 Python 路径下的逐位一致性与边界契约。"""

    def test_rng_primitives_rust_vs_python_bit_exact_parity(self) -> None:
        """验证多组种子下状态、u64、浮点、整数区间与无权抽取在双后端逐位一致。"""
        seeds = (0, 1, 42, 20261208, _U64_MAX)
        items = ("alpha", "beta", "gamma", "delta", "epsilon")
        for seed in seeds:
            with self.subTest(seed=seed):
                rng_rust = SamplingRng(seed)
                with _backend_ctx(False):
                    rng_py = SamplingRng(seed)
                self.assertEqual(rng_rust.state, rng_py.state)
                self.assertEqual(rng_rust, rng_py)

                for _ in range(32):
                    self.assertEqual(rng_rust.next_u64(), rng_py.next_u64())

                for _ in range(32):
                    f_rust = rng_rust.uniform_float()
                    f_py = rng_py.uniform_float()
                    self.assertEqual(f_rust, f_py)
                    self.assertGreaterEqual(f_rust, 0.0)
                    self.assertLess(f_rust, 1.0)

                for bound in (1, 2, 3, 7, 100, (1 << 63) + 12345):
                    v_rust = rng_rust.rand_below(bound)
                    v_py = rng_py.rand_below(bound)
                    self.assertEqual(v_rust, v_py)
                    self.assertGreaterEqual(v_rust, 0)
                    self.assertLess(v_rust, bound)

                for low, high in (
                    (0, 0),
                    (-10, 10),
                    (-5, -5),
                    (_I64_MIN, _I64_MIN + 5),
                    (_I64_MAX - 5, _I64_MAX),
                    (_I64_MIN, _I64_MAX),
                ):
                    r_rust = rng_rust.randint(low, high)
                    r_py = rng_py.randint(low, high)
                    self.assertEqual(r_rust, r_py)
                    self.assertGreaterEqual(r_rust, low)
                    self.assertLessEqual(r_rust, high)

                for _ in range(16):
                    self.assertEqual(
                        rng_rust.choice_index(len(items)),
                        rng_py.choice_index(len(items)),
                    )
                    self.assertEqual(
                        choice(rng_rust, items),
                        choice(rng_py, items),
                    )
                self.assertEqual(rng_rust.state, rng_py.state)

    def test_state_serialization_copy_and_equality(self) -> None:
        """验证 state 存档还原、copy 独立分叉以及相等性与 repr 行为。"""
        for use_rust in (True, False):
            with self.subTest(use_rust=use_rust), _backend_ctx(use_rust):
                rng = SamplingRng(1337)
                for _ in range(5):
                    rng.next_u64()
                saved = rng.state
                cloned = rng.copy()
                restored = SamplingRng.from_state(saved)
                self.assertEqual(rng, cloned)
                self.assertEqual(rng, restored)
                self.assertNotEqual(rng, "not-an-rng")
                self.assertIn("SamplingRng", repr(rng))

                seq_orig = [rng.next_u64() for _ in range(10)]
                seq_clone = [cloned.next_u64() for _ in range(10)]
                seq_restored = [restored.next_u64() for _ in range(10)]
                self.assertEqual(seq_orig, seq_clone)
                self.assertEqual(seq_orig, seq_restored)
                self.assertNotEqual(rng.state, saved)

    def test_weighted_sampling_rust_vs_python_parity_and_mixed_interop(
        self,
    ) -> None:
        """验证单次加权抽取、预编译分布与跨后端混用均产生逐位相同的索引序列。"""
        weight_cases: tuple[tuple[float, ...], ...] = (
            (1.0, 2.0, 3.0, 4.0),
            (0.0, 1.5, 0.0, 2.5, 6.0, 0.0),
            (0.0, 5.0, 0.0),
            (1, 0, 2, 0, 7),
            (5e-324, 5e-324, 0.0),
            (1e-300, 3e-300, 6e-300),
        )
        for weights in weight_cases:
            with self.subTest(weights=weights):
                items = tuple(f"item_{i}" for i in range(len(weights)))
                rng_rust_one = SamplingRng(9001)
                rng_rust_dist = SamplingRng(9001)
                dist_rust = WeightedDistribution(weights)
                with _backend_ctx(False):
                    rng_py_one = SamplingRng(9001)
                    rng_py_dist = SamplingRng(9001)
                    dist_py = WeightedDistribution(weights)

                self.assertEqual(len(dist_rust), len(weights))
                self.assertEqual(len(dist_py), len(weights))
                self.assertEqual(dist_rust.total_weight, dist_py.total_weight)
                self.assertIn("WeightedDistribution", repr(dist_rust))
                self.assertIn("WeightedDistribution", repr(dist_py))

                for _ in range(64):
                    i_rust = weighted_index(rng_rust_one, iter(weights))
                    i_py = weighted_index(rng_py_one, iter(weights))
                    d_rust = dist_rust.sample_index(rng_rust_dist)
                    d_py = dist_py.sample_index(rng_py_dist)
                    self.assertEqual(i_rust, i_py)
                    self.assertEqual(i_rust, d_rust)
                    self.assertEqual(d_rust, d_py)
                    self.assertIsNotNone(i_rust)
                    assert i_rust is not None
                    self.assertGreater(weights[i_rust], 0.0)

                c_rust = weighted_choice(rng_rust_one, items, weights)
                c_py = weighted_choice(rng_py_one, items, weights)
                di_rust = dist_rust.sample_item(rng_rust_dist, items)
                di_py = dist_py.sample_item(rng_py_dist, items)
                self.assertEqual(c_rust, c_py)
                self.assertEqual(c_rust, di_rust)
                self.assertEqual(di_rust, di_py)

    def test_lazy_weights_inline_validation_and_reentrant_rng_read(
        self,
    ) -> None:
        """验证惰性权重迭代在双后端逐项即时校验且允许读取同一生成器状态。"""
        bad_mixed_a: Any = [-1.0, "bad"]
        bad_mixed_b: Any = [float("nan"), None]
        for use_rust in (True, False):
            with self.subTest(use_rust=use_rust), _backend_ctx(use_rust):
                rng = SamplingRng(123)
                with self.assertRaises(ValueError):
                    WeightedDistribution(bad_mixed_a)
                with self.assertRaises(ValueError):
                    rng.weighted_index(bad_mixed_b)

                def _unbounded_bad() -> Any:
                    yield 1.0
                    yield -1.0
                    while True:
                        yield 1.0

                with self.assertRaises(ValueError):
                    WeightedDistribution(_unbounded_bad())

                seen_states: list[tuple[int, int, int, int]] = []

                def _lazy_reads_rng(
                    target_rng: SamplingRng = rng,
                    log: list[tuple[int, int, int, int]] = seen_states,
                ) -> Any:
                    log.append(target_rng.state)
                    yield 1.0
                    yield 3.0

                idx = rng.weighted_index(_lazy_reads_rng())
                self.assertIn(idx, (0, 1))
                self.assertEqual(len(seen_states), 1)

    def test_empty_and_all_zero_weights_return_none_without_advancing_rng(
        self,
    ) -> None:
        """验证空序列与全零权重在全部接口上返回 None 且不推进生成器状态。"""
        for use_rust in (True, False):
            with self.subTest(use_rust=use_rust), _backend_ctx(use_rust):
                rng = SamplingRng(55)
                before = rng.state
                self.assertIsNone(rng.choice_index(0))
                self.assertIsNone(rng.choice(()))
                self.assertIsNone(choice(rng, []))
                self.assertIsNone(rng.weighted_index([]))
                self.assertIsNone(rng.weighted_index((0, 0.0, -0.0)))
                self.assertIsNone(rng.weighted_choice([], []))
                self.assertIsNone(rng.weighted_choice(("a", "b"), (0.0, -0.0)))

                empty_dist = WeightedDistribution([])
                zero_dist = WeightedDistribution((0.0, 0, -0.0))
                self.assertEqual(len(empty_dist), 0)
                self.assertEqual(empty_dist.total_weight, 0.0)
                self.assertEqual(len(zero_dist), 3)
                self.assertEqual(zero_dist.total_weight, 0.0)
                self.assertIsNone(empty_dist.sample_index(rng))
                self.assertIsNone(empty_dist.sample_item(rng, ()))
                self.assertIsNone(zero_dist.sample_index(rng))
                self.assertIsNone(zero_dist.sample_item(rng, ("a", "b", "c")))
                self.assertEqual(rng.state, before)

    def test_validation_errors_match_across_backends(self) -> None:
        """验证非法种子、状态、区间、权重与长度失配在双后端抛出一致异常。"""
        for use_rust in (True, False):
            with self.subTest(use_rust=use_rust), _backend_ctx(use_rust):
                bad_types: tuple[Any, ...] = (True, False, 1.5, "42", None)
                for bad_type in bad_types:
                    with self.assertRaises(TypeError):
                        SamplingRng(bad_type)
                for bad_seed in (-1, 1 << 64):
                    with self.assertRaises(ValueError):
                        SamplingRng(bad_seed)

                with self.assertRaises(ValueError):
                    SamplingRng.from_state((0, 0, 0, 0))
                with self.assertRaises(ValueError):
                    SamplingRng.from_state((1, 2, 3))
                with self.assertRaises(ValueError):
                    SamplingRng.from_state((1, 2, 3, 4, 5))
                with self.assertRaises(ValueError):
                    SamplingRng.from_state((-1, 2, 3, 4))
                with self.assertRaises(ValueError):
                    SamplingRng.from_state((1 << 64, 2, 3, 4))
                with self.assertRaises(TypeError):
                    SamplingRng.from_state((True, 2, 3, 4))

                rng = SamplingRng(123)
                with self.assertRaises(ValueError):
                    rng.rand_below(0)
                with self.assertRaises(ValueError):
                    rng.rand_below(-5)
                with self.assertRaises(ValueError):
                    rng.rand_below(1 << 64)
                with self.assertRaises(TypeError):
                    rng.rand_below(True)
                bad_float: Any = 3.0
                with self.assertRaises(TypeError):
                    rng.rand_below(bad_float)

                with self.assertRaises(ValueError):
                    rng.randint(5, 4)
                with self.assertRaises(ValueError):
                    rng.randint(_I64_MIN - 1, 0)
                with self.assertRaises(ValueError):
                    rng.randint(0, _I64_MAX + 1)
                with self.assertRaises(TypeError):
                    rng.randint(False, 1)

                with self.assertRaises(ValueError):
                    rng.choice_index(-1)
                with self.assertRaises(ValueError):
                    rng.choice_index(1 << 64)
                with self.assertRaises(TypeError):
                    rng.choice_index(True)

                for bad_weights in (
                    [-0.1],
                    [0.0, -1.0],
                    [1.0, float("nan")],
                    [1.0, float("inf")],
                    [1.0, float("-inf")],
                    [1e308, 1e308],
                    [10**400],
                ):
                    with self.assertRaises(ValueError):
                        rng.weighted_index(bad_weights)
                    with self.assertRaises(ValueError):
                        WeightedDistribution(bad_weights)

                wrong_type_cases: tuple[Any, ...] = ([True], ["1.0"], [None])
                for wrong_type_weights in wrong_type_cases:
                    with self.assertRaises(TypeError):
                        rng.weighted_index(wrong_type_weights)
                    with self.assertRaises(TypeError):
                        WeightedDistribution(wrong_type_weights)

                before = rng.state
                with self.assertRaises(ValueError):
                    rng.weighted_choice(("a", "b"), (1.0,))
                dist = WeightedDistribution((1.0, 2.0))
                with self.assertRaises(ValueError):
                    dist.sample_item(rng, ("only_one",))
                self.assertEqual(rng.state, before)

                not_rng: Any = "not-rng"
                with self.assertRaises(TypeError):
                    dist.sample_index(not_rng)
                with self.assertRaises(TypeError):
                    dist.sample_item(not_rng, ("a", "b"))
                with self.assertRaises(TypeError):
                    weighted_index(not_rng, (1.0,))
                with self.assertRaises(TypeError):
                    weighted_choice(not_rng, ("a",), (1.0,))
                with self.assertRaises(TypeError):
                    choice(not_rng, ("a",))

    def test_weighted_empirical_distribution_and_zero_exclusion(self) -> None:
        """验证离散加权抽样的经验频率收敛且零权重条目永不被抽中。"""
        weights = (0.0, 1.0, 0.0, 3.0, 6.0, 0.0)
        dist = WeightedDistribution(weights)
        rng = SamplingRng(2026)
        counts = [0] * len(weights)
        draws = 5000
        for _ in range(draws):
            idx = dist.sample_index(rng)
            self.assertIsNotNone(idx)
            assert idx is not None
            counts[idx] += 1

        self.assertEqual(counts[0], 0)
        self.assertEqual(counts[2], 0)
        self.assertEqual(counts[5], 0)
        self.assertAlmostEqual(counts[1] / draws, 0.1, delta=0.03)
        self.assertAlmostEqual(counts[3] / draws, 0.3, delta=0.03)
        self.assertAlmostEqual(counts[4] / draws, 0.6, delta=0.03)
