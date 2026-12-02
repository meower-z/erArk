# -*- coding: UTF-8 -*-
"""
医疗系统包的面板导入边界
========================
通过语法树检查 Script/System/Medical_System 顶层各 .py 文件。
检查断言这些文件不导入名称段以 _panel 结尾的模块或成员。
"""

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.static.test_gameplay_resolution_panel_imports import panel_imports
from tests.ui_boundary import ROOT

MEDICAL_DIR = "Script/System/Medical_System"
""" 医疗系统包的仓库相对目录路径 """


class PackageSourceBoundaryTest(StaticTestCase):
    """通过语法树验证医疗系统包顶层 .py 文件不导入名称段以 _panel 结尾的模块或成员。"""

    def test_non_panel_modules_skip_panels(self) -> None:
        """验证医疗系统包顶层 .py 文件（含 __init__.py）的 panel_imports 返回空列表。"""
        checked = [
            path.relative_to(ROOT).as_posix()
            for path in sorted((ROOT / MEDICAL_DIR).glob("*.py"))
        ]
        self.assertIn(f"{MEDICAL_DIR}/__init__.py", checked)
        for relative in checked:
            with self.subTest(path=relative):
                self.assertEqual(
                    panel_imports(sources.import_tree(relative), relative), []
                )
