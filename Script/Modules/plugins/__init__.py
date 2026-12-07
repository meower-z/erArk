"""
可选插件后端包
==============
集中导出可选插件清单登记表、持久化选择存储与对局空闲态组装/卸载会话控制器。
本包保持无界面，不依赖任何 Tk 或 UI 模块。
"""

from Script.Modules.plugins import builtins as _builtins
from Script.Modules.plugins.manifest import (
    DEFAULT_PLUGINS_DIRNAME,
    MANIFEST_FILENAME,
    OptionalPluginConfig,
    PluginManifest,
    PluginManifestError,
    PythonComponent,
    RustComponent,
    default_plugins_dir,
    discover_plugins,
    load_manifest,
    register_discovered_plugins,
)
from Script.Modules.plugins.registry import (
    REGISTRY,
    SLOT_RANK,
    OptionalPluginSpec,
    PluginLoadError,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    PluginSlot,
    register,
)
from Script.Modules.plugins.session import SESSION, PluginSession
from Script.Modules.plugins.store import (
    DEFAULT_FILENAME,
    SCHEMA_VERSION,
    STORE,
    PluginStore,
    dump_selection,
    parse_selection,
)

del _builtins

__all__ = [
    "DEFAULT_FILENAME",
    "DEFAULT_PLUGINS_DIRNAME",
    "MANIFEST_FILENAME",
    "OptionalPluginConfig",
    "OptionalPluginSpec",
    "PluginLoadError",
    "PluginManifest",
    "PluginManifestError",
    "PluginOrderError",
    "PluginRegistry",
    "PluginSelection",
    "PluginSession",
    "PluginSlot",
    "PluginStore",
    "PythonComponent",
    "REGISTRY",
    "RustComponent",
    "SCHEMA_VERSION",
    "SESSION",
    "SLOT_RANK",
    "STORE",
    "default_plugins_dir",
    "discover_plugins",
    "dump_selection",
    "load_manifest",
    "parse_selection",
    "register",
    "register_discovered_plugins",
]
