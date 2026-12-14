"""
kernel.save_seed 生命周期与持久化快速单元测试
============================================
验证 kernel.save_seed 在默认 schema 中声明为全局稀疏整数标量，
在 new_game 与 new_round 写入 63 位确定性存档种子并保留显式预设值，
经 v36 编解码与 save.json 磁盘读写无损往返，并在旧档缺省时确定性回退为 0。
"""

from __future__ import annotations

import itertools
import random
import sys
import tempfile
from collections.abc import Mapping
from types import ModuleType
from unittest import mock

from Script.Kernel import contract, core, schema
from Script.Modules.save_load import index, kernel_state, upgrade
from tests.fast.base import FastTestCase

_serial = itertools.count()


class KernelSaveSeedTest(FastTestCase):
    """验证 kernel.save_seed 的 schema 声明、初始化、新周目更新与持久化往返"""

    def test_schema_declares_sparse_global_int_scalar(self) -> None:
        """默认 schema 将 kernel.save_seed 声明为全局稀疏 Int(0) 标量，空 World 不含该键"""
        reg = schema.default_schema()
        self.assertTrue(reg.has(contract.SAVE_SEED_KEY))
        spec = reg.table(contract.SAVE_SEED_KEY)
        self.assertEqual(spec.scope, "global")
        self.assertEqual(spec.shape, "scalar")
        self.assertTrue(spec.sparse)
        self.assertEqual(spec.default, 0)

        empty = core.World(reg, clock=100)
        self.assertFalse(empty.has_table(None, contract.SAVE_SEED_KEY))
        self.assertNotIn(contract.SAVE_SEED_KEY, empty.global_data())

    def test_new_game_populates_or_preserves_save_seed(self) -> None:
        """new_game 为空局、效果列表与缺省 World 写入 63 位种子，并保留显式预设种子（含 0）"""
        core.load(())

        random.seed(314159)
        expected_empty = random.getrandbits(63)
        random.seed(314159)
        kernel_state.new_game(100)
        live = core.world()
        self.assertTrue(live.has_table(None, contract.SAVE_SEED_KEY))
        self.assertEqual(
            live.get_table(None, contract.SAVE_SEED_KEY), expected_empty
        )
        self.assertGreaterEqual(expected_empty, 0)
        self.assertLess(expected_empty, 1 << 63)
        self.assertEqual(live.journal.position(), (0, 0))
        self.assertEqual(
            contract.ReadView(core.world(), plugin_id="demo")
            .rng("roll", "1")
            .seed,
            contract.KeyedRng.derived(
                expected_empty, 100, 0, "demo", "roll", "1"
            ).seed,
        )

        random.seed(271828)
        expected_effects = random.getrandbits(63)
        random.seed(271828)
        kernel_state.new_game(
            120, (core.StateChange(None, "test.marker", None, 7),)
        )
        self.assertEqual(
            core.world().get_table(None, contract.SAVE_SEED_KEY),
            expected_effects,
        )
        self.assertEqual(core.world().get_table(None, "test.marker"), 7)
        self.assertEqual(core.world().journal.position(), (0, 0))

        random.seed(11111)
        before_preset_rng = random.getstate()
        kernel_state.new_game(
            120,
            (core.StateChange(None, contract.SAVE_SEED_KEY, None, 0),),
        )
        self.assertTrue(core.world().has_table(None, contract.SAVE_SEED_KEY))
        self.assertEqual(
            core.world().get_table(None, contract.SAVE_SEED_KEY), 0
        )
        self.assertEqual(random.getstate(), before_preset_rng)

        unseeded = core.World(schema.default_schema(), clock=140)
        random.seed(77777)
        expected_world = random.getrandbits(63)
        random.seed(77777)
        kernel_state.new_game(140, unseeded)
        self.assertEqual(
            core.world().get_table(None, contract.SAVE_SEED_KEY), expected_world
        )
        self.assertEqual(core.world().journal.position(), (0, 0))

        for preset_val in (424242, 0):
            preset = core.World(schema.default_schema(), clock=150)
            preset.set_table(None, contract.SAVE_SEED_KEY, preset_val)
            random.seed(22222)
            before = random.getstate()
            kernel_state.new_game(150, preset)
            self.assertEqual(
                core.world().get_table(None, contract.SAVE_SEED_KEY),
                preset_val,
            )
            self.assertEqual(random.getstate(), before)
            self.assertEqual(core.world().journal.position(), (0, 0))

    def test_new_round_generates_fresh_seed_and_keeps_old_on_failure(
        self,
    ) -> None:
        """new_round 为新周目生成新的 63 位种子，换态失败时保留旧世界与旧种子"""
        core.load(())
        preset = core.World(schema.default_schema(), clock=200)
        preset.set_table(None, contract.SAVE_SEED_KEY, 13579)
        kernel_state.new_game(200, preset)
        old_seed = core.world().get_table(None, contract.SAVE_SEED_KEY)
        self.assertEqual(old_seed, 13579)

        random.seed(987654)
        expected_round_seed = random.getrandbits(63)
        random.seed(987654)
        kernel_state.new_round({})
        after = core.world()
        self.assertTrue(after.has_table(None, contract.SAVE_SEED_KEY))
        self.assertEqual(
            after.get_table(None, contract.SAVE_SEED_KEY), expected_round_seed
        )
        self.assertNotEqual(expected_round_seed, old_seed)
        self.assertEqual(after.journal.position(), (0, 0))
        self.assertEqual(
            contract.ReadView(core.world(), plugin_id="demo")
            .rng("roll", "1")
            .seed,
            contract.KeyedRng.derived(
                expected_round_seed, after.clock, 0, "demo", "roll", "1"
            ).seed,
        )

        toy = ModuleType(f"tests.fast.save_seed_fail_{next(_serial)}")
        sys.modules[toy.__name__] = toy

        def fail_reset(
            new: core.GameState, why: Mapping[str, core.JSON]
        ) -> tuple[core.GameState, Mapping[str, core.JSON]]:
            raise RuntimeError("abort new_round")

        fail_reset.__module__ = toy.__name__
        core.input_hook(core.reset)(fail_reset)
        core.load((toy,))
        before_world = core.world()
        with self.assertRaises(RuntimeError):
            kernel_state.new_round({})
        self.assertIs(core.world(), before_world)
        self.assertEqual(
            core.world().get_table(None, contract.SAVE_SEED_KEY),
            expected_round_seed,
        )

    def test_v36_codec_disk_roundtrip_and_legacy_fallback(self) -> None:
        """v36 编解码与磁盘读写无损保留边界与常规种子，旧档缺失该键时回退为 0"""
        core.load(())
        self.assertEqual(upgrade.CURRENT, 36)

        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(index, "SAVE_DIR", folder):
                for seed_val in (0, 918273645, (1 << 63) - 1):
                    preset = core.World(schema.default_schema(), clock=300)
                    preset.set_table(None, contract.SAVE_SEED_KEY, seed_val)
                    kernel_state.new_game(300, preset)

                    encoded = kernel_state.encode_world(core.world())
                    self.assertEqual(encoded["version"], 36)
                    self.assertEqual(
                        encoded["data"][contract.SAVE_SEED_KEY], seed_val
                    )

                    decoded = kernel_state.decode_world(encoded, tagged=True)
                    self.assertTrue(
                        decoded.has_table(None, contract.SAVE_SEED_KEY)
                    )
                    self.assertEqual(
                        decoded.get_table(None, contract.SAVE_SEED_KEY),
                        seed_val,
                    )

                    kernel_state.write("seed_slot", {"slot": seed_val})
                    kernel_state.reset_clock(0)
                    loaded, version = kernel_state.read_world("seed_slot")
                    self.assertEqual(version, 36)
                    assert loaded is not None
                    self.assertTrue(
                        loaded.has_table(None, contract.SAVE_SEED_KEY)
                    )
                    self.assertEqual(
                        loaded.get_table(None, contract.SAVE_SEED_KEY),
                        seed_val,
                    )
                    core.reset_world(loaded)
                    self.assertEqual(
                        contract.ReadView(core.world(), plugin_id="demo")
                        .rng("roll", "1")
                        .seed,
                        contract.KeyedRng.derived(
                            seed_val, 300, 0, "demo", "roll", "1"
                        ).seed,
                    )

        encoded_latest = kernel_state.encode_world(core.world())
        legacy_doc = dict(encoded_latest)
        legacy_data = dict(encoded_latest["data"])
        legacy_data.pop(contract.SAVE_SEED_KEY, None)
        legacy_doc["data"] = legacy_data
        legacy_world = kernel_state.decode_world(legacy_doc, tagged=True)
        self.assertFalse(legacy_world.has_table(None, contract.SAVE_SEED_KEY))
        self.assertNotIn(contract.SAVE_SEED_KEY, legacy_world.global_data())
        core.reset_world(legacy_world)
        self.assertEqual(
            contract.ReadView(core.world(), plugin_id="demo")
            .rng("roll", "1")
            .seed,
            contract.KeyedRng.derived(0, 300, 0, "demo", "roll", "1").seed,
        )
