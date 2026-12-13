"""
内核插件表与生命周期管理
========================
BodyTable、ActionTable 与 EventTable 按定义模块归属登记本体、行动起止与事件规格，
load() 时按当前已载入模块列表原地重编活跃表，未载入模块的回调、行动与事件绝不生效。
PluginLifecycle 跟踪当前已载入插件集合，在 load()/unload() 切换时通知激活监听器并按序
执行 on_unload 与 on_load 回调，回调期间标记转换态以阻止重入。
"""

from collections.abc import Callable, Sequence
from typing import Any

from Script.Kernel.triggers import ActiveEvents, EventSpec

type LifecycleCallback = Callable[[], None]
type ActivateCallback = Callable[[tuple[str, ...]], None]


class BodyTable:
    """按模块名登记钩子点本体与仅循环标记，载入模块集合后原地重编活跃表"""

    def __init__(self, core_module: str) -> None:
        """初始化本体登记表，默认仅激活内核模块本身"""
        self.bodies: dict[str, Callable[..., Any]] = {}
        self.hook_only: set[str] = set()
        self._defs: dict[
            str, tuple[str, str | None, Callable[..., Any], bool]
        ] = {}
        self._plugins: frozenset[str] = frozenset((core_module,))

    def _is_active(self, owner: str, extra_owner: str | None) -> bool:
        return owner in self._plugins and (
            extra_owner is None or extra_owner in self._plugins
        )

    def _sync_one(
        self,
        name: str,
        owner: str,
        extra_owner: str | None,
        fn: Callable[..., Any],
        hook_only: bool,
    ) -> None:
        if self._is_active(owner, extra_owner):
            self.bodies[name] = fn
            if hook_only:
                self.hook_only.add(name)
            else:
                self.hook_only.discard(name)
        else:
            self.bodies.pop(name, None)
            self.hook_only.discard(name)

    def add(
        self,
        name: str,
        module: str,
        fn: Callable[..., Any],
        *,
        hook_only: bool = False,
        extra_owner: str | None = None,
    ) -> None:
        """在 module 名下登记或更新钩子点本体，归属模块已载入时立即激活"""
        self._defs[name] = (module, extra_owner, fn, hook_only)
        self._sync_one(name, module, extra_owner, fn, hook_only)

    def update_extra_owner(self, name: str, extra_owner: str) -> None:
        """若 name 已登记本体，更新其关联前置所有者并同步活跃状态"""
        entry = self._defs.get(name)
        if entry is None:
            return
        owner, _, fn, hook_only = entry
        self._defs[name] = (owner, extra_owner, fn, hook_only)
        self._sync_one(name, owner, extra_owner, fn, hook_only)

    def has(self, name: str) -> bool:
        """判断钩子点 name 是否已登记本体"""
        return name in self._defs

    def remove(self, name: str) -> None:
        """移除指定钩子点本体的登记并同步从活跃表摘除"""
        self._defs.pop(name, None)
        self.bodies.pop(name, None)
        self.hook_only.discard(name)

    def load(self, plugins: tuple[str, ...]) -> None:
        """按当前已载入模块集合原地重编活跃本体表与仅循环集合"""
        self._plugins = frozenset(plugins)
        self.bodies.clear()
        self.hook_only.clear()
        for name, (owner, extra_owner, fn, hook_only) in self._defs.items():
            if self._is_active(owner, extra_owner):
                self.bodies[name] = fn
                if hook_only:
                    self.hook_only.add(name)


