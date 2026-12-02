# -*- coding: UTF-8 -*-
"""
按源码造出的测试模块
====================
不导入测试文件，只按语法树逐条执行顶层与类体里的导入、class、def 与赋值，造出与导入后同形的模块对象：
命名空间里有同名的类、函数与别名，类按源码里的基类建出继承关系。tests/registration.py 的登记规则
查这些对象，与查真正导入的模块用同一套规则，所以快速层不必载入小世界也能在静态层里查。
仓库 tests 下的模块按源码造；其余仓库模块（Script 等）与第三方模块的值记作 Opaque；标准库真的导入。
if、try、with、for、while 的各分支都执行。类体里只记下 __init__、__new__、__test__ 与不以双下划线开头的名字。
"""

import ast
import builtins
import functools
import importlib
import os
import sys
import types
from typing import TYPE_CHECKING
import unittest

from tests import registration
from tests.static import sources
from tests.world import ROOT

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    type Lookup = Callable[[str], object]

KEPT_DUNDERS = frozenset({"__init__", "__new__", "__test__"})
""" 类体里记下的双下划线名字：登记规则只看它们 """
WRAPPERS = (staticmethod, classmethod, property, functools.cached_property)
""" 方法上的这些装饰器照样包装占位函数，其余装饰器不改变占位函数 """


class Opaque:
    """源码里算不出的值：可以取属性，不可调用（登记规则不把它当测试），用作基类时换成同名的空类"""

    def __init__(self, path: str) -> None:
        """
        记下值的来历
        Keyword arguments:
        path -- 写出这个值的源码，如 Script.Core.game_type.Character
        Return arguments:
        无
        """
        self.path = path


class SourceModule(types.ModuleType):
    """按源码造出的模块；源码路径与执行进度记在 Universe 里，命名空间里只有源码绑定的名字"""


def stand_in(name: str, qualname: str, module: str) -> "Callable[..., object]":
    """
    源码里 def 与 lambda 的占位函数：名字与真函数相同，调用什么也不做；__new__ 照常造出实例
    Keyword arguments:
    name -- 函数名
    qualname -- 函数的全名
    module -- 所在模块名
    Return arguments:
    Callable -- 占位函数
    """

    def call(*args: object, **kwargs: object) -> object:
        """
        __new__ 的占位返回新实例，其余返回 None
        Keyword arguments:
        args, kwargs -- __new__ 的第一个参数是类
        Return arguments:
        object -- 新实例或 None
        """
        if name == "__new__" and args and isinstance(args[0], type):
            return object.__new__(args[0])
        return None

    call.__name__ = name
    call.__qualname__ = qualname
    call.__module__ = module
    return call


