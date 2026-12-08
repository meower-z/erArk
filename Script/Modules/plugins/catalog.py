"""
已发现插件清单只读目录与扩展段查询
==================================
在启动扫描阶段将全部合法 plugin.toml 清单缓存于内存目录（含必选与可选插件），
对外提供按目标插件 id 查询自定义扩展段的纯内存只读接口，绝不访问磁盘或导入禁用的插件模块。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from Script.Modules.plugins.extensions import (
    ManifestExtensionEntry,
    PluginManifestError,
    validate_plugin_id,
)
from Script.Modules.plugins.manifest import (
    PluginManifest,
    _collect_manifests,
    _sort_by_dependencies,
    default_plugins_dir,
)
from Script.Modules.plugins.registry import (
    REGISTRY,
    OptionalPluginSpec,
    PluginRegistry,
    PluginSelection,
)


class ManifestCatalog:
    """保存已发现插件清单的内存只读目录，按启用状态与依赖闭包提供扩展段查询。"""

    def __init__(self, manifests: Iterable[PluginManifest] = ()) -> None:
        """以可选初始清单序列构造目录，重复且冲突的插件 id 会抛出异常。"""
        self._manifests: dict[str, PluginManifest] = {}
        for manifest in manifests:
            self.register(manifest)

    def register(self, manifest: PluginManifest) -> PluginManifest:
        """登记单个插件清单；同 id 且内容完全一致时幂等，否则抛出 PluginManifestError。"""
        existing = self._manifests.get(manifest.id)
        if existing is not None:
            if existing == manifest:
                return existing
            raise PluginManifestError(
                f"发现的插件清单 id {manifest.id!r} 与已登记清单冲突"
            )
        self._manifests[manifest.id] = manifest
        return manifest

    def unregister(self, plugin_id: str) -> bool:
        """按 plugin_id 注销已缓存清单，返回是否实际移除了条目。"""
        return self._manifests.pop(plugin_id, None) is not None

    def clear(self) -> None:
        """清空目录内全部已缓存插件清单。"""
        self._manifests.clear()

    def replace(self, manifests: Iterable[PluginManifest]) -> None:
        """先校验新清单集合无冲突再原子替换目录快照。"""
        fresh: dict[str, PluginManifest] = {}
        for manifest in manifests:
            existing = fresh.get(manifest.id)
            if existing is not None and existing != manifest:
                raise PluginManifestError(
                    f"替换目录时发现冲突的插件清单 id {manifest.id!r}"
                )
            fresh[manifest.id] = manifest
        self._manifests = fresh

    def get(self, plugin_id: str) -> PluginManifest | None:
        """按 plugin_id 查询已缓存的插件清单，不存在时返回 None。"""
        return self._manifests.get(plugin_id)

    def manifests(self) -> tuple[PluginManifest, ...]:
        """按目录登记顺序返回全部已缓存插件清单元组。"""
        return tuple(self._manifests.values())

    def _resolve_enabled(
        self, selection: PluginSelection | None
    ) -> dict[str, bool]:
        resolved: dict[str, bool] = {}
        visiting: set[str] = set()

        def resolve(plugin_id: str) -> bool:
            cached = resolved.get(plugin_id)
            if cached is not None:
                return cached
            manifest = self._manifests.get(plugin_id)
            if manifest is None or plugin_id in visiting:
                return False
            if manifest.optional is not None:
                direct = (
                    manifest.optional.default_enabled
                    if selection is None
                    else selection.enabled.get(
                        plugin_id, manifest.optional.default_enabled
                    )
                )
            else:
                direct = True
            if not direct:
                resolved[plugin_id] = False
                return False
            visiting.add(plugin_id)
            deps_ok = all(resolve(dep) for dep in manifest.dependencies)
            visiting.remove(plugin_id)
            resolved[plugin_id] = deps_ok
            return deps_ok

        for pid in self._manifests:
            resolve(pid)
        return resolved

    def is_enabled(
        self,
        plugin_id: str,
        selection: PluginSelection | None = None,
    ) -> bool:
        """判断指定已发现插件在给定选择与硬依赖闭包下是否处于启用状态。"""
        if plugin_id not in self._manifests:
            return False
        return self._resolve_enabled(selection)[plugin_id]

    def query_extensions(
        self,
        target_plugin_id: str,
        selection: PluginSelection | None = None,
    ) -> tuple[ManifestExtensionEntry, ...]:
        """按目标插件 id 查询所有已发现插件（含启用与禁用）的冻结扩展段条目。"""
        valid_target = validate_plugin_id(target_plugin_id, field="目标插件 id")
        enabled_map = self._resolve_enabled(selection)
        entries: list[ManifestExtensionEntry] = []
        for manifest in self._manifests.values():
            section = manifest.extensions.get(valid_target)
            if section is not None:
                entries.append(
                    ManifestExtensionEntry(
                        plugin_id=manifest.id,
                        enabled=enabled_map[manifest.id],
                        section=section,
                    )
                )
        return tuple(entries)


MANIFESTS = ManifestCatalog()
""" 全局默认已发现插件清单只读目录 """


def query_manifest_extensions(
    target_plugin_id: str,
    selection: PluginSelection | None = None,
    *,
    catalog: ManifestCatalog = MANIFESTS,
) -> tuple[ManifestExtensionEntry, ...]:
    """从插件清单目录按目标插件 id 查询全部已发现插件的冻结扩展段，零磁盘与模块导入。"""
    return catalog.query_extensions(target_plugin_id, selection)


def register_discovered_plugins(
    root: Path | str | None = None,
    registry: PluginRegistry = REGISTRY,
    *,
    strict: bool = True,
    catalog: ManifestCatalog | None = None,
) -> tuple[OptionalPluginSpec, ...]:
    """
    从插件目录发现全部插件清单并原子同步至目录与可选插件注册表，零实现导入。
    Keyword arguments:
    root -- 待扫描的顶层插件目录路径，缺省指向游戏根目录下的 plugins/
    registry -- 目标可选插件注册表，默认使用全局 REGISTRY
    strict -- 为真时遇任何非法清单或冲突抛出 PluginManifestError，否则跳过坏项
    catalog -- 目标插件清单目录；缺省在 registry 为全局 REGISTRY 时同步至 MANIFESTS
    Return arguments:
    tuple[OptionalPluginSpec, ...] -- 本次发现并存在于注册表的可选插件清单元组
    """
    base = default_plugins_dir() if root is None else Path(root)
    if not base.is_dir():
        return ()
    by_id = _collect_manifests(base, strict=strict)
    manifests = _sort_by_dependencies(by_id, strict=strict)
    target_catalog = (
        MANIFESTS if (catalog is None and registry is REGISTRY) else catalog
    )
    claimed_modules: dict[str, str] = {
        mod: spec.plugin_id for spec in registry.specs() for mod in spec.modules
    }
    specs_to_register: list[OptionalPluginSpec] = []
    manifests_to_register: list[PluginManifest] = []
    result: list[OptionalPluginSpec] = []
    for manifest in manifests:
        if target_catalog is not None:
            existing_manifest = target_catalog.get(manifest.id)
            if existing_manifest is not None and existing_manifest != manifest:
                if strict:
                    raise PluginManifestError(
                        f"发现的插件清单 id {manifest.id!r} 与已登记清单冲突"
                    )
                continue
        spec = manifest.to_optional_spec()
        if spec is None:
            if (
                target_catalog is not None
                and target_catalog.get(manifest.id) is None
            ):
                manifests_to_register.append(manifest)
            continue
        existing = registry.get(spec.plugin_id)
        if existing is not None:
            if existing != spec:
                if strict:
                    raise PluginManifestError(
                        f"发现的插件 id {spec.plugin_id!r} 与已登记清单冲突"
                    )
                continue
            if (
                target_catalog is not None
                and target_catalog.get(manifest.id) is None
            ):
                manifests_to_register.append(manifest)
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
        specs_to_register.append(spec)
        if (
            target_catalog is not None
            and target_catalog.get(manifest.id) is None
        ):
            manifests_to_register.append(manifest)
        result.append(spec)

    for spec in specs_to_register:
        registry.register(spec)
    if target_catalog is not None:
        for manifest in manifests_to_register:
            target_catalog.register(manifest)
    return tuple(result)
