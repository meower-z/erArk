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


class HookTable:
    """按模块名登记钩子，载入模块顺序后预编译按钩子点索引的稀疏派发表"""

    def __init__(self) -> None:
        """初始化空的钩子登记表与稀疏派发表"""
        self._inputs: _ModuleHooks = {}
        self._outputs: _ModuleHooks = {}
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
        return self._add(self._outputs, name, fn)

    def load(self, plugins: tuple[str, ...]) -> None:
        """
        按由内到外的模块名顺序重编稀疏派发表，只收录 plugins 里实际挂了钩子的调用点
        Keyword arguments:
        plugins -- 由内到外的模块名元组
        """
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
        compiled: dict[str, HookChain] = {
            name: (
                tuple(in_by_name.get(name, ())),
                tuple(out_by_name.get(name, ())),
            )
            for name in in_by_name.keys() | out_by_name.keys()
        }
        self._plugins = plugins
        self.dispatch.clear()
        self.dispatch.update(compiled)

    def is_loaded(self, module: str) -> bool:
        """模块名是否已处于当前稀疏派发表的载入列表中"""
        return module in self._plugins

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