class Universe:
    """一次检查里按源码造出的全部模块；同名模块与同一来历的空基类只造一个"""

    def __init__(self, files: "Collection[str]") -> None:
        """
        Keyword arguments:
        files -- 仓库 tests 下全部 .py 的仓库相对路径，用 / 分隔
        Return arguments:
        无
        """
        self.files = frozenset(files)
        self.modules: dict[str, object] = {}
        self.paths: dict[str, str] = {}
        self.started: set[str] = set()
        self.opaque_bases: dict[str, type] = {}

    def module(self, name: str) -> object:
        """
        按全名取模块：tests 下有源码的造 SourceModule，其他仓库模块与第三方模块为 Opaque，标准库真的导入
        Keyword arguments:
        name -- 模块全名
        Return arguments:
        object -- 模块
        """
        if name not in self.modules:
            self.modules[name] = self.find(name)
        return self.modules[name]

    def find(self, name: str) -> object:
        """
        造出或导入还没取过的模块
        Keyword arguments:
        name -- 模块全名
        Return arguments:
        object -- 模块
        """
        top = name.split(".")[0]
        if top == "tests":
            relative = name.replace(".", "/")
            for path in (f"{relative}.py", f"{relative}/__init__.py"):
                if path in self.files:
                    self.paths[name] = path
                    module = SourceModule(name)
                    module.__file__ = os.path.join(ROOT, path)
                    return module
        elif top in sys.stdlib_module_names:
            try:
                return importlib.import_module(name)
            except ImportError:
                pass
        return Opaque(name)

    def namespace(self, module: SourceModule) -> dict[str, object]:
        """
        模块的命名空间，没执行过就先按源码执行；正在执行中（循环导入）时给出已有的部分；
        自己或所导入的模块有语法错误时抛出 SyntaxError，下次取时重新执行，与导入出错一样每次都报
        Keyword arguments:
        module -- 模块
        Return arguments:
        dict[str, object] -- 模块的命名空间
        """
        name = module.__name__
        namespace = vars(module)
        if name not in self.started:
            body = sources.tree(self.paths[name]).body
            self.started.add(name)
            try:
                self.run(body, namespace, self.lookup_in(namespace), name, "")
            except SyntaxError:
                self.started.discard(name)
                raise
        return namespace

    def attr(self, value: object, name: str) -> object:
        """
        取值的属性：SourceModule 先找命名空间再找子模块，Opaque 得到 Opaque，其余照常取，取不到为 Opaque
        Keyword arguments:
        value -- 值
        name -- 属性名
        Return arguments:
        object -- 属性的值
        """
        if isinstance(value, Opaque):
            return Opaque(f"{value.path}.{name}")
        if isinstance(value, SourceModule):
            namespace = self.namespace(value)
            if name in namespace:
                return namespace[name]
        elif hasattr(value, name):
            return getattr(value, name)
        if isinstance(value, types.ModuleType):
            return self.module(f"{value.__name__}.{name}")
        return Opaque(name)

    def lookup_in(self, *namespaces: dict[str, object]) -> "Lookup":
        """
        按名字取值的函数：依次找各命名空间，再找内置名字，都没有为 Opaque
        Keyword arguments:
        namespaces -- 命名空间，先给的先找
        Return arguments:
        Callable[[str], object] -- 取值函数
        """

        def lookup(name: str) -> object:
            """
            Keyword arguments:
            name -- 名字
            Return arguments:
            object -- 值
            """
            for namespace in (*namespaces, vars(builtins)):
                if name in namespace:
                    return namespace[name]
            return Opaque(name)

        return lookup

    def evaluate(self, node: ast.expr, lookup: "Lookup") -> object:
        """
        算出表达式的值：名字、属性、lambda 与字面量，其余为 Opaque
        Keyword arguments:
        node -- 表达式
        lookup -- 按名字取值的函数
        Return arguments:
        object -- 值
        """
        if isinstance(node, ast.Name):
            return lookup(node.id)
        if isinstance(node, ast.Attribute):
            return self.attr(self.evaluate(node.value, lookup), node.attr)
        if isinstance(node, ast.Lambda):
            return stand_in("<lambda>", "<lambda>", "")
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            return Opaque(ast.unparse(node))

    def base(self, value: object) -> object:
        """
        用作基类的值：类与带 __mro_entries__ 的照用，其余换成按来历造的空类
        Keyword arguments:
        value -- 基类表达式的值
        Return arguments:
        object -- 交给 types.new_class 的基类
        """
        if isinstance(value, type) or hasattr(value, "__mro_entries__"):
            return value
        path = value.path if isinstance(value, Opaque) else repr(value)
        if path not in self.opaque_bases:
            module, _, name = path.rpartition(".")
            self.opaque_bases[path] = types.new_class(
                name,
                exec_body=lambda ns: ns.update(
                    __module__=module, __qualname__=name
                ),
            )
        return self.opaque_bases[path]

    def make_class(
        self, node: ast.ClassDef, lookup: "Lookup", module: str, prefix: str
    ) -> type:
        """
        按 class 语句建类：基类在所在作用域里算，类体只看自己、模块与内置名字；
        元类不接受这些基类时只留 TestCase 子类与按源码建的类
        Keyword arguments:
        node -- class 语句
        lookup -- 所在作用域的取值函数
        module -- 所在模块名
        prefix -- 外层类的全名加点，顶层为空
        Return arguments:
        type -- 类
        """
        qualname = f"{prefix}{node.name}"
        bases = tuple(self.base(self.evaluate(b, lookup)) for b in node.bases)
        outer = vars(self.modules[module])

        def body(namespace: dict[str, object]) -> None:
            """
            Keyword arguments:
            namespace -- 类的命名空间
            Return arguments:
            无
            """
            namespace.update(__module__=module, __qualname__=qualname)
            scope = self.lookup_in(namespace, outer)
            self.run(node.body, namespace, scope, module, f"{qualname}.")

        try:
            return types.new_class(node.name, bases, exec_body=body)
        except TypeError:
            plain = tuple(
                b
                for b in bases
                if isinstance(b, type)
                and (
                    issubclass(b, unittest.TestCase)
                    or b.__module__ in self.paths
                )
            )
            return types.new_class(node.name, plain, exec_body=body)

    def function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        lookup: "Lookup",
        module: str,
        prefix: str,
    ) -> object:
        """
        def 语句的值：占位函数；最外面一层 staticmethod、classmethod、property 之类的装饰器与 .setter 之类照样包装
        Keyword arguments:
        node -- def 语句
        lookup -- 所在作用域的取值函数
        module -- 所在模块名
        prefix -- 在类体里时为类的全名加点，模块顶层为空
        Return arguments:
        object -- 函数或包装后的描述器
        """
        function = stand_in(node.name, f"{prefix}{node.name}", module)
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Attribute) and decorator.attr in {
                "setter",
                "getter",
                "deleter",
            }:
                return property(function)
            wrap = self.evaluate(decorator, lookup)
            for kind in WRAPPERS:
                if wrap is kind:
                    return kind(function)
        return function

    def run(
        self,
        body: list[ast.stmt],
        namespace: dict[str, object],
        lookup: "Lookup",
        module: str,
        prefix: str,
    ) -> None:
        """
        逐条执行语句，把绑定的名字写进命名空间
        Keyword arguments:
        body -- 语句
        namespace -- 写入的命名空间
        lookup -- 取值函数
        module -- 所在模块名
        prefix -- 在类体里时为类的全名加点，模块顶层为空
        Return arguments:
        无
        """
        for node in body:
            bound: list[tuple[str, object]] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    value = self.module(alias.name)
                    if alias.asname is None:
                        top = alias.name.split(".")[0]
                        bound.append((top, self.module(top)))
                    else:
                        bound.append((alias.asname, value))
            elif isinstance(node, ast.ImportFrom):
                source = self.module(self.absolute(node, module))
                bound += [
                    (alias.asname or alias.name, self.attr(source, alias.name))
                    for alias in node.names
                ]
            elif isinstance(node, ast.ClassDef):
                value = self.make_class(node, lookup, module, prefix)
                bound.append((node.name, value))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                value = self.function(node, lookup, module, prefix)
                bound.append((node.name, value))
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = (
                    node.targets
                    if isinstance(node, ast.Assign)
                    else [node.target]
                )
                if node.value is not None:
                    value = self.evaluate(node.value, lookup)
                    bound += [
                        (t.id, value)
                        for t in targets
                        if isinstance(t, ast.Name)
                    ]
            else:
                for field in ("body", "orelse", "finalbody"):
                    branch = getattr(node, field, [])
                    self.run(branch, namespace, lookup, module, prefix)
                for handler in getattr(node, "handlers", []):
                    self.run(handler.body, namespace, lookup, module, prefix)
            for name, value in bound:
                if not (
                    prefix
                    and name.startswith("__")
                    and name not in KEPT_DUNDERS
                ):
                    namespace[name] = value

    def absolute(self, node: ast.ImportFrom, module: str) -> str:
        """
        from 导入的模块全名，相对导入按所在模块的包换算
        Keyword arguments:
        node -- from 导入语句
        module -- 所在模块名
        Return arguments:
        str -- 模块全名
        """
        if not node.level:
            return node.module or ""
        package = module
        if not self.paths[module].endswith("/__init__.py"):
            package = module.rpartition(".")[0]
        for _ in range(node.level - 1):
            package = package.rpartition(".")[0]
        return f"{package}.{node.module}" if node.module else package


