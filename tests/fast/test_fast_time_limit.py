# -*- coding: UTF-8 -*-
"""
快速层单测试 1 秒耗时上限的单元测试
====================================
把仓库真实的 tests/conftest.py 与 tests/fast_time_limit.py 复制到临时工作区，
用轻量 pytest 子进程验证耗时上限、阶段拆分、失败保真、目录隔离、根级 conftest
重执行不提前导入 tests.fast、coverage 采样暂缓默认上限，以及子进程编码与参数隔离。
"""

import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import fast_time_limit
from tests.fast.base import FastTestCase
from tests.world import ROOT, SEED

HAS_PYTEST = importlib.util.find_spec("pytest") is not None
"""当前解释器环境是否已安装 pytest。"""
HAS_COVERAGE = importlib.util.find_spec("coverage") is not None
"""当前解释器环境是否已安装 coverage。"""
TESTS_ROOT = Path(ROOT) / "tests"
"""仓库中真实的 tests 目录路径。"""
TIME_LIMIT_SOURCE = TESTS_ROOT / "fast_time_limit.py"
"""仓库中真实的快速层耗时上限辅助模块路径。"""
PYPROJECT_TEXT = '[tool.pytest.ini_options]\npython_files = ["test_*.py"]\n'
"""临时工作区复用的最小 pytest 配置，与仓库 pyproject.toml 一致。"""
BREAKDOWN_PATTERN = re.compile(
    r"快速层测试超时：总耗时 (?P<total>\d+\.\d+)s > 上限 (?P<limit>\d+\.\d+)s"
    r"（setup=(?P<setup>\d+\.\d+)s，call=(?P<call>\d+\.\d+)s，"
    r"teardown=(?P<teardown>\d+\.\d+)s）"
)
"""匹配快速层超时报错首行中总耗时、上限与三阶段明细的正则表达式。"""
CHDIR_FAST_INIT = (
    "import os\n"
    "from pathlib import Path\n"
    "ROOT = Path(__file__).resolve().parents[2]\n"
    "with (ROOT / 'boot.log').open('a', encoding='utf-8') as f:\n"
    "    f.write(f\"{os.getpid()}:{os.environ.get('PYTHONHASHSEED')}\\n\")\n"
    "os.chdir(ROOT)\n"
)
"""模拟 tests.fast 导入时记录进程/哈希种子并切换工作目录到仓库根目录的桩代码。"""
COV_START_HEADER = (
    "import atexit, coverage, time\n"
    "_cov = coverage.Coverage("
    "data_file=None, config_file=False, include=[__file__])\n"
    "_cov.start()\n"
    "atexit.register(_cov.stop)\n"
)
"""在合成测试模块内启动内存 coverage 采样并在退出时停止的通用头部。"""


def build_workspace(root: Path, files: dict[str, str]) -> None:
    """
    在临时目录构建带 pyproject.toml、真实根级 conftest 与测试文件的合成工作区。
    Keyword arguments:
    root -- Path，临时工作区根目录
    files -- dict[str, str]，相对 root 的测试文件路径到源码文本的映射
    Return arguments:
    None -- 无返回值
    """
    (root / "pyproject.toml").write_text(PYPROJECT_TEXT, encoding="utf-8")
    defaults = {
        "tests/__init__.py": "",
        "tests/world.py": f"SEED = {SEED}\n",
        "tests/fast_time_limit.py": TIME_LIMIT_SOURCE.read_text(
            encoding="utf-8"
        ),
    }
    for conftest_path in sorted(TESTS_ROOT.rglob("conftest.py")):
        if "__pycache__" not in conftest_path.parts:
            rel = conftest_path.relative_to(ROOT).as_posix()
            defaults[rel] = conftest_path.read_text(encoding="utf-8")
    for rel_path, content in {**defaults, **files}.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def run_pytest(
    cwd: Path,
    args: list[str],
    *,
    limit: str | None = "0.05",
    hash_seed: str | None = str(SEED),
) -> subprocess.CompletedProcess[str]:
    """
    在给定目录中隔离编码、插件与 addopts 环境变量并运行 pytest 子进程。
    Keyword arguments:
    cwd -- Path，子进程工作目录
    args -- list[str]，传给 pytest 的参数列表
    limit -- str | None，写入 ERARK_FAST_TEST_LIMIT_S 的值，None 表示移除该变量
    hash_seed -- str | None，写入 PYTHONHASHSEED 的值，None 表示移除该变量
    Return arguments:
    subprocess.CompletedProcess[str] -- 包含退出码与标准输出/错误的进程结果
    """
    env = dict(os.environ)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTHONPATH", None)
    if hash_seed is None:
        env.pop("PYTHONHASHSEED", None)
    else:
        env["PYTHONHASHSEED"] = hash_seed
    if limit is None:
        env.pop(fast_time_limit.LIMIT_ENV, None)
    else:
        env[fast_time_limit.LIMIT_ENV] = limit
    return subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def extract_breakdown(output: str) -> dict[str, float]:
    """
    从 pytest 输出中提取第一条超时报错的总耗时、上限与三阶段耗时（秒）。
    Keyword arguments:
    output -- str，pytest 进程的标准输出与标准错误合并文本
    Return arguments:
    dict[str, float] -- 含 total、limit、setup、call、teardown 键的浮点数字典
    """
    match = BREAKDOWN_PATTERN.search(output)
    if match is None:
        raise AssertionError(f"未在输出中找到超时阶段明细：\n{output}")
    return {name: float(value) for name, value in match.groupdict().items()}


