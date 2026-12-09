"""
Rust 原生扩展加载器与 PyO3 桥接层的快速层单元测试
================================================
覆盖 _native 加载器的可选回退与 ERARK_REQUIRE_RUST=1 强制守卫，
以及 _erark_rust 的持久化映射结构共享、精确 Fraction 与 $frac JSON 编解码、
标量精确类型约束、循环容器递归保护以及递归 SchemaRegistry 校验。
"""

import importlib
import json
import os
from enum import Enum, StrEnum
from fractions import Fraction
from types import MappingProxyType, ModuleType
from typing import Any
from unittest import mock

from Script.Kernel import _native
from tests.fast.base import FastTestCase


class _SampleKey(StrEnum):
    """用于测试 StrEnum 键归一化的示例字符串枚举"""

    ALPHA = "alpha"


class _BigIntEnum(int, Enum):
    """用于测试超出 i64 范围的 (int, Enum) 归一化"""

    HUGE = 10**30 + 7


class _IntSub(int):
    """用于测试拒绝非 Enum 标量子类的示例整数子类"""


class _FloatSub(float):
    """用于测试拒绝非 Enum 标量子类的示例浮点子类"""


class _FracSub(Fraction):
    """用于测试拒绝非 Enum 标量子类的示例分数子类"""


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
    """测试编译后的 _erark_rust 原生扩展全部核心接口"""

    def _native_mod(self) -> ModuleType:
        """获取已加载的原生扩展模块，未编译且非强制环境时跳过测试"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_backend_info_and_abi_version(self) -> None:
        """校验 ABI_VERSION 与 backend_info 元数据字段"""
        mod = self._native_mod()
        self.assertEqual(mod.ABI_VERSION, (0, 19, 0))
        info = mod.backend_info()
        self.assertEqual(info["backend"], "rust")
        self.assertEqual(info["abi_version"], "0.19.0")
        self.assertEqual(info["abi3"], "py312")

    def test_walking_routing_table_bridge(self) -> None:
        """校验 WalkingRoutingTable 与 walking_movement_plugin_info 原生桥接接口"""
        mod = self._native_mod()
        tbl = mod.WalkingRoutingTable(
            {"A": {"C": 1, "B": 2}, "B": {"D": 2}, "C": {"D": 3}, "D": {}},
            version=3,
        )
        self.assertEqual(tbl.version, 3)
        self.assertEqual(tbl.node_count, 4)
        self.assertEqual(tbl.edge_count, 4)
        self.assertEqual(tbl.locations(), ("A", "B", "C", "D"))
        self.assertEqual(tbl.next_hop("A", "D"), "B")
        self.assertEqual(tbl.hop_duration("A", "B"), 2)
        self.assertEqual(tbl.total_distance("A", "D"), 4)
        self.assertEqual(tbl.route("A", "D"), ("B", "D"))
        self.assertEqual(tbl.total_distance("A", "A"), 0)
        self.assertEqual(tbl.route("A", "A"), ())
        self.assertIsNone(tbl.total_distance("D", "A"))
        with self.assertRaises(KeyError):
            tbl.hop_duration("A", "D")
        wm_info = mod.walking_movement_plugin_info()
        self.assertEqual(wm_info["plugin_id"], "walking_movement")
        self.assertEqual(wm_info["backend"], "rust")

    def test_persistent_map_structural_sharing_and_identity(self) -> None:
        """验证 PersistentMap 的空表共享、O(1) 结构共享与不可变更新语义"""
        mod = self._native_mod()
        empty_a = mod.PersistentMap()
        empty_b = mod.PersistentMap({})
        self.assertEqual(len(empty_a), 0)
        self.assertEqual(empty_a.identity_id(), empty_b.identity_id())

        nested = mod.PersistentMap({"leaf": 7})
        base = mod.PersistentMap({"nested": nested, "count": 1})
        updated = base.set("count", 2)

        self.assertNotEqual(base.identity_id(), updated.identity_id())
        self.assertEqual(base["count"], 1)
        self.assertEqual(updated["count"], 2)
        self.assertEqual(
            base["nested"].identity_id(), updated["nested"].identity_id()
        )
        self.assertEqual(base["nested"].identity_id(), nested.identity_id())
        self.assertEqual(list(updated.keys()), ["count", "nested"])
        self.assertEqual(updated.keys(), {"count", "nested"})
        self.assertIn("count", updated)
        self.assertNotIn("missing", updated)
        self.assertNotIn(123, updated)
        self.assertEqual(updated.get("missing", "fallback"), "fallback")
        self.assertEqual(updated.to_dict(), {"count": 2, "nested": {"leaf": 7}})

        shrunk = updated.delete("count").delete("nested")
        self.assertEqual(len(shrunk), 0)
        self.assertEqual(shrunk.identity_id(), empty_a.identity_id())
        with self.assertRaises(KeyError):
            shrunk.delete("absent")

    def test_exact_fraction_and_frac_json_codec(self) -> None:
        """验证大小整数与精确 Fraction 的冻结、JSON/$frac 往返及单键 $frac 拒绝"""
        mod = self._native_mod()
        big_int = 10**40 + 123456789
        big_frac = Fraction(10**40 + 1, 10**39 + 7)
        min_i64_frac = Fraction(-(2**63), 1)
        payload = {
            "none": None,
            "flag": True,
            "small_int": 1,
            "big_int": big_int,
            "flt": 1.5,
            "frac_small": Fraction(3, 4),
            "frac_int": Fraction(5, 1),
            "frac_neg": Fraction(-7, 3),
            "frac_min": min_i64_frac,
            "frac_big": big_frac,
            "seq": [1, Fraction(2, 5), "ok"],
            "nested": MappingProxyType({_SampleKey.ALPHA: "v"}),
        }
        frozen = mod.freeze_value(payload)
        self.assertIsInstance(frozen, mod.PersistentMap)
        self.assertIs(frozen["flag"], True)
        self.assertIs(type(frozen["small_int"]), int)
        self.assertEqual(frozen["big_int"], big_int)
        self.assertEqual(frozen["frac_small"], Fraction(3, 4))
        self.assertEqual(frozen["frac_int"], Fraction(5, 1))
        self.assertEqual(frozen["frac_min"], min_i64_frac)
        self.assertEqual(frozen["frac_big"], big_frac)
        self.assertEqual(frozen["seq"], (1, Fraction(2, 5), "ok"))
        self.assertEqual(frozen["nested"]["alpha"], "v")

        encoded = mod.encode_json_value(frozen)
        parsed_raw = json.loads(encoded)
        self.assertEqual(parsed_raw["frac_small"], {"$frac": "3/4"})
        self.assertEqual(parsed_raw["frac_int"], {"$frac": "5"})
        self.assertEqual(parsed_raw["frac_neg"], {"$frac": "-7/3"})
        self.assertEqual(parsed_raw["frac_big"], {"$frac": str(big_frac)})

        decoded = mod.decode_json_value(encoded, tagged=True)
        self.assertEqual(decoded, frozen)

        untagged = mod.decode_json_value('{"$frac":"1/2"}', tagged=False)
        self.assertIsInstance(untagged, mod.PersistentMap)
        self.assertEqual(untagged["$frac"], "1/2")

        with self.assertRaises(TypeError):
            mod.encode_json_value({"$frac": "1/2"})
        with self.assertRaises(TypeError):
            mod.freeze_value({1: "non-str-key"})

        multi_raw = mod.encode_json_value({"$frac": "1/2", "extra": 1})
        multi_decoded = mod.decode_json_value(multi_raw, tagged=True)
        self.assertEqual(multi_decoded.to_dict(), {"$frac": "1/2", "extra": 1})

    def test_schema_registry_recursive_validation(self) -> None:
        """验证 SchemaRegistry 的作用域隔离、递归类型校验、JsonTree 与拒绝错误默认值"""
        mod = self._native_mod()
        reg = mod.SchemaRegistry()
        reg.register_key("zeta", "global", "int", 0)
        reg.register_key(
            "alpha",
            "global",
            {
                "record": {
                    "id": "str",
                    "ratio": {"optional": "rational"},
                    "pair": {"tuple": ["int", {"list": "str"}]},
                    "scores": {"typed_map": "float"},
                    "tree": "json_tree",
                }
            },
            {
                "id": "init",
                "ratio": None,
                "pair": (1, ["x"]),
                "scores": {"a": 1.0},
                "tree": {"l1": {"l2": [None, True, Fraction(1, 2)]}},
            },
            has_rule=True,
        )
        reg.register_key("alpha", "character", "bool", False)

        self.assertEqual(reg.keys("global"), ["alpha", "zeta"])
        self.assertEqual(reg.slot_of("global", "alpha"), 0)
        self.assertEqual(reg.slot_of("global", "zeta"), 1)
        self.assertEqual(reg.slot_of("character", "alpha"), 0)
        self.assertIsNone(reg.slot_of("character", "zeta"))
        self.assertEqual(reg.default_of("global", "zeta"), 0)

        reg.validate("global", "zeta", 42)
        with self.assertRaises(ValueError):
            reg.validate("global", "zeta", True)
        with self.assertRaises(ValueError):
            reg.register_key("zeta", "global", "int", 1)
        with self.assertRaises(ValueError):
            reg.register_key("bad_default", "global", "int", "not-an-int")
        with self.assertRaises(KeyError):
            reg.validate("global", "unknown", 1)

    def test_exact_scalar_subclasses_and_recursion_guards(self) -> None:
        """验证拒绝非 Enum 标量子类、归一化超大整数枚举，以及拦截循环容器递归"""
        mod = self._native_mod()
        self.assertEqual(mod.freeze_value(_BigIntEnum.HUGE), 10**30 + 7)
        self.assertIs(type(mod.freeze_value(_BigIntEnum.HUGE)), int)

        for bad in (_IntSub(1), _FloatSub(1.5), _FracSub(1, 2)):
            with self.assertRaises(TypeError):
                mod.freeze_value(bad)

        cyclic_list: list[object] = []
        cyclic_list.append(cyclic_list)
        with self.assertRaises(RecursionError):
            mod.freeze_value(cyclic_list)

        cyclic_dict: dict[str, object] = {}
        cyclic_dict["self"] = cyclic_dict
        with self.assertRaises(RecursionError):
            mod.freeze_value(cyclic_dict)

        cyclic_spec: dict[str, object] = {}
        cyclic_spec["list"] = cyclic_spec
        reg = mod.SchemaRegistry()
        with self.assertRaises(RecursionError):
            reg.register_key("loop", "global", cyclic_spec, [])

    def test_action_state_deltas_bridge(self) -> None:
        """验证 action_state_deltas PyO3 桥接键校验、差量合并、过滤与状态更新"""
        mod = self._native_mod()
        self.assertEqual(mod.action_state_deltas_validate_key("hp"), "hp")
        with self.assertRaises(ValueError):
            mod.action_state_deltas_validate_key("   ")
        with self.assertRaises(ValueError):
            mod.action_state_deltas_validate_key("action_state_deltas.window")
        with self.assertRaises(ValueError):
            mod.action_state_deltas_validate_key("action_state_deltas.extra")

        self.assertEqual(mod.action_state_deltas_numeric_delta(10, 15), 5)
        self.assertEqual(
            mod.action_state_deltas_numeric_delta(1, Fraction(3, 2)),
            Fraction(1, 2),
        )
        self.assertIsNone(mod.action_state_deltas_numeric_delta(True, False))
        self.assertIsNone(
            mod.action_state_deltas_numeric_delta(float("nan"), 1.0)
        )

        a0 = mod.PersistentMap({"hp": 100})
        a1 = a0.set("hp", 80)
        a2 = a1.set("hp", 100)
        g0 = mod.PersistentMap({"day": 1})
        g1 = g0.set("day", 2)

        changed0, win0 = mod.action_state_deltas_merge_commit_maps(
            None, [("hp", [("alice", a0, a0)])], g0, g0, ["day"]
        )
        self.assertFalse(changed0)
        self.assertIsNone(win0)

        changed1, win1 = mod.action_state_deltas_merge_commit_maps(
            None, [("hp", [("alice", a0, a1)])], g0, g1, ["day"]
        )
        self.assertTrue(changed1)
        self.assertEqual(win1["chars"]["alice"]["hp"], (100, 80))
        self.assertEqual(win1["globals"]["day"], (1, 2))

        filtered = mod.action_state_deltas_filter_window(
            win1, ["bob"], include_globals=False
        )
        self.assertIsNone(filtered)
        filtered_g = mod.action_state_deltas_filter_window(
            win1, ["bob"], include_globals=True
        )
        self.assertEqual(filtered_g["globals"]["day"], (1, 2))

        changed2, win2 = mod.action_state_deltas_merge_commit_maps(
            win1, [("hp", [("alice", a1, a2)])], g1, g0, ["day"]
        )
        self.assertTrue(changed2)
        self.assertIsNone(win2)

        diffed = mod.action_state_deltas_diff_maps(
            [("alice", a0, a1)], ["hp"], g0, g1, ["day"]
        )
        self.assertEqual(diffed["chars"]["alice"]["hp"], (100, 80))
        self.assertEqual(diffed["globals"]["day"], (1, 2))

        act = mod.RustAction("alice", "kernel.Idle", None, 0, 1)
        s0 = mod.RustGameState(
            0, {"alice": mod.RustCharacter(act, a0)}, g0, None
        )
        s1 = s0.with_value("alice", "hp", 80)
        win_state = mod.action_state_deltas_diff_commit_state(
            s0, s1, {"hp": ["alice"]}, [], ["hp"], ["day"]
        )
        self.assertEqual(win_state["chars"]["alice"]["hp"], (100, 80))
        s1_applied = mod.action_state_deltas_apply_commit_state(
            s0, s1, {"hp": ["alice"]}, [], ["hp"], ["day"]
        )
        self.assertIn("action_state_deltas.window", s1_applied.data)

        pinfo = mod.action_state_deltas_plugin_info()
        self.assertEqual(pinfo["name"], "action_state_deltas")
        self.assertEqual(pinfo["window_key"], "action_state_deltas.window")
        self.assertEqual(pinfo["fallback_cleanup_priority"], 100)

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

    def test_player_context_bridge(self) -> None:
        """验证 player_context PyO3 桥接索引构建、差量更新与映射往返。"""
        mod = self._native_mod()
        empty = mod.RustPlayerContextIndex.empty()
        self.assertIsNone(empty.protagonist)
        self.assertIsNone(empty.location)
        self.assertEqual(empty.same_room_characters(), ())
        self.assertEqual(empty.same_room_characters(True), ())
        self.assertFalse(empty.in_same_room("alice"))
        self.assertIsNone(empty.default_room_target())
        self.assertFalse(empty.can_see("alice"))

        idx = mod.RustPlayerContextIndex.build(
            "alice",
            "bridge",
            [("charlie", "bridge"), ("bob", "dorm"), ("alice", "bridge")],
        )
        self.assertEqual(idx.protagonist, "alice")
        self.assertEqual(idx.location, "bridge")
        self.assertEqual(idx.same_room_characters(), ("charlie",))
        self.assertEqual(idx.same_room_characters(True), ("alice", "charlie"))
        self.assertTrue(idx.in_same_room("alice"))
        self.assertTrue(idx.in_same_room("charlie"))
        self.assertFalse(idx.in_same_room("bob"))
        self.assertEqual(idx.default_room_target(), "charlie")
        self.assertTrue(idx.can_see("charlie"))
        self.assertFalse(idx.can_see("bob"))

        pm = idx.to_persistent_map()
        decoded = mod.RustPlayerContextIndex.from_persistent_map(pm)
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual(
            decoded.same_room_characters(True), ("alice", "charlie")
        )

        updated = idx.apply_delta([("bob", True), ("charlie", False)])
        self.assertEqual(updated.same_room_characters(), ("bob",))
        self.assertEqual(updated.default_room_target(), "bob")

        from_bucket = mod.RustPlayerContextIndex.from_room_bucket(
            "alice", "bridge", ["bob", "alice"]
        )
        self.assertEqual(
            from_bucket.same_room_characters(True), ("alice", "bob")
        )

        built_map = mod.player_context_build_index(
            "alice", "bridge", [("charlie", "bridge"), ("bob", "dorm")]
        )
        self.assertEqual(built_map["others"], ("charlie",))
        bucket_map = mod.player_context_build_from_bucket(
            "alice", "bridge", ["charlie", "alice"]
        )
        self.assertEqual(bucket_map, built_map)

        sentinel = object()
        self.assertEqual(
            mod.player_context_apply_delta(
                built_map, [("bob", False)], sentinel
            ),
            {},
        )
        delta = mod.player_context_apply_delta(
            built_map, [("bob", True), ("charlie", False)], sentinel
        )
        self.assertEqual(delta["others"], ("bob",))
        self.assertEqual(delta["all"], ("alice", "bob"))
        self.assertEqual(delta["default_target"], "bob")
        self.assertTrue(delta["members"]["bob"])
        self.assertNotIn("charlie", delta["members"])
