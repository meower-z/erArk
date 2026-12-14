"""
插件清单解析、目录自动发现与依赖校验快速测试
==========================================
覆盖纯 Python、纯 Rust 与混合插件的 plugin.toml 解析、kind 必填与层级校验、
未知与旧版字段拒绝、平铺/嵌套目录与逻辑 id 解耦发现、依赖拓扑排序与缺口/环路报错及零导入自动登记。
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from unittest import mock

from Script.Core import game_path_config
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    REGISTRY,
    OptionalPluginConfig,
    OptionalPluginSpec,
    PluginManifestError,
    PluginRegistry,
    PythonComponent,
    RustComponent,
    default_plugins_dir,
    discover_plugins,
    load_manifest,
    register_discovered_plugins,
)
from tests.fast.base import FastTestCase


def _write_manifest(plugin_dir: Path, content: str) -> Path:
    """在指定插件目录写入 plugin.toml 并返回清单文件路径。"""
    plugin_dir.mkdir(parents=True, exist_ok=True)
    path = plugin_dir / MANIFEST_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


class PluginManifestTest(FastTestCase):
    """验证 plugin.toml 清单解析、目录发现与可选插件零导入自动登记。"""

    def test_parse_hybrid_rust_only_and_python_only_manifests(self) -> None:
        """验证纯 Python、纯 Rust 与混合三种插件形态及 kind 字段均可正确解析。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hybrid = _write_manifest(
                root / "expr",
                (
                    'id = "expr"\n'
                    'kind = "infra"\n'
                    'version = "0.1.0"\n'
                    'display_name = "表达式与符号"\n'
                    'description = "纯只读表达式求值"\n'
                    'dependencies = ["condition_filter"]\n'
                    "\n"
                    "[rust]\n"
                    'crate = "expr"\n'
                    "\n"
                    "[python]\n"
                    'package = "plugins.expr"\n'
                ),
            )
            rust_only = _write_manifest(
                root / "native_only",
                (
                    'id = "native_only"\n'
                    'kind = "infra"\n'
                    'version = "0.2.0"\n'
                    'display_name = "纯原生插件"\n'
                    "\n"
                    "[rust]\n"
                    'crate = "native_only"\n'
                ),
            )
            py_only = _write_manifest(
                root / "checker",
                (
                    'id = "demo.checker"\n'
                    'kind = "tool"\n'
                    'version = "1.0.0"\n'
                    'display_name = "示例检查器"\n'
                    "\n"
                    "[python]\n"
                    'package = "plugins.checker"\n'
                    "\n"
                    "[python.optional]\n"
                    'modules = ["plugins.checker.plugin"]\n'
                    "default_enabled = false\n"
                ),
            )

            m_hybrid = load_manifest(hybrid.parent)
            self.assertEqual(m_hybrid.id, "expr")
            self.assertEqual(m_hybrid.kind, "infra")
            self.assertEqual(m_hybrid.dependencies, ("condition_filter",))
            self.assertEqual(m_hybrid.rust, RustComponent(crate="expr"))
            self.assertEqual(
                m_hybrid.python,
                PythonComponent(package="plugins.expr", optional=None),
            )
            self.assertIsNone(m_hybrid.to_optional_spec())

            m_rust = load_manifest(rust_only)
            self.assertEqual(m_rust.kind, "infra")
            self.assertEqual(m_rust.rust, RustComponent(crate="native_only"))
            self.assertIsNone(m_rust.python)

            m_py = load_manifest(py_only)
            self.assertEqual(m_py.kind, "tool")
            self.assertIsNone(m_py.rust)
            self.assertEqual(
                m_py.optional,
                OptionalPluginConfig(
                    modules=("plugins.checker.plugin",),
                    default_enabled=False,
                ),
            )
            spec = m_py.to_optional_spec()
            self.assertIsNotNone(spec)
            assert spec is not None
            self.assertEqual(spec.plugin_id, "demo.checker")
            self.assertEqual(spec.kind, "tool")

    def test_invalid_manifests_are_rejected(self) -> None:
        """验证非法 id、缺失或非法 kind、缺少实现段、未知字段、自依赖与旧版 slot/before/after 均被拒绝。"""
        cases = (
            (
                "upper_id",
                'id = "ConditionFilter"\nkind = "infra"\nversion = "0.1.0"\n'
                'display_name = "X"\n[python]\npackage = "p"\n',
            ),
            (
                "missing_kind",
                'id = "no_kind"\nversion = "0.1.0"\n'
                'display_name = "X"\n[python]\npackage = "p"\n',
            ),
            (
                "bad_kind",
                'id = "bad_kind"\nkind = "mod"\nversion = "0.1.0"\n'
                'display_name = "X"\n[python]\npackage = "p"\n',
            ),
            (
                "no_components",
                'id = "empty_plugin"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "X"\n',
            ),
            (
                "unknown_key",
                'id = "extra_key"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "X"\n'
                'bogus = 1\n[python]\npackage = "p"\n',
            ),
            (
                "self_dep",
                'id = "self_dep"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "X"\n'
                'dependencies = ["self_dep"]\n[python]\npackage = "p"\n',
            ),
            (
                "legacy_slot",
                'id = "legacy_slot"\nkind = "tool"\nversion = "0.1.0"\ndisplay_name = "X"\n'
                '[python]\npackage = "p"\n[python.optional]\n'
                'modules = ["p.mod"]\nslot = "outermost"\n',
            ),
            (
                "legacy_before",
                'id = "legacy_before"\nkind = "tool"\nversion = "0.1.0"\ndisplay_name = "X"\n'
                '[python]\npackage = "p"\n[python.optional]\n'
                'modules = ["p.mod"]\nbefore = ["other"]\n',
            ),
            (
                "legacy_after",
                'id = "legacy_after"\nkind = "tool"\nversion = "0.1.0"\ndisplay_name = "X"\n'
                '[python]\npackage = "p"\n[python.optional]\n'
                'modules = ["p.mod"]\nafter = ["other"]\n',
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, content in cases:
                with self.subTest(case=name):
                    path = _write_manifest(root / name, content)
                    with self.assertRaises(PluginManifestError):
                        load_manifest(path)

    def test_discovery_decouples_id_from_directory_and_orders_deps(
        self,
    ) -> None:
        """验证任意平铺或嵌套目录均按 plugin.toml 发现并按依赖拓扑序返回。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "nested" / "tier2" / "folder_name_differs",
                (
                    'id = "beta_plugin"\n'
                    'kind = "gameplay"\n'
                    'version = "0.1.0"\n'
                    'display_name = "Beta"\n'
                    'dependencies = ["alpha_plugin"]\n'
                    "[python]\n"
                    'package = "plugins.beta"\n'
                ),
            )
            _write_manifest(
                root / "flat_alpha",
                (
                    'id = "alpha_plugin"\n'
                    'kind = "infra"\n'
                    'version = "0.1.0"\n'
                    'display_name = "Alpha"\n'
                    "[rust]\n"
                    'crate = "alpha_plugin"\n'
                ),
            )
            _write_manifest(
                root / ".hidden" / "ignored",
                'id = "hidden"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "H"\n'
                '[python]\npackage = "h"\n',
            )
            _write_manifest(
                root / "target" / "ignored",
                'id = "in_target"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "T"\n'
                '[python]\npackage = "t"\n',
            )

            discovered = discover_plugins(root)
            self.assertEqual(
                [m.id for m in discovered],
                ["alpha_plugin", "beta_plugin"],
            )
            self.assertEqual(
                discovered[1].root,
                (root / "nested" / "tier2" / "folder_name_differs").resolve(),
            )

    def test_discovery_rejects_duplicate_missing_cyclic_and_infra_to_gameplay(
        self,
    ) -> None:
        """验证重复插件 id、缺失依赖、循环依赖及非法 infra->gameplay 依赖均触发 PluginManifestError。"""
        with tempfile.TemporaryDirectory() as tmp:
            dup_root = Path(tmp) / "dup"
            for folder in ("a", "b"):
                _write_manifest(
                    dup_root / folder,
                    'id = "same_id"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "D"\n'
                    '[python]\npackage = "p"\n',
                )
            with self.assertRaises(PluginManifestError):
                discover_plugins(dup_root)

            missing_root = Path(tmp) / "missing"
            _write_manifest(
                missing_root / "a",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                'dependencies = ["nope"]\n[python]\npackage = "a"\n',
            )
            with self.assertRaises(PluginManifestError):
                discover_plugins(missing_root)

            cycle_root = Path(tmp) / "cycle"
            _write_manifest(
                cycle_root / "a",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                'dependencies = ["b"]\n[python]\npackage = "a"\n',
            )
            _write_manifest(
                cycle_root / "b",
                'id = "b"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "B"\n'
                'dependencies = ["a"]\n[python]\npackage = "b"\n',
            )
            with self.assertRaises(PluginManifestError):
                discover_plugins(cycle_root)

            bad_kind_root = Path(tmp) / "infra_to_gameplay"
            _write_manifest(
                bad_kind_root / "gp",
                'id = "gp"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "GP"\n'
                '[python]\npackage = "gp"\n[python.optional]\nmodules = ["gp.plugin"]\n',
            )
            _write_manifest(
                bad_kind_root / "inf",
                'id = "inf"\nkind = "infra"\nversion = "0.1.0"\ndisplay_name = "INF"\n'
                'dependencies = ["gp"]\n[python]\npackage = "inf"\n'
                '[python.optional]\nmodules = ["inf.plugin"]\n',
            )
            with self.assertRaises(PluginManifestError):
                discover_plugins(bad_kind_root)

    def test_register_discovered_optional_without_importing_module(
        self,
    ) -> None:
        """验证自动发现并登记可选插件时幂等且绝不提前导入其实现模块。"""
        fake_mod = "plugins._never_imported_manifest_test.plugin"
        self.assertNotIn(fake_mod, sys.modules)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "opt_demo",
                (
                    'id = "opt_demo"\n'
                    'kind = "gameplay"\n'
                    'version = "0.1.0"\n'
                    'display_name = "演示可选插件"\n'
                    "[python]\n"
                    'package = "plugins._never_imported_manifest_test"\n'
                    "[python.optional]\n"
                    f'modules = ["{fake_mod}"]\n'
                ),
            )
            reg = PluginRegistry()
            first = register_discovered_plugins(root, reg)
            second = register_discovered_plugins(root, reg)
            self.assertEqual(len(first), 1)
            self.assertEqual(first, second)
            self.assertIsNotNone(reg.get("opt_demo"))
            self.assertNotIn(fake_mod, sys.modules)

    def test_register_atomic_on_id_and_module_conflicts(self) -> None:
        """验证严格模式下 id 冲突或模块重叠原子拒绝且不遗留部分登记状态。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "good_a",
                'id = "good_a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                '[python]\npackage = "p.a"\n[python.optional]\n'
                'modules = ["p.a.plugin"]\n',
            )
            _write_manifest(
                root / "overlap_b",
                'id = "overlap_b"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "B"\n'
                '[python]\npackage = "p.b"\n[python.optional]\n'
                'modules = ["p.a.plugin"]\n',
            )
            reg = PluginRegistry()
            with self.assertRaises(PluginManifestError):
                register_discovered_plugins(root, reg, strict=True)
            self.assertEqual(reg.specs(), ())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "clash",
                'id = "existing_id"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "新"\n'
                '[python]\npackage = "p.new"\n[python.optional]\n'
                'modules = ["p.new.plugin"]\n',
            )
            reg = PluginRegistry()
            reg.register(
                OptionalPluginSpec(
                    plugin_id="existing_id",
                    display_name="旧",
                    modules=("p.old.plugin",),
                )
            )
            with self.assertRaises(PluginManifestError):
                register_discovered_plugins(root, reg, strict=True)
            self.assertEqual(len(reg.specs()), 1)

    def test_tolerant_registration_skips_broken_manifests(self) -> None:
        """验证容错模式跳过损坏清单但仍登记目录中的合法可选插件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(root / "broken", "not valid toml = [")
            _write_manifest(
                root / "healthy",
                'id = "healthy"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "健康"\n'
                '[python]\npackage = "p.ok"\n[python.optional]\n'
                'modules = ["p.ok.plugin"]\n',
            )
            reg = PluginRegistry()
            registered = register_discovered_plugins(root, reg, strict=False)
            self.assertEqual([s.plugin_id for s in registered], ["healthy"])
            self.assertIsNotNone(reg.get("healthy"))

    def test_default_plugins_dir_tracks_game_path_config(self) -> None:
        """验证默认插件目录跟随 game_path_config.game_path 且完整发现全部真实插件。"""
        self.assertTrue(default_plugins_dir().is_dir())
        discovered = discover_plugins()
        ids = [m.id for m in discovered]
        self.assertEqual(
            set(ids),
            {
                "action_effect_registry",
                "body_needs",
                "character_lifecycle_registry",
                "clock_beat_registry",
                "condition_filter",
                "instruct_registry",
                "new_day_registry",
                "npc_decision_registry",
                "premise_registry",
                "seasonal_calendar",
                "status_tag_registry",
                "graph",
                "sampling",
                "game_state_invariant_check",
                "hunger",
                "canteen",
                "map_bookmarks",
                "achievements",
            },
        )
        by_id = {m.id: m for m in discovered}
        for pure_infra_id in (
            "action_effect_registry",
            "character_lifecycle_registry",
            "clock_beat_registry",
            "instruct_registry",
            "new_day_registry",
            "npc_decision_registry",
            "premise_registry",
            "status_tag_registry",
        ):
            pure_manifest = by_id[pure_infra_id]
            self.assertEqual(pure_manifest.kind, "infra")
            self.assertEqual(pure_manifest.dependencies, ())
            self.assertIsNone(pure_manifest.rust)
            self.assertEqual(
                pure_manifest.python,
                PythonComponent(
                    package=f"plugins.{pure_infra_id}", optional=None
                ),
            )
            self.assertIsNone(pure_manifest.optional)
        for plugin_id in (
            "condition_filter",
            "seasonal_calendar",
            "graph",
            "sampling",
        ):
            manifest = by_id[plugin_id]
            self.assertEqual(manifest.kind, "infra")
            self.assertEqual(manifest.rust, RustComponent(crate=plugin_id))
            self.assertEqual(
                manifest.python,
                PythonComponent(package=f"plugins.{plugin_id}", optional=None),
            )
        self.assertEqual(by_id["sampling"].dependencies, ())
        invariant_manifest = by_id["game_state_invariant_check"]
        self.assertEqual(invariant_manifest.kind, "tool")
        body_needs_manifest = by_id["body_needs"]
        self.assertEqual(body_needs_manifest.kind, "gameplay")
        self.assertEqual(body_needs_manifest.dependencies, ())
        self.assertIsNone(body_needs_manifest.optional)
        self.assertEqual(
            body_needs_manifest.python,
            PythonComponent(
                package="plugins.body_needs",
                optional=None,
                entry="plugins.body_needs:PLUGIN",
            ),
        )
        hunger_manifest = by_id["hunger"]
        self.assertEqual(hunger_manifest.kind, "gameplay")
        self.assertEqual(
            hunger_manifest.dependencies,
            (
                "action_effect_registry",
                "body_needs",
                "character_lifecycle_registry",
                "clock_beat_registry",
                "premise_registry",
                "status_tag_registry",
            ),
        )
        self.assertEqual(
            dict(hunger_manifest.premises),
            {
                "le_20": False,
                "le_79": True,
                "ge_80": 0,
                "is_ge_80": False,
                "is_full": False,
                "eat_phase_1": 0,
                "eat_phase_2": 0,
                "eat_active": False,
            },
        )
        hunger_optional = OptionalPluginConfig(
            modules=("plugins.hunger",), default_enabled=True
        )
        self.assertEqual(hunger_manifest.optional, hunger_optional)
        self.assertEqual(
            REGISTRY.get("hunger"), hunger_manifest.to_optional_spec()
        )
        self.assertEqual(
            hunger_manifest.python,
            PythonComponent(
                package="plugins.hunger",
                optional=None,
                entry="plugins.hunger:PLUGIN",
            ),
        )
        self.assertEqual(invariant_manifest.dependencies, ())
        self.assertIsNone(invariant_manifest.rust)
        expected_optional = OptionalPluginConfig(
            modules=("plugins.game_state_invariant_check.plugin",),
            default_enabled=False,
        )
        self.assertEqual(
            invariant_manifest.python,
            PythonComponent(
                package="plugins.game_state_invariant_check",
                optional=expected_optional,
            ),
        )
        self.assertEqual(invariant_manifest.optional, expected_optional)
        self.assertEqual(
            REGISTRY.get("game_state_invariant_check"),
            invariant_manifest.to_optional_spec(),
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(game_path_config, "game_path", tmp):
                self.assertEqual(default_plugins_dir(), Path(tmp) / "plugins")
