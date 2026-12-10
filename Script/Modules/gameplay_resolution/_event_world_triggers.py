"""
gameplay_resolution 事件的 World 原生触发器辅助
=============================================
以零 GameState 物化、只读 ReadOnlyWorldView 路径实现 BecomeTired、PlayerSpent、
HEnd、GroupExit、StopFollowing、HLeftBehind 与 GroupInviteEnd 的原生触发判定，
严格遵循只读锁护栏、冷数据深冻结与精确触达槽订阅。
"""

from collections.abc import Mapping, Sequence
from typing import cast

from Script.Core import constant, num
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    flags,
    modes,
    needs,
    npc_constraints,
    player_ability,
    player_pending,
)
from Script.Modules.gameplay_resolution import time_hooks
from plugins import working_buffer as working

PLAYER = "0"

BECOME_TIRED_TABLES: tuple[str, ...] = (
    needs.KEY,
    flags.KEY,
    activity.DEAD,
    modes.TIME_STOP,
    time_hooks.SETTLED_DAY,
)
PLAYER_SPENT_TABLES: tuple[str, ...] = (
    needs.KEY,
    activity.TARGET,
    modes.GROUP_SEX,
    flags.KEY,
    player_pending.H_END,
    player_pending.ARTS_HYPNOSIS_CANCEL,
    player_pending.ARTS_TIME_STOP_OFF,
    player_pending.SCRIPT,
    activity.BEHAVIOR,
    player_ability.KEY,
    modes.TIME_STOP,
    time_hooks.SETTLED_DAY,
)
H_END_TABLES: tuple[str, ...] = (
    *PLAYER_SPENT_TABLES,
    npc_constraints.KEY,
    activity.DEAD,
)
STOP_FOLLOWING_TABLES: tuple[str, ...] = (
    flags.KEY,
    needs.KEY,
    npc_constraints.KEY,
    activity.BEHAVIOR,
    activity.DEAD,
    modes.GROUP_SEX,
    modes.TIME_STOP,
    time_hooks.SETTLED_DAY,
)
H_LEFT_BEHIND_TABLES: tuple[str, ...] = (
    *PLAYER_SPENT_TABLES,
    npc_constraints.KEY,
    activity.POSITION,
    activity.DEAD,
)
GROUP_INVITE_END_TABLES: tuple[str, ...] = (
    flags.KEY,
    modes.GROUP_SEX,
    modes.SEX_CLASS,
    time_hooks.SETTLED_DAY,
)


def _char_get(
    view: core.ReadOnlyWorldView, who: str, key: str, default: object
) -> object:
    if view.has_character(who):
        return view.get_table(who, key) if view.has_table(who, key) else default
    return working.get_world(view, who, key)


def _struct_field(
    view: core.ReadOnlyWorldView,
    who: str,
    table: str,
    field: str,
    default: object,
) -> object:
    if view.has_character(who):
        return view.get_struct_field(who, table, field)
    stored = working.get_world(view, who, table)
    if isinstance(stored, Mapping):
        return stored.get(field, default)
    return default


def _has_h_end_world(view: core.ReadOnlyWorldView) -> bool:
    if (
        _char_get(view, PLAYER, player_pending.H_END, None) is not None
        or _char_get(view, PLAYER, player_pending.ARTS_HYPNOSIS_CANCEL, None)
        is not None
        or _char_get(view, PLAYER, player_pending.ARTS_TIME_STOP_OFF, None)
        is not None
    ):
        return True
    raw = _char_get(view, PLAYER, player_pending.SCRIPT, None)
    if raw is None:
        return False
    if isinstance(raw, Mapping):
        return str(raw["behavior_id"]) in player_pending.H_END_BEHAVIORS
    return any(
        str(cast(Mapping[str, object], rec)["behavior_id"])
        in player_pending.H_END_BEHAVIORS
        for rec in cast(Sequence[object], raw)
    )


def _npc_active_settled_world(view: core.ReadOnlyWorldView, who: str) -> bool:
    return (
        not view.get_table(who, activity.DEAD)
        and not view.get_table(None, modes.TIME_STOP)
        and time_hooks.clock_settled_world(view)
    )


def _becomes_tired_world(view: core.ReadOnlyWorldView, who: str) -> bool:
    hit = cast(num.Num, view.get_struct_field(who, needs.KEY, "hit"))
    return hit <= 1 and not view.get_struct_field(who, flags.KEY, "tired")


def _tired_case_world(view: core.ReadOnlyWorldView, who: str) -> str | None:
    is_h = bool(view.get_struct_field(who, flags.KEY, "is_h"))
    is_follow = cast(int, view.get_struct_field(who, flags.KEY, "is_follow"))
    if not (is_h or is_follow):
        return None
    constraint = view.get_table(who, npc_constraints.KEY)
    if (
        isinstance(constraint, Mapping)
        and constraint.get("kind") == npc_constraints.GROUP_SEX_TIRED_EXIT
    ):
        return None
    from Script.Design import attr_calculation

    tired_val = cast(num.Num, view.get_struct_field(who, needs.KEY, "tired"))
    if not (
        view.get_struct_field(who, flags.KEY, "tired")
        or attr_calculation.get_tired_level(num.whole(tired_val)) >= 2
    ):
        return None
    if (
        is_follow
        and view.get_struct_field(who, activity.BEHAVIOR, "behavior_id")
        != constant.Behavior.WAIT
    ):
        return "follow"
    if view.get_table(None, modes.GROUP_SEX) and is_h:
        return "group"
    if is_h and (
        not view.get_struct_field(who, flags.KEY, "unconscious_h")
        or cast(num.Num, view.get_struct_field(who, needs.KEY, "hit")) <= 1
    ):
        return "h"
    return None


