"""
可选插件的对局会话组装与卸载生命周期
====================================
在内核处于 idle 阶段时负责组装基础模块与已启用可选插件并调用 core.load，
在离开对局或退出主流程时卸载全部可选插件并恢复基础模块集合。
"""

from __future__ import annotations

import contextlib
import importlib
from collections.abc import Callable, Mapping, Sequence
import sys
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
    """协调登记表、持久化选择与内核空闲态 core.load 的会话生命周期控制器"""

    def __init__(
        self,
        registry: PluginRegistry = REGISTRY,
        store: PluginStore = STORE,
        catalog: ManifestCatalog = MANIFESTS,
    ) -> None:
        """初始化会话控制器，默认绑定全局登记表、全局存储与全局清单目录"""
        self._registry = registry
        self._store = store
        self._catalog = catalog
        self._active_optional_ids: tuple[str, ...] = ()
        self._active_selection: PluginSelection | None = None
        self._session_active = False

    @property
    def is_active(self) -> bool:
        """当前是否已进入对局并完成可选插件组装"""
        return self._session_active

    @property
    def active_plugin_ids(self) -> tuple[str, ...]:
        """返回本次对局按依赖拓扑序已启用的可选插件 id 元组"""
        return self._active_optional_ids

    @property
    def active_selection(self) -> PluginSelection | None:
        """返回当前对局生效的插件选择快照，空闲态返回 None"""
        return self._active_selection

    def query_extensions(
        self,
        target_plugin_id: str,
        selection: PluginSelection | None = None,
    ) -> tuple[ManifestExtensionEntry, ...]:
        """按当前对局或指定插件选择查询面向目标插件的全部冻结清单扩展段"""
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

    def _sync_from_kernel(self, base_order: Sequence[ModuleType]) -> None:
        loaded = set(core.loaded_plugins())
        base_names = {mod.__name__ for mod in base_order}
        remaining = tuple(
            spec.plugin_id
            for spec in self._registry.specs()
            if any(
                mod in loaded and mod not in base_names for mod in spec.modules
            )
        )
        self._active_optional_ids = remaining
        self._session_active = bool(remaining)
        if not remaining:
            self._active_selection = None
        else:
            remaining_set = set(remaining)
            synced_enabled = {
                spec.plugin_id: (spec.plugin_id in remaining_set)
                for spec in self._registry.specs()
            }
            self._active_selection = PluginSelection(enabled=synced_enabled)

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

    def _reconcile_contracts(
        self,
        prev_contract: tuple[contract.Plugin, ...],
        prev_legacy_reads: Mapping[str, frozenset[str]],
    ) -> None:
        loaded = set(core.loaded_plugins())
        keep = tuple(
            plugin
            for plugin in prev_contract
            if (spec := self._registry.get(plugin.id)) is None
            or all(mod in loaded for mod in spec.modules)
        )
        keep_reads = {
            plugin.id: prev_legacy_reads.get(plugin.id, frozenset())
            for plugin in keep
        }
        if keep == contract.active_plugins() and all(
            contract.legacy_reads_of(plugin.id) == keep_reads[plugin.id]
            for plugin in keep
        ):
            return
        with contextlib.suppress(RuntimeError):
            contract.mount_plugins(keep, legacy_reads=keep_reads)

    def enter_session(
        self,
        base_order: Sequence[ModuleType],
        selection: PluginSelection | None = None,
        *,
        outer_order: Sequence[ModuleType] = (),
        importer: Callable[[str], ModuleType] = importlib.import_module,
    ) -> tuple[str, ...]:
        """组装并经 core.load 挂载当前启用的可选插件，成功后标记对局已激活"""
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
        prev_mod_names = core.loaded_plugins()
        prev_contract = contract.active_plugins()
        prev_legacy_reads = {
            plugin.id: contract.legacy_reads_of(plugin.id)
            for plugin in prev_contract
        }
        self._active_selection = effective
        try:
            core.load(modules)
        except BaseException:
            self._reconcile_contracts(prev_contract, prev_legacy_reads)
            self._sync_from_kernel(base_order)
            raise
        if contract_plugins or prev_contract:
            try:
                contract.mount_plugins(
                    contract_plugins, legacy_reads=legacy_reads
                )
            except BaseException:
                prev_modules = tuple(
                    sys.modules[name]
                    for name in prev_mod_names
                    if name in sys.modules
                )
                with contextlib.suppress(BaseException):
                    core.load(prev_modules)
                self._reconcile_contracts(prev_contract, prev_legacy_reads)
                self._sync_from_kernel(base_order)
                raise
        _mounted_catalog = contract_plugins, self._catalog
        self._session_active = True
        self._active_optional_ids = active_ids
        return active_ids

    def ensure_session_loaded(
        self,
        base_order: Sequence[ModuleType],
        *,
        outer_order: Sequence[ModuleType] = (),
    ) -> tuple[str, ...]:
        """若尚未进入对局则执行 enter_session，否则直接返回已激活的可选插件 id"""
        if not self._session_active:
            return self.enter_session(base_order, outer_order=outer_order)
        return self._active_optional_ids

    def leave_session(self, base_order: Sequence[ModuleType]) -> None:
        """在空闲态切回基础模块集合以卸载离开的可选插件，并同步会话标记"""
        global _mounted_catalog
        prev_contract = contract.active_plugins()
        prev_legacy_reads = {
            plugin.id: contract.legacy_reads_of(plugin.id)
            for plugin in prev_contract
        }
        try:
            core.load(base_order)
            if prev_contract:
                contract.unmount_plugins()
            _mounted_catalog = None
        except BaseException:
            self._reconcile_contracts(prev_contract, prev_legacy_reads)
            raise
        finally:
            self._sync_from_kernel(base_order)


SESSION = PluginSession()
""" 全局默认可选插件会话控制器 """
