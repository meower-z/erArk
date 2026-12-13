"""
插件清单解析与目录自动发现
==========================
纯标准库实现，通过递归扫描目录中的 plugin.toml 发现自包含插件。
插件的逻辑标识（id）与物理目录路径彻底解耦，支持纯 Python、纯 Rust 及混合形态，
并在发现阶段校验字段合法性、类别层级、唯一性、依赖完整性与无环拓扑顺序，绝不导入任何插件模块。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
import re
import tomllib
from typing import cast

from Script.Core import game_path_config
from Script.Modules.plugins._discovery import (
    collect_manifests as _collect_manifests_with,
    sort_by_dependencies as _sort_by_dependencies,
)
from Script.Modules.plugins.contract_fields import (
    EMPTY_PREMISES,
    PremiseMap,
    PremiseOffValue,
    parse_contract_key_list,
    parse_entry,
    parse_premises,
    parse_schema_version,
    parse_top_default_enabled,
)
from Script.Modules.plugins.extensions import (
    EMPTY_EXTENSIONS,
    PLUGIN_ID_RE,
    ExtensionMap,
    ExtensionSection,
    PluginManifestError,
    parse_extensions,
    validate_plugin_id,
)
from Script.Modules.plugins.registry import (
    PLUGIN_KINDS,
    OptionalPluginSpec,
    PluginKind,
)

MANIFEST_FILENAME = "plugin.toml"
""" 单个插件子目录中的声明式清单文件名 """

DEFAULT_PLUGINS_DIRNAME = "plugins"
""" 位于游戏根目录下的默认顶层插件目录名 """


def default_plugins_dir() -> Path:
    """按游戏根目录（兼容源码与打包环境）返回默认顶层插件目录路径。"""
    return Path(game_path_config.game_path) / DEFAULT_PLUGINS_DIRNAME


_ID_RE = PLUGIN_ID_RE
_CRATE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_TOP_KEYS = frozenset(
    (
        "id",
        "kind",
        "version",
        "display_name",
        "description",
        "dependencies",
        "default_enabled",
        "schema_version",
        "premises",
        "legacy_reads",
        "actions",
        "rust",
        "python",
        "extensions",
    )
)
_RUST_KEYS = frozenset(("crate",))
_PYTHON_KEYS = frozenset(("package", "entry", "optional"))
_OPTIONAL_KEYS = frozenset(("modules", "default_enabled"))


@dataclass(frozen=True, slots=True)
class RustComponent:
    """插件声明的 Rust 实现段，记录工作区内的 crate 名称。"""

    crate: str


@dataclass(frozen=True, slots=True)
class OptionalPluginConfig:
    """可选插件挂入对局内核加载顺序时的模块与默认开关声明。"""

    modules: tuple[str, ...]
    default_enabled: bool = False


@dataclass(frozen=True, slots=True)
class PythonComponent:
    """插件声明的 Python 包段，可按需附带契约入口与可选对局挂载配置。"""

    package: str
    optional: OptionalPluginConfig | None = None
    entry: str | None = None


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """单个 plugin.toml 解析后的不可变插件清单。"""

    id: str
    version: str
    display_name: str
    root: Path
    kind: PluginKind = "infra"
    description: str = ""
    dependencies: tuple[str, ...] = ()
    rust: RustComponent | None = None
    python: PythonComponent | None = None
    extensions: ExtensionMap = field(default_factory=lambda: EMPTY_EXTENSIONS)
    schema_version: int = 1
    premises: PremiseMap = field(default_factory=lambda: EMPTY_PREMISES)
    legacy_reads: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    default_enabled: bool | None = None

    def __post_init__(self) -> None:
        """校验类别与契约字段并冻结扩展段与前提表，保证清单对象深层不可变。"""
        if self.kind not in PLUGIN_KINDS:
            raise PluginManifestError(f"字段 kind 非法: {self.kind!r}")
        if type(self.schema_version) is not int or self.schema_version < 1:
            raise PluginManifestError(
                f"字段 schema_version 非法: {self.schema_version!r}"
            )
        if self.default_enabled is not None and (
            self.python is None
            or (self.python.entry is None and self.python.optional is None)
        ):
            raise PluginManifestError(
                "顶层 default_enabled 仅允许与 [python].entry 或 [python.optional] 一起声明"
            )
        object.__setattr__(
            self, "extensions", parse_extensions(self.extensions)
        )
        object.__setattr__(self, "premises", parse_premises(self.premises))

    def extension(self, target_plugin_id: str) -> ExtensionSection | None:
        """按目标插件 id 查询本清单声明的只读扩展表，未声明时返回 None。"""
        valid_target = validate_plugin_id(target_plugin_id, field="目标插件 id")
        return self.extensions.get(valid_target)

    def premise_off_value(
        self, name: str, default: PremiseOffValue | None = None
    ) -> PremiseOffValue | None:
        """查询插件关闭时指定前提的声明默认值，未声明时返回 default。"""
        if name in self.premises:
            return self.premises[name]
        prefix = f"{self.id}."
        if name.startswith(prefix):
            short = name[len(prefix) :]
            if short in self.premises:
                return self.premises[short]
        return default

    @property
    def optional(self) -> OptionalPluginConfig | None:
        """返回插件声明的可选对局挂载配置；非可选插件返回 None。"""
        if self.python is None:
            return None
        if self.python.optional is not None:
            return self.python.optional
        if self.python.entry is not None and self.default_enabled is not None:
            entry_mod = self.python.entry.split(":", 1)[0]
            return OptionalPluginConfig(
                modules=(entry_mod,),
                default_enabled=self.default_enabled,
            )
        return None

    def to_optional_spec(self) -> OptionalPluginSpec | None:
        """将带可选配置的清单转换为注册表所需的 OptionalPluginSpec。"""
        opt = self.optional
        if opt is None:
            return None
        return OptionalPluginSpec(
            plugin_id=self.id,
            display_name=self.display_name,
            description=self.description,
            kind=self.kind,
            modules=opt.modules,
            default_enabled=opt.default_enabled,
            dependencies=self.dependencies,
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


def _require_kind(table: Mapping[str, object], source: Path) -> PluginKind:
    raw_kind = _require_str(table, "kind", source)
    if raw_kind not in PLUGIN_KINDS:
        allowed = ", ".join(sorted(PLUGIN_KINDS))
        raise PluginManifestError(
            f"{source}: 字段 kind 必须为 {allowed} 之一，实际为 {raw_kind!r}"
        )
    return cast(PluginKind, raw_kind)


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
    return OptionalPluginConfig(
        modules=modules,
        default_enabled=default_enabled,
    )


def _parse_python(raw: object, source: Path) -> PythonComponent:
    if not isinstance(raw, dict):
        raise PluginManifestError(f"{source}: [python] 段必须为表")
    _reject_unknown_keys(raw, _PYTHON_KEYS, "[python]", source)
    entry = parse_entry(raw.get("entry"), source)
    if "package" in raw or entry is None:
        package = _require_str(raw, "package", source)
        if not _MODULE_RE.match(package):
            raise PluginManifestError(
                f"{source}: [python].package 格式非法: {package!r}"
            )
    else:
        package = entry.split(":", 1)[0]
    raw_opt = raw.get("optional")
    optional = None if raw_opt is None else _parse_optional(raw_opt, source)
    return PythonComponent(package=package, optional=optional, entry=entry)


def load_manifest(path: Path | str) -> PluginManifest:
    """读取并严格校验单个 plugin.toml（或包含它的插件目录），返回不可变清单对象。"""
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
    kind = _require_kind(data, manifest_file)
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
    extensions = (
        EMPTY_EXTENSIONS
        if "extensions" not in data
        else parse_extensions(data["extensions"], manifest_file)
    )
    schema_version = parse_schema_version(
        data.get("schema_version"), manifest_file
    )
    premises = parse_premises(data.get("premises"), manifest_file)
    legacy_reads = parse_contract_key_list(data, "legacy_reads", manifest_file)
    actions = parse_contract_key_list(data, "actions", manifest_file)
    top_default = parse_top_default_enabled(
        data.get("default_enabled"), manifest_file
    )
    if top_default is not None and (
        python is None or (python.entry is None and python.optional is None)
    ):
        raise PluginManifestError(
            f"{manifest_file}: 顶层 default_enabled 仅允许与 [python].entry 或 [python.optional] 一起声明"
        )
    if (
        top_default is not None
        and python is not None
        and python.optional is not None
        and python.optional.default_enabled != top_default
    ):
        raise PluginManifestError(
            f"{manifest_file}: 顶层 default_enabled 与 [python.optional].default_enabled 冲突"
        )

    manifest = PluginManifest(
        id=plugin_id,
        version=version,
        display_name=display_name,
        root=manifest_file.parent.resolve(),
        kind=kind,
        description=raw_desc.strip(),
        dependencies=dependencies,
        rust=rust,
        python=python,
        extensions=extensions,
        schema_version=schema_version,
        premises=premises,
        legacy_reads=legacy_reads,
        actions=actions,
        default_enabled=top_default,
    )
    if manifest.optional is not None:
        try:
            manifest.to_optional_spec()
        except ValueError as exc:
            raise PluginManifestError(f"{manifest_file}: {exc}") from exc
    return manifest


def _collect_manifests(
    root: Path, *, strict: bool
) -> dict[str, PluginManifest]:
    return _collect_manifests_with(
        root, MANIFEST_FILENAME, load_manifest, strict=strict
    )


def discover_plugins(
    root: Path | str | None = None,
    *,
    validate_deps: bool = True,
) -> tuple[PluginManifest, ...]:
    """递归扫描插件根目录下的全部 plugin.toml，校验唯一性与依赖关系并返回有序清单。"""
    base = default_plugins_dir() if root is None else Path(root)
    if not base.is_dir():
        return ()
    by_id = _collect_manifests(base, strict=True)
    if validate_deps:
        return _sort_by_dependencies(by_id, strict=True)
    return tuple(by_id[pid] for pid in sorted(by_id))
