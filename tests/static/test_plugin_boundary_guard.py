"""
插件边界与 Sever 闸门静态守卫
=============================
复用 tools.plugin_manifest_ast 与 tests.static.sources，校验两项硬不变量：
1. gameplay/infra 插件仅可导入标准库、自身、声明依赖、Script.Kernel.contract 及（仅 Rust infra）Script.Kernel._native；tool 插件不可导入未声明的 plugins.*；
2. Script/ 零导入任何可选插件（[python.optional] 或顶层 default_enabled + [python].entry）。
清单种类与依赖 DAG 规则由 Script/Modules/plugins/manifest.py 单源校验。
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
import sys
import tempfile

from tests.static import sources
from tests.static.base import StaticTestCase
from tools.plugin_manifest_ast import (
    ROOT,
    PluginSpec,
    discover_plugins,
    imported_modules,
    package_matches,
    parse_manifest,
    scan_plugin_importers,
    walk_repo_files,
)

CONTRACT_MODULE = "Script.Kernel.contract"
NATIVE_MODULE = "Script.Kernel._native"


def _plugin_py_files(
    specs: Sequence[PluginSpec], root: Path = ROOT
) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for spec in specs:
        folder = PurePosixPath(spec.manifest_path).parent.as_posix()
        out[spec.plugin_id] = tuple(walk_repo_files(root, folder, ".py"))
    return out


def _is_stdlib(module_name: str) -> bool:
    return module_name.split(".", 1)[0] in sys.stdlib_module_names


def _import_allowed(
    spec: PluginSpec, mod: str, dep_packages: tuple[str, ...]
) -> bool:
    if spec.package and package_matches(mod, spec.package):
        return True
    if any(package_matches(mod, pkg) for pkg in dep_packages):
        return True
    if spec.kind == "tool":
        return not package_matches(mod, "plugins")
    if _is_stdlib(mod):
        return True
    if package_matches(mod, CONTRACT_MODULE):
        return True
    if (
        spec.kind == "infra"
        and spec.has_rust
        and package_matches(mod, NATIVE_MODULE)
    ):
        return True
    return False


def _default_loaders(
    root: Path,
) -> tuple[Callable[[str], bytes] | None, Callable[[str], ast.Module]]:
    if root.resolve() == ROOT:
        return sources.source, sources.import_tree
    return None, lambda rel: ast.parse((root / rel).read_bytes(), rel)


def plugin_import_violations(
    specs: Sequence[PluginSpec] | None = None,
    files_by_plugin: Mapping[str, Sequence[str]] | None = None,
    tree_loader: Callable[[str], ast.Module] | None = None,
    root: Path = ROOT,
) -> list[str]:
    """检查各插件源码的导入边界，返回违规记录列表。"""
    read_bytes, default_tree = _default_loaders(root)
    active = (
        discover_plugins(root, read_bytes=read_bytes)
        if specs is None
        else tuple(specs)
    )
    by_id = {spec.plugin_id: spec for spec in active}
    files_map = (
        _plugin_py_files(active, root)
        if files_by_plugin is None
        else files_by_plugin
    )
    load_tree = default_tree if tree_loader is None else tree_loader
    found: list[str] = []
    for spec in active:
        dep_pkgs = tuple(
            pkg
            for dep in spec.dependencies
            if dep in by_id and (pkg := by_id[dep].package) is not None
        )
        for rel in files_map.get(spec.plugin_id, ()):
            for line, mod in imported_modules(load_tree(rel), rel):
                if not _import_allowed(spec, mod, dep_pkgs):
                    found.append(
                        f"{rel}:{line}: {spec.plugin_id} ({spec.kind}) -> {mod}"
                    )
    return sorted(found)


def sever_gate_violations(
    specs: Sequence[PluginSpec] | None = None,
    tree_loader: Callable[[str], ast.Module] | None = None,
    root: Path = ROOT,
) -> list[str]:
    """检查 Script/ 是否导入任意可选插件（[python.optional] 或 default_enabled + entry）。"""
    read_bytes, default_tree = _default_loaders(root)
    active = (
        discover_plugins(root, read_bytes=read_bytes)
        if specs is None
        else tuple(specs)
    )
    opt_ids = [spec.plugin_id for spec in active if spec.optional]
    if not opt_ids:
        return []
    load_tree = default_tree if tree_loader is None else tree_loader
    importers = scan_plugin_importers(
        root, active, plugin_ids=opt_ids, tree_loader=load_tree
    )
    return [
        f"{imp.path}:{imp.line}: {imp.imported} (blocks {imp.plugin_id})"
        for imp in importers
    ]


def _spec(
    pid: str,
    kind: str,
    deps: tuple[str, ...] = (),
    opt: bool = False,
    rust: bool = False,
) -> PluginSpec:
    return PluginSpec(
        pid,
        kind,
        f"plugins.{pid}",
        deps,
        opt,
        rust,
        f"plugins/{pid}/plugin.toml",
    )


class PluginBoundaryGuardTest(StaticTestCase):
    """验证 live 仓库与合成用例均满足插件导入与 Sever 守卫。"""

    def test_live_repo_passes_all_plugin_guards(self) -> None:
        """断言当前仓库的插件导入边界与 Sever 闸门均零违规。"""
        specs = discover_plugins(ROOT, read_bytes=sources.source)
        self.assertGreaterEqual(len(specs), 5)
        self.assertEqual(plugin_import_violations(specs), [])
        self.assertEqual(sever_gate_violations(specs), [])

    def test_plugin_import_guard_catches_planted_violations(self) -> None:
        """验证 gameplay、纯 Python infra、Rust infra 与 tool 的允许及禁止导入。"""
        specs = (
            _spec("base", "infra", rust=True),
            _spec("pure_infra", "infra"),
            _spec("hunger", "gameplay", ("base",), opt=True, rust=True),
            _spec("diag", "tool", ("base",), opt=True),
        )
        planted = {
            "plugins/base/a.py": (
                b"import math\n"
                b"from Script.Kernel._native import load_native\n"
                b"from Script.Kernel.contract import Plugin\n"
                b"from . import helper\n"
            ),
            "plugins/pure_infra/a.py": (
                b"from Script.Kernel._native import load_native\n"
                b"from Script.Modules.domains import needs\n"
            ),
            "plugins/hunger/a.py": (
                b"import json\n"
                b"from plugins.base import api\n"
                b"from Script.Kernel.contract import Plugin\n"
                b"from Script.Kernel._native import load_native\n"
                b"from plugins.pure_infra import secret\n"
                b"from Script.Modules.domains import needs\n"
            ),
            "plugins/diag/a.py": (
                b"from Script.Modules.domains import needs\n"
                b"from plugins.base import api\n"
                b"from plugins.pure_infra import secret\n"
            ),
        }
        files = {
            "base": ("plugins/base/a.py",),
            "pure_infra": ("plugins/pure_infra/a.py",),
            "hunger": ("plugins/hunger/a.py",),
            "diag": ("plugins/diag/a.py",),
        }
        with sources.planted(planted):
            hits = plugin_import_violations(specs, files)
        self.assertEqual(
            hits,
            [
                "plugins/diag/a.py:3: diag (tool) -> plugins.pure_infra.secret",
                "plugins/hunger/a.py:4: hunger (gameplay) -> Script.Kernel._native.load_native",
                "plugins/hunger/a.py:5: hunger (gameplay) -> plugins.pure_infra.secret",
                "plugins/hunger/a.py:6: hunger (gameplay) -> Script.Modules.domains.needs",
                "plugins/pure_infra/a.py:1: pure_infra (infra) -> Script.Kernel._native.load_native",
                "plugins/pure_infra/a.py:2: pure_infra (infra) -> Script.Modules.domains.needs",
            ],
        )

    def test_sever_gate_catches_optional_import_and_allows_infra(self) -> None:
        """验证 Script/ 导入可选插件（含函数内延迟导入）会被拦下，而导入非可选 infra 放行。"""
        specs = discover_plugins(ROOT, read_bytes=sources.source)
        planted = {
            "Script/Core/dijkstra.py": b"from plugins.graph import shortest_paths\n",
            "Script/Core/save_handle.py": (
                b"def f():\n"
                b"    from plugins import game_state_invariant_check\n"
                b"    return game_state_invariant_check\n"
            ),
        }
        with sources.planted(planted):
            hits = sever_gate_violations(specs)
        self.assertEqual(
            hits,
            [
                "Script/Core/save_handle.py:2: "
                "plugins.game_state_invariant_check "
                "(blocks game_state_invariant_check)"
            ],
        )

    def test_parse_manifest_reads_optional_and_rust_flags(self) -> None:
        """验证 parse_manifest 能准确识别 optional、entry 派生包名、has_rust、kind 与 dependencies。"""
        raw = (
            b'id = "hunger"\n'
            b'kind = "gameplay"\n'
            b'dependencies = ["graph"]\n'
            b'[python]\npackage = "plugins.hunger"\n'
            b'[python.optional]\nmodules = ["plugins.hunger"]\n'
        )
        spec = parse_manifest(raw, "plugins/hunger/plugin.toml")
        self.assertEqual(spec.plugin_id, "hunger")
        self.assertEqual(spec.kind, "gameplay")
        self.assertEqual(spec.dependencies, ("graph",))
        self.assertTrue(spec.optional)
        self.assertFalse(spec.has_rust)

        entry_on = parse_manifest(
            b'id = "canteen"\n'
            b'kind = "gameplay"\n'
            b"default_enabled = true\n"
            b'[python]\nentry = "plugins.canteen:PLUGIN"\n',
            "plugins/canteen/plugin.toml",
        )
        self.assertEqual(entry_on.package, "plugins.canteen")
        self.assertTrue(entry_on.optional)

        entry_off = parse_manifest(
            b'id = "canteen_off"\n'
            b'kind = "gameplay"\n'
            b"default_enabled = false\n"
            b'[python]\npackage = "plugins.canteen_off"\n'
            b'entry = "plugins.canteen_off.plugin:PLUGIN"\n',
            "plugins/canteen_off/plugin.toml",
        )
        self.assertEqual(entry_off.package, "plugins.canteen_off")
        self.assertTrue(entry_off.optional)

        always_on = parse_manifest(
            b'id = "always_entry"\n'
            b'kind = "gameplay"\n'
            b'[python]\nentry = "plugins.always_entry:PLUGIN"\n',
            "plugins/always_entry/plugin.toml",
        )
        self.assertEqual(always_on.package, "plugins.always_entry")
        self.assertFalse(always_on.optional)

        no_entry = parse_manifest(
            b'id = "no_entry"\n'
            b'kind = "gameplay"\n'
            b"default_enabled = true\n"
            b'[python]\npackage = "plugins.no_entry"\n',
            "plugins/no_entry/plugin.toml",
        )
        self.assertFalse(no_entry.optional)

        non_bool_default = parse_manifest(
            {
                "id": "bad_flag",
                "kind": "gameplay",
                "default_enabled": 1,
                "python": {"entry": "plugins.bad_flag:PLUGIN"},
            },
            "plugins/bad_flag/plugin.toml",
        )
        self.assertFalse(non_bool_default.optional)

    def test_sever_gate_catches_top_level_default_enabled_entry_plugin(
        self,
    ) -> None:
        """验证顶层 default_enabled + [python].entry 声明的可选插件（含省略 package）触发 Sever 守卫。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in {
                "plugins/toggle_entry/plugin.toml": (
                    'id = "toggle_entry"\nkind = "gameplay"\n'
                    "default_enabled = true\n"
                    '[python]\nentry = "plugins.toggle_entry:PLUGIN"\n'
                ),
                "plugins/toggle_entry/mod.py": (
                    "from plugins.toggle_entry import helper\n"
                    "from Script.Modules.domains import needs\n"
                ),
                "plugins/always_entry/plugin.toml": (
                    'id = "always_entry"\nkind = "gameplay"\n'
                    '[python]\nentry = "plugins.always_entry:PLUGIN"\n'
                ),
                "plugins/demo/plugin.toml": (
                    'id = "demo"\nkind = "gameplay"\n'
                    "default_enabled = false\n"
                    '[python]\nentry = "plugins.demo.plugin:PLUGIN"\n'
                ),
                "Script/caller.py": (
                    "from plugins.toggle_entry import mod\n"
                    "from plugins.always_entry import mod as always_mod\n"
                    "import plugins.demo.helpers\n"
                    "import plugins.demo_extra.helpers\n"
                ),
            }.items():
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            import_hits = plugin_import_violations(root=root)
            sever_hits = sever_gate_violations(root=root)
        self.assertEqual(
            import_hits,
            [
                "plugins/toggle_entry/mod.py:2: "
                "toggle_entry (gameplay) -> Script.Modules.domains.needs"
            ],
        )
        self.assertEqual(
            sever_hits,
            [
                "Script/caller.py:1: "
                "plugins.toggle_entry.mod (blocks toggle_entry)",
                "Script/caller.py:3: plugins.demo.helpers (blocks demo)",
            ],
        )

    def test_parse_manifest_rejects_missing_kind_and_non_str_deps(
        self,
    ) -> None:
        """验证 parse_manifest 拒绝缺失 kind 或非字符串依赖项的清单。"""
        with self.assertRaises(ValueError):
            parse_manifest(b'id = "no_kind"\n', "plugins/no_kind/plugin.toml")
        with self.assertRaises(ValueError):
            parse_manifest(
                b'id = "bad_dep"\nkind = "gameplay"\ndependencies = [123]\n',
                "plugins/bad_dep/plugin.toml",
            )

    def test_helpers_read_from_non_default_root(self) -> None:
        """验证传入非默认 root 时，边界与 Sever 守卫直接读取该目录而非仓库 ROOT。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in {
                "plugins/opt_mod/plugin.toml": (
                    'id = "opt_mod"\nkind = "gameplay"\n'
                    '[python]\npackage = "plugins.opt_mod"\n'
                    '[python.optional]\nmodules = ["plugins.opt_mod"]\n'
                ),
                "plugins/opt_mod/bad.py": (
                    "from Script.Modules.domains import needs\n"
                ),
                "Script/caller.py": "from plugins.opt_mod import bad\n",
            }.items():
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            import_hits = plugin_import_violations(root=root)
            sever_hits = sever_gate_violations(root=root)
        self.assertEqual(
            import_hits,
            [
                "plugins/opt_mod/bad.py:1: "
                "opt_mod (gameplay) -> Script.Modules.domains.needs"
            ],
        )
        self.assertEqual(
            sever_hits,
            ["Script/caller.py:1: plugins.opt_mod.bad (blocks opt_mod)"],
        )
