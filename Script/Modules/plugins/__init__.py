"""
可选插件后端包
==============
集中导出可选插件清单登记表、持久化选择存储与启动期装载控制器。
本包保持无界面，不依赖任何 Tk 或 UI 模块。
"""

from Script.Modules.plugins.catalog import (
    MANIFESTS,
    ManifestCatalog,
    query_manifest_extensions,
    register_discovered_plugins,
)
from Script.Modules.plugins.contract_fields import (
    EMPTY_PREMISES,
    PremiseMap,
    PremiseOffValue,
)
from Script.Modules.plugins.extensions import (
    EMPTY_EXTENSIONS,
    PLUGIN_ID_RE,
    ExtensionMap,
    ExtensionSection,
    ExtensionValue,
    FrozenMapping,
    ManifestExtensionEntry,
    PluginManifestError,
)
from Script.Modules.plugins.manifest import (
    DEFAULT_PLUGINS_DIRNAME,
    MANIFEST_FILENAME,
    OptionalPluginConfig,
    PluginManifest,
    PythonComponent,
    RustComponent,
    default_plugins_dir,
    discover_plugins,
    load_manifest,
)
from Script.Modules.plugins.registry import (
    PLUGIN_KINDS,
    REGISTRY,
    ActivationState,
    AlwaysOnSpec,
    DagNode,
    OptionalPluginSpec,
    PluginActivation,
    PluginKind,
    PluginLoadError,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    register,
    resolve_dag,
)
from Script.Modules.plugins.session import (
    SESSION,
    PluginSession,
    active_plugin_module,
)
from Script.Modules.plugins.store import (
    DEFAULT_FILENAME,
    SCHEMA_VERSION,
    STORE,
    PluginStore,
    dump_selection,
    parse_selection,
)

register_discovered_plugins(strict=False)

__all__ = [
    "ActivationState",
    "AlwaysOnSpec",
    "DEFAULT_FILENAME",
    "DEFAULT_PLUGINS_DIRNAME",
    "DagNode",
    "EMPTY_EXTENSIONS",
    "EMPTY_PREMISES",
    "ExtensionMap",
    "ExtensionSection",
    "ExtensionValue",
    "FrozenMapping",
    "MANIFESTS",
    "MANIFEST_FILENAME",
    "ManifestCatalog",
    "ManifestExtensionEntry",
    "OptionalPluginConfig",
    "OptionalPluginSpec",
    "PLUGIN_ID_RE",
    "PLUGIN_KINDS",
    "PluginActivation",
    "PluginKind",
    "PluginLoadError",
    "PluginManifest",
    "PluginManifestError",
    "PluginOrderError",
    "PluginRegistry",
    "PluginSelection",
    "PluginSession",
    "PluginStore",
    "PremiseMap",
    "PremiseOffValue",
    "PythonComponent",
    "REGISTRY",
    "RustComponent",
    "SCHEMA_VERSION",
    "SESSION",
    "STORE",
    "active_plugin_module",
    "default_plugins_dir",
    "discover_plugins",
    "dump_selection",
    "load_manifest",
    "parse_selection",
    "query_manifest_extensions",
    "register",
    "register_discovered_plugins",
    "resolve_dag",
]
