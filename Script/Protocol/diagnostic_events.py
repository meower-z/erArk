"""
带外诊断通知事件定义模块，仅导入 Python 标准库。
定义诊断级别类型别名 DiagnosticLevel、合法级别元组 DIAGNOSTIC_LEVELS、
不可变带外诊断事件 DiagnosticNotice 与入参校验函数 validate_diagnostic。
"""

from dataclasses import dataclass
from typing import Literal

type DiagnosticLevel = Literal["info", "warning", "error"]
DIAGNOSTIC_LEVELS: tuple[DiagnosticLevel, ...] = ("info", "warning", "error")


@dataclass(frozen=True, slots=True)
class DiagnosticNotice:
    """
    游戏逻辑或后台线程通过带外通道发出的诊断通知事件。
    不进入屏幕投影，也不打断常规输出缓冲、面板槽位或分页输入门控。
    """

    session_id: str
    seq: int
    level: DiagnosticLevel
    summary: str
    detail: str = ""
    source: str = ""
    count: int = 1


def prepare_diagnostic(
    level: DiagnosticLevel,
    summary: str,
    detail: str,
    source: str,
    count: int,
) -> DiagnosticNotice:
    """校验并预构造带外诊断通知草稿，供端口加锁写入会话标识与序号。"""
    validate_diagnostic(level, summary, count)
    return DiagnosticNotice("", 0, level, summary, detail, source, count)


def validate_diagnostic(
    level: DiagnosticLevel, summary: str, count: int
) -> None:
    """校验诊断通知的级别、非空摘要与非负计数，不满足时抛出 ValueError。"""
    if level not in DIAGNOSTIC_LEVELS:
        raise ValueError(f"diagnostic level {level!r} is invalid")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("diagnostic summary must be a non-blank str")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(
            f"diagnostic count must be non-negative, got {count!r}"
        )
