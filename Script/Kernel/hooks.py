"""
内核稀疏钩子派发表
==================
按模块名登记输入与输出钩子，load() 时按由内到外的拓扑序预编译成按钩子点索引的稀疏邻接表。
无钩子的调用点不在派发表里，运行时 O(1) 直调本体；有钩子的调用点只遍历实际挂上的回调。
"""

from collections.abc import Callable
from typing import Any

type IndexedHook = tuple[int, Callable[..., Any]]
type IndexedHooks = tuple[IndexedHook, ...]
type HookChain = tuple[IndexedHooks, IndexedHooks]
type _ModuleHooks = dict[str, dict[str, list[Callable[..., Any]]]]


class HookSealed(RuntimeError):
    """试图重复封口或由非所有者模块挂接已封口钩子点时抛出"""


class SealTable:
    """钩子点单所有者封口表：在载入期与运行期阻止非所有者模块挂接已封口钩子点"""

    __slots__ = ("sealed", "active", "_hooks")

    def __init__(self, hooks: "HookTable") -> None:
        self.sealed: dict[str, str] = {}
        self.active: dict[str, str] = {}
        self._hooks = hooks

    def check_owner(self, name: str, module: str) -> None:
        owner = self.active.get(name)
        if owner is not None and self._hooks.is_loaded(module):
            if module != owner:
                raise HookSealed(
                    f"{name} is sealed by {owner}; {module} cannot hook it"
                )

    def validate(self, plugins: tuple[str, ...]) -> None:
        if not self.sealed:
            return
        loaded = set(plugins)
        for name, owner in self.sealed.items():
            if owner not in loaded:
                continue
            offenders = sorted(
                (self._hooks.modules_for(name) & loaded) - {owner}
            )
            if offenders:
                raise HookSealed(
                    f"{name} is sealed by {owner}; "
                    f"loaded module(s) {offenders} cannot hook it"
                )

    def seal(self, name: str, owner: str) -> None:
        existing = self.sealed.get(name)
        if existing is not None and existing != owner:
            raise HookSealed(f"{name} is already sealed by {existing}")
        if self._hooks.is_loaded(owner):
            offenders = sorted(self._hooks.loaded_modules_for(name) - {owner})
            if offenders:
                raise HookSealed(
                    f"{name} is sealed by {owner}; "
                    f"loaded module(s) {offenders} cannot hook it"
                )
            self.active[name] = owner
        self.sealed[name] = owner

    def unseal(self, name: str, owner: str) -> None:
        existing = self.sealed.get(name)
        if existing is None:
            return
        if existing != owner:
            raise HookSealed(f"{name} is sealed by {existing}, not {owner}")
        self.sealed.pop(name, None)
        self.active.pop(name, None)

    def activate(self, plugins: tuple[str, ...]) -> None:
        loaded = set(plugins)
        self.active.clear()
        self.active.update(
            {n: owner for n, owner in self.sealed.items() if owner in loaded}
        )


class HookTable:
    """按模块名登记钩子，载入模块顺序后预编译按钩子点索引的稀疏派发表"""

    def __init__(self) -> None:
        """初始化空的钩子登记表与稀疏派发表"""
        self._inputs: _ModuleHooks = {}
        self._outputs: _ModuleHooks = {}
        self._hook_modules: dict[str, set[str]] = {}
        self._plugins: tuple[str, ...] = ()
        self.dispatch: dict[str, HookChain] = {}

    def add_input[F: Callable[..., Any]](self, name: str, fn: F) -> F:
        """
        为钩子点 name 登记输入钩子，归属 fn.__module__
        Keyword arguments:
        name -- 钩子点名
        fn -- 输入钩子函数
        Return arguments:
        F -- 同一个函数
        """
        self._hook_modules.setdefault(name, set()).add(fn.__module__)
        return self._add(self._inputs, name, fn)

    def add_output[F: Callable[..., Any]](self, name: str, fn: F) -> F:
        """
        为钩子点 name 登记输出钩子，归属 fn.__module__
        Keyword arguments:
        name -- 钩子点名
        fn -- 输出钩子函数
        Return arguments:
        F -- 同一个函数
        """
        self._hook_modules.setdefault(name, set()).add(fn.__module__)
        return self._add(self._outputs, name, fn)

    def load(self, plugins: tuple[str, ...]) -> None:
        """
        按由内到外的模块名顺序重编稀疏派发表，只收录 plugins 里实际挂了钩子的调用点
        Keyword arguments:
        plugins -- 由内到外的模块名元组
        """
        self._plugins = plugins
        in_by_name: dict[str, list[IndexedHook]] = {}
        out_by_name: dict[str, list[IndexedHook]] = {}
        for order in range(len(plugins) - 1, -1, -1):
            mod_inputs = self._inputs.get(plugins[order])
            if mod_inputs:
                for name, hooks in mod_inputs.items():
                    in_by_name.setdefault(name, []).extend(
                        (order, hook) for hook in reversed(hooks)
                    )
        for order, module in enumerate(plugins):
            mod_outputs = self._outputs.get(module)
            if mod_outputs:
                for name, hooks in mod_outputs.items():
                    out_by_name.setdefault(name, []).extend(
                        (order, hook) for hook in hooks
                    )
        compiled = {
            name: (
                tuple(in_by_name.get(name, ())),
                tuple(out_by_name.get(name, ())),
            )
            for name in in_by_name.keys() | out_by_name.keys()
        }
        self.dispatch.clear()
        self.dispatch.update(compiled)

    def is_loaded(self, module: str) -> bool:
        """模块名是否已处于当前稀疏派发表的载入列表中"""
        return module in self._plugins

    def modules_for(self, name: str) -> frozenset[str]:
        """返回在钩子点 name 上登记过输入或输出钩子的模块名集合"""
        return frozenset(self._hook_modules.get(name, ()))

    def loaded_modules_for(self, name: str) -> frozenset[str]:
        """返回当前已载入且在钩子点 name 上挂有输入或输出钩子的模块名集合"""
        mods = self._hook_modules.get(name)
        if not mods:
            return frozenset()
        return frozenset(m for m in mods if self.is_loaded(m))

    def _add[F: Callable[..., Any]](
        self, table: _ModuleHooks, name: str, fn: F
    ) -> F:
        module = fn.__module__
        table.setdefault(module, {}).setdefault(name, []).append(fn)
        if module in self._plugins:
            self._compile_one(name)
        return fn

    def _compile_one(self, name: str) -> None:
        inputs: list[IndexedHook] = []
        outputs: list[IndexedHook] = []
        plugins = self._plugins
        for order in range(len(plugins) - 1, -1, -1):
            hooks = self._inputs.get(plugins[order], {}).get(name)
            if hooks:
                inputs.extend((order, hook) for hook in reversed(hooks))
        for order, module in enumerate(plugins):
            hooks = self._outputs.get(module, {}).get(name)
            if hooks:
                outputs.extend((order, hook) for hook in hooks)
        if inputs or outputs:
            self.dispatch[name] = (tuple(inputs), tuple(outputs))
        else:
            self.dispatch.pop(name, None)
