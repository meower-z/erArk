"""
快速层用时上限的测试
====================
在临时目录里用 pytest.main 跑几个小测试，上限临时调到 LIMIT_S 秒，看哪个测试报错、报错写了什么。
临时目录照仓库的样子摆：pytest.ini 在 tests 里，测试和豁免表的基准目录 HERE 是 tests/fast。
里层清空 PYTEST_ADDOPTS，外层用它传的选项不进里层。
里层关掉 unraisableexception 插件：它收尾时调 gc.collect，在载入了小世界的进程里一次约 0.5 秒。
"""

import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from tests.fast import conftest
from tests.fast.base import FastTestCase

LIMIT_S = 0.1
"""临时调低的上限（秒）。"""
PROBE = """
import time

import pytest


@pytest.fixture
def slow_edges():
    time.sleep(0.04)
    yield
    time.sleep(0.04)


@pytest.fixture
def skip_at_teardown():
    yield
    time.sleep(0.12)
    pytest.skip("teardown")


def test_fast():
    pass


def test_slow(slow_edges):
    time.sleep(0.04)


def test_skip_at_teardown(skip_at_teardown):
    pass


class TestExempt:
    def test_slow(self):
        time.sleep(0.12)
"""
"""
临时目录里的测试：test_slow 每段都不到上限、三段合计超过上限；test_skip_at_teardown 超限后在 teardown 跳过；
TestExempt 整个类豁免。
"""


class Reports:
    """pytest 插件：收下每段的报告"""

    def __init__(self) -> None:
        """
        初始化
        Keyword arguments:
        无
        Return arguments:
        无
        """
        self.reports: list[pytest.TestReport] = []

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """
        收下一段的报告
        Keyword arguments:
        report -- 报告
        Return arguments:
        无
        """
        self.reports.append(report)


class TimeLimitTest(FastTestCase):
    """三段合计超限而未豁免的测试在 teardown 报错，其余测试通过；豁免与 rootdir 无关"""

    def assert_only_slow_unexempt_fail(self, rootdir: str, prefix: str) -> None:
        """
        以临时目录下的 rootdir 为 pytest 的 rootdir 跑探针测试，检查只有 test_slow 与 test_skip_at_teardown
        在 teardown 报错，报错写明三段用时与 CPU 用时
        Keyword arguments:
        rootdir -- pytest 的 rootdir，相对临时目录
        prefix -- 这个 rootdir 下节点 id 里探针文件的路径前缀
        Return arguments:
        无
        """
        reports = Reports()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"PYTEST_ADDOPTS": ""}
        ), mock.patch.object(conftest, "LIMIT_S", LIMIT_S), mock.patch.object(
            conftest, "EXEMPT", frozenset({"test_probe.py::TestExempt"})
        ):
            fast = Path(tmp, "tests", "fast")
            fast.mkdir(parents=True)
            fast.with_name("pytest.ini").write_text("[pytest]\n", "utf-8")
            fast.joinpath("test_probe.py").write_text(PROBE, "utf-8")
            with mock.patch.object(conftest, "HERE", fast):
                code = pytest.main(
                    [
                        str(fast),
                        f"--rootdir={Path(tmp, rootdir)}",
                        "-q",
                        "-p",
                        "no:cacheprovider",
                        "-p",
                        "no:unraisableexception",
                        "--import-mode=importlib",
                    ],
                    plugins=[conftest, reports],
                )
        probe = f"{prefix}test_probe.py"
        self.assertEqual(code, pytest.ExitCode.TESTS_FAILED)
        self.assertEqual(
            {
                r.nodeid
                for r in reports.reports
                if r.when == "call" and r.passed
            },
            {
                f"{probe}::test_fast",
                f"{probe}::test_slow",
                f"{probe}::test_skip_at_teardown",
                f"{probe}::TestExempt::test_slow",
            },
        )
        failed = [r for r in reports.reports if r.failed]
        self.assertEqual(
            [(r.nodeid, r.when) for r in failed],
            [
                (f"{probe}::test_slow", "teardown"),
                (f"{probe}::test_skip_at_teardown", "teardown"),
            ],
        )
        for word in (f"{LIMIT_S} s", "setup", "call", "teardown", "CPU"):
            self.assertIn(word, failed[0].longreprtext)

    def test_rootdir_tests(self) -> None:
        """rootdir 是 pytest.ini 所在的 tests（照常运行快速层时的样子）"""
        self.assert_only_slow_unexempt_fail("tests", "fast/")

    def test_rootdir_repository(self) -> None:
        """rootdir 换成仓库根（如 --rootdir=.），节点 id 多了 tests/，豁免照样对得上"""
        self.assert_only_slow_unexempt_fail("", "tests/fast/")
