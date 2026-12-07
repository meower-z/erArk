"""
插件清单解析与目录自动发现
==========================
纯标准库实现，通过递归扫描目录中的 plugin.toml 发现自包含插件。
插件的逻辑标识（id）与物理目录路径彻底解耦，支持纯 Python、纯 Rust 及混合形态，
并在发现阶段校验字段合法性、唯一性、依赖完整性与无环拓扑顺序，绝不导入任何插件模块。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import heapq
import os
from pathlib import Path
import re
import tomllib

from Script.Core import game_path_config
from Script.Modules.plugins.registry import (
    REGISTRY,
    SLOT_RANK,
    OptionalPluginSpec,
    PluginRegistry,
    PluginSlot,
)

MANIFEST_FILENAME = "plugin.toml"
""" 单个插件子目录中的声明式清单文件名 """

DEFAULT_PLUGINS_DIRNAME = "plugins"
""" 位于游戏根目录下的默认顶层插件目录名 """


def default_plugins_dir() -> Path:
    """按游戏根目录（兼容源码与打包环境）返回默认顶层插件目录路径。"""
    return Path(game_path_config.game_path) / DEFAULT_PLUGINS_DIRNAME


_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
_CRATE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_SKIP_DIRS = frozenset(("__pycache__", "target", "node_modules"))
_TOP_KEYS = frozenset(
    (
        "id",
        "version",
        "display_name",
        "description",
        "dependencies",
        "rust",
        "python",
    )
)
_RUST_KEYS = frozenset(("crate",))
_PYTHON_KEYS = frozenset(("package", "optional"))
_OPTIONAL_KEYS = frozenset(
    ("modules", "default_enabled", "slot", "before", "after")
)


class PluginManifestError(ValueError):
    """插件清单缺失、字段非法、标识冲突或依赖存在缺口与环路时抛出。"""


@dataclass(frozen=True, slots=True)
class RustComponent:
    """插件声明的 Rust 实现段，记录工作区内的 crate 名称。"""

    crate: str


@dataclass(frozen=True, slots=True)
class OptionalPluginConfig:
    """可选插件挂入对局内核加载顺序时的锚点与约束声明。"""

    modules: tuple[str, ...]
    default_enabled: bool = False
    slot: PluginSlot = "outermost"
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PythonComponent:
    """插件声明的 Python 包段，可按需附带可选对局插件挂载配置。"""

    package: str
    optional: OptionalPluginConfig | None = None


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """单个 plugin.toml 解析后的不可变插件清单。"""

    id: str
    version: str
    display_name: str
    root: Path
    description: str = ""
    dependencies: tuple[str, ...] = ()
    rust: RustComponent | None = None
    python: PythonComponent | None = None

    @property
    def optional(self) -> OptionalPluginConfig | None:
        """返回插件声明的可选对局挂载配置；非可选插件返回 None。"""
        if self.python is None:
            return None
        return self.python.optional

    def to_optional_spec(self) -> OptionalPluginSpec | None:
        """将带可选配置的清单转换为注册表所需的 OptionalPluginSpec。"""
        opt = self.optional
        if opt is None:
            return None
        return OptionalPluginSpec(
            plugin_id=self.id,
            display_name=self.display_name,
            description=self.description,
            modules=opt.modules,
            default_enabled=opt.default_enabled,
            slot=opt.slot,
            before=opt.before,
            after=opt.after,
        )


def _reject_unknown_keys(
    table: Mapping[str, object],
    allowed: frozenset[str],
    section: str,
    source: Path,
) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        joined = ", ".join(unknown)
        raise PluginManifestError(
            f"{source}: {section} 包含未识别字段: {joined}"
        )


def _require_str(
    table: Mapping[str, object],
    key: str,
    source: Path,
) -> str:
    value = table.get(key)
    if not isinstance(value, str):
        raise PluginManifestError(f"{source}: 字段 {key} 必须为字符串")
    if not value or value != value.strip():
        raise PluginManifestError(
            f"{source}: 字段 {key} 必须为不含首尾空白的非空字符串"
        )
    return value


def _parse_str_list(
    table: Mapping[str, object],
    key: str,
    source: Path,
    *,
    allow_empty: bool = True,
    pattern: re.Pattern[str] | None = None,
) -> tuple[str, ...]:
    raw = table.get(key)
    if raw is None:
        if not allow_empty:
            raise PluginManifestError(f"{source}: 缺少必填列表字段 {key}")
        return ()
    if not isinstance(raw, list):
        raise PluginManifestError(f"{source}: 字段 {key} 必须为字符串列表")
    items: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str) or not entry or entry != entry.strip():
            raise PluginManifestError(
                f"{source}: 字段 {key} 的元素必须为不含首尾空白的非空字符串"
            )
        if pattern is not None and not pattern.match(entry):
            raise PluginManifestError(
                f"{source}: 字段 {key} 包含格式非法的值 {entry!r}"
            )
        if entry in seen:
            raise PluginManifestError(
                f"{source}: 字段 {key} 包含重复项 {entry!r}"
            )
        seen.add(entry)
        items.append(entry)
    if not allow_empty and not items:
        raise PluginManifestError(f"{source}: 字段 {key} 不能为空列表")
    return tuple(items)


def _parse_rust(raw: object, source: Path) -> RustComponent:
    if not isinstance(raw, dict):
        raise PluginManifestError(f"{source}: [rust] 段必须为表")
    _reject_unknown_keys(raw, _RUST_KEYS, "[rust]", source)
    crate = _require_str(raw, "crate", source)
    if not _CRATE_RE.match(crate):
        raise PluginManifestError(
            f"{source}: [rust].crate 必须为小写下划线标识，实际为 {crate!r}"
        )
    return RustComponent(crate=crate)


def _parse_optional(raw: object, source: Path) -> OptionalPluginConfig:
    if not isinstance(raw, dict):
        raise PluginManifestError(f"{source}: [python.optional] 段必须为表")
    _reject_unknown_keys(raw, _OPTIONAL_KEYS, "[python.optional]", source)
    modules = _parse_str_list(
        raw, "modules", source, allow_empty=False, pattern=_MODULE_RE
    )
    default_enabled = raw.get("default_enabled", False)
    if not isinstance(default_enabled, bool):
        raise PluginManifestError(
            f"{source}: [python.optional].default_enabled 必须为布尔值"
        )
    raw_slot = raw.get("slot", "outermost")
    if not isinstance(raw_slot, str) or raw_slot not in SLOT_RANK:
        raise PluginManifestError(
            f"{source}: [python.optional].slot 非法: {raw_slot!r}"
        )
    before = _parse_str_list(raw, "before", source, allow_empty=True)
    after = _parse_str_list(raw, "after", source, allow_empty=True)
    return OptionalPluginConfig(
        modules=modules,
        default_enabled=default_enabled,
        slot=raw_slot,
        before=before,
        after=after,
    )


def _parse_python(raw: object, source: Path) -> PythonComponent:
    if not isinstance(raw, dict):
        raise PluginManifestError(f"{source}: [python] 段必须为表")
    _reject_unknown_keys(raw, _PYTHON_KEYS, "[python]", source)
    package = _require_str(raw, "package", source)
    if not _MODULE_RE.match(package):
        raise PluginManifestError(
            f"{source}: [python].package 格式非法: {package!r}"
        )
    raw_opt = raw.get("optional")
    optional = None if raw_opt is None else _parse_optional(raw_opt, source)
    return PythonComponent(package=package, optional=optional)


def load_manifest(path: Path | str) -> PluginManifest:
    """
    读取并严格校验单个 plugin.toml（或包含它的插件目录）。
    Keyword arguments:
    path -- plugin.toml 文件路径或其所在插件目录路径
    Return arguments:
    PluginManifest -- 校验通过的不可变插件清单对象
    """
    target = Path(path)
    manifest_file = target / MANIFEST_FILENAME if target.is_dir() else target
    if not manifest_file.is_file():
        raise PluginManifestError(f"插件清单不存在: {manifest_file}")
    try:
        raw_text = manifest_file.read_text(encoding="utf-8")
        data = tomllib.loads(raw_text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PluginManifestError(
            f"{manifest_file}: 解析 TOML 失败: {exc}"
        ) from exc

    _reject_unknown_keys(data, _TOP_KEYS, "顶层", manifest_file)
    plugin_id = _require_str(data, "id", manifest_file)
    if not _ID_RE.match(plugin_id):
        raise PluginManifestError(
            f"{manifest_file}: id 必须为小写下划线标识（可含点号命名空间），"
            f"实际为 {plugin_id!r}"
        )
    version = _require_str(data, "version", manifest_file)
    display_name = _require_str(data, "display_name", manifest_file)
    raw_desc = data.get("description", "")
    if not isinstance(raw_desc, str):
        raise PluginManifestError(f"{manifest_file}: description 必须为字符串")
    dependencies = _parse_str_list(
        data, "dependencies", manifest_file, allow_empty=True, pattern=_ID_RE
    )
    if plugin_id in dependencies:
        raise PluginManifestError(
            f"{manifest_file}: 插件 {plugin_id!r} 不能依赖自身"
        )

    rust = (
        None if "rust" not in data else _parse_rust(data["rust"], manifest_file)
    )
    python = (
        None
        if "python" not in data
        else _parse_python(data["python"], manifest_file)
    )
    if rust is None and python is None:
        raise PluginManifestError(
            f"{manifest_file}: 插件至少必须声明 [rust] 或 [python] 段之一"
        )

    manifest = PluginManifest(
        id=plugin_id,
        version=version,
        display_name=display_name,
        root=manifest_file.parent.resolve(),
        description=raw_desc.strip(),
        dependencies=dependencies,
        rust=rust,
        python=python,
    )
    if manifest.optional is not None:
        try:
            manifest.to_optional_spec()
        except ValueError as exc:
            raise PluginManifestError(f"{manifest_file}: {exc}") from exc
    return manifest


def _scan_manifest_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS
        )
        if MANIFEST_FILENAME in files:
            found.append(Path(current) / MANIFEST_FILENAME)
            dirs.clear()
    return found


def _sort_by_dependencies(
    manifests: Mapping[str, PluginManifest], *, strict: bool
) -> tuple[PluginManifest, ...]:
    active: dict[str, PluginManifest] = dict(manifests)
    if strict:
        for pid, manifest in active.items():
            for dep in manifest.dependencies:
                if dep not in active:
                    raise PluginManifestError(
                        f"插件 {pid!r} 依赖的插件 {dep!r} 未在插件目录中发现"
                    )
    else:
        while True:
            drop = [
                pid
                for pid, m in active.items()
                if any(dep not in active for dep in m.dependencies)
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


def _collect_manifests(
    root: Path, *, strict: bool
) -> dict[str, PluginManifest]:
    by_id: dict[str, PluginManifest] = {}
    conflicted: set[str] = set()
    for manifest_file in _scan_manifest_files(root):
        try:
            manifest = load_manifest(manifest_file)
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


def discover_plugins(
    root: Path | str | None = None,
    *,
    validate_deps: bool = True,
) -> tuple[PluginManifest, ...]:
    """
    递归扫描插件根目录下的全部 plugin.toml，校验唯一性与依赖关系并返回有序清单。
    Keyword arguments:
    root -- 待扫描的顶层插件目录路径，缺省指向游戏根目录下的 plugins/
    validate_deps -- 为真时校验依赖完整性与无环性并按依赖拓扑序返回
    Return arguments:
    tuple[PluginManifest, ...] -- 发现并校验通过的插件清单元组
    """
    base = default_plugins_dir() if root is None else Path(root)
    if not base.is_dir():
        return ()
    by_id = _collect_manifests(base, strict=True)
    if validate_deps:
        return _sort_by_dependencies(by_id, strict=True)
    return tuple(by_id[pid] for pid in sorted(by_id))


def register_discovered_plugins(
    root: Path | str | None = None,
    registry: PluginRegistry = REGISTRY,
    *,
    strict: bool = True,
) -> tuple[OptionalPluginSpec, ...]:
    """
    从插件目录发现声明了 [python.optional] 的插件并原子登记到注册表，零实现导入。
    Keyword arguments:
    root -- 待扫描的顶层插件目录路径，缺省指向游戏根目录下的 plugins/
    registry -- 目标可选插件注册表，默认使用全局 REGISTRY
    strict -- 为真时遇任何非法清单或冲突抛出 PluginManifestError，否则跳过坏项
    Return arguments:
    tuple[OptionalPluginSpec, ...] -- 本次发现并存在于注册表的可选插件清单元组
    """
    base = default_plugins_dir() if root is None else Path(root)
    if not base.is_dir():
        return ()
    by_id = _collect_manifests(base, strict=strict)
    manifests = _sort_by_dependencies(by_id, strict=strict)
    claimed_modules: dict[str, str] = {
        mod: spec.plugin_id for spec in registry.specs() for mod in spec.modules
    }
    to_register: list[OptionalPluginSpec] = []
    result: list[OptionalPluginSpec] = []
    for manifest in manifests:
        spec = manifest.to_optional_spec()
        if spec is None:
            continue
        existing = registry.get(spec.plugin_id)
        if existing is not None:
            if existing != spec:
                if strict:
                    raise PluginManifestError(
                        f"发现的插件 id {spec.plugin_id!r} 与已登记清单冲突"
                    )
                continue
            result.append(existing)
            continue
        overlap = next(
            (
                (mod, claimed_modules[mod])
                for mod in spec.modules
                if mod in claimed_modules
            ),
            None,
        )
        if overlap is not None:
            if strict:
                raise PluginManifestError(
                    f"插件 {spec.plugin_id!r} 的模块 {overlap[0]!r} "
                    f"已被插件 {overlap[1]!r} 声明"
                )
            continue
        for mod in spec.modules:
            claimed_modules[mod] = spec.plugin_id
        to_register.append(spec)
        result.append(spec)

    for spec in to_register:
        registry.register(spec)
    return tuple(result)
