"""
前端导入边界守卫测试：双向用 `ast` 扫描 `Script/`，禁止后端导入 Tk 前端与 Tk 接口，
并限制 `Script/Frontend/Tk/` 仅导入标准库、Tk/PIL、协议层、前端自身及显式白名单模块。
"""

import ast
import sys
from pathlib import Path

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.world import ROOT

FRONTEND = Path("Script/Frontend/Tk")
"""允许导入 Tk 依赖的前端包相对路径。"""
BANNED_PREFIXES = ("tkinter", "_tkinter", "PIL.ImageTk", "Script.Frontend.Tk")
"""游戏后端代码中禁止导入的模块前缀元组。"""
FRONTEND_ALLOWED_PREFIXES = (
    "tkinter",
    "_tkinter",
    "PIL",
    "Script.Frontend.Tk",
    "Script.Protocol",
)
"""Tk 前端允许导入的界面、协议与前端包模块前缀元组。"""
FRONTEND_ALLOWED_HELPER_PREFIXES = (
    "Script.Config.normal_config",
    "Script.Core.game_path_config",
    "Script.Core.image_path_index",
)
"""Tk 前端允许直接导入的轻量配置、路径与图片索引模块前缀元组。"""
FRONTEND_TEMP_DEV_PREFIXES = ("Script.Core.perf_hook",)
"""Tk 前端临时允许导入的开发期性能埋点模块前缀，仅在单进程性能分析模式下使用。"""


def absolute_module(node: ast.ImportFrom, package: str) -> str:
    """
    结合当前文件所属包名解析 `ast.ImportFrom` 节点，将相对导入还原为绝对模块路径

    参数：
    node (ast.ImportFrom) -- 导入语法树节点
    package (str) -- 当前源码文件所在包名，顶层文件为空字符串

    返回值类型：str -- 解析后的模块全名
    """
    if node.level == 0:
        return node.module or ""
    parts = package.split(".") if package else []
    base = parts[: max(len(parts) - node.level + 1, 0)]
    return ".".join([*base, *([node.module] if node.module else [])])


def imported_names(tree: ast.AST, package: str = "") -> list[str]:
    """
    遍历抽象语法树中的导入节点，结合所属包名解析相对导入并返回模块及成员名称列表

    参数：
    tree (ast.AST) -- 待检查的 Python 抽象语法树
    package (str) -- 当前源码文件所在包名，默认为空字符串

    返回值类型：list[str] -- 提取出的导入名称列表
    """
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = absolute_module(node, package)
            names.append(module)
            names.extend(f"{module}.{alias.name}" for alias in node.names)
    return names


def _matches_prefix(name: str, prefixes: tuple[str, ...]) -> bool:
    """判断导入目标名称是否等于或位于给定前缀元组中的任一模块之下。"""
    return any(
        name == prefix or name.startswith(prefix + ".") for prefix in prefixes
    )


def banned(name: str) -> bool:
    """
    判断单条导入名称是否命中禁止前缀

    参数：
    name (str) -- 待检查的导入名称

    返回值类型：bool -- 命中禁用规则时返回 True，否则返回 False
    """
    return _matches_prefix(name, BANNED_PREFIXES)


def frontend_import_targets(tree: ast.AST, package: str = "") -> list[str]:
    """遍历语法树中的导入语句，解析相对导入并返回每条导入指向的完整目标名称列表。"""
    targets: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = absolute_module(node, package)
            targets.extend(
                f"{module}.{alias.name}" if module else alias.name
                for alias in node.names
            )
    return targets


def frontend_allowed(name: str) -> bool:
    """判断 Tk 前端源码中的单条解析后导入目标是否处于允许白名单内。"""
    if name.split(".", 1)[0] in sys.stdlib_module_names:
        return True
    return (
        _matches_prefix(name, FRONTEND_ALLOWED_PREFIXES)
        or _matches_prefix(name, FRONTEND_ALLOWED_HELPER_PREFIXES)
        or _matches_prefix(name, FRONTEND_TEMP_DEV_PREFIXES)
    )


def frontend_violations() -> list[str]:
    """扫描 `Script/Frontend/Tk/` 下全部 `.py` 文件，收集白名单之外的违规导入记录。"""
    found: list[str] = []
    root = Path(ROOT)
    for path in sorted((root / FRONTEND).rglob("*.py")):
        relative = path.relative_to(root)
        package = ".".join(relative.parent.parts)
        found.extend(
            f"{relative.as_posix()}: {name}"
            for name in frontend_import_targets(
                sources.import_tree(relative.as_posix()), package
            )
            if not frontend_allowed(name)
        )
    return found


def game_entry_violations() -> list[str]:
    """扫描顶层前端入口 `game.py` 的导入语句，收集前端白名单之外的违规导入记录。"""
    return [
        f"game.py: {name}"
        for name in frontend_import_targets(sources.import_tree("game.py"), "")
        if not frontend_allowed(name)
    ]


