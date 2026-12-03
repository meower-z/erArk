# -*- coding: UTF-8 -*-
"""
pytest 的公共设置：固定哈希种子与快速层单测试耗时上限
====================================================
PYTHONHASHSEED 只能在解释器启动前设定，未固定时用相同命令行重执行 pytest。
重执行放在 pytest_plugin_registered 中：pytest 自根向叶逐个导入并注册
conftest.py，并在本文件注册时立即调用该钩子，严格早于任何子目录 conftest.py
及其所属包 __init__.py 的导入。
快速层耗时上限钩子暂留根级 conftest，按测试项路径限定于 tests/fast/，
待后续迁移至 tests/fast/conftest.py。
"""

from collections.abc import Generator
import os
import subprocess
import sys

import pytest

from tests import fast_time_limit
from tests.world import SEED

LIMIT_KEY = pytest.StashKey[fast_time_limit.LimitConfig]()
"""在 pytest.Config.stash 上缓存快速层耗时上限配置的键。"""
TIMING_KEY = pytest.StashKey[fast_time_limit.ItemTiming]()
"""在 pytest.Item.stash 上保存单测试三阶段计时与失败状态的键。"""


def pytest_plugin_registered(manager: pytest.PytestPluginManager) -> None:
    """
    固定 PYTHONHASHSEED：未固定时停止全局捕获并以相同命令行重执行进程。
    pytest 在本根级 conftest 注册为插件时立即调用本钩子，严格早于子目录
    conftest.py 及其所属包 __init__.py 的导入。
    Keyword arguments:
    manager -- pytest.PytestPluginManager，用于获取输出捕获插件
    Return arguments:
    None -- 种子已固定时直接返回；否则重执行，不返回
    """
    if os.environ.get("PYTHONHASHSEED") == str(SEED):
        return
    capture = manager.get_plugin("capturemanager")
    stop = getattr(capture, "stop_global_capturing", None)
    if callable(stop):
        stop()
    sys.stdout.flush()
    sys.stderr.flush()
    env = dict(os.environ, PYTHONHASHSEED=str(SEED))
    argv = [sys.executable, *sys.orig_argv[1:]]
    if os.name == "nt":
        os._exit(subprocess.call(argv, env=env))
    os.execve(sys.executable, argv, env)


def pytest_configure(config: pytest.Config) -> None:
    """
    解析并缓存快速层单测试耗时上限。
    Keyword arguments:
    config -- pytest.Config，pytest 配置对象
    Return arguments:
    None -- 无返回值；环境变量非法时抛出 pytest.UsageError
    """
    try:
        config.stash[LIMIT_KEY] = fast_time_limit.configure_limit(
            os.environ.get(fast_time_limit.LIMIT_ENV)
        )
    except ValueError as error:
        raise pytest.UsageError(str(error)) from error


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """
    只对 tests/fast/ 下的测试项汇总三阶段耗时，未先失败且超限时于 teardown 报错。
    Keyword arguments:
    item -- pytest.Item，当前执行的测试项
    call -- pytest.CallInfo[None]，当前阶段的调用信息
    Return arguments:
    pytest.TestReport -- 原样返回或在 teardown 超时时改写为失败的测试报告
    """
    report = yield
    if not fast_time_limit.is_fast_path(item.path):
        return report
    timing = item.stash.setdefault(TIMING_KEY, fast_time_limit.ItemTiming())
    synthetic_subtest = (
        call.when == "call" and call.start == 0 and call.stop == 0
    )
    fast_time_limit.record_phase(
        timing,
        report.when,
        report.duration,
        failed=report.failed,
        synthetic_subtest=synthetic_subtest,
    )
    if report.when == "teardown" and not timing.failed:
        limit_cfg = item.config.stash.get(
            LIMIT_KEY, fast_time_limit.DEFAULT_CONFIG
        )
        if limit_cfg.is_enforced() and timing.total > limit_cfg.seconds:
            report.outcome = "failed"
            report.longrepr = fast_time_limit.format_timeout_message(
                timing, limit_cfg.seconds
            )
    return report
