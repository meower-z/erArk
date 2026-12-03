# -*- coding: UTF-8 -*-
"""
无头函数级单元测试模板端到端回归测试
====================================
将 tools/verify/headless_unit_template.py 拷贝至检出目录外的临时目录后，
以仓库根目录为工作目录在子进程中直接执行，锁定其基于 MinimalWorld 全量配置的
端到端断言（含口上已编译进 Character_Talk 与零失败汇总）在 CI 中持续通过。
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from tests.slow.base import ChildProcessTestCase
from tests.world import ROOT

TEMPLATE_PATH = Path(ROOT) / "tools" / "verify" / "headless_unit_template.py"
""" 无头函数级单元测试模板文件路径 """


class HeadlessUnitTemplateTest(ChildProcessTestCase):
    """验证 tools/verify/headless_unit_template.py 拷贝到临时目录后可端到端运行通过。"""

    def test_headless_unit_template_runs_end_to_end(self) -> None:
        """
        将无头单元测试模板拷贝至临时目录并在子进程中以仓库根目录运行，
        断言退出码为 0、口上已编译进 Character_Talk 且汇总显示 FAIL=0。
        Keyword arguments:
        无
        Return arguments:
        无
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            script_path = Path(tmp_dir) / "headless_unit_template.py"
            shutil.copy2(TEMPLATE_PATH, script_path)
            proc = subprocess.run(
                [sys.executable, "-u", str(script_path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env={
                    **os.environ,
                    "PYTHONUTF8": "1",
                    "PYTHONIOENCODING": "utf-8",
                },
                timeout=300,
                check=False,
            )
        self.assertEqual(
            proc.returncode,
            0,
            f"无头单元测试模板退出码异常（{proc.returncode}）：\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        self.assertIn("[OK] 口上已编译进 Character_Talk", proc.stdout)
        self.assertIn("FAIL=0", proc.stdout)
