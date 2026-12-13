"""插件清单发现与 AST 导入图分析共享模块（纯标准库，零 Script.* 导入）。"""

from __future__ import annotations

import ast
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = frozenset({"__pycache__", "target", "node_modules"})


@dataclass(frozen=True, slots=True, order=True)
class PluginSpec:
    plugin_id: str
    kind: str
    package: str | None
    dependencies: tuple[str, ...]
    optional: bool
    has_rust: bool
    manifest_path: str


@dataclass(frozen=True, slots=True, order=True)
class ImporterRef:
    path: str
    line: int
    imported: str
    plugin_id: str
    blocks_toggle: bool


def parse_manifest(
    data: bytes | Mapping[str, object], relative: str
) -> PluginSpec:
    """解析单个 plugin.toml 字节或映射为 PluginSpec。"""
    raw = (
        tomllib.loads(data.decode("utf-8")) if isinstance(data, bytes) else data
    )
    plugin_id = raw.get("id")
    kind = raw.get("kind")
    deps = raw.get("dependencies", ())
    valid_head = (
        isinstance(plugin_id, str)
        and bool(plugin_id)
        and isinstance(kind, str)
        and bool(kind)
    )
    if (
        not valid_head
        or not isinstance(deps, (list, tuple))
        or not all(isinstance(dep, str) and bool(dep) for dep in deps)
    ):
        raise ValueError(f"{relative}: invalid manifest")
    python_table = (
        table if isinstance(table := raw.get("python"), Mapping) else {}
    )
    raw_entry = python_table.get("entry")
    entry = raw_entry if isinstance(raw_entry, str) else ""
    package = python_table.get("package")
    if not isinstance(package, str) or not package:
        module = entry.partition(":")[0] or None
        root = ".".join(PurePosixPath(relative).parent.parts)
        package = root if module and package_matches(module, root) else module
    optional = isinstance(python_table.get("optional"), Mapping) or (
        bool(entry) and isinstance(raw.get("default_enabled"), bool)
    )
    has_rust = isinstance(raw.get("rust"), Mapping)
    return PluginSpec(
        plugin_id=plugin_id,
        kind=kind,
        package=package,
        dependencies=tuple(deps),
        optional=optional,
        has_rust=has_rust,
        manifest_path=relative,
    )


def walk_repo_files(
    root: Path,
    subdir: str,
    suffix: str,
    skip_dirs: Collection[str] = SKIP_DIRS,
) -> list[str]:
    """按确定性顺序枚举 root/subdir 下指定后缀的 POSIX 相对路径。"""
    base = root / subdir
    if not base.is_dir():
        return []
    excluded = frozenset(skip_dirs)
    found: list[str] = []
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(
            name
            for name in dirs
            if not name.startswith(".") and name not in excluded
        )
        rel_dir = Path(current).relative_to(root).as_posix()
        for filename in sorted(files):
            if filename.endswith(suffix):
                found.append(f"{rel_dir}/{filename}")
    return found


def discover_plugins(
    root: Path, read_bytes: Callable[[str], bytes] | None = None
) -> tuple[PluginSpec, ...]:
    """发现 root/plugins 下的全部 plugin.toml（命中后不再向下递归）。"""
    base = root / "plugins"
    if not base.is_dir():
        return ()
    reader = read_bytes or (lambda rel: (root / rel).read_bytes())
    specs: list[PluginSpec] = []
    for current, dirs, files in os.walk(base):
        if "plugin.toml" in files:
            dirs.clear()
            rel = (Path(current) / "plugin.toml").relative_to(root).as_posix()
            specs.append(parse_manifest(reader(rel), rel))
            continue
        dirs[:] = sorted(
            name
            for name in dirs
            if not name.startswith(".") and name not in SKIP_DIRS
        )
    return tuple(sorted(specs))


def resolve_import_from(node: ast.ImportFrom, relative: str) -> str:
    """将 ast.ImportFrom 的基模块路径解析为绝对点分名称。"""
    base = node.module or ""
    if not node.level:
        return base
    parts = PurePosixPath(relative).parent.parts
    prefix = parts[: max(0, len(parts) - node.level + 1)]
    return ".".join((*prefix, base) if base else prefix)


def imported_modules(tree: ast.Module, relative: str) -> list[tuple[int, str]]:
    """提取语法树全部导入语句的 (行号, 绝对模块或成员路径) 列表。"""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            base = resolve_import_from(node, relative)
            for alias in node.names:
                target = (
                    base
                    if alias.name == "*"
                    else f"{base}.{alias.name}".strip(".")
                )
                if target:
                    found.append((node.lineno, target))
    return sorted(found)


def package_matches(imported: str, package: str) -> bool:
    """判断 imported 是否等于 package 或位于其子模块路径下。"""
    return imported == package or imported.startswith(package + ".")


def scan_plugin_importers(
    root: Path,
    specs: Sequence[PluginSpec],
    plugin_ids: Sequence[str] | None = None,
    tree_loader: Callable[[str], ast.Module] | None = None,
) -> tuple[ImporterRef, ...]:
    """扫描 Script/ 下导入目标插件包的全部旧代码位置。"""
    wanted = (
        {spec.plugin_id for spec in specs}
        if plugin_ids is None
        else set(plugin_ids)
    )
    targets = [
        spec for spec in specs if spec.package and spec.plugin_id in wanted
    ]
    if not targets:
        return ()
    refs: set[ImporterRef] = set()
    for rel in walk_repo_files(root, "Script", ".py"):
        tree = (
            ast.parse((root / rel).read_bytes(), rel)
            if tree_loader is None
            else tree_loader(rel)
        )
        for line, module_name in imported_modules(tree, rel):
            for spec in targets:
                if spec.package and package_matches(module_name, spec.package):
                    refs.add(
                        ImporterRef(
                            rel, line, module_name, spec.plugin_id, True
                        )
                    )
    return tuple(sorted(refs))