def _player_spent_world(view: core.ReadOnlyWorldView) -> bool:
    hit = cast(num.Num, _struct_field(view, PLAYER, needs.KEY, "hit", 0))
    if hit > 1:
        return False
    raw_target = _char_get(view, PLAYER, activity.TARGET, 0)
    target_id = (
        raw_target
        if isinstance(raw_target, int) and not isinstance(raw_target, bool)
        else 0
    )
    if not (
        view.get_table(None, modes.GROUP_SEX)
        or _struct_field(view, str(target_id), flags.KEY, "is_h", False)
    ):
        return False
    return not _has_h_end_world(view)


def become_tired_world(view: core.ReadOnlyWorldView, who: str) -> str | None:
    """BecomeTired 的 World 原生触发：干员体力到 1 且未疲劳、未死亡、不在时停且时钟已结算"""
    if who == PLAYER:
        return None
    if _becomes_tired_world(view, who) and _npc_active_settled_world(view, who):
        return who
    return None


def player_spent_world(view: core.ReadOnlyWorldView) -> str | None:
    """PlayerSpent 的 World 原生触发：玩家力竭，在跨日结算与源石技艺中断之后"""
    if (
        _player_spent_world(view)
        and time_hooks.clock_settled_world(view)
        and time_hooks.arts_settled_world(view)
    ):
        return PLAYER
    return None


def h_end_world(view: core.ReadOnlyWorldView, who: str) -> str | None:
    """HEnd 的 World 原生触发：H 中干员疲劳且玩家未排结束，在源石技艺中断与玩家力竭之后"""
    if who == PLAYER or not view.get_struct_field(who, flags.KEY, "is_h"):
        return None
    if (
        _tired_case_world(view, who) == "h"
        and _npc_active_settled_world(view, who)
        and time_hooks.arts_settled_world(view)
        and not _player_spent_world(view)
        and not _has_h_end_world(view)
    ):
        return who
    return None


def group_exit_world(view: core.ReadOnlyWorldView, who: str) -> str | None:
    """GroupExit 的 World 原生触发：群交中干员疲劳且未排退出，在源石技艺中断与玩家力竭之后"""
    if who == PLAYER or not view.get_table(None, modes.GROUP_SEX):
        return None
    if not view.get_struct_field(who, flags.KEY, "is_h"):
        return None
    if (
        _tired_case_world(view, who) == "group"
        and _npc_active_settled_world(view, who)
        and time_hooks.arts_settled_world(view)
        and not _player_spent_world(view)
    ):
        return who
    return None


def stop_following_world(view: core.ReadOnlyWorldView, who: str) -> str | None:
    """StopFollowing 的 World 原生触发：跟随中干员疲劳或困倦，且 BecomeTired 已结算"""
    if who == PLAYER or not view.get_struct_field(who, flags.KEY, "is_follow"):
        return None
    if (
        not _becomes_tired_world(view, who)
        and _tired_case_world(view, who) == "follow"
        and _npc_active_settled_world(view, who)
    ):
        return who
    return None


def h_left_behind_world(view: core.ReadOnlyWorldView, who: str) -> str | None:
    """HLeftBehind 的 World 原生触发：玩家离开后干员仍在 H 或性爱模式中，在玩家力竭与疲劳收场之后"""
    if who == PLAYER:
        return None
    hidden = cast(int, view.get_struct_field(who, flags.KEY, "hidden_sex_mode"))
    if hidden == 5:
        return None
    unconscious = cast(
        int, view.get_struct_field(who, flags.KEY, "unconscious_h")
    )
    is_h = bool(view.get_struct_field(who, flags.KEY, "is_h"))
    exhib = cast(
        int, view.get_struct_field(who, flags.KEY, "exhibitionism_sex_mode")
    )
    if not (
        is_h or unconscious == 1 or unconscious == 5 or hidden > 0 or exhib > 0
    ):
        return None
    if _tired_case_world(view, who) is not None:
        return None
    pos = view.get_table(who, activity.POSITION)
    if (
        unconscious == 5
        and not (is_h or hidden > 0 or exhib > 0)
        and pos
        == _struct_field(
            view, PLAYER, player_ability.KEY, "air_hypnosis_position", ""
        )
    ):
        return None
    if pos == _char_get(view, PLAYER, activity.POSITION, ("0", "0")):
        return None
    if _npc_active_settled_world(view, who) and not _player_spent_world(view):
        return who
    return None


def group_invite_end_world(
    view: core.ReadOnlyWorldView, who: str
) -> str | None:
    """GroupInviteEnd 的 World 原生触发：双模式均关闭且干员仍带受邀前往标记、时钟已结算"""
    if who == PLAYER or not view.get_struct_field(
        who, flags.KEY, "go_to_join_group_sex"
    ):
        return None
    if (
        not view.get_table(None, modes.GROUP_SEX)
        and not view.get_table(None, modes.SEX_CLASS)
        and time_hooks.clock_settled_world(view)
    ):
        return who
    return None
