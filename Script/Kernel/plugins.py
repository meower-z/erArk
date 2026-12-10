"""
内核插件事件表与生命周期管理
============================
EventTable 按定义模块归属登记事件规格，load() 时按当前已载入模块列表原地重编活跃事件名表，
未载入模块的事件绝不进入扫描；已载入模块动态补登或跨模块迁移归属时立即重编并通知失效。
PluginLifecycle 跟踪当前已载入插件集合，在 load()/unload() 切换时按序执行 on_unload 与 on_load
回调，并在回调期间标记转换态以阻止重入。存在原生扩展时委托给 Rust EventTableCore 与 PluginLifecycleCore。
"""

from collections.abc import Callable, Sequence
from typing import Any

from Script.Kernel._native import load_native
from Script.Kernel.triggers import EventSpec

_rust = load_native()

type LifecycleCallback = Callable[[], None]


class EventTable:
    """按模块名登记事件规格，载入模块顺序后原地重编活跃事件列表"""

    def __init__(
        self, on_loaded_change: Callable[[], None] | None = None
    ) -> None:
        """初始化空的事件规格表、模块索引与活跃事件列表"""
        self.specs: dict[str, EventSpec] = {}
        self.active: list[str] = []
        self._core: Any = None if _rust is None else _rust.EventTableCore()
        self._by_module: dict[str, list[str]] = {}
        self._owners: dict[str, str] = {}
        self._plugins: tuple[str, ...] = ()
        self._on_loaded_change = on_loaded_change
        self._world_trigger_count: int = 0

    def _refresh_world_trigger_count(self) -> None:
        self._world_trigger_count = sum(
            1
            for name in self.active
            if (spec := self.specs.get(name)) is not None
            and spec.world_trigger is not None
        )

    @property
    def has_world_triggers(self) -> bool:
        """当前活跃事件中是否存在声明了 world_trigger 的事件（O(1)）"""
        return self._world_trigger_count > 0

    def has_world_triggers_for(self, events: Sequence[str]) -> bool:
        """判断指定事件列表是否含 world_trigger；常规活跃表为 O(1)"""
        if events is self.active:
            return self._world_trigger_count > 0
        return any(
            (spec := self.specs.get(name)) is not None
            and spec.world_trigger is not None
            for name in events
        )

    def add(self, name: str, module: str, spec: EventSpec) -> None:
        """在 module 名下登记或更新事件规格，涉及已载入模块时立刻重编并通知失效"""
        self.specs[name] = spec
        if self._core is not None:
            if self._core.add(name, module, spec.priority):
                self.active[:] = self._core.active()
                self._refresh_world_trigger_count()
                if self._on_loaded_change is not None:
                    self._on_loaded_change()
            return
        prev_owner = self._owners.get(name)
        if prev_owner is not None and prev_owner != module:
            self._by_module[prev_owner].remove(name)
        self._owners[name] = module
        bucket = self._by_module.setdefault(module, [])
        if name not in bucket:
            bucket.append(name)
        if module in self._plugins or (
            prev_owner is not None and prev_owner in self._plugins
        ):
            self._compile()
            self._refresh_world_trigger_count()
            if self._on_loaded_change is not None:
                self._on_loaded_change()

    def load(self, plugins: tuple[str, ...]) -> None:
        """按由内到外的模块名顺序原地重编活跃事件列表"""
        self._plugins = plugins
        if self._core is not None:
            self.active[:] = self._core.load(plugins)
            self._refresh_world_trigger_count()
            return
        self._compile()
        self._refresh_world_trigger_count()

    def is_loaded(self, module: str) -> bool:
        """模块名是否处于当前事件表的载入列表中"""
        if self._core is not None:
            return bool(self._core.is_loaded(module))
        return module in self._plugins

    def _compile(self) -> None:
        compiled: list[str] = []
        seen: set[str] = set()
        for module in self._plugins:
            for name in self._by_module.get(module, ()):
                if name not in seen:
                    seen.add(name)
                    compiled.append(name)
        compiled.sort(key=lambda name: self.specs[name].priority, reverse=True)
        self.active[:] = compiled


