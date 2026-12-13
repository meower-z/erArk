"""
插件边界、清单层级与 Sever 闸门静态守卫
=======================================
复用 tools.plugin_slice_scan 与 tests.static.sources，校验三项硬不变量：
1. gameplay/infra 插件仅可导入标准库、自身、声明依赖、Script.Kernel.contract 及（仅 Rust infra）Script.Kernel._native；tool 插件不可导入未声明的 plugins.*；
2. 清单类别与依赖 DAG 合法（infra 不依赖非 infra、非可选不依赖可选、无缺失/自依赖/环路）；
3. Script/ 零导入任何带 [python.optional] 的可选插件。
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
import sys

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
)
from tools.plugin_slice_ast import FieldTarget
from tools.plugin_slice_scan import scan_slice

CONTRACT_MODULE = "Script.Kernel.contract"
NATIVE_MODULE = "Script.Kernel._native"
VALID_KINDS = frozenset(("gameplay", "infra", "tool"))


def _plugin_py_files(
    specs: Sequence[PluginSpec], root: Path = ROOT
) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for spec in specs:
        folder = root / PurePosixPath(spec.manifest_path).parent
        if not folder.is_dir():
            out[spec.plugin_id] = ()
            continue
        out[spec.plugin_id] = tuple(
            p.relative_to(root).as_posix() for p in sorted(folder.rglob("*.py"))
        )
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


def plugin_import_violations(
    specs: Sequence[PluginSpec] | None = None,
    files_by_plugin: Mapping[str, Sequence[str]] | None = None,
    tree_loader: Callable[[str], ast.Module] | None = None,
    root: Path = ROOT,
) -> list[str]:
    """检查各插件源码的导入边界，返回违规记录列表。"""
    active = (
        discover_plugins(root, read_bytes=sources.source)
        if specs is None
        else tuple(specs)
    )
    by_id = {spec.plugin_id: spec for spec in active}
    files_map = (
        _plugin_py_files(active, root)
        if files_by_plugin is None
        else files_by_plugin
    )
    load_tree = sources.import_tree if tree_loader is None else tree_loader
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


def manifest_kind_violations(
    specs: Sequence[PluginSpec] | None = None, root: Path = ROOT
) -> list[str]:
    """检查插件清单类别合法性、依赖层级规则与无环性，返回违规记录列表。"""
    active = (
        discover_plugins(root, read_bytes=sources.source)
        if specs is None
        else tuple(specs)
    )
    found: list[str] = []
    by_id: dict[str, PluginSpec] = {}
    for spec in active:
        if spec.plugin_id in by_id:
            found.append(f"{spec.manifest_path}: duplicate id {spec.plugin_id}")
            continue
        by_id[spec.plugin_id] = spec
        if spec.kind not in VALID_KINDS:
            found.append(f"{spec.manifest_path}: invalid kind {spec.kind}")

    indeg: dict[str, int] = {pid: 0 for pid in by_id}
    children: dict[str, list[str]] = {pid: [] for pid in by_id}
    for spec in by_id.values():
        for dep in spec.dependencies:
            if dep == spec.plugin_id:
                found.append(f"{spec.plugin_id}: self dependency")
                continue
            target = by_id.get(dep)
            if target is None:
                found.append(f"{spec.plugin_id}: missing dependency {dep}")
                continue
            if spec.kind == "infra" and target.kind != "infra":
                found.append(
                    f"{spec.plugin_id}: infra cannot depend on {target.kind} {dep}"
                )
            if not spec.optional and target.optional:
                found.append(
                    f"{spec.plugin_id}: non-optional cannot depend on optional {dep}"
                )
            indeg[spec.plugin_id] += 1
            children[dep].append(spec.plugin_id)

    queue = [pid for pid, deg in indeg.items() if deg == 0]
    visited = 0
    while queue:
        pid = queue.pop()
        visited += 1
        for child in children[pid]:
            indeg[child] -= 1
            if indeg[child] == 0:
                queue.append(child)
    if visited != len(by_id):
        cycle = ", ".join(sorted(pid for pid, deg in indeg.items() if deg > 0))
        found.append(f"dependency cycle: {cycle}")
    return sorted(found)


def sever_gate_violations(
    specs: Sequence[PluginSpec] | None = None,
    tree_loader: Callable[[str], ast.Module] | None = None,
    root: Path = ROOT,
) -> list[str]:
    """检查 Script/ 是否导入任意带 [python.optional] 的可选插件。"""
    active = (
        discover_plugins(root, read_bytes=sources.source)
        if specs is None
        else tuple(specs)
    )
    opt_ids = [spec.plugin_id for spec in active if spec.optional]
    if not opt_ids:
        return []
    load_tree = sources.import_tree if tree_loader is None else tree_loader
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
    """验证 live 仓库与合成用例均满足插件导入、清单层级与 Sever 守卫。"""

    def test_live_repo_passes_all_plugin_guards(self) -> None:
        """断言当前仓库的插件导入边界、清单依赖 DAG 与 Sever 闸门均零违规。"""
        specs = discover_plugins(ROOT, read_bytes=sources.source)
        self.assertGreaterEqual(len(specs), 5)
        self.assertEqual(plugin_import_violations(specs), [])
        self.assertEqual(manifest_kind_violations(specs), [])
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

    def test_manifest_kind_guard_catches_illegal_graphs(self) -> None:
        """验证清单守卫能检出 infra 依赖非 infra、非可选依赖可选、缺失、自依赖与环路。"""
        bad_infra = (_spec("g", "gameplay"), _spec("i", "infra", ("g",)))
        self.assertIn(
            "i: infra cannot depend on gameplay g",
            manifest_kind_violations(bad_infra),
        )
        bad_opt = (
            _spec("opt", "gameplay", opt=True),
            _spec("req", "gameplay", ("opt",)),
        )
        self.assertIn(
            "req: non-optional cannot depend on optional opt",
            manifest_kind_violations(bad_opt),
        )
        bad_misc = (
            _spec("self_p", "gameplay", ("self_p",), opt=True),
            _spec("miss_p", "gameplay", ("ghost",), opt=True),
        )
        self.assertEqual(
            manifest_kind_violations(bad_misc),
            ["miss_p: missing dependency ghost", "self_p: self dependency"],
        )
        cycle = (
            _spec("a", "gameplay", ("b",), opt=True),
            _spec("b", "gameplay", ("a",), opt=True),
        )
        self.assertEqual(
            manifest_kind_violations(cycle), ["dependency cycle: a, b"]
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
        """验证 parse_manifest 能准确识别 optional、has_rust、kind 与 dependencies。"""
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

    def test_live_repo_needs_hunger_slice_scan(self) -> None:
        """在真实仓库上冒烟扫描 needs.hunger 与插件 Sever 就绪度。"""
        report = scan_slice(
            ROOT,
            (FieldTarget("needs", "hunger"),),
            plugin_ids=("game_state_invariant_check", "graph"),
        )
        self.assertIn(("needs", "body.needs"), report.domain_keys)
        self.assertEqual(
            {p.premise_id for p in report.premises},
            {
                "hunger_le_20",
                "hunger_le_79",
                "hunger_ge_80",
                "t_hunger_le_79",
                "t_hunger_ge_80",
            },
        )
        self.assertEqual({e.effect_id for e in report.effects}, {"34", "35"})
        self.assertTrue(
            any(
                m.handler_path == "Script/Design/npc_ai_target_filter.py"
                and m.premise_id == "hunger_ge_80"
                for m in report.mirrored_premises
            )
        )
        self.assertTrue(len(report.data_rows) > 0)
        self.assertTrue(len(report.save_keys) > 0)
        self.assertEqual(
            report.toggle_ready,
            {"game_state_invariant_check": True, "graph": False},
        )
