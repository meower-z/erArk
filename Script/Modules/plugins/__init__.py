"""
可选插件后端包
==============
集中导出可选插件清单登记表、持久化选择存储与对局空闲态组装/卸载会话控制器。
本包保持无界面，不依赖任何 Tk 或 UI 模块。
"""

from Script.Modules.plugins.builtins import (
    STATIC_CHECK_MODULE,
    STATIC_CHECK_PLUGIN_ID,
    STATIC_CHECK_SPEC,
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

__all__ = [
    "DEFAULT_FILENAME",
    "OptionalPluginSpec",
    "PluginLoadError",
    "PluginOrderError",
    "PluginRegistry",
    "PluginSelection",
    "PluginSession",
    "PluginSlot",
    "PluginStore",
    "REGISTRY",
    "SCHEMA_VERSION",
    "SESSION",
    "SLOT_RANK",
    "STATIC_CHECK_MODULE",
    "STATIC_CHECK_PLUGIN_ID",
    "STATIC_CHECK_SPEC",
    "STORE",
    "dump_selection",
    "parse_selection",
    "register",
]