class PluginLifecycle:
    """管理已载入插件集合与 load()/unload() 切换期间的生命周期回调"""

    def __init__(self, core_module: str) -> None:
        """初始化生命周期表，默认仅包含内核模块本身"""
        self._core_module = core_module
        self._core: Any = (
            None if _rust is None else _rust.PluginLifecycleCore(core_module)
        )
        self._plugins: tuple[str, ...] = (core_module,)
        self._on_load: dict[str, list[LifecycleCallback]] = {}
        self._on_unload: dict[str, list[LifecycleCallback]] = {}
        self._in_transition = False

    @property
    def in_transition(self) -> bool:
        """当前是否正处于插件载入或卸载的生命周期转换回调期间"""
        if self._core is not None:
            return bool(self._core.in_transition)
        return self._in_transition

    def loaded(self) -> tuple[str, ...]:
        """返回当前已载入的插件模块名元组（不含内核模块本身）"""
        if self._core is not None:
            return self._core.loaded()
        return tuple(m for m in self._plugins if m != self._core_module)

    def add_load(self, fn: LifecycleCallback) -> LifecycleCallback:
        """在 fn.__module__ 名下登记载入完成回调"""
        self._on_load.setdefault(fn.__module__, []).append(fn)
        return fn

    def add_unload(self, fn: LifecycleCallback) -> LifecycleCallback:
        """在 fn.__module__ 名下登记卸载清理回调"""
        self._on_unload.setdefault(fn.__module__, []).append(fn)
        return fn

    def _plan_py(
        self, plugins: tuple[str, ...]
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        prev = self._plugins
        prev_set = set(prev)
        new_set = set(plugins)
        departing: list[str] = []
        seen_dep: set[str] = set()
        for mod in reversed(prev):
            if (
                mod != self._core_module
                and mod not in new_set
                and mod not in seen_dep
            ):
                seen_dep.add(mod)
                departing.append(mod)
        arriving: list[str] = []
        seen_arr: set[str] = set()
        for mod in plugins:
            if (
                mod != self._core_module
                and mod not in prev_set
                and mod not in seen_arr
            ):
                seen_arr.add(mod)
                arriving.append(mod)
        retained = tuple(m for m in prev if m in new_set)
        return tuple(departing), tuple(arriving), retained

    def transition(
        self,
        plugins: tuple[str, ...],
        activate: Callable[[tuple[str, ...]], None],
    ) -> None:
        """切换到目标插件元组：先卸载离场模块，再激活目标集合，最后运行入场模块回调"""
        core = self._core
        if core is not None:
            departing, arriving, retained = core.begin_transition(plugins)
        else:
            departing, arriving, retained = self._plan_py(plugins)
            self._in_transition = True

        def _mark_retained() -> None:
            if core is not None:
                core.set_retained()
            else:
                self._plugins = retained

        def _mark_target() -> None:
            if core is not None:
                core.set_target()
            else:
                self._plugins = plugins

        try:
            if departing:
                activate(retained)
                _mark_retained()
                errors: list[Exception] = []
                for mod in departing:
                    for cb in reversed(self._on_unload.get(mod, ())):
                        try:
                            cb()
                        except Exception as exc:
                            errors.append(exc)
                if errors:
                    if len(errors) == 1:
                        raise errors[0]
                    raise ExceptionGroup("plugin unload failed", errors)
            activate(plugins)
            _mark_target()
            if arriving:
                mounted: list[str] = []
                for mod in arriving:
                    try:
                        for cb in self._on_load.get(mod, ()):
                            cb()
                    except BaseException:
                        activate(retained)
                        _mark_retained()
                        for done_mod in reversed(mounted):
                            for cb in reversed(
                                self._on_unload.get(done_mod, ())
                            ):
                                try:
                                    cb()
                                except Exception:
                                    pass
                        raise
                    mounted.append(mod)
        finally:
            if core is not None:
                core.finish_transition()
            else:
                self._in_transition = False
