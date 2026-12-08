"""
行动历史外环基础设施插件
========================
挂接内核 kernel.EndAction 输入/输出钩子与 action_history.recent 所有者规则，
在不可变 GameState 中按角色维护最近 5 条经 kernel.EndAction 收尾（FINISHED / INTERRUPTED）
的行动记录（无 action_end 的行动如 kernel.Idle 不经收尾且不入史），并导出显式快照纯函数查询。
"""

from __future__ import annotations

from Script.Kernel import core
from plugins.action_history._records import (
    HISTORY_KEY,
    MAX_HISTORY,
    PLUGIN_ID,
    ActionRecord,
    append_history_value,
    has_recent_action,
    last_action,
    last_action_id,
    plugin_info,
    recent_action_count,
    recent_action_ids,
    recent_actions,
    record_completed_action,
)

_pending_ended: list[core.Action] = []


@core.input_hook(core.end_action)
def capture_ended_action(act: core.Action) -> tuple[core.Action]:
    """在 kernel.EndAction 执行前暂存本次结束的行动，供输出钩子生成记录效果。"""
    _pending_ended.append(act)
    return (act,)


@core.output_hook(core.end_action)
def append_history_effect(effects: core.Effects) -> core.Effects:
    """在 kernel.EndAction 输出端追加历史记录效果，并完整保留上游全部效果。"""
    if not _pending_ended:
        return effects
    act = _pending_ended.pop()
    record = ActionRecord.from_action(act)
    change = core.Change(act.who, HISTORY_KEY, "record", record.to_mapping())
    return (*effects, change)


@core.rule(HISTORY_KEY)
def apply_history_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """作为 action_history.recent 所有者规则，将已完成记录写入角色持久化数据。"""
    if change.op != "record":
        raise ValueError(f"unsupported action_history op {change.op!r}")
    if change.who is None:
        raise ValueError("action_history.recent requires a character key")
    if change.who not in game.characters:
        return game
    rec = ActionRecord.from_mapping(change.operand)
    updated = append_history_value(
        game.characters[change.who].data,
        rec.action_id,
        rec.action_data,
        rec.start,
        rec.duration,
        rec.status,
        rec.interrupted_at,
    )
    return core.with_value(game, change.who, HISTORY_KEY, updated)


@core.input_hook(core.step_failed)
def clear_pending_on_failure() -> tuple[()]:
    """单步异常回滚（kernel.StepFailed）时清空未配对的待记录行动栈。"""
    _pending_ended.clear()
    return ()


@core.output_hook(core.reset)
def clear_pending_on_reset(game: core.GameState) -> core.GameState:
    """状态换入（kernel.Reset）时清空待记录行动栈并原样返回状态。"""
    _pending_ended.clear()
    return game


@core.on_unload
def clear_pending_on_unload() -> None:
    """插件卸载时清空待记录行动栈。"""
    _pending_ended.clear()


__all__ = [
    "ActionRecord",
    "HISTORY_KEY",
    "MAX_HISTORY",
    "PLUGIN_ID",
    "append_history_effect",
    "append_history_value",
    "apply_history_change",
    "capture_ended_action",
    "clear_pending_on_failure",
    "clear_pending_on_reset",
    "clear_pending_on_unload",
    "has_recent_action",
    "last_action",
    "last_action_id",
    "plugin_info",
    "recent_action_count",
    "recent_action_ids",
    "recent_actions",
    "record_completed_action",
]
