"""
已发现插件清单只读目录与扩展段查询
==================================
在启动扫描阶段将全部合法 plugin.toml 清单缓存于内存目录（含常驻与可选插件），
复用统一依赖 DAG 求解器提供三态激活查询与扩展段只读查询，绝不访问磁盘或导入禁用的插件模块。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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
    AlwaysOnSpec,
    DagNode,
    OptionalPluginSpec,
    PluginActivation,
    PluginRegistry,
    PluginSelection,
    resolve_dag,
)


class ManifestCatalog:
    """保存已发现插件清单的内存只读目录，按统一 DAG 求解提供激活状态与扩展段查询。"""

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

    def get(self, plugin_id: str) -> PluginManifest | None:
        """按 plugin_id 查询已缓存的插件清单，不存在时返回 None。"""
        return self._manifests.get(plugin_id)

    def manifests(self) -> tuple[PluginManifest, ...]:
        """按目录登记顺序返回全部已缓存插件清单元组。"""
        return tuple(self._manifests.values())

    def premise_off_value(
        self,
        plugin_id: str,
        premise_name: str,
        default: object = None,
    ) -> object:
        """从清单目录读取禁用插件的 [premises] 声明默认值，零模块导入。"""
        manifest = self._manifests.get(plugin_id)
        if manifest is None:
            return default
        found = manifest.premise_off_value(premise_name)
        return default if found is None else found

    def owner_for_action(self, action_id: str) -> PluginManifest | None:
        """按声明 actions 列表或 '<plugin_id>.' 前缀反查行动归属清单，零模块导入。"""
        for manifest in self._manifests.values():
            if action_id in manifest.actions:
                return manifest
        best: PluginManifest | None = None
        for manifest in self._manifests.values():
            if action_id.startswith(f"{manifest.id}."):
                if best is None or len(manifest.id) > len(best.id):
                    best = manifest
        return best

    def resolve_activations(
        self, selection: PluginSelection | None = None
    ) -> Mapping[str, PluginActivation]:
        """按统一依赖 DAG 求解目录中全部插件的三态激活状态（自动启用传递前置依赖）。"""
        nodes: dict[str, DagNode] = {}
        for pid, manifest in self._manifests.items():
            if manifest.optional is not None:
                direct = (
                    manifest.optional.default_enabled
                    if selection is None
                    else selection.enabled.get(
                        pid, manifest.optional.default_enabled
                    )
                )
                is_opt = True
            else:
                direct = True
                is_opt = False
            nodes[pid] = DagNode(
                plugin_id=pid,
                kind=manifest.kind,
                dependencies=manifest.dependencies,
                direct_enabled=direct,
                optional=is_opt,
            )
        activations, _ = resolve_dag(nodes)
        return activations

    def is_enabled(
        self,
        plugin_id: str,
        selection: PluginSelection | None = None,
    ) -> bool:
        """判断指定已发现插件在给定选择与依赖 DAG 下是否处于启用状态。"""
        if plugin_id not in self._manifests:
            return False
        return self.resolve_activations(selection)[plugin_id].is_active

    def query_extensions(
        self,
        target_plugin_id: str,
        selection: PluginSelection | None = None,
    ) -> tuple[ManifestExtensionEntry, ...]:
        """按目标插件 id 查询所有已发现插件（含启用与禁用）的冻结扩展段条目。"""
        valid_target = validate_plugin_id(target_plugin_id, field="目标插件 id")
        activations = self.resolve_activations(selection)
        entries: list[ManifestExtensionEntry] = []
        for manifest in self._manifests.values():
            section = manifest.extensions.get(valid_target)
            if section is not None:
                entries.append(
                    ManifestExtensionEntry(
                        plugin_id=manifest.id,
                        enabled=activations[manifest.id].is_active,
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
    """从插件目录发现全部清单并原子同步至目录与注册表（含常驻与可选插件），零实现导入。"""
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
    always_on_to_register: list[AlwaysOnSpec] = []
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
            always_entry = AlwaysOnSpec(
                plugin_id=manifest.id,
                kind=manifest.kind,
                dependencies=manifest.dependencies,
            )
            if registry.get(manifest.id) is not None:
                if strict:
                    raise PluginManifestError(
                        f"发现的常驻插件 id {manifest.id!r} 与已登记可选插件冲突"
                    )
                continue
            existing_always = registry.always_on_spec(manifest.id)
            if existing_always is not None and existing_always != always_entry:
                if strict:
                    raise PluginManifestError(
                        f"发现的常驻插件 id {manifest.id!r} 与已登记定义冲突"
                    )
                continue
            if existing_always is None:
                always_on_to_register.append(always_entry)
            if (
                target_catalog is not None
                and target_catalog.get(manifest.id) is None
            ):
                manifests_to_register.append(manifest)
            continue
        if registry.always_on_spec(spec.plugin_id) is not None:
            if strict:
                raise PluginManifestError(
                    f"发现的可选插件 id {spec.plugin_id!r} 与已登记常驻插件冲突"
                )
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

    for always_entry in always_on_to_register:
        registry.register_always_on(
            always_entry.plugin_id,
            kind=always_entry.kind,
            dependencies=always_entry.dependencies,
        )
    for spec in specs_to_register:
        registry.register(spec)
    if target_catalog is not None:
        for manifest in manifests_to_register:
            target_catalog.register(manifest)
    return tuple(result)
