"""前提链导入测试：新子进程只导入数值工具与前提包时不载入 numpy。"""

import json
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

IMPORT_CHAIN = """
import json
import sys

import Script.Core.value_handle

after_value = "numpy" in sys.modules
import Script.Design.handle_premise

print(json.dumps([after_value, "numpy" in sys.modules]))
"""
"""依次导入 `value_handle` 与 `handle_premise`，各报一次 numpy 是否已载入的子进程脚本。"""


class PremiseImportNoNumpyTest(FastTestCase):
    """验证前提链的子进程不为 numpy 付出启动开销。"""

    def test_value_handle_and_premise_skip_numpy(self) -> None:
        """运行子进程脚本 `IMPORT_CHAIN`，断言两步导入后 numpy 都未载入。"""
        result = subprocess.run(
            [sys.executable, "-c", IMPORT_CHAIN],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(report, [False, False])