class ActionTable:
    """按模块名登记行动与行动结束函数，原地重编活跃集合并保证 ends <= actions"""

    def __init__(
        self,
        core_module: str,
        bodies: BodyTable,
        on_ends_change: Callable[[], None] | None = None,
    ) -> None:
        """初始化行动登记表，默认仅激活内核模块本身"""
        self.actions: set[str] = set()
        self.ends: set[str] = set()
        self._bodies = bodies
        self._action_owners: dict[str, str] = {}
        self._end_owners: dict[str, str] = {}
        self._plugins: frozenset[str] = frozenset((core_module,))
        self._on_ends_change = on_ends_change

    def register_action(
        self, name: str, fn: Callable[..., Any], owner: str | None = None
    ) -> None:
        """登记行动开始函数与本体，归属取 owner 或 fn.__module__"""
        mod = fn.__module__ if owner is None else owner

        def checked(act: Any) -> Any:
            if act.action_id != name:
                raise RuntimeError(f"{name} got an action of {act.action_id}")
            return fn(act)

        checked.__module__ = mod
        self._bodies.add(name, mod, checked, hook_only=True)
        self.add_action(name, mod)
        self._bodies.update_extra_owner(f"{name}.end", mod)

    def register_end(
        self, name: str, fn: Callable[..., Any], owner: str | None = None
    ) -> None:
        """登记行动结束函数与本体，归属取 owner 或 fn.__module__"""
        mod = fn.__module__ if owner is None else owner
        action_owner = self.add_end(name, mod)
        self._bodies.add(
            f"{name}.end", mod, fn, hook_only=True, extra_owner=action_owner
        )

    def add_action(self, name: str, module: str) -> None:
        """在 module 名下登记行动，涉及活跃结束集合变化时通知失效"""
        self._action_owners[name] = module
        had_end = name in self.ends
        if module in self._plugins:
            self.actions.add(name)
            end_owner = self._end_owners.get(name)
            if end_owner is not None and end_owner in self._plugins:
                self.ends.add(name)
        else:
            self.actions.discard(name)
            self.ends.discard(name)
        if (name in self.ends) != had_end and self._on_ends_change is not None:
            self._on_ends_change()

    def add_end(self, name: str, module: str) -> str:
        """在 module 名下为已登记行动绑定结束函数，返回该行动的所有者模块名"""
        action_owner = self._action_owners.get(name)
        if action_owner is None:
            raise RuntimeError(f"{name} is not a registered action")
        if name in self._end_owners:
            raise RuntimeError(f"{name} already has an end")
        self._end_owners[name] = module
        if module in self._plugins and name in self.actions:
            self.ends.add(name)
            if self._on_ends_change is not None:
                self._on_ends_change()
        return action_owner

    def has(self, name: str) -> bool:
        """判断行动 name 是否已登记"""
        return name in self._action_owners

    def remove(self, name: str) -> None:
        """移除指定行动及其结束函数的登记并同步从活跃表摘除"""
        had_end = name in self.ends
        self._action_owners.pop(name, None)
        self._end_owners.pop(name, None)
        self.actions.discard(name)
        self.ends.discard(name)
        self._bodies.remove(name)
        self._bodies.remove(f"{name}.end")
        if had_end and self._on_ends_change is not None:
            self._on_ends_change()

    def load(self, plugins: tuple[str, ...]) -> None:
        """按当前已载入模块集合原地重编活跃行动与结束集合（强制 ends <= actions）"""
        loaded = frozenset(plugins)
        self._plugins = loaded
        self.actions.clear()
        self.actions.update(
            name
            for name, owner in self._action_owners.items()
            if owner in loaded
        )
        self.ends.clear()
        self.ends.update(
            name
            for name, owner in self._end_owners.items()
            if owner in loaded and name in self.actions
        )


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
    """管理已载入插件集合与 load()/unload() 切换期间的生命周期回调"""

    def __init__(self, core_module: str) -> None:
        """初始化生命周期表，默认仅包含内核模块本身"""
        self._core_module = core_module
        self._plugins: tuple[str, ...] = (core_module,)
        self._on_load: dict[str, list[LifecycleCallback]] = {}
        self._on_unload: dict[str, list[LifecycleCallback]] = {}
        self._on_activate: list[ActivateCallback] = []
        self._in_transition = False

    @property
    def in_transition(self) -> bool:
        """当前是否正处于插件载入或卸载的生命周期转换回调期间"""
        return self._in_transition

    def loaded(self) -> tuple[str, ...]:
        """返回当前已载入的插件模块名元组（不含内核模块本身）"""
        return tuple(m for m in self._plugins if m != self._core_module)

    def add_load(self, fn: LifecycleCallback) -> LifecycleCallback:
        """在 fn.__module__ 名下登记载入完成回调"""
        self._on_load.setdefault(fn.__module__, []).append(fn)
        return fn

    def add_unload(self, fn: LifecycleCallback) -> LifecycleCallback:
        """在 fn.__module__ 名下登记卸载清理回调"""
        self._on_unload.setdefault(fn.__module__, []).append(fn)
        return fn

    def add_activate(self, fn: ActivateCallback) -> ActivateCallback:
        """登记激活监听器并立即按当前已载入模块元组同步一次，载入、卸载或回滚时自动调用"""
        fn(self._plugins)
        if fn not in self._on_activate:
            self._on_activate.append(fn)
        return fn

    def notify_activate(self, plugins: tuple[str, ...]) -> None:
        """按登记顺序通知全部激活监听器重建当前会话的活跃视图"""
        for cb in self._on_activate:
            cb(plugins)

    def _plan(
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
        prev = self._plugins
        departing, arriving, retained = self._plan(plugins)
        self._in_transition = True
        try:
            if departing:
                self._plugins = retained
                try:
                    activate(retained)
                except BaseException:
                    self._plugins = prev
                    raise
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
            before_target = self._plugins
            self._plugins = plugins
            try:
                activate(plugins)
            except BaseException:
                self._plugins = before_target
                raise
            if arriving:
                mounted: list[str] = []
                for mod in arriving:
                    try:
                        for cb in self._on_load.get(mod, ()):
                            cb()
                    except BaseException:
                        self._plugins = retained
                        activate(retained)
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
            self._in_transition = False
