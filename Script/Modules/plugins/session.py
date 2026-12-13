"""
插件的启动期一次性组装与挂载控制
================================
在进程启动空闲态负责解析并一次性挂载基础模块、已启用可选插件与契约插件。
修改插件开关仅持久化至 plugins.json，重启游戏后生效，不执行运行期卸载或会话重建。
"""

from __future__ import annotations

import importlib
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
    if _mounted_catalog is not None:
        plugins, catalog = _mounted_catalog
        if plugins == contract.active_plugins():
            return catalog
    return MANIFESTS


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

    def assemble(
        self,
        base_order: Sequence[ModuleType],
        selection: PluginSelection | None = None,
        *,
        outer_order: Sequence[ModuleType] = (),
        importer: Callable[[str], ModuleType] = importlib.import_module,
    ) -> tuple[tuple[ModuleType, ...], tuple[str, ...]]:
        """按当前选择惰性解析并返回合并后的模块序列及拓扑序已启用可选插件 id"""
        effective = self._store.load() if selection is None else selection
        active_specs = self._registry.enabled_specs(effective)
        modules = self._registry.resolve_modules(
            base_order,
            effective,
            outer_order=outer_order,
            importer=importer,
        )
        active_ids = tuple(spec.plugin_id for spec in active_specs)
        return modules, active_ids

    def _resolve_contract_plugins(
        self,
        active_ids: tuple[str, ...],
        importer: Callable[[str], ModuleType],
    ) -> tuple[tuple[contract.Plugin, ...], dict[str, tuple[str, ...]]]:
        found: list[contract.Plugin] = []
        legacy_reads: dict[str, tuple[str, ...]] = {}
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
            if manifest.legacy_reads:
                legacy_reads[pid] = manifest.legacy_reads
        return tuple(found), legacy_reads

    def enter_session(
        self,
        base_order: Sequence[ModuleType],
        selection: PluginSelection | None = None,
        *,
        outer_order: Sequence[ModuleType] = (),
        importer: Callable[[str], ModuleType] = importlib.import_module,
    ) -> tuple[str, ...]:
        """组装并经 core.load 与 contract.mount_plugins 挂载当前启用的插件"""
        global _mounted_catalog
        effective = self._store.load() if selection is None else selection
        modules, active_ids = self.assemble(
            base_order,
            effective,
            outer_order=outer_order,
            importer=importer,
        )
        active_all = self._registry.active_plugin_ids(effective)
        contract_plugins, legacy_reads = self._resolve_contract_plugins(
            active_all, importer
        )
        prev_selection = self._active_selection
        self._active_selection = effective
        try:
            core.load(modules)
            if contract_plugins or contract.active_plugins():
                contract.mount_plugins(
                    contract_plugins, legacy_reads=legacy_reads
                )
        except BaseException:
            self._active_selection = prev_selection
            raise
        _mounted_catalog = contract_plugins, self._catalog
        self._session_active = True
        self._active_optional_ids = active_ids
        return active_ids

    def enter_base_session(
        self,
        base_order: Sequence[ModuleType],
        *,
        outer_order: Sequence[ModuleType] = (),
    ) -> tuple[str, ...]:
        """关闭全部可选插件，仅挂载基础模块与常驻插件"""
        disabled = PluginSelection(
            enabled={spec.plugin_id: False for spec in self._registry.specs()}
        )
        return self.enter_session(
            base_order, selection=disabled, outer_order=outer_order
        )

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