def tests_files() -> list[str]:
    """
    仓库 tests 下全部 .py 的仓库相对路径
    Keyword arguments:
    无
    Return arguments:
    list[str] -- 用 / 分隔的路径
    """
    found = []
    for folder, dirs, files in os.walk(os.path.join(ROOT, "tests")):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        relative = os.path.relpath(folder, ROOT).replace(os.sep, "/")
        found += [
            f"{relative}/{name}" for name in files if name.endswith(".py")
        ]
    return found


def layer_problems(
    layer: str, base: str, files: "Collection[str] | None" = None
) -> list[str]:
    """
    按源码查一层：像 unittest discover 那样找出会载入的测试文件，造出模块，再按 tests.registration 的规则查
    Keyword arguments:
    layer -- 层的目录，相对仓库根目录、以 / 结尾
    base -- 该层基类的全名，如 tests.fast.base.FastTestCase
    files -- tests 下全部 .py 的仓库相对路径，不给时读磁盘；检查自身的测试配合 sources.planted 给出
    Return arguments:
    list[str] -- 问题，每条写明文件、类或函数与改法
    功能描述:
        discover 只进有 __init__.py 的目录，所在目录链缺 __init__.py 的测试文件没有载入。
        有语法错误的文件记作导入出错。
    """
    universe = Universe(tests_files() if files is None else files)
    paths = sorted(
        path
        for path in universe.files
        if path.startswith(layer) and registration.is_test_file(path)
    )
    problems = []
    failed = set()
    loaded = set()
    modules = []
    for path in paths:
        folders = path.split("/")[:-1]
        if not all(
            "/".join(folders[: end + 1]) + "/__init__.py" in universe.files
            for end in range(len(folders))
        ):
            continue
        loaded.add(path)
        name = path[:-3].replace("/", ".")
        module = universe.module(name)
        assert isinstance(module, SourceModule)
        try:
            universe.namespace(module)
        except SyntaxError as error:
            failed.add(name)
            problems.append(
                registration.import_problem(name, f"SyntaxError: {error.msg}")
            )
            continue
        modules.append(module)
    problems += registration.undiscovered(paths, loaded, failed)
    module_name, _, class_name = base.rpartition(".")
    base_class = universe.attr(universe.module(module_name), class_name)
    assert isinstance(base_class, type), base
    return problems + registration.modules_problems(
        modules, base_class, unittest.TestLoader()
    )
