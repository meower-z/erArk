# -*- coding: UTF-8 -*-
"""
OpenBLAS 线程数默认环境变量的子进程测试
======================================
导入 tests 包时未设置 OPENBLAS_NUM_THREADS 则默认设为 "1"，显式设置时原样保留。
单独建文件以与参与变异测试的 test_world.py 分离。
"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

PROBE = "import os, tests; print(os.environ.get('OPENBLAS_NUM_THREADS', ''))"
""" 在独立子进程中导入 tests 后打印 OPENBLAS_NUM_THREADS 的探测代码 """


class OpenBlasEnvTest(FastTestCase):
    """验证导入 tests 包对 OPENBLAS_NUM_THREADS 默认设置与显式覆盖的行为"""

    def probe(self, value: str | None) -> str:
        """
        在指定 OPENBLAS_NUM_THREADS 初始环境下启动子进程导入 tests 并返回其取值
        Keyword arguments:
        value -- str | None，None 时从子进程环境移除该变量，否则设为给定字符串
        Return arguments:
        str -- 子进程导入 tests 后读到的 OPENBLAS_NUM_THREADS 值
        """
        env = dict(os.environ)
        if value is None:
            env.pop("OPENBLAS_NUM_THREADS", None)
        else:
            env["OPENBLAS_NUM_THREADS"] = value
        result = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        return result.stdout.strip()

    def test_defaults_to_one_when_unset(self) -> None:
        """未设置 OPENBLAS_NUM_THREADS 时，导入 tests 后默认设为 1"""
        self.assertEqual(self.probe(None), "1")

    def test_preserves_explicit_value(self) -> None:
        """显式设置 OPENBLAS_NUM_THREADS 时，导入 tests 后保持原值不变"""
        self.assertEqual(self.probe("3"), "3")
