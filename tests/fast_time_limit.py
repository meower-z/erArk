# -*- coding: UTF-8 -*-
"""
快速层单测试耗时上限的纯逻辑辅助模块
====================================
供根级 tests/conftest.py 调用，严格只针对 tests/fast/ 下的测试项生效。
本模块不导入 pytest 或 tests.fast，避免在哈希种子重执行前触发快速层小世界载入。
"""

from dataclasses import dataclass
import math
from pathlib import Path
import sys

LIMIT_ENV = "ERARK_FAST_TEST_LIMIT_S"
"""覆盖快速层单测试耗时上限（秒）的环境变量名。"""
DEFAULT_LIMIT_SECONDS = 1.0
"""快速层单个测试的默认墙钟耗时上限（秒）。"""
FAST_DIR = (Path(__file__).resolve().parent / "fast").resolve()
"""快速层测试目录的规范绝对路径。"""


@dataclass(frozen=True)
class LimitConfig:
    """快速层耗时上限配置，区分默认上限与环境变量显式覆盖。"""

    seconds: float
    """生效的耗时上限（秒）。"""
    explicit: bool
    """是否来自 ERARK_FAST_TEST_LIMIT_S 显式覆盖。"""

    def is_enforced(self) -> bool:
        """
        判断当前进程中该上限是否应强制执行；未显式覆盖且正处于 coverage 采样时暂缓。
        Return arguments:
        bool -- True 表示需要执行超时判定，False 表示暂缓
        """
        return self.explicit or not coverage_tracing_active()


DEFAULT_CONFIG = LimitConfig(seconds=DEFAULT_LIMIT_SECONDS, explicit=False)
"""默认的快速层耗时上限配置（1.0 秒，非显式覆盖）。"""


@dataclass
class ItemTiming:
    """单个快速层测试项在 setup、call、teardown 三个阶段的耗时与失败状态。"""

    setup: float = 0.0
    """setup 阶段耗时（秒）。"""
    call: float = 0.0
    """call 阶段耗时（秒）。"""
    teardown: float = 0.0
    """teardown 阶段耗时（秒）。"""
    failed: bool = False
    """该测试项在任一阶段或子测试中是否已经失败。"""

    @property
    def total(self) -> float:
        """
        计算三个阶段的累计墙钟耗时。
        Return arguments:
        float -- setup、call 与 teardown 耗时之和（秒）
        """
        return self.setup + self.call + self.teardown


def coverage_tracing_active() -> bool:
    """
    判断当前进程是否正处于 coverage 采样中，不主动导入 coverage 模块。
    Return arguments:
    bool -- 当前进程存在活动 coverage 采样器时返回 True，否则返回 False
    """
    coverage_mod = sys.modules.get("coverage")
    if coverage_mod is None:
        return False
    coverage_cls = getattr(coverage_mod, "Coverage", None)
    current = getattr(coverage_cls, "current", None)
    return callable(current) and current() is not None


def is_fast_path(path: Path, fast_dir: Path = FAST_DIR) -> bool:
    """
    判断给定测试文件路径是否位于快速层目录之下。
    Keyword arguments:
    path -- Path，pytest 测试项所在文件路径
    fast_dir -- Path，快速层根目录路径，默认为本仓库 tests/fast
    Return arguments:
    bool -- 位于快速层目录内时返回 True，否则返回 False
    """
    return path.resolve().is_relative_to(fast_dir)


def parse_limit(raw: str | None) -> float:
    """
    解析快速层单测试耗时上限；未设置或为空白时返回默认值 1.0 秒。
    Keyword arguments:
    raw -- str | None，来自环境变量的原始字符串
    Return arguments:
    float -- 大于 0 的有限秒数上限
    """
    if raw is None or not raw.strip():
        return DEFAULT_LIMIT_SECONDS
    try:
        value = float(raw)
    except ValueError as error:
        raise ValueError(
            f"{LIMIT_ENV} 必须是大于 0 的有限秒数，当前值为 {raw!r}"
        ) from error
    if not math.isfinite(value) or value <= 0:
        raise ValueError(
            f"{LIMIT_ENV} 必须是大于 0 的有限秒数，当前值为 {raw!r}"
        )
    return value


def configure_limit(raw: str | None) -> LimitConfig:
    """
    从环境变量原始值构造 LimitConfig，标记是否来自显式覆盖。
    Keyword arguments:
    raw -- str | None，来自环境变量的原始字符串
    Return arguments:
    LimitConfig -- 已校验的耗时上限配置对象
    """
    explicit = raw is not None and bool(raw.strip())
    return LimitConfig(seconds=parse_limit(raw), explicit=explicit)


def format_timeout_message(timing: ItemTiming, limit: float) -> str:
    """
    构造快速层测试超时的中文报错信息，列出总耗时、上限、三阶段耗时与分层说明。
    Keyword arguments:
    timing -- ItemTiming，该测试项的三阶段耗时记录
    limit -- float，生效的耗时上限（秒）
    Return arguments:
    str -- 写入 teardown 报告的报错正文
    """
    return (
        f"快速层测试超时：总耗时 {timing.total:.3f}s > 上限 {limit:.3f}s"
        f"（setup={timing.setup:.3f}s，call={timing.call:.3f}s，"
        f"teardown={timing.teardown:.3f}s）\n"
        f"快速层单个测试须在 {limit:g}s 内完成；"
        "需要完整载入、真实存档或重型流程的测试请移入 tests/slow/。"
    )


def record_phase(
    timing: ItemTiming,
    when: str,
    duration: float,
    *,
    failed: bool,
    synthetic_subtest: bool = False,
) -> None:
    """
    把单次阶段报告写入 ItemTiming；子测试合成报告只同步失败状态而不覆盖 call 耗时。
    Keyword arguments:
    timing -- ItemTiming，待更新的测试项计时记录
    when -- str，pytest 阶段名（setup、call 或 teardown）
    duration -- float，该阶段耗时（秒）
    failed -- bool，该报告是否为失败结果
    synthetic_subtest -- bool，是否为 unittest subTest 产生的零耗时合成报告
    Return arguments:
    None -- 原地更新 timing
    """
    if failed:
        timing.failed = True
    if synthetic_subtest:
        return
    if when == "setup":
        timing.setup = duration
    elif when == "call":
        timing.call = duration
    elif when == "teardown":
        timing.teardown = duration
