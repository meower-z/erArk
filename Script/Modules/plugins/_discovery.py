"""
插件目录扫描与依赖拓扑排序辅助
==============================
提供 plugin.toml 递归扫描、冲突收集、依赖层级校验与确定性拓扑排序，
供 Script.Modules.plugins.manifest 与 catalog 复用。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import heapq
import os
from pathlib import Path
from typing import TYPE_CHECKING

from Script.Modules.plugins.extensions import PluginManifestError

if TYPE_CHECKING:
    from Script.Modules.plugins.manifest import PluginManifest

_SKIP_DIRS = frozenset(("__pycache__", "target", "node_modules"))


def scan_manifest_files(root: Path, filename: str) -> list[Path]:
    """递归扫描目录下全部清单文件，命中插件根后不再深入其子目录"""
    found: list[Path] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS
        )
        if filename in files:
            found.append(Path(current) / filename)
            dirs.clear()
    return found


def dep_violation(
    manifest: PluginManifest,
    dep: str,
    active: Mapping[str, PluginManifest],
) -> str | None:
    """校验单条依赖是否存在缺失、常驻依赖可选或基础依赖非基础违规"""
    target = active.get(dep)
    if target is None:
        return f"插件 {manifest.id!r} 依赖的插件 {dep!r} 未在插件目录中发现"
    if manifest.optional is None and target.optional is not None:
        return f"非可选插件 {manifest.id!r} 不能硬依赖可选插件 {dep!r}"
    if manifest.kind == "infra" and target.kind != "infra":
        return f"基础插件 {manifest.id!r} 不能依赖非基础插件 {dep!r}"
    return None


def sort_by_dependencies(
    manifests: Mapping[str, PluginManifest], *, strict: bool
) -> tuple[PluginManifest, ...]:
    """按依赖 DAG 拓扑排序清单（同级按 plugin_id 字典序），strict 时对缺口与环路报错"""
    active: dict[str, PluginManifest] = dict(manifests)
    if strict:
        for manifest in active.values():
            for dep in manifest.dependencies:
                reason = dep_violation(manifest, dep, active)
                if reason is not None:
                    raise PluginManifestError(reason)
    else:
        while True:
            drop = [
                pid
                for pid, m in active.items()
                if any(
                    dep_violation(m, dep, active) is not None
                    for dep in m.dependencies
                )
            ]
            if not drop:
                break
            for pid in drop:
                del active[pid]

    in_degree: dict[str, int] = {
        pid: len(m.dependencies) for pid, m in active.items()
    }
    dependents: dict[str, list[str]] = {pid: [] for pid in active}
    for pid, manifest in active.items():
        for dep in manifest.dependencies:
            dependents[dep].append(pid)

    ready = [pid for pid, deg in in_degree.items() if deg == 0]
    heapq.heapify(ready)
    ordered: list[PluginManifest] = []
    while ready:
        pid = heapq.heappop(ready)
        ordered.append(active[pid])
        for child in dependents[pid]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                heapq.heappush(ready, child)

    if strict and len(ordered) != len(active):
        cycle_nodes = sorted(pid for pid, deg in in_degree.items() if deg > 0)
        raise PluginManifestError(f"插件依赖存在环路: {', '.join(cycle_nodes)}")
    return tuple(ordered)


def collect_manifests(
    root: Path,
    filename: str,
    loader: Callable[[Path], PluginManifest],
    *,
    strict: bool,
) -> dict[str, PluginManifest]:
    """扫描并解析目录下全部插件清单，处理重复 plugin_id 冲突"""
    by_id: dict[str, PluginManifest] = {}
    conflicted: set[str] = set()
    for manifest_file in scan_manifest_files(root, filename):
        try:
            manifest = loader(manifest_file)
        except PluginManifestError:
            if strict:
                raise
            continue
        if manifest.id in conflicted:
            continue
        existing = by_id.get(manifest.id)
        if existing is not None:
            if strict:
                raise PluginManifestError(
                    f"重复插件 id {manifest.id!r}: "
                    f"{existing.root} 与 {manifest.root}"
                )
            del by_id[manifest.id]
            conflicted.add(manifest.id)
            continue
        by_id[manifest.id] = manifest
    return by_id
