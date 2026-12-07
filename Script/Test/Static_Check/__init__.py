# -*- coding: UTF-8 -*-
"""
静态检查系统（位置无关包）
这是随游戏发布的运行时自检代码，不可从发行包裁剪。提供纯函数契约入口 check_state(game) 与
方向 A 增量引擎 IncrementalContractEngine，并兼容旧同步入口 run_turn_check()、
run_load_repair()、run_all_checks() 与 LOG_PATH。
"""

from collections.abc import Mapping

from Script.Kernel import core
from Script.Modules.domains import identity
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
    "run_turn_check",
    "run_load_repair",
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

_default_turn_engine = IncrementalContractEngine()


def run_all_checks(
    game: core.GameState | None = None,
) -> list[CheckFailure]:
    """
    对给定 GameState（缺省时物化当前缓冲区）执行全部已注册检查并返回失败列表。
    每个检查项独立隔离异常，不会中断其余检查项。
    """
    target = game if game is not None else materialize_live_game()
    return list(check_state(target).failures)


def run_turn_check() -> bool:
    """
    在当前状态就绪时通过增量契约引擎执行本回合检查，并将首次失败写入日志。
    返回 True 表示本轮向日志追加了新条目；任何异常仅尝试留痕，绝不向调用方抛出。
    """
    try:
        target = materialize_live_game()
        raw_id = target.data.get(identity.KEY)
        if not isinstance(raw_id, Mapping) or "0" not in raw_id:
            _default_turn_engine.reset()
            return False
        report = _default_turn_engine.evaluate(target)
        if report.failures:
            return check_log.write_error_log(list(report.failures), game=target)
        return False
    except Exception as e:
        check_log.write_self_error_log(e)
        return False


def run_load_repair() -> list[dict]:
    """
    惰性导入 repair 模块并执行载入存档修复，保留既有同步入口与兜底语义。
    """
    try:
        if not identity.table():
            return []
        if not identity.exists(0):
            return []
        from . import repair

        return repair.apply_all_repairs()
    except Exception as e:
        check_log.write_self_error_log(e)
        return []
