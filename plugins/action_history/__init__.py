"""
行动历史外环基础设施插件
========================
挂接内核 kernel.EndAction 输出钩子（经 core.current_action() 读取当前收尾行动）与
action_history.recent 所有者规则，在不可变 GameState 中按角色维护最近 5 条经
kernel.EndAction 收尾（FINISHED / INTERRUPTED）的行动记录（无 action_end 的行动如
kernel.Idle 不经收尾且不入史），并导出显式快照纯函数查询。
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


@core.output_hook(core.end_action)
def append_history_effect(effects: core.Effects) -> core.Effects:
    """在 kernel.EndAction 输出端读取 core.current_action() 并追加历史记录效果，完整保留上游全部效果。"""
    act = core.current_action()
    if act is None:
        return effects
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


__all__ = [
    "ActionRecord",
    "HISTORY_KEY",
    "MAX_HISTORY",
    "PLUGIN_ID",
    "append_history_effect",
    "append_history_value",
    "apply_history_change",
    "has_recent_action",
    "last_action",
    "last_action_id",
    "plugin_info",
    "recent_action_count",
    "recent_action_ids",
    "recent_actions",
    "record_completed_action",
]
