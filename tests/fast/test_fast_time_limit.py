# -*- coding: UTF-8 -*-
"""
快速层单测试 1 秒耗时上限的单元测试
====================================
把仓库真实的 tests/conftest.py、tests/fast/conftest.py 与
tests/fast/time_limit.py 复制到临时工作区，用轻量 pytest 子进程验证耗时上限、
阶段拆分、失败保真、目录隔离、pytest 原生 subtests、coverage 采样暂缓默认上限，
以及子进程编码与参数隔离。
"""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.fast import time_limit
from tests.fast.base import FastTestCase
from tests.fast.pytest_workspace import (
    COV_START_HEADER,
    HAS_COVERAGE,
    HAS_PYTEST,
    build_workspace,
    extract_breakdown,
    run_pytest,
)
from tests.world import SEED


@unittest.skipUnless(HAS_PYTEST, "未安装 pytest")
class FastTimeLimitTest(FastTestCase):
    """验证快速层耗时上限、阶段拆分、失败保真、目录隔离与 coverage 兼容。"""

    def run_synthetic(
        self,
        files: dict[str, str],
        args: list[str],
        *,
        limit: str | None = "0.05",
        from_fast_dir: bool = False,
        hash_seed: str | None = str(SEED),
    ) -> tuple[int, str, Path]:
        """
        创建临时合成工作区并执行 pytest，返回退出码、完整输出文本与工作区根目录。
        Keyword arguments:
        files -- dict[str, str]，写入工作区的测试文件映射
        args -- list[str]，传给 pytest 的参数列表
        limit -- str | None，ERARK_FAST_TEST_LIMIT_S 覆盖值
        from_fast_dir -- bool，True 时在 tests/fast 子目录运行，否则在根目录运行
        hash_seed -- str | None，子进程 PYTHONHASHSEED 值，None 表示不设置
        Return arguments:
        tuple[int, str, Path] -- (退出码, stdout 与 stderr 拼接文本, 工作区根目录)
        """
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        build_workspace(root, files)
        cwd = root / "tests" / "fast" if from_fast_dir else root
        result = run_pytest(cwd, args, limit=limit, hash_seed=hash_seed)
        return result.returncode, result.stdout + "\n" + result.stderr, root

    def test_under_limit_and_non_fast_dir_pass(self) -> None:
        """未超限的快速层测试通过，且同一会话中其他目录超过快速层上限的测试不受影响。"""
        files = {
            "tests/fast/test_ok.py": (
                "import unittest\nclass FastOk(unittest.TestCase):\n"
                "    def test_quick(self): self.assertEqual(1 + 1, 2)\n"
            ),
            "tests/other/test_outside.py": (
                "import time, unittest\nclass OutsideCase(unittest.TestCase):\n"
                "    def test_slow_outside_fast(self): time.sleep(0.065)\n"
            ),
        }
        code, out, _ = self.run_synthetic(
            files,
            [
                "-v",
                "--rootdir=.",
                "tests/fast/test_ok.py",
                "tests/other/test_outside.py",
            ],
        )
        self.assertEqual(code, 0, out)
        self.assertIn("FastOk::test_quick PASSED", out)
        self.assertIn("OutsideCase::test_slow_outside_fast PASSED", out)

    def test_setup_cap_charged_once_per_class(self) -> None:
        """setUpClass 超限时仅首条测试在 teardown 报超时并给出 setup 明细，同类后续测试不重复计费。"""
        src = (
            "import time, unittest\nclass SlowSetupCase(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls): time.sleep(0.065)\n"
            "    def test_a_first(self): self.assertTrue(True)\n"
            "    def test_b_second(self): self.assertTrue(True)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_setup_cap.py": src},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_setup_cap.py"],
        )
        self.assertEqual(code, 1, out)
        self.assertIn("SlowSetupCase::test_b_second PASSED", out)
        self.assertNotIn(
            "ERROR tests/fast/test_setup_cap.py::SlowSetupCase::test_b_second",
            out,
        )
        self.assertIn(
            "ERROR tests/fast/test_setup_cap.py::SlowSetupCase::test_a_first",
            out,
        )
        self.assertIn("tests/slow/", out)
        parts = extract_breakdown(out)
        self.assertGreater(parts["setup"], 0.05)
        self.assertGreater(parts["total"], parts["limit"])

    def test_call_cap_reports_breakdown_even_if_env_cleared(self) -> None:
        """call 阶段超限时报告总耗时与三阶段明细，且测试中途删除环境变量不能绕过上限。"""
        src = (
            "import os, time, unittest\nclass SlowCallCase(unittest.TestCase):\n"
            "    def test_slow_call(self):\n"
            '        os.environ.pop("ERARK_FAST_TEST_LIMIT_S", None)\n'
            "        time.sleep(0.065)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_call_cap.py": src},
            [
                "-v",
                "-rfEs",
                "--rootdir=.",
                "tests/fast/test_call_cap.py::SlowCallCase::test_slow_call",
            ],
        )
        self.assertEqual(code, 1, out)
        self.assertIn("tests/slow/", out)
        parts = extract_breakdown(out)
        self.assertGreater(parts["call"], 0.05)
        self.assertGreater(parts["total"], parts["limit"])

    def test_teardown_cap_reports_breakdown(self) -> None:
        """teardown 阶段超限时报告总耗时与 teardown 阶段明细。"""
        src = (
            "import time, unittest\nclass SlowTdCase(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def tearDownClass(cls): time.sleep(0.065)\n"
            "    def test_fast_body(self): self.assertTrue(True)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_teardown_cap.py": src},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_teardown_cap.py"],
        )
        self.assertEqual(code, 1, out)
        self.assertIn("tests/slow/", out)
        parts = extract_breakdown(out)
        self.assertGreater(parts["teardown"], 0.05)
        self.assertGreater(parts["total"], parts["limit"])

    def test_combined_phases_cap_reports_breakdown(self) -> None:
        """三阶段单项均低于上限但合计超过上限时仍触发超时失败。"""
        src = (
            "import time, unittest\nclass CombinedCase(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls): time.sleep(0.035)\n"
            "    @classmethod\n    def tearDownClass(cls): time.sleep(0.035)\n"
            "    def test_combined(self): time.sleep(0.035)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_combined.py": src},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_combined.py"],
            limit="0.08",
        )
        self.assertEqual(code, 1, out)
        parts = extract_breakdown(out)
        self.assertLess(parts["setup"], 0.08)
        self.assertLess(parts["call"], 0.08)
        self.assertLess(parts["teardown"], 0.08)
        self.assertGreater(parts["total"], 0.08)

    def test_failed_assertion_and_subtest_not_masked(self) -> None:
        """测试在 call 或 subTest 已断言失败时，即使超限也保留真实断言失败而非 teardown 超时。"""
        src = (
            "import time, unittest\nclass RealFailCase(unittest.TestCase):\n"
            "    def test_slow_assert(self):\n"
            '        time.sleep(0.05); self.assertEqual(1, 2, "REAL_ASSERT")\n'
            "    def test_slow_subtest(self):\n"
            '        with self.subTest(case="slow"):\n'
            '            time.sleep(0.05); self.assertEqual(1, 2, "REAL_SUB")\n'
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_fail_keep.py": src},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_fail_keep.py"],
            limit="0.03",
        )
        self.assertEqual(code, 1, out)
        self.assertIn("REAL_ASSERT", out)
        self.assertIn("REAL_SUB", out)
        self.assertNotIn("快速层测试超时", out)
        self.assertNotIn("ERROR at teardown", out)

    def test_failed_setup_not_masked(self) -> None:
        """setup 阶段本身已抛错失败时，即使超限也不追加 teardown 超时错误。"""
        src = (
            "import time, unittest\nclass SetupFailCase(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls):\n"
            '        time.sleep(0.05); raise RuntimeError("REAL_SETUP_FAIL")\n'
            "    def test_never_runs(self): self.assertTrue(True)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_setup_fail.py": src},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_setup_fail.py"],
            limit="0.03",
        )
        self.assertEqual(code, 1, out)
        self.assertIn("REAL_SETUP_FAIL", out)
        self.assertNotIn("快速层测试超时", out)
        self.assertNotIn("ERROR at teardown", out)

    def test_helper_forces_utf8_and_strips_inherited_addopts(self) -> None:
        """子进程辅助函数强制 UTF-8 标准输出并清除继承的 PYTEST_ADDOPTS。"""
        polluted = {
            "PYTEST_ADDOPTS": "-q --tb=no",
            "PYTHONIOENCODING": "ascii",
            "PYTHONUTF8": "0",
        }
        src = (
            "import time, unittest\nclass EnvIsoCase(unittest.TestCase):\n"
            "    def test_slow_utf8(self): time.sleep(0.065)\n"
        )
        with mock.patch.dict(os.environ, polluted):
            code, out, _ = self.run_synthetic(
                {"tests/fast/test_env_iso.py": src},
                ["-v", "-rfEs", "tests/fast/test_env_iso.py"],
            )
        self.assertEqual(code, 1, out)
        self.assertIn("EnvIsoCase::test_slow_utf8 PASSED", out)
        self.assertGreater(extract_breakdown(out)["call"], 0.05)

    @unittest.skipUnless(HAS_COVERAGE, "未安装 coverage")
    def test_coverage_tracing_suspends_default_cap(self) -> None:
        """coverage 采样期间未显式设置上限时暂缓超时判定，避免采样开销导致误报。"""
        src = (
            COV_START_HEADER
            + "from tests.fast import conftest, time_limit\n"
            + "def test_under_cov(request):\n"
            + "    assert time_limit.coverage_tracing_active()\n"
            + "    request.config.stash[conftest.LIMIT_KEY] = (\n"
            + "        time_limit.LimitConfig(0.02, explicit=False)\n"
            + "    )\n"
            + "    time.sleep(0.045)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_cov_default.py": src},
            ["-v", "tests/fast/test_cov_default.py"],
            limit=None,
        )
        self.assertEqual(code, 0, out)
        self.assertIn("test_under_cov PASSED", out)

    @unittest.skipUnless(HAS_COVERAGE, "未安装 coverage")
    def test_coverage_tracing_respects_explicit_limit(self) -> None:
        """coverage 采样期间显式设置 ERARK_FAST_TEST_LIMIT_S 仍强制执行超时判定。"""
        src = (
            COV_START_HEADER
            + "import unittest\nclass CovExpCase(unittest.TestCase):\n"
            + "    def test_slow_explicit(self): time.sleep(0.045)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_cov_explicit.py": src},
            ["-v", "-rfEs", "tests/fast/test_cov_explicit.py"],
            limit="0.02",
        )
        self.assertEqual(code, 1, out)
        self.assertGreater(extract_breakdown(out)["call"], 0.02)

    def test_default_limit_and_invalid_env_rejected(self) -> None:
        """默认上限严格为 1.0 秒，非法环境变量值由 parse_limit 与快速层配置阶段拒绝。"""
        self.assertEqual(time_limit.DEFAULT_LIMIT_SECONDS, 1.0)
        self.assertEqual(time_limit.parse_limit(None), 1.0)
        self.assertEqual(time_limit.parse_limit("  "), 1.0)
        self.assertEqual(time_limit.parse_limit("0.25"), 0.25)
        for bad in ("0", "-0.5", "nan", "inf", "abc"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                time_limit.parse_limit(bad)
        src = (
            "import unittest\nclass BadEnvCase(unittest.TestCase):\n"
            "    def test_noop(self): self.assertTrue(True)\n"
        )
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_bad_env.py": src},
            ["--rootdir=.", "tests/fast/test_bad_env.py"],
            limit="0",
        )
        self.assertEqual(code, 4, out)
        self.assertIn(time_limit.LIMIT_ENV, out)

    def test_clocked_records_phase_normally_and_on_error(self) -> None:
        """clocked 在正常返回与抛错时都只写入对应阶段耗时，不改动其他字段。"""
        timing = time_limit.ItemTiming()
        with mock.patch.object(
            time_limit.time, "perf_counter", side_effect=[1.0, 1.25, 2.0, 2.75]
        ):
            with time_limit.clocked(timing, "setup"):
                pass
            with (
                self.assertRaisesRegex(RuntimeError, "boom"),
                time_limit.clocked(timing, "call"),
            ):
                raise RuntimeError("boom")
        self.assertAlmostEqual(timing.setup, 0.25)
        self.assertAlmostEqual(timing.call, 0.75)
        self.assertEqual(timing.teardown, 0.0)
        self.assertAlmostEqual(timing.total, 1.0)

    def test_invalid_env_ignored_outside_fast_dir(self) -> None:
        """仅运行 tests/fast 以外的目录时，非法耗时上限不报错且不导入 tests.fast。"""
        src = (
            "import sys, unittest\nclass OutCase(unittest.TestCase):\n"
            "    def test_out(self):\n"
            '        self.assertNotIn("tests.fast", sys.modules)\n'
        )
        code, out, root = self.run_synthetic(
            {"tests/other/test_outside.py": src},
            ["-q", "tests/other/test_outside.py"],
            limit="abc",
        )
        self.assertEqual(code, 0, out)
        self.assertFalse((root / "boot.log").exists())

    def _native_subtest_src(self, teardown_body: str) -> str:
        """
        构造同时在 call 与 fixture teardown 使用 pytest 原生 subtests 的慢测源码。
        Keyword arguments:
        teardown_body -- str，fixture teardown 中 subtests.test 块内的执行语句
        Return arguments:
        str -- 合成测试模块的 Python 源码文本
        """
        return (
            "import time, pytest\n"
            "@pytest.fixture\n"
            "def late(subtests):\n"
            "    yield\n"
            "    with subtests.test(msg='teardown-sub'):\n"
            f"        {teardown_body}\n"
            "def test_slow_call(late, subtests):\n"
            "    with subtests.test(msg='call-sub'):\n"
            "        pass\n"
            "    time.sleep(0.065)\n"
        )

    def test_native_subtests_in_teardown_keep_call_duration(self) -> None:
        """fixture teardown 中的 pytest 原生 subtests 不会覆写 call 耗时，超限仍报超时。"""
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_native.py": self._native_subtest_src("pass")},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_native.py"],
        )
        self.assertEqual(code, 1, out)
        self.assertGreater(extract_breakdown(out)["call"], 0.05)

    def test_native_subtests_failure_in_teardown_not_masked(self) -> None:
        """fixture teardown 中原生 subtests 失败时保留真实失败，不追加超时错误。"""
        src = self._native_subtest_src("assert 1 == 2, 'REAL_NATIVE_SUB'")
        code, out, _ = self.run_synthetic(
            {"tests/fast/test_native_fail.py": src},
            ["-v", "-rfEs", "--rootdir=.", "tests/fast/test_native_fail.py"],
        )
        self.assertEqual(code, 1, out)
        self.assertIn("REAL_NATIVE_SUB", out)
        self.assertNotIn("快速层测试超时", out)

    def test_mixed_directory_enforces_cap_only_in_fast_dir(self) -> None:
        """混合目录同时跑快速层与外部慢测时，仅快速层超限失败，外部慢测照常通过。"""
        files = {
            "tests/fast/test_slow_fast.py": (
                "import time, unittest\nclass SlowFast(unittest.TestCase):\n"
                "    def test_slow_in_fast(self): time.sleep(0.065)\n"
            ),
            "tests/other/test_slow_outside.py": (
                "import time, unittest\nclass SlowOut(unittest.TestCase):\n"
                "    def test_slow_outside(self): time.sleep(0.065)\n"
            ),
        }
        code, out, _ = self.run_synthetic(
            files,
            [
                "-v",
                "-rfEs",
                "--rootdir=.",
                "tests/fast/test_slow_fast.py",
                "tests/other/test_slow_outside.py",
            ],
        )
        self.assertEqual(code, 1, out)
        self.assertIn("SlowOut::test_slow_outside PASSED", out)
        self.assertIn(
            "ERROR tests/fast/test_slow_fast.py::SlowFast::test_slow_in_fast",
            out,
        )
        self.assertGreater(extract_breakdown(out)["call"], 0.05)
