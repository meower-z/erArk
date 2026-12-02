"""
快速层的 pytest 设置：每个测试的用时上限
========================================
每个测试的 setup、call、teardown 三段墙钟用时合计不能超过 LIMIT_S 秒。超过的测试在 teardown 报错，
报错写明合计、三段各自的用时，以及本进程与子进程的 CPU 用时。
time_limit_exempt.txt 列出暂不受上限约束的测试，这张表只减不增。
"""

import os
import time
from collections.abc import Generator
from pathlib import Path
from typing import NamedTuple

import pytest

LIMIT_S = 1.0
"""快速层每个测试的墙钟用时上限（秒），setup、call、teardown 三段合计。"""
HERE = Path(__file__).parent
"""豁免表里的路径相对这个目录写，换 rootdir 运行时照样对得上。"""
EXEMPT = frozenset(
    line
    for line in HERE.joinpath("time_limit_exempt.txt")
    .read_text("utf-8")
    .splitlines()
    if line and not line.startswith("#")
)
"""暂不受上限约束的节点 id，路径相对 HERE；只写到类的一项包括类里的全部测试。"""
CHILD_CPU_KNOWN = os.name != "nt"
"""os.times 在 Windows 上不给子进程的 CPU 用时，那里的报错不写这一项。"""


class Phase(NamedTuple):
    """测试一段（setup、call 或 teardown）的用时，单位为秒。"""

    wall_s: float
    """墙钟用时。"""
    own_cpu_s: float
    """本进程的 CPU 用时。"""
    child_cpu_s: float
    """这一段里结束的子进程的 CPU 用时。"""


PHASES = pytest.StashKey[dict[str, Phase]]()
"""测试各段的用时，按 setup、call、teardown 的先后记下。"""


def timed(item: pytest.Item, when: str) -> Generator[None, object, object]:
    """
    包住测试的一段，记下这一段的用时
    Keyword arguments:
    item -- 测试
    when -- 段名：setup、call 或 teardown
    Return arguments:
    object -- 原样返回这一段的钩子结果
    """
    wall, cpu = time.perf_counter(), os.times()
    try:
        return (yield)
    finally:
        end = os.times()
        item.stash.setdefault(PHASES, {})[when] = Phase(
            time.perf_counter() - wall,
            end.user + end.system - cpu.user - cpu.system,
            end.children_user
            + end.children_system
            - cpu.children_user
            - cpu.children_system,
        )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, object, object]:
    """
    记下 setup 段的用时
    Keyword arguments:
    item -- 测试
    Return arguments:
    object -- 原样返回钩子结果
    """
    return (yield from timed(item, "setup"))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    """
    记下 call 段的用时
    Keyword arguments:
    item -- 测试
    Return arguments:
    object -- 原样返回钩子结果
    """
    return (yield from timed(item, "call"))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(
    item: pytest.Item,
) -> Generator[None, object, object]:
    """
    记下 teardown 段的用时
    Keyword arguments:
    item -- 测试
    Return arguments:
    object -- 原样返回钩子结果
    """
    return (yield from timed(item, "teardown"))


def exempt_id(item: pytest.Item) -> str:
    """
    测试在豁免表里的写法：节点 id 里 rootdir 相对的文件路径换成相对 HERE 的路径
    Keyword arguments:
    item -- 测试
    Return arguments:
    str -- 豁免表写法的节点 id
    """
    names = item.nodeid.partition("::")[2]
    return f"{item.path.relative_to(HERE).as_posix()}::{names}"


def over_limit(nodeid: str, phases: dict[str, Phase]) -> str | None:
    """
    测试超出用时上限且不在豁免表里时，给出报错文字
    Keyword arguments:
    nodeid -- 豁免表写法的节点 id
    phases -- 测试各段的用时
    Return arguments:
    str | None -- 报错文字；没超限或已豁免时为 None
    """
    total = sum(phase.wall_s for phase in phases.values())
    if total <= LIMIT_S or any(
        nodeid == entry or nodeid.startswith(entry + "::") for entry in EXEMPT
    ):
        return None
    own = sum(phase.own_cpu_s for phase in phases.values())
    child = sum(phase.child_cpu_s for phase in phases.values())
    cpu = f"CPU：本进程 {own:.2f} s"
    if CHILD_CPU_KNOWN:
        cpu += f"，子进程 {child:.2f} s"
    return "\n".join(
        (
            f"用时 {total:.2f} s，超过快速层每个测试 {LIMIT_S} s 的上限（三段合计）",
            "，".join(
                f"{when} {phase.wall_s:.2f} s" for when, phase in phases.items()
            ),
            cpu,
            "把测试改快，或移到 tests/slow/",
        )
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """
    测试的 teardown 没有失败（通过或跳过）而三段合计超限时，把 teardown 的报告改成失败
    Keyword arguments:
    item -- 测试
    Return arguments:
    pytest.TestReport -- 这一段的报告
    """
    report = yield
    if report.when == "teardown" and not report.failed:
        problem = over_limit(exempt_id(item), item.stash[PHASES])
        if problem is not None:
            report.outcome = "failed"
            report.longrepr = problem
    return report
