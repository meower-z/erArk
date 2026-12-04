# -*- coding: UTF-8 -*-
"""
后端界面边界的导入规则
======================
BANNED 列出后端不能导入的界面、输入输出与 Tk 模块；banned_imports 在一份源码里找出这样的导入。
静态层的 tests/static/test_backend_ui_boundary_guard.py 用它扫描后端目录，快速层的测试用它检查单个模块。
本模块只导入标准库与 tests.world，两层都能导入。
"""

import ast
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath

from tests import world

ROOT = Path(world.ROOT)
""" 仓库根目录路径 """
BANNED = (
    "Script.UI",
    "Script.Core.flow_handle",
    "Script.Core.io_init",
    "Script.Core.io_style",
    "Script.Core.py_cmd",
    "Script.Frontend",
    "Script.Modules.tk_ui",
    "tkinter",
    "_tkinter",
    "PIL.ImageTk",
)
""" 禁止后端目录导入的界面、输入输出与 Tk（窗口、事件、图像、适配）模块（含子模块） """


def _reported(name: str) -> bool:
    return any(name == root or name.startswith(root + ".") for root in BANNED)


def banned_imports(
    code: str | bytes | ast.Module, path: str
) -> list[tuple[int, str]]:
    """
    找出源码里命中 BANNED 的导入语句。
    Keyword arguments:
    code -- 待检查的 Python 源码，或已解析的语法树
    path -- 文件的仓库相对路径，用于解析相对导入
    Return arguments:
    list -- 排序后的 (行号, 首个报出的解析后模块全名) 列表，每条语句至多一项
    """
    package = ".".join(PurePosixPath(path).parent.parts)
    tree = code if isinstance(code, ast.Module) else ast.parse(code)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names = [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        hits = [name for name in names if _reported(name)]
        if hits:
            found.append((node.lineno, hits[0]))
    return sorted(found)
