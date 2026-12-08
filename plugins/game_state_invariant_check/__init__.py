# -*- coding: UTF-8 -*-
"""
静态检查系统（位置无关包）
这是随游戏发布的运行时自检代码，不可从发行包裁剪。提供纯函数契约入口 check_state(game)、
方向 A 增量引擎 IncrementalContractEngine 与同步检查入口 run_all_checks()，
运行期接入通过可选插件 plugins.game_state_invariant_check.plugin 的后台工作线程完成。
"""

from Script.Kernel import core
from . import check_log
from .check_log import LOG_PATH
from .check_registry import (
    CharacterUniverse,
    CheckDeps,
    CheckFailure,
    CheckReport,
    CheckScope,
    Severity,
    get_all_checks,
    get_check_specs,
)
from .context import CheckContext
from .context_views import materialize_live_game
from .engine import IncrementalContractEngine, check_state

__all__ = [
    "run_all_checks",
    "check_state",
    "IncrementalContractEngine",
    "CheckContext",
    "CheckFailure",
    "CheckReport",
    "CheckDeps",
    "CheckScope",
    "CharacterUniverse",
    "Severity",
    "get_all_checks",
    "get_check_specs",
    "LOG_PATH",
]

try:
    from . import checks
except Exception as _import_error:
    check_log.write_self_error_log(_import_error)


def run_all_checks(
    game: core.GameState | None = None,
) -> list[CheckFailure]:
    """
    对给定 GameState（缺省时物化当前缓冲区）执行全部已注册检查并返回失败列表。
    每个检查项独立隔离异常，不会中断其余检查项。
    """
    target = game if game is not None else materialize_live_game()
    return list(check_state(target).failures)
