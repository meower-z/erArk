# -*- coding: UTF-8 -*-
"""
静态层共用的源码缓存
====================
检查经 source 读文件的字节，经 tree 取文件的语法树，经 import_tree 取只含导入语句的树。
三者都按仓库相对路径缓存，每个文件在一个进程里只读一次、只解析一次、只为导入遍历一次，各项检查共用。
树是共用的，检查只读，不改动它。
调用方写 sources.tree(...)，不把函数导入到自己的命名空间，planted 才能替换它们。
"""

import ast
import contextlib
import functools
import gc
from pathlib import Path
import sys
from typing import TYPE_CHECKING
from unittest import mock

from tests.world import ROOT

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping


@functools.cache
def source(relative: str) -> bytes:
    """
    文件的字节内容
    Keyword arguments:
    relative -- 仓库相对路径，用 / 分隔
    Return arguments:
    bytes -- 文件内容
    """
    return (Path(ROOT) / relative).read_bytes()


@functools.cache
def tree(relative: str) -> ast.Module:
    """
    Python 文件的语法树，按字节解析（编码声明与 BOM 由解析器处理）
    Keyword arguments:
    relative -- 仓库相对路径，用 / 分隔
    Return arguments:
    ast.Module -- 语法树，各检查共用，不可改动
    功能描述:
        缓存的树一直留到进程结束。解析后冻结进程里现有的对象（gc.freeze），
        循环垃圾回收就不再一遍遍扫描这几十万个节点：整棵 Script 的解析时间约减半，退出时也不再逐个回收它们。
    """
    parsed = ast.parse(source(relative), relative)
    gc.freeze()
    return parsed


@functools.cache
def import_tree(relative: str) -> ast.Module:
    """
    只含 Python 文件全部导入语句的模块树：函数、类与分支里的导入也在内，行号不变。
    只看导入的检查遍历它，不必再遍历整棵树
    Keyword arguments:
    relative -- 仓库相对路径，用 / 分隔
    Return arguments:
    ast.Module -- body 为文件里全部 Import 与 ImportFrom 节点的模块树，各检查共用，不可改动
    """
    return imports_only(tree(relative))


def imports_only(module: ast.Module) -> ast.Module:
    """
    把一棵语法树里的导入语句收进一棵新模块树，按 ast.walk 的顺序
    Keyword arguments:
    module -- 语法树
    Return arguments:
    ast.Module -- body 为其中全部 Import 与 ImportFrom 节点的模块树
    """
    body: list[ast.stmt] = [
        node
        for node in ast.walk(module)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    return ast.Module(body=body, type_ignores=[])


@contextlib.contextmanager
def planted(files: "Mapping[str, bytes]") -> "Generator[None]":
    """
    在 with 块里让 source、tree 与 import_tree 读 files 给的内容，不在其中的文件读作空文件；检查自身的测试用
    Keyword arguments:
    files -- 仓库相对路径到源码字节的映射
    Return arguments:
    Generator[None] -- 上下文管理器，退出时恢复缓存版本
    """

    def fake(relative: str) -> bytes:
        """
        files 里的内容，不在其中时为空
        Keyword arguments:
        relative -- 仓库相对路径
        Return arguments:
        bytes -- 源码字节
        """
        return files.get(relative, b"")

    def parsed(relative: str) -> ast.Module:
        """
        files 里内容的语法树
        Keyword arguments:
        relative -- 仓库相对路径
        Return arguments:
        ast.Module -- 语法树
        """
        return ast.parse(fake(relative), relative)

    module = sys.modules[__name__]
    with (
        mock.patch.object(module, "source", fake),
        mock.patch.object(module, "tree", parsed),
        mock.patch.object(
            module,
            "import_tree",
            lambda relative: imports_only(parsed(relative)),
        ),
    ):
        yield
