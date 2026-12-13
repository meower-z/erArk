"""
内核事件表与启动期插件生命周期
==============================
EventTable 按定义模块归属登记事件规格，load() 时按当前已载入模块顺序原地重编活跃事件表。
PluginLifecycle 跟踪当前已载入插件集合，在 load() 载入新模块时按序执行 on_load 回调，
回调期间标记转换态以阻止重入。
"""

from collections.abc import Callable, Sequence

from Script.Kernel.triggers import ActiveEvents, EventSpec

type LifecycleCallback = Callable[[], None]


class EventTable:
    """按模块名登记事件规格，载入模块顺序后原地重编活跃事件名表与活跃规格表"""

    def __init__(
        self, on_loaded_change: Callable[[], None] | None = None
    ) -> None:
        """初始化空的事件规格表、模块索引与活跃事件列表"""
        self.specs: dict[str, EventSpec] = {}
        self._all_specs: dict[str, EventSpec] = {}
        self._active = ActiveEvents()
        self._by_module: dict[str, list[str]] = {}
        self._owners: dict[str, str] = {}
        self._plugins: tuple[str, ...] = ()
        self._on_loaded_change = on_loaded_change

    @property
    def active(self) -> Sequence[str]:
        return self._active

    def _recompile(self) -> None:
        compiled: list[str] = []
        seen: set[str] = set()
        for module in self._plugins:
            for name in self._by_module.get(module, ()):
                if name not in seen:
                    seen.add(name)
                    compiled.append(name)
        compiled.sort(
            key=lambda name: self._all_specs[name].priority, reverse=True
        )
        self.specs.clear()
        self.specs.update({name: self._all_specs[name] for name in compiled})
        self._active._names = tuple(compiled)

    def add(self, name: str, module: str, spec: EventSpec) -> None:
        """在 module 名下登记或更新事件规格，涉及已载入模块时立刻重编并通知失效"""
        self._all_specs[name] = spec
        prev_owner = self._owners.get(name)
        if prev_owner is not None and prev_owner != module:
            self._by_module[prev_owner].remove(name)
        self._owners[name] = module
        bucket = self._by_module.setdefault(module, [])
        if name not in bucket:
            bucket.append(name)
        if module not in self._plugins and prev_owner not in self._plugins:
            return
        self._recompile()
        if self._on_loaded_change is not None:
            self._on_loaded_change()

    def has(self, name: str) -> bool:
        """判断事件 name 是否已登记"""
        return name in self._all_specs

    def remove(self, name: str) -> None:
        """移除指定事件规格的登记并在涉及活跃事件时重编"""
        owner = self._owners.pop(name, None)
        self._all_specs.pop(name, None)
        if owner is not None:
            bucket = self._by_module.get(owner)
            if bucket is not None and name in bucket:
                bucket.remove(name)
        if owner in self._plugins:
            self._recompile()
            if self._on_loaded_change is not None:
                self._on_loaded_change()

    def load(self, plugins: tuple[str, ...]) -> None:
        """按由内到外的模块名顺序原地重编活跃事件名表与规格表"""
        self._plugins = plugins
        self._recompile()

    def is_loaded(self, module: str) -> bool:
        """模块名是否处于当前事件表的载入列表中"""
        return module in self._plugins


class PluginLifecycle:
    """管理已载入插件集合与 load() 期间的 on_load 回调"""

    def __init__(self, core_module: str) -> None:
        """初始化生命周期表，默认仅包含内核模块本身"""
        self._core_module = core_module
        self._plugins: tuple[str, ...] = (core_module,)
        self._on_load: dict[str, list[LifecycleCallback]] = {}
        self._in_transition = False

    @property
    def in_transition(self) -> bool:
        """当前是否正处于插件载入生命周期回调期间"""
        return self._in_transition

    def loaded(self) -> tuple[str, ...]:
        """返回当前已载入的插件模块名元组（不含内核模块本身）"""
        return tuple(m for m in self._plugins if m != self._core_module)

    def add_load(self, fn: LifecycleCallback) -> LifecycleCallback:
        """在 fn.__module__ 名下登记载入完成回调"""
        self._on_load.setdefault(fn.__module__, []).append(fn)
        return fn

    def load(
        self,
        plugins: tuple[str, ...],
        activate: Callable[[tuple[str, ...]], None],
    ) -> None:
        """激活目标插件元组并为新加入的模块按序执行 on_load 回调"""
        prev_set = set(self._plugins)
        arriving = tuple(
            dict.fromkeys(
                m
                for m in plugins
                if m != self._core_module and m not in prev_set
            )
        )
        self._in_transition = True
        try:
            self._plugins = plugins
            activate(plugins)
            for mod in arriving:
                for cb in self._on_load.get(mod, ()):
                    cb()
        finally:
            self._in_transition = False