def violations() -> list[str]:
    """
    扫描 `Script/` 下前端包之外的全部 `.py` 文件，收集所有违规导入记录

    参数：无

    返回值类型：list[str] -- 形如 "相对路径: 模块名" 的违规列表
    """
    found = []
    root = Path(ROOT)
    for path in sorted((root / "Script").rglob("*.py")):
        relative = path.relative_to(root)
        if relative.is_relative_to(FRONTEND):
            continue
        package = ".".join(relative.parent.parts)
        found.extend(
            f"{relative.as_posix()}: {name}"
            for name in imported_names(
                sources.import_tree(relative.as_posix()), package
            )
            if banned(name)
        )
    return found


class FrontendBoundaryGuardTest(StaticTestCase):
    """验证游戏后端代码不导入任何 Tk 相关模块，且守卫匹配规则能检出每类禁用导入。"""

    def test_backend_imports_no_tk_module(self) -> None:
        """断言 `Script/` 除 Tk 前端包外的全部源码文件不存在违规导入。"""
        self.assertEqual(violations(), [])

    def test_guard_flags_each_banned_import(self) -> None:
        """用固定源码样本断言 `imported_names` 与 `banned` 准确检出每类禁用导入并放行允许导入。"""
        source = "\n".join(
            (
                "import tkinter.font",
                "from _tkinter import TclError",
                "from PIL import ImageTk",
                "from Script.Frontend.Tk import app",
                "from ..Frontend.Tk import app",
                "from .. import Frontend",
                "from PIL import Image",
                "from Script.Core import io_init",
                "from . import flow_handle",
            )
        )
        flagged = [
            name
            for name in imported_names(ast.parse(source), "Script.Core")
            if banned(name)
        ]
        self.assertEqual(
            flagged,
            [
                "tkinter.font",
                "_tkinter",
                "_tkinter.TclError",
                "PIL.ImageTk",
                "Script.Frontend.Tk",
                "Script.Frontend.Tk.app",
                "Script.Frontend.Tk",
                "Script.Frontend.Tk.app",
            ],
        )

    def test_frontend_imports_only_allowed_modules(self) -> None:
        """断言 `Script/Frontend/Tk/` 下全部源码文件只导入白名单内允许的模块。"""
        self.assertEqual(frontend_violations(), [])

    def test_game_entrypoint_imports_only_allowed_modules(self) -> None:
        """断言顶层前端入口 `game.py` 只导入白名单内允许的轻量模块，且守卫能拦截重型后端导入。"""
        self.assertEqual(game_entry_violations(), [])
        planted = {
            "game.py": (
                b"from Script.Config import game_config\n"
                b"from Script.Kernel import core\n"
            )
        }
        with sources.planted(planted):
            self.assertEqual(
                game_entry_violations(),
                [
                    "game.py: Script.Config.game_config",
                    "game.py: Script.Kernel.core",
                ],
            )

    def test_frontend_guard_flags_banned_backend_imports(self) -> None:
        """用固定源码样本断言前端反向守卫拦截顶层、相对、通配符与函数内后端导入并放行白名单模块。"""
        source = "\n".join(
            (
                "import os",
                "import unicodedata",
                "import tkinter.ttk",
                "from _tkinter import TclError",
                "from PIL import Image",
                "from PIL.ImageTk import PhotoImage",
                "from Script.Protocol import FrontendBootstrap",
                "from Script.Frontend.Tk import screen",
                "from . import fonts",
                "from Script.Config import normal_config",
                "from Script.Core import game_path_config, image_path_index",
                "from Script.Core import perf_hook",
                "from Script.Config import game_config",
                "from Script.Config import *",
                "from Script.Core import constant, get_text, text_handle",
                "from Script.Core import game_type, image_catalog",
                "from ...Core import constant as rel_const",
                "from ...Modules.domains import roster",
                "import Script.UI.Flow",
                "import plugins.working_buffer",
                "def lazy():",
                "    import ctypes",
                "    from Script.Core import image_catalog",
                "    from Script.Kernel import state",
            )
        )
        flagged = [
            name
            for name in frontend_import_targets(
                ast.parse(source), "Script.Frontend.Tk"
            )
            if not frontend_allowed(name)
        ]
        self.assertEqual(
            flagged,
            [
                "Script.Config.game_config",
                "Script.Config.*",
                "Script.Core.constant",
                "Script.Core.get_text",
                "Script.Core.text_handle",
                "Script.Core.game_type",
                "Script.Core.image_catalog",
                "Script.Core.constant",
                "Script.Modules.domains.roster",
                "Script.UI.Flow",
                "plugins.working_buffer",
                "Script.Core.image_catalog",
                "Script.Kernel.state",
            ],
        )
