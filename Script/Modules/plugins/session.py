"""
插件的启动期一次性组装与挂载控制
================================
在进程启动空闲态负责解析并一次性挂载基础模块、已启用可选插件与契约插件。
修改插件开关仅持久化至 plugins.json，重启游戏后生效，不执行运行期卸载或会话重建。
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Sequence
from types import ModuleType

from Script.Kernel import contract, core
from Script.Modules.plugins.catalog import MANIFESTS, ManifestCatalog
from Script.Modules.plugins.extensions import ManifestExtensionEntry
from Script.Modules.plugins.registry import (
    REGISTRY,
    PluginRegistry,
    PluginSelection,
)
from Script.Modules.plugins.store import STORE, PluginStore

type _Mount = tuple[tuple[contract.Plugin, ...], ManifestCatalog]
_mounted_catalog: _Mount | None = None


def mounted_catalog() -> ManifestCatalog:
    """返回当前已挂载会话的清单目录；无活跃契约插件或未匹配时回退至全局 MANIFESTS"""
    if _mounted_catalog is None:
        return MANIFESTS
    plugins, catalog = _mounted_catalog
    return catalog if plugins == contract.active_plugins() else MANIFESTS


def active_plugin_module(plugin_id: str) -> ModuleType | None:
    """返回当前已挂载契约插件的入口模块；插件未挂载或未载入时返回 None，绝不导入禁用插件"""
    if contract.active_plugin(plugin_id) is None:
        return None
    manifest = mounted_catalog().get(plugin_id)
    if manifest is None or manifest.python is None:
        return None
    mod_name = (
        manifest.python.entry.split(":", 1)[0]
        if manifest.python.entry is not None
        else manifest.python.package
    )
    return sys.modules.get(mod_name)


class PluginSession:
    """协调登记表、持久化选择与内核启动期一次性装载的控制器"""

    def __init__(
        self,
        registry: PluginRegistry = REGISTRY,
        store: PluginStore = STORE,
        catalog: ManifestCatalog = MANIFESTS,
    ) -> None:
        """初始化装载控制器，默认绑定全局登记表、全局存储与全局清单目录"""
        self._registry = registry
        self._store = store
        self._catalog = catalog
        self._active_optional_ids: tuple[str, ...] = ()
        self._active_selection: PluginSelection | None = None
        self._session_active = False

    @property
    def is_active(self) -> bool:
        """当前是否已完成启动期插件组装与挂载"""
        return self._session_active

    @property
    def active_plugin_ids(self) -> tuple[str, ...]:
        """返回本次启动按依赖拓扑序已启用的可选插件 id 元组"""
        return self._active_optional_ids

    @property
    def active_selection(self) -> PluginSelection | None:
        """返回当前启动生效的插件选择快照，尚未载入时返回 None"""
        return self._active_selection

    def query_extensions(
        self,
        target_plugin_id: str,
        selection: PluginSelection | None = None,
    ) -> tuple[ManifestExtensionEntry, ...]:
        """按当前生效选择或指定选择查询面向目标插件的全部冻结清单扩展段"""
        if selection is not None:
            effective = selection
        elif self._active_selection is not None:
            effective = self._active_selection
        else:
            effective = self._store.load()
        return self._catalog.query_extensions(target_plugin_id, effective)

    def _resolve_contract_plugins(
        self,
        active_ids: tuple[str, ...],
        importer: Callable[[str], ModuleType],
    ) -> tuple[contract.Plugin, ...]:
        found: list[contract.Plugin] = []
        for pid in active_ids:
            manifest = self._catalog.get(pid)
            if (
                manifest is None
                or manifest.python is None
                or manifest.python.entry is None
            ):
                continue
            mod_name, attr_name = manifest.python.entry.split(":", 1)
            mod = importer(mod_name)
            obj = getattr(mod, attr_name, None)
            if not isinstance(obj, contract.Plugin):
                raise TypeError(
                    f"plugin {pid!r} entry {manifest.python.entry!r} is not a contract.Plugin"
                )
            if obj.id != pid:
                raise ValueError(
                    f"plugin {pid!r} entry declared mismatched id {obj.id!r}"
                )
            found.append(obj)
        return tuple(found)

    def enter_session(
        self,
        base_order: Sequence[ModuleType],
        selection: PluginSelection | None = None,
        *,
        outer_order: Sequence[ModuleType] = (),
        importer: Callable[[str], ModuleType] = importlib.import_module,
    ) -> tuple[str, ...]:
        """组装并经 core.load 与 contract.mount_plugins 挂载当前启用的插件"""
        effective = self._store.load() if selection is None else selection
        return self._enter(
            self._registry, base_order, effective, outer_order, importer
        )

    def enter_base_session(
        self,
        base_order: Sequence[ModuleType],
        *,
        outer_order: Sequence[ModuleType] = (),
    ) -> tuple[str, ...]:
        """清理可选插件留在公共登记表中的登记项，关闭全部可选插件并仅挂载基础模块与常驻插件"""
        disabled = PluginSelection(
            enabled={spec.plugin_id: False for spec in self._registry.specs()}
        )
        self._discard_optional_registrations()
        return self._enter(
            self._registry.base(),
            base_order,
            disabled,
            outer_order,
            importlib.import_module,
        )

    def _enter(
        self,
        registry: PluginRegistry,
        base_order: Sequence[ModuleType],
        effective: PluginSelection,
        outer_order: Sequence[ModuleType],
        importer: Callable[[str], ModuleType],
    ) -> tuple[str, ...]:
        global _mounted_catalog
        active_all = registry.active_plugin_ids(effective)
        modules = registry.resolve_modules(
            base_order, effective, outer_order=outer_order, importer=importer
        )
        active_ids = tuple(
            pid for pid in active_all if registry.get(pid) is not None
        )
        contract_plugins = self._resolve_contract_plugins(active_all, importer)
        prev_selection = self._active_selection
        self._active_selection = effective
        try:
            core.load(modules)
            if contract_plugins or contract.active_plugins():
                contract.mount_plugins(contract_plugins)
        except BaseException:
            self._active_selection = prev_selection
            if not contract.active_plugins():
                _mounted_catalog = None
            raise
        active = contract.active_plugins()
        _mounted_catalog = (
            (active, self._catalog)
            if active and self._catalog is not MANIFESTS
            else None
        )
        self._session_active = True
        self._active_optional_ids = active_ids
        return active_ids

    def _discard_optional_registrations(self) -> None:
        exact_ids: set[str] = set()
        prefixes: set[str] = set()
        for spec in self._registry.specs():
            exact_ids.add(spec.plugin_id)
            prefixes.update(spec.modules)
            manifest = self._catalog.get(spec.plugin_id)
            if manifest is not None and manifest.python is not None:
                prefixes.add(manifest.python.package)

        def stale(owner: str) -> bool:
            return owner in exact_ids or any(
                owner == root or owner.startswith(f"{root}.")
                for root in prefixes
            )

        for manifest in self._catalog.manifests():
            if manifest.python is None or manifest.optional is not None:
                continue
            module = sys.modules.get(manifest.python.package)
            discard = getattr(module, "discard_owners", None)
            if callable(discard):
                discard(stale)

    def ensure_session_loaded(
        self,
        base_order: Sequence[ModuleType],
        *,
        outer_order: Sequence[ModuleType] = (),
    ) -> tuple[str, ...]:
        """若尚未完成启动装载则执行 enter_session，否则直接返回已启用的可选插件 id"""
        if not self._session_active:
            return self.enter_session(base_order, outer_order=outer_order)
        return self._active_optional_ids


SESSION = PluginSession()
""" 全局默认插件装载控制器 """
