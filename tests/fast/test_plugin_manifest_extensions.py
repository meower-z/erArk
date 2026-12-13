"""
插件清单自定义扩展段与只读查询快速测试
======================================
覆盖 [extensions.<target_plugin_id>] 的嵌套不可变可哈希解析、非法扩展段拒绝、
启用与禁用混合插件零导入零磁盘只读查询、传递前置依赖自动启用与注册表一致及既有插件回归。
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
from unittest import mock

from Script.Modules.plugins import (
    EMPTY_EXTENSIONS,
    MANIFEST_FILENAME,
    MANIFESTS,
    FrozenMapping,
    ManifestCatalog,
    ManifestExtensionEntry,
    PluginActivation,
    PluginKind,
    PluginManifest,
    PluginManifestError,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    PythonComponent,
    discover_plugins,
    load_manifest,
    query_manifest_extensions,
    register_discovered_plugins,
)
from tests.fast.base import FastTestCase


def _write_manifest(plugin_dir: Path, content: str) -> Path:
    """在指定目录写入 plugin.toml 并返回清单文件路径。"""
    plugin_dir.mkdir(parents=True, exist_ok=True)
    path = plugin_dir / MANIFEST_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def _py_header(
    pid: str,
    package: str | None = None,
    deps: str = "",
    *,
    kind: PluginKind = "infra",
) -> str:
    """构造最小纯 Python 插件清单头部文本。"""
    pkg = package or f"plugins.{pid}"
    dep_line = f"dependencies = [{deps}]\n" if deps else ""
    return (
        f'id = "{pid}"\nkind = "{kind}"\nversion = "0.1.0"\n'
        f'display_name = "{pid}"\n{dep_line}[python]\npackage = "{pkg}"\n'
    )


def _write_opt(
    plugin_dir: Path,
    pid: str,
    mod: str,
    ext_body: str = "",
    *,
    pkg: str | None = None,
    deps: str = "",
    default_enabled: bool = False,
    kind: PluginKind = "gameplay",
) -> Path:
    """写入带可选配置与扩展段的纯 Python 插件清单。"""
    flag = "true" if default_enabled else "false"
    return _write_manifest(
        plugin_dir,
        _py_header(pid, pkg, deps=deps, kind=kind)
        + f'[python.optional]\nmodules = ["{mod}"]\ndefault_enabled = {flag}\n'
        + ext_body,
    )


def _set_item(target: Any, key: str, value: object) -> None:
    """用于运行时验证只读映射拒绝原地写入。"""
    target[key] = value


def _manifest_with_extensions(pid: str, raw_ext: Any) -> PluginManifest:
    """以原始扩展对象构造 PluginManifest，验证运行期边界校验与深层冻结。"""
    return PluginManifest(
        id=pid,
        version="0.1.0",
        display_name=pid,
        root=Path("."),
        kind="infra",
        python=PythonComponent(package=f"plugins.{pid}"),
        extensions=raw_ext,
    )


class PluginManifestExtensionsTest(FastTestCase):
    """验证清单自定义扩展段的校验冻结、可哈希性、纯内存查询与零导入零磁盘契约。"""

    def test_parse_nested_extensions_frozen_and_hashable(self) -> None:
        """验证嵌套表、数组、表数组与标量递归冻结且清单与扩展条目仍可哈希。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_manifest(
                Path(tmp) / "hunger",
                _py_header("hunger", kind="gameplay")
                + "[extensions.expr]\n"
                + "version = 1\nratio = 0.25\n"
                + 'tags = ["need", "food"]\nupdated = 2026-12-08\n'
                + "[extensions.expr.absent_values]\n"
                + "is_hungry = false\nhunger_level = 0\n"
                + "[[extensions.expr.rules]]\n"
                + 'symbol = "is_hungry"\nkind = "bool"\n'
                + '[extensions."demo.checker"]\nstrict = true\n'
                + "[extensions.empty_target]\n",
            )
            manifest = load_manifest(path)

        self.assertIsInstance(manifest.extensions, FrozenMapping)
        self.assertIn(manifest, {manifest})
        expr_sec = manifest.extension("expr")
        self.assertIsNotNone(expr_sec)
        assert expr_sec is not None
        self.assertIsInstance(expr_sec, FrozenMapping)
        self.assertEqual(expr_sec["version"], 1)
        self.assertEqual(expr_sec["ratio"], 0.25)
        self.assertEqual(expr_sec["tags"], ("need", "food"))
        self.assertIsInstance(expr_sec["tags"], tuple)
        self.assertEqual(expr_sec["updated"], datetime.date(2026, 12, 8))

        absent = expr_sec["absent_values"]
        self.assertIsInstance(absent, FrozenMapping)
        self.assertEqual(absent, {"is_hungry": False, "hunger_level": 0})
        rules = expr_sec["rules"]
        self.assertIsInstance(rules, tuple)
        assert isinstance(rules, tuple)
        self.assertEqual(rules, ({"symbol": "is_hungry", "kind": "bool"},))
        self.assertIsInstance(rules[0], FrozenMapping)

        self.assertEqual(manifest.extension("demo.checker"), {"strict": True})
        self.assertEqual(manifest.extension("empty_target"), {})
        self.assertIsNone(manifest.extension("unreferenced_target"))

        with self.assertRaises(TypeError):
            _set_item(manifest.extensions, "other", {})
        with self.assertRaises(TypeError):
            _set_item(absent, "is_hungry", True)
        with self.assertRaises(PluginManifestError):
            manifest.extension("InvalidTarget")

        inner_list = [1, 2]
        direct = _manifest_with_extensions(
            "direct_demo", {"expr": {"nested": {"items": inner_list}}}
        )
        inner_list.append(3)
        self.assertEqual(
            direct.extension("expr"), {"nested": {"items": (1, 2)}}
        )
        self.assertEqual(hash(direct), hash(direct))

    def test_invalid_extension_sections_and_non_optional_dep_rejected(
        self,
    ) -> None:
        """验证非表扩展段、非法目标 id、非纯数据值及非可选依赖可选插件均被拒绝。"""
        base = _py_header("bad_ext")
        cases = (
            ("extensions_str", base + 'extensions = "oops"\n'),
            ("extensions_list", base + "extensions = [1, 2]\n"),
            ("target_scalar", base + '[extensions]\nexpr = "nope"\n'),
            ("target_int", base + "[extensions]\nexpr = 42\n"),
            ("target_list", base + "[extensions]\nexpr = [1, 2]\n"),
            ("target_aot", base + "[[extensions.expr]]\na = 1\n"),
            ("upper_target", base + "[extensions.Expr]\na = 1\n"),
            ("empty_target_id", base + '[extensions.""]\na = 1\n'),
            ("space_target_id", base + '[extensions." expr"]\na = 1\n'),
            ("double_dot_target", base + '[extensions."a..b"]\na = 1\n'),
            ("hyphen_target", base + '[extensions."expr-plugin"]\na = 1\n'),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, content in cases:
                with self.subTest(case=name):
                    path = _write_manifest(root / name, content)
                    with self.assertRaises(PluginManifestError):
                        load_manifest(path)

            dep_root = root / "non_opt_dep_opt"
            _write_manifest(
                dep_root / "opt_base",
                _py_header("opt_base", kind="infra")
                + '[python.optional]\nmodules = ["plugins.opt_base.plugin"]\n',
            )
            _write_manifest(
                dep_root / "always_on",
                _py_header("always_on", deps='"opt_base"', kind="infra"),
            )
            with self.assertRaises(PluginManifestError):
                discover_plugins(dep_root)

        bad_programmatic: tuple[tuple[str, object], ...] = (
            ("none_value", {"expr": {"x": None}}),
            ("custom_object", {"expr": {"x": object()}}),
            ("non_str_key", {"expr": {1: "v"}}),
            ("bad_target", {"BadId": {"x": 1}}),
        )
        for name, raw_ext in bad_programmatic:
            with self.subTest(programmatic=name):
                with self.assertRaises(PluginManifestError):
                    _manifest_with_extensions("prog_bad", raw_ext)

        cat = ManifestCatalog()
        for bad_target in ("", "BadId", "a-b", " leading"):
            with self.subTest(query_target=bad_target):
                with self.assertRaises(PluginManifestError):
                    cat.query_extensions(bad_target)

    def test_query_mixed_enabled_disabled_auto_enables_deps_without_import(
        self,
    ) -> None:
        """验证传递前置依赖自动启用在目录与注册表中完全一致，删目录后零磁盘零导入查询。"""
        never_hunger = "plugins._never_imported_hunger_ext.plugin"
        never_canteen = "plugins._never_imported_canteen_ext.plugin"
        never_sleep = "plugins._never_imported_sleep_ext.plugin"
        for mod in (never_hunger, never_canteen, never_sleep):
            self.assertNotIn(mod, sys.modules)

        reg = PluginRegistry()
        cat = ManifestCatalog()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "expr",
                'id = "expr"\nkind = "infra"\nversion = "0.1.0"\n'
                'display_name = "表达式与符号"\n[rust]\ncrate = "expr"\n',
            )
            _write_manifest(
                root / "core_stats",
                _py_header("core_stats", kind="infra")
                + "[extensions.expr.absent_values]\nstamina = 0\n",
            )
            _write_opt(
                root / "hunger",
                "hunger",
                never_hunger,
                "[extensions.expr.absent_values]\n"
                "is_hungry = false\nhunger_level = 0\n",
                pkg="plugins._never_imported_hunger_ext",
            )
            _write_opt(
                root / "canteen",
                "canteen",
                never_canteen,
                "[extensions.expr.absent_values]\nstarving = false\n",
                pkg="plugins._never_imported_canteen_ext",
                deps='"hunger", "expr"',
                default_enabled=True,
            )
            _write_opt(
                root / "sleep",
                "sleep",
                never_sleep,
                "[extensions.expr.absent_values]\nis_asleep = false\n"
                '[extensions."demo.other"]\npriority = 10\n',
                pkg="plugins._never_imported_sleep_ext",
                default_enabled=True,
            )
            first = register_discovered_plugins(
                root, reg, catalog=cat, strict=True
            )
            second = register_discovered_plugins(
                root, reg, catalog=cat, strict=True
            )
            self.assertEqual(first, second)

        default_entries = cat.query_extensions("expr")
        self.assertEqual(
            [(e.plugin_id, e.enabled) for e in default_entries],
            [
                ("core_stats", True),
                ("hunger", True),
                ("canteen", True),
                ("sleep", True),
            ],
        )
        self.assertEqual(
            cat.resolve_activations()["hunger"],
            PluginActivation("hunger", "auto_on", ("canteen",)),
        )
        self.assertEqual(
            [s.plugin_id for s in reg.enabled_specs(PluginSelection())],
            ["hunger", "canteen", "sleep"],
        )

        sel_off_canteen = PluginSelection(
            enabled={"canteen": False, "sleep": False}
        )
        toggled = query_manifest_extensions(
            "expr", sel_off_canteen, catalog=cat
        )
        self.assertEqual(
            [(e.plugin_id, e.enabled) for e in toggled],
            [
                ("core_stats", True),
                ("hunger", False),
                ("canteen", False),
                ("sleep", False),
            ],
        )
        self.assertEqual(reg.enabled_specs(sel_off_canteen), ())

        sel_forced_canteen = PluginSelection(
            enabled={"hunger": False, "canteen": True}
        )
        self.assertTrue(cat.is_enabled("hunger", sel_forced_canteen))
        self.assertTrue(cat.is_enabled("canteen", sel_forced_canteen))
        self.assertEqual(
            [s.plugin_id for s in reg.enabled_specs(sel_forced_canteen)],
            ["hunger", "canteen", "sleep"],
        )
        self.assertFalse(
            cat.is_enabled("nonexistent_plugin", sel_forced_canteen)
        )
        broken_cat = ManifestCatalog(
            (
                PluginManifest(
                    id="broken_dep",
                    version="0.1.0",
                    display_name="broken_dep",
                    root=Path("."),
                    kind="gameplay",
                    dependencies=("missing_dep",),
                    python=PythonComponent(package="plugins.broken_dep"),
                ),
            )
        )
        with self.assertRaises(PluginOrderError):
            broken_cat.resolve_activations()
        other_entries = cat.query_extensions("demo.other", sel_off_canteen)
        self.assertEqual(
            other_entries,
            (
                ManifestExtensionEntry(
                    plugin_id="sleep",
                    enabled=False,
                    section=FrozenMapping({"priority": 10}),
                ),
            ),
        )
        self.assertIn(other_entries[0], {other_entries[0]})
        self.assertEqual(cat.query_extensions("unused_target"), ())
        for mod in (never_hunger, never_canteen, never_sleep):
            self.assertNotIn(mod, sys.modules)

    def test_register_atomic_on_catalog_conflict_and_tolerant_skips_bad_ext(
        self,
    ) -> None:
        """验证目录冲突时严格模式原子拒绝，容错模式跳过坏扩展清单并登记其余健康插件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "alpha",
                _py_header("alpha", "p.a", kind="gameplay")
                + '[python.optional]\nmodules = ["p.a.plugin"]\n',
            )
            _write_manifest(
                root / "conflict",
                'id = "conflict"\nkind = "infra"\nversion = "0.2.0"\ndisplay_name = "New"\n'
                '[python]\npackage = "p.c"\n',
            )
            reg = PluginRegistry()
            cat = ManifestCatalog((_manifest_with_extensions("conflict", {}),))
            with self.assertRaises(PluginManifestError):
                register_discovered_plugins(root, reg, catalog=cat, strict=True)
            self.assertEqual(reg.specs(), ())
            self.assertEqual([m.id for m in cat.manifests()], ["conflict"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "bad_ext",
                _py_header("bad_ext", "p.bad")
                + '[extensions]\nexpr = "not_a_table"\n',
            )
            _write_manifest(
                root / "good_ext",
                _py_header("good_ext", "p.good")
                + "[extensions.expr]\nflag = false\n",
            )
            reg = PluginRegistry()
            cat = ManifestCatalog()
            register_discovered_plugins(root, reg, catalog=cat, strict=False)
            self.assertEqual([m.id for m in cat.manifests()], ["good_ext"])
            entries = cat.query_extensions("expr")
            self.assertEqual(
                [(e.plugin_id, e.enabled) for e in entries],
                [("good_ext", True)],
            )

    def test_existing_real_plugins_auto_discovered_into_global_manifests(
        self,
    ) -> None:
        """验证仓库全部真实插件启动时已缓存进全局 MANIFESTS，可哈希且零磁盘查询。"""
        ids = [m.id for m in MANIFESTS.manifests()]
        expected_ids = [m.id for m in discover_plugins()]
        self.assertEqual(ids, expected_ids)
        for manifest in MANIFESTS.manifests():
            self.assertEqual(manifest.extensions, EMPTY_EXTENSIONS)
            self.assertIn(manifest, {manifest})
        self.assertTrue(MANIFESTS.is_enabled("sampling"))
        self.assertFalse(MANIFESTS.is_enabled("game_state_invariant_check"))
        self.assertTrue(
            MANIFESTS.is_enabled(
                "game_state_invariant_check",
                PluginSelection(enabled={"game_state_invariant_check": True}),
            )
        )
        with mock.patch.object(
            os, "walk", side_effect=AssertionError("禁止触碰磁盘")
        ):
            self.assertEqual(query_manifest_extensions("expr"), ())
