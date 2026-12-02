# -*- coding: UTF-8 -*-
"""
玩法结算层的面板导入边界
========================
检查 Script/Modules/gameplay_resolution 目录不导入面板模块。
panel_imports 也供医疗系统包的同类检查使用。
"""

import ast
from importlib.util import resolve_name
from pathlib import PurePosixPath

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.ui_boundary import ROOT

PACKAGE = "Script/Modules/gameplay_resolution"
""" 禁止导入面板模块的后端目录相对路径。 """


def panel_imports(tree: ast.Module, path: str) -> list[str]:
    """
    在源码语法树的导入语句里，找出名称中含有以 _panel 结尾的段的模块或成员。
    Keyword arguments:
    tree -- ast.Module，待检查的源码语法树
    path -- str，文件相对仓库根目录的 POSIX 路径，用于展开相对导入
    Return arguments:
    list[str] -- 名称中含有以 _panel 结尾的段的导入模块或成员完整名称列表
    """
    package = ".".join(PurePosixPath(path).parent.parts)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        else:
            continue
        found.extend(
            name
            for name in names
            if any(part.endswith("_panel") for part in name.split("."))
        )
    return found


class PanelImportBoundaryTest(StaticTestCase):
    """验证 Script/Modules/gameplay_resolution 目录不导入面板模块。"""

    def test_no_panel_imports(self) -> None:
        """验证 Script/Modules/gameplay_resolution 下的每个 Python 文件都不导入含 _panel 结尾段的模块或成员。"""
        for path in sorted((ROOT / PACKAGE).rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            with self.subTest(path=relative):
                self.assertEqual(
                    panel_imports(sources.import_tree(relative), relative), []
                )

    def test_checker_finds_panel_imports(self) -> None:
        """验证 panel_imports 能识别绝对导入、相对导入、函数内导入与同句多名称导入，并忽略非 _panel 结尾的名称。"""
        path = f"{PACKAGE}/npc_starters.py"
        source = "\n".join(
            (
                "import Script.UI.Panel.hidden_sex_panel",
                "from ...UI.Panel import sex_be_discovered_panel",
                "from Script.UI.Panel import handle, condom_panel",
                "def f():",
                "    from Script.UI.Panel.see_panel import x",
                "from . import panel_starters",
            )
        )
        self.assertEqual(
            panel_imports(ast.parse(source), path),
            [
                "Script.UI.Panel.hidden_sex_panel",
                "Script.UI.Panel.sex_be_discovered_panel",
                "Script.UI.Panel.condom_panel",
                "Script.UI.Panel.see_panel",
                "Script.UI.Panel.see_panel.x",
            ],
        )
