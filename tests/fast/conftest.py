# -*- coding: UTF-8 -*-
"""
快速层的 pytest 设置：单个测试 1 秒墙钟耗时上限
==============================================
pytest 只对本目录下的测试项调用这里的钩子，别的层不经过本文件，也不校验本层的环境变量。
setup、call、teardown 三个阶段各自在阶段钩子外计时；测试是否已失败取自它的每一份报告（含子测试的报告）。
未先失败而三阶段合计超限时，把 teardown 报告改写为失败。
"""

from collections.abc import Generator
import os

import pytest

from tests.fast import time_limit

LIMIT_KEY = pytest.StashKey[time_limit.LimitConfig]()
"""在 pytest.Config.stash 上缓存耗时上限配置的键。"""
TIMING_KEY = pytest.StashKey[time_limit.ItemTiming]()
"""在 pytest.Item.stash 上保存单测试三阶段计时与失败状态的键。"""


def pytest_configure(config: pytest.Config) -> None:
    """
    解析并缓存单测试耗时上限。
    Keyword arguments:
    config -- pytest.Config，pytest 配置对象
    Return arguments:
    None -- 无返回值；环境变量非法时抛出 pytest.UsageError
    """
    try:
        config.stash[LIMIT_KEY] = time_limit.configure_limit(
            os.environ.get(time_limit.LIMIT_ENV)
        )
    except ValueError as error:
        raise pytest.UsageError(str(error)) from error


def timing_of(item: pytest.Item) -> time_limit.ItemTiming:
    """
    取测试项的计时记录，没有时新建。
    Keyword arguments:
    item -- pytest.Item，测试项
    Return arguments:
    time_limit.ItemTiming -- 该测试项的计时记录
    """
    return item.stash.setdefault(TIMING_KEY, time_limit.ItemTiming())


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, object, object]:
    """
    给 setup 阶段计时。
    Keyword arguments:
    item -- pytest.Item，当前执行的测试项
    Return arguments:
    object -- 原样返回内层钩子的结果
    """
    with time_limit.clocked(timing_of(item), "setup"):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    """
    给 call 阶段计时。
    Keyword arguments:
    item -- pytest.Item，当前执行的测试项
    Return arguments:
    object -- 原样返回内层钩子的结果
    """
    with time_limit.clocked(timing_of(item), "call"):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(
    item: pytest.Item,
) -> Generator[None, object, object]:
    """
    给 teardown 阶段计时。
    Keyword arguments:
    item -- pytest.Item，当前执行的测试项
    Return arguments:
    object -- 原样返回内层钩子的结果
    """
    with time_limit.clocked(timing_of(item), "teardown"):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """
    记下测试项是否已失败；未先失败且三阶段合计超限时，把 teardown 报告改写为失败。
    Keyword arguments:
    item -- pytest.Item，当前执行的测试项
    Return arguments:
    pytest.TestReport -- 原样返回或改写为超时失败的测试报告
    """
    report = yield
    timing = timing_of(item)
    timing.failed = timing.failed or report.failed
    if report.when == "teardown" and not timing.failed:
        limit = item.config.stash.get(LIMIT_KEY, time_limit.DEFAULT_CONFIG)
        if limit.is_enforced() and timing.total > limit.seconds:
            report.outcome = "failed"
            report.longrepr = time_limit.format_timeout_message(
                timing, limit.seconds
            )
    return report
