"""
Rust 原生扩展加载器与工具桥接层的快速层单元测试
================================================
覆盖 _native 加载器的可选回退、ERARK_REQUIRE_RUST=1 强制守卫与 ABI 校验，
以及 _erark_rust 的后端元数据与采样工具桥接接口。
"""

import importlib
import os
from types import ModuleType
from typing import Any
from unittest import mock

from Script.Kernel import _native
from tests.fast.base import FastTestCase


class NativeLoaderTest(FastTestCase):
    """测试 Script.Kernel._native 加载与 ERARK_REQUIRE_RUST 强制守卫"""

    def test_missing_extension_returns_none_when_optional(self) -> None:
        """未设置 ERARK_REQUIRE_RUST 时，缺少原生扩展应返回 None 且 has_native 为假"""
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(
                importlib,
                "import_module",
                side_effect=ModuleNotFoundError("Script.Kernel._erark_rust"),
            ),
        ):
            os.environ.pop(_native.REQUIRE_RUST_ENV, None)
            self.assertIsNone(_native.load_native())
            self.assertFalse(_native.has_native())
            with self.assertRaises(ImportError):
                _native.require_native()

    def test_missing_extension_raises_when_required(self) -> None:
        """设置 ERARK_REQUIRE_RUST=1 时，缺少原生扩展应立即抛 ImportError"""
        with (
            mock.patch.dict(os.environ, {_native.REQUIRE_RUST_ENV: "1"}),
            mock.patch.object(
                importlib,
                "import_module",
                side_effect=ModuleNotFoundError("Script.Kernel._erark_rust"),
            ),
        ):
            with self.assertRaises(ImportError):
                _native.load_native()
            with self.assertRaises(ImportError):
                _native.require_native()

    def test_abi_mismatch_falls_back_or_raises(self) -> None:
        """扩展 ABI_VERSION 不匹配时，非强制模式回退 None，强制模式抛 ImportError"""
        stale: Any = ModuleType("Script.Kernel._erark_rust")
        stale.ABI_VERSION = (0, 1, 0)
        with mock.patch.object(importlib, "import_module", return_value=stale):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(_native.REQUIRE_RUST_ENV, None)
                self.assertIsNone(_native.load_native())
                self.assertFalse(_native.has_native())
            with mock.patch.dict(os.environ, {_native.REQUIRE_RUST_ENV: "1"}):
                with self.assertRaisesRegex(ImportError, "ABI_VERSION"):
                    _native.load_native()


class RustBridgeTest(FastTestCase):
    """测试编译后的 _erark_rust 原生扩展元数据与工具桥接接口"""

    def _native_mod(self) -> ModuleType:
        """获取已加载的原生扩展模块，未编译且非强制环境时跳过测试"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_backend_info_and_abi_version(self) -> None:
        """校验 ABI_VERSION 与 backend_info 元数据字段"""
        mod = self._native_mod()
        self.assertEqual(mod.ABI_VERSION, (0, 33, 0))
        info = mod.backend_info()
        self.assertEqual(info["backend"], "rust")
        self.assertEqual(info["abi_version"], "0.33.0")
        self.assertEqual(info["abi3"], "py312")

    def test_sampling_bridge(self) -> None:
        """验证 RustSamplingRng 与 RustWeightedDistribution PyO3 桥接行为"""
        mod = self._native_mod()
        rng_a = mod.RustSamplingRng(42)
        rng_b = mod.RustSamplingRng(42)
        self.assertEqual(rng_a.state, rng_b.state)
        self.assertEqual(rng_a.next_u64(), rng_b.next_u64())
        restored = mod.RustSamplingRng.from_state(rng_a.state)
        self.assertEqual(rng_a.uniform_float(), restored.uniform_float())
        self.assertEqual(rng_a.rand_below(10), restored.rand_below(10))
        self.assertEqual(rng_a.randint(-3, 7), restored.randint(-3, 7))
        self.assertIsNone(rng_a.choice_index(0))

        dist = mod.RustWeightedDistribution([0.0, 2.0, 0.0, 3.0, 0.0])
        self.assertEqual(len(dist), 5)
        self.assertEqual(dist.total_weight, 5.0)
        self.assertEqual(dist.select_unit(0.0), 1)
        self.assertEqual(dist.select_unit(0.4), 3)
        self.assertEqual(dist.sample_index(rng_a), dist.sample_index(restored))

        zero_dist = mod.RustWeightedDistribution([0.0, 0.0])
        self.assertIsNone(zero_dist.sample_index(rng_a))
        with self.assertRaises(ValueError):
            mod.RustSamplingRng.from_state((0, 0, 0, 0))
        with self.assertRaises(ValueError):
            mod.RustWeightedDistribution([1.0, -0.5])
        with self.assertRaises(ValueError):
            mod.RustWeightedDistribution([1.0, float("nan")])
        with self.assertRaises(ValueError):
            dist.select_unit(1.0)