@unittest.skipUnless(HAS_PYTEST, "未安装 pytest")
class FastTimeLimitTest(FastTestCase):
    """验证快速层耗时上限、阶段拆分、失败保真、目录隔离、根级重执行与 coverage 兼容。"""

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

    def assert_single_seeded_boot(self, root: Path) -> None:
        """
        断言模拟快速层初始化脚本在整个运行期间仅执行一次且带固定 PYTHONHASHSEED。
        Keyword arguments:
        root -- Path，临时合成工作区根目录
        Return arguments:
        None -- 无返回值
        """
        boots = (root / "boot.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(boots), 1, boots)
        self.assertTrue(boots[0].endswith(f":{SEED}"), boots)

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
            "    @classmethod\n    def tearDownClass(cls): time.sleep(0.065)\n"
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

    def test_subdir_relative_file_with_hash_seed_unset_loads_once(self) -> None:
        """未设 PYTHONHASHSEED 且 tests.fast 切换目录时，在 tests/fast 用相对路径运行仅载入一次并强制上限。"""
        files = {
            "tests/fast/__init__.py": CHDIR_FAST_INIT,
            "tests/fast/test_dir_invoke.py": (
                "import time, unittest\nclass DirCase(unittest.TestCase):\n"
                "    def test_fast_here(self): self.assertTrue(True)\n"
                "    def test_slow_here(self): time.sleep(0.04)\n"
            ),
        }
        code, out, root = self.run_synthetic(
            files,
            ["-v", "-rfEs", "test_dir_invoke.py"],
            limit="0.025",
            from_fast_dir=True,
            hash_seed=None,
        )
        self.assertEqual(code, 1, out)
        self.assertIn("DirCase::test_fast_here PASSED", out)
        self.assertGreater(extract_breakdown(out)["call"], 0.025)
        self.assert_single_seeded_boot(root)

    def test_subdir_bare_collect_with_hash_seed_unset_stays_in_fast(
        self,
    ) -> None:
        """未设 PYTHONHASHSEED 时在 tests/fast 运行裸 --collect-only 仅收集快速层且只载入一次。"""
        files = {
            "tests/fast/__init__.py": CHDIR_FAST_INIT,
            "tests/fast/test_inside.py": (
                "import unittest\nclass InCase(unittest.TestCase):\n"
                "    def test_in(self): self.assertTrue(True)\n"
            ),
            "tests/other/test_outside.py": (
                "import unittest\nclass OutCase(unittest.TestCase):\n"
                "    def test_out(self): self.assertTrue(True)\n"
            ),
        }
        code, out, root = self.run_synthetic(
            files,
            ["--collect-only", "-q"],
            from_fast_dir=True,
            hash_seed=None,
        )
        self.assertEqual(code, 0, out)
        self.assertIn("test_inside.py::InCase::test_in", out)
        self.assertNotIn("test_outside.py", out)
        self.assert_single_seeded_boot(root)

    def test_root_invocation_with_hash_seed_unset_loads_once(self) -> None:
        """未设 PYTHONHASHSEED 时从根目录运行快速层测试，重执行前不导入 tests.fast，总计只载入一次。"""
        files = {
            "tests/fast/__init__.py": CHDIR_FAST_INIT,
            "tests/fast/test_once.py": (
                "import unittest\nclass OnceCase(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n"
            ),
        }
        code, out, root = self.run_synthetic(
            files, ["-q", "tests/fast/test_once.py"], hash_seed=None
        )
        self.assertEqual(code, 0, out)
        self.assert_single_seeded_boot(root)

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
            + "from tests import conftest, fast_time_limit\n"
            + "def test_under_cov(request):\n"
            + "    assert fast_time_limit.coverage_tracing_active()\n"
            + "    request.config.stash[conftest.LIMIT_KEY] = (\n"
            + "        fast_time_limit.LimitConfig(0.02, explicit=False)\n"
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
        """默认上限严格为 1.0 秒，非法环境变量值由 parse_limit 与 pytest 配置阶段拒绝。"""
        self.assertEqual(fast_time_limit.DEFAULT_LIMIT_SECONDS, 1.0)
        self.assertEqual(fast_time_limit.parse_limit(None), 1.0)
        self.assertEqual(fast_time_limit.parse_limit("  "), 1.0)
        self.assertEqual(fast_time_limit.parse_limit("0.25"), 0.25)
        for bad in ("0", "-0.5", "nan", "inf", "abc"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                fast_time_limit.parse_limit(bad)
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
        self.assertIn(fast_time_limit.LIMIT_ENV, out)
