# -*- coding: UTF-8 -*-
"""
测试进程的 OpenBLAS 线程数
==========================
导入 tests 包的进程没有设 OPENBLAS_NUM_THREADS 时设为 1，设了时保留原值，子进程继承它。
"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

SHOW = "import os, tests; print(os.environ['OPENBLAS_NUM_THREADS'])"
""" 子进程脚本：导入 tests 包后打印 OPENBLAS_NUM_THREADS """


class OpenBlasThreadsTest(FastTestCase):
    """导入 tests 包时 OPENBLAS_NUM_THREADS 的默认值"""

    def test_single_thread_unless_set(self) -> None:
        """没设时子进程读到 1，设成 3 时读到 3"""
        for given, expected in ((None, "1"), ("3", "3")):
            env = dict(os.environ)
            env.pop("OPENBLAS_NUM_THREADS", None)
            if given is not None:
                env["OPENBLAS_NUM_THREADS"] = given
            with self.subTest(given=given):
                result = subprocess.run(
                    [sys.executable, "-c", SHOW],
                    cwd=ROOT,
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                self.assertEqual(result.stdout.strip(), expected)
