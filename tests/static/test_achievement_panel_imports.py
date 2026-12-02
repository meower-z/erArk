# -*- coding: UTF-8 -*-
"""
成就面板的导入边界
==================
通过语法树检查 Script 下除 Script/UI/ 与 Script/Modules/tk_ui/callbacks.py 外的源码
不导入成就面板（achievement_panel）。
"""

import ast
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.world import ROOT

PANEL = "Script.UI.Panel.achievement_panel"
""" 禁止后端调用方导入的成就面板模块全名 """
SKIPPED = ("Script/UI/", "Script/Modules/tk_ui/callbacks.py")
""" 边界检查跳过的目录与回调文件路径前缀 """


def panel_imports(tree: ast.Module, path: str) -> list[int]:
    """
    在源码语法树里找出导入 PANEL 或其成员的语句行号。
    Keyword arguments:
    tree -- ast.Module，待检查的源码语法树
    path -- str，文件的仓库相对路径，用于解析相对导入
    Return arguments:
    list[int] -- 升序排列的命中导入语句行号列表
    """
    package = ".".join(PurePosixPath(path).parent.parts)
    found: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names = [base] + [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        if any(name == PANEL or name.startswith(PANEL + ".") for name in names):
            found.append(node.lineno)
    return sorted(found)


def violations() -> list[str]:
    """
    扫描 Script 下除 SKIPPED 外的 .py 文件，收集命中 PANEL 的导入位置。
    Keyword arguments:
    无
    Return arguments:
    list[str] -- 形如 "相对路径:行号" 的违规导入列表
    """
    found: list[str] = []
    for path in sorted((Path(ROOT) / "Script").rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative.startswith(SKIPPED):
            continue
        found.extend(
            f"{relative}:{line}"
            for line in panel_imports(sources.import_tree(relative), relative)
        )
    return found


class PanelImportBoundaryTest(StaticTestCase):
    """验证 Script 下界面目录与 Tk 回调以外的代码不导入成就面板"""

    def test_game_code_outside_ui_imports_no_panel(self) -> None:
        """断言 Script 下除 SKIPPED 外的源码不含导入 PANEL 的语句"""
        self.assertEqual(violations(), [])

    def test_checker_resolves_absolute_and_relative_imports(self) -> None:
        """验证 panel_imports 能检出绝对导入、相对导入与函数内导入，且不误报其他模块或相近前缀"""
        settle = "Script/Settle/sample.py"
        medical = "Script/System/Medical_System/sample.py"
        cases = (
            ("from Script.UI.Panel import achievement_panel", settle, True),
            ("import Script.UI.Panel.achievement_panel", settle, True),
            ("from Script.UI.Panel.achievement_panel import x", settle, True),
            ("from ..UI.Panel import achievement_panel", settle, True),
            ("from ..UI.Panel.achievement_panel import x", settle, True),
            ("from ...UI.Panel import draw, achievement_panel", medical, True),
            (
                "def f():\n    from ..UI.Panel import achievement_panel",
                settle,
                True,
            ),
            ("from . import achievement_panel", "Script/UI/Panel/a.py", True),
            ("from ..UI.Panel import achievement_panel", medical, False),
            (
                "from Script.UI.Panel import achievement_panel_extra",
                settle,
                False,
            ),
            ("from ..UI.Panel import ejaculation_panel", settle, False),
            ("from Script.Modules.gameplay_resolution import x", settle, False),
        )
        self.assertEqual(
            [
                bool(panel_imports(ast.parse(source), path))
                for source, path, _hit in cases
            ],
            [hit for _source, _path, hit in cases],
        )
