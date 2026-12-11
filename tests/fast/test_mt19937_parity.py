"""
原生 MT19937 随机源与 CPython 3.12 逐位一致及 random 模块重绑定测试
===================================================================
验证 Script.Kernel._erark_rust.Mt19937Rng 与 Script.Kernel.rng 的逐位对拍：
涵盖 100,000+ 次连续抽取、正负及超大整数/浮点/字符串/字节 SHA-512 播种、
任意位宽 getrandbits、派生采样方法、getstate/setstate 双向往返、
install_native_rng/uninstall_native_rng 重绑定以及 keyed_random 协议一致性。
"""

from __future__ import annotations

import os
import random
from types import ModuleType
from typing import Any
from unittest import mock

from Script.Kernel import _native
from Script.Kernel import rng as krng
from tests.fast.base import FastTestCase


class Mt19937ParityTest(FastTestCase):
    """验证原生 MT19937 随机源与 CPython 3.12 random.Random 的逐位一致性"""

    def _native_mod(self) -> ModuleType:
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_100k_draws_and_diverse_seeds_parity(self) -> None:
        """校验 100,000 次连续抽取及多种类型种子与 CPython 3.12 逐位一致"""
        mod = self._native_mod()
        ref = random.Random(2026)
        nat = mod.Mt19937Rng(2026)
        for _ in range(100_000):
            self.assertEqual(nat.random(), ref.random())
        self.assertEqual(nat.getstate(), ref.getstate())

        seeds: tuple[Any, ...] = (
            0,
            1,
            -1,
            42,
            -(2**63),
            (2**64) + 17,
            -((2**128) + 999),
            (2**300) + 123456789,
            -((2**300) + 987654321),
            True,
            False,
            0.0,
            -0.0,
            1.5,
            -1.5,
            3.141592653589793,
            float("inf"),
            float("-inf"),
            "",
            b"",
            "erArk-seed-42",
            "中文种子对拍测试",
            b"\x00\xff\x10hello-world",
            bytearray(b"mutable-seed-bytes"),
        )
        for seed in seeds:
            ref.seed(seed)
            nat.seed(seed)
            self.assertEqual(nat.getstate(), ref.getstate(), f"seed={seed!r}")
            for _ in range(128):
                self.assertEqual(nat.random(), ref.random(), f"seed={seed!r}")

        for v1_seed in (
            "abc",
            b"abc",
            "",
            b"",
            "\x00\x12\U000bd19c\U0009c035\U000559db",
        ):
            ref.seed(v1_seed, version=1)
            nat.seed(v1_seed, version=1)
            self.assertEqual(nat.getstate(), ref.getstate())
            for _ in range(64):
                self.assertEqual(nat.random(), ref.random())

    def test_getrandbits_arbitrary_widths_0_to_128_and_large(self) -> None:
        """校验 getrandbits 在 0..128 及大位宽上与 CPython 3.12 完全一致"""
        mod = self._native_mod()
        ref = random.Random(99)
        nat = mod.Mt19937Rng(99)
        for k in (*range(0, 129), 256, 513, 1024):
            for _ in range(8):
                self.assertEqual(
                    nat.getrandbits(k), ref.getrandbits(k), f"k={k}"
                )
        self.assertEqual(nat.getstate(), ref.getstate())
        with self.assertRaises(ValueError):
            nat.getrandbits(-1)

    def test_derived_random_methods_and_native_helpers_parity(self) -> None:
        """校验 NativeMt19937Random 继承的标准库全部方法与 CPython 逐位一致"""
        self._native_mod()
        ref = random.Random("derived-parity-seed")
        nat = krng.NativeMt19937Random("derived-parity-seed")
        items = ["a", "b", "c", "d", "e", "f"]
        weights = [0.25, 1.5, 0.0, 3.75, 2.0, 0.5]

        for _ in range(500):
            self.assertEqual(nat.random(), ref.random())
            self.assertEqual(nat.randint(-100, 100), ref.randint(-100, 100))
            self.assertEqual(nat.randrange(1, 97, 3), ref.randrange(1, 97, 3))
            self.assertEqual(nat.choice(items), ref.choice(items))
            self.assertEqual(
                nat.choices(items, weights=weights, k=3),
                ref.choices(items, weights=weights, k=3),
            )
            self.assertEqual(nat.uniform(-7.5, 12.25), ref.uniform(-7.5, 12.25))
            self.assertEqual(nat.gauss(0.0, 1.0), ref.gauss(0.0, 1.0))

        seq_ref = list(range(20))
        seq_nat = list(range(20))
        ref.shuffle(seq_ref)
        nat.shuffle(seq_nat)
        self.assertEqual(seq_nat, seq_ref)
        self.assertEqual(nat.sample(seq_nat, 7), ref.sample(seq_ref, 7))
        self.assertEqual(nat.getstate(), ref.getstate())

        raw_nat = nat.native
        for bound in (1, 2, 7, 100, (1 << 40) + 13):
            self.assertEqual(raw_nat.randbelow(bound), ref.randrange(bound))
        for _ in range(64):
            self.assertEqual(
                raw_nat.choices_index(weights),
                ref.choices(range(len(weights)), weights=weights, k=1)[0],
            )
        with self.assertRaises(ValueError):
            raw_nat.randbelow(0)
        with self.assertRaises(ValueError):
            raw_nat.choices_index([])
        with self.assertRaises(ValueError):
            raw_nat.choices_index([0.0, 0.0])

    def test_getstate_setstate_roundtrip_and_validation(self) -> None:
        """校验 getstate/setstate 双向互操作、OS 熵播种与非法状态拦截"""
        mod = self._native_mod()
        ref = random.Random(777)
        for _ in range(13):
            ref.random()
        ref.gauss(0.0, 1.0)
        mid_state = ref.getstate()
        self.assertIsNotNone(mid_state[2])

        nat = krng.NativeMt19937Random(0)
        nat.setstate(mid_state)
        self.assertEqual(nat.getstate(), mid_state)
        for _ in range(256):
            self.assertEqual(nat.gauss(1.0, 2.0), ref.gauss(1.0, 2.0))
            self.assertEqual(nat.random(), ref.random())

        restored_ref = random.Random(0)
        restored_ref.setstate(nat.getstate())
        for _ in range(128):
            self.assertEqual(restored_ref.random(), nat.random())

        ent_a = mod.Mt19937Rng()
        ent_b = mod.Mt19937Rng()
        self.assertNotEqual(
            [ent_a.random() for _ in range(8)],
            [ent_b.random() for _ in range(8)],
        )

        bad_seed: Any = object()
        bad_state: Any = "not-a-tuple"
        with self.assertRaises(TypeError):
            nat.seed(bad_seed)
        with self.assertRaises(TypeError):
            nat.native.setstate(bad_state)
        with self.assertRaises(ValueError):
            nat.native.setstate((3, mid_state[1]))
        with self.assertRaises(ValueError):
            nat.native.setstate((2, mid_state[1], None))
        with self.assertRaises(ValueError):
            nat.native.setstate((3, mid_state[1][:-1], None))
        with self.assertRaises(ValueError):
            nat.native.setstate((3, (*mid_state[1][:-1], 625), None))
        with self.assertRaises(ValueError):
            nat.native.setstate((3, (*mid_state[1][:-1], -1), None))

    def test_install_uninstall_scope_and_keyed_random_parity(self) -> None:
        """校验 install/uninstall 重绑定还原与 keyed_random 键控流逐位一致"""
        self._native_mod()
        mod_any: Any = random
        orig_inst = mod_any._inst
        orig_random_fn = random.random
        orig_seed_fn = random.seed
        saved_global = random.getstate()

        try:
            random.seed("before-install-seed")
            ref = random.Random()
            ref.setstate(random.getstate())

            installed = krng.install_native_rng()
            self.assertIs(krng.active_native_rng(), installed)
            self.assertIs(mod_any._inst, installed)
            self.assertIs(random.random.__self__, installed)

            for _ in range(200):
                self.assertEqual(random.random(), ref.random())
                self.assertEqual(random.randint(1, 50), ref.randint(1, 50))

            for idx in range(10):
                key = f"42|{idx}|2026-01-01 08:00|2026-01-01 08:0{idx}"
                snap_nat = random.getstate()
                snap_ref = ref.getstate()
                random.seed(key)
                ref.seed(key)
                for _ in range(32):
                    self.assertEqual(random.random(), ref.random())
                    self.assertEqual(
                        random.choices(["x", "y", "z"], weights=[1, 2, 3]),
                        ref.choices(["x", "y", "z"], weights=[1, 2, 3]),
                    )
                random.setstate(snap_nat)
                ref.setstate(snap_ref)
                self.assertEqual(random.random(), ref.random())

            post_state = random.getstate()
            krng.uninstall_native_rng()
            self.assertIsNone(krng.active_native_rng())
            self.assertIs(mod_any._inst, orig_inst)
            self.assertIs(random.random, orig_random_fn)
            self.assertIs(random.seed, orig_seed_fn)
            self.assertEqual(random.getstate(), post_state)
            self.assertEqual(random.random(), ref.random())

            with krng.native_rng_scope() as outer:
                self.assertIs(krng.active_native_rng(), outer)
                with krng.native_rng_scope() as inner:
                    self.assertIs(krng.active_native_rng(), inner)
                    self.assertEqual(random.random(), ref.random())
                self.assertIs(krng.active_native_rng(), outer)
                self.assertEqual(random.random(), ref.random())
            self.assertIsNone(krng.active_native_rng())
            self.assertIs(mod_any._inst, orig_inst)
        finally:
            krng.uninstall_native_rng(sync_state=False)
            random.setstate(saved_global)

    def test_gauss_next_delegates_directly_to_native(self) -> None:
        """回归 #1638：gauss_next 属性直连底层原生实例，gauss/seed/setstate 零分叉。"""
        mod = self._native_mod()
        nat = krng.NativeMt19937Random(1234)
        ref = random.Random(1234)
        self.assertIsNone(nat.gauss_next)
        self.assertIsNone(nat.native.gauss_next)

        self.assertEqual(nat.gauss(0.0, 1.0), ref.gauss(0.0, 1.0))
        self.assertIsNotNone(nat.native.gauss_next)
        self.assertEqual(nat.gauss_next, nat.native.gauss_next)
        self.assertEqual(nat.gauss_next, ref.getstate()[2])
        self.assertEqual(nat.native.getstate(), ref.getstate())

        nat.native.seed(5678)
        ref.seed(5678)
        self.assertIsNone(nat.gauss_next)
        self.assertIsNone(nat.native.gauss_next)

        ref.gauss(0.0, 1.0)
        cached_state = ref.getstate()
        self.assertIsNotNone(cached_state[2])
        nat.native.setstate(cached_state)
        self.assertEqual(nat.gauss_next, cached_state[2])
        for _ in range(16):
            self.assertEqual(nat.gauss(0.0, 1.0), ref.gauss(0.0, 1.0))

        raw = mod.Mt19937Rng(77)
        raw.gauss_next = 0.75
        wrapped = krng.NativeMt19937Random(native=raw)
        self.assertEqual(wrapped.gauss_next, 0.75)
        wrapped.gauss_next = -0.25
        self.assertEqual(raw.gauss_next, -0.25)

    def test_disabled_native_mode_fails_cleanly(self) -> None:
        """禁用原生扩展时，_native.Mt19937Rng 返回 None 且构造 NativeMt19937Random 抛 ImportError"""
        with mock.patch.dict(
            os.environ,
            {_native.DISABLE_RUST_ENV: "1", _native.REQUIRE_RUST_ENV: "0"},
        ):
            self.assertIsNone(_native.Mt19937Rng)
            with self.assertRaises(ImportError):
                krng.NativeMt19937Random(0)
