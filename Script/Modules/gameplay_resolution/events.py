"""
gameplay_resolution 的事件
==========================
疲劳、跟随、H 结束与邀请清理（GroupInviteEnd）是内核事件（core.event）：触发函数读 GameState，
按名单顺序检查干员，交回第一个成立的角色键；结算当场写游戏状态、画字，接着要做的行动分别记入
干员约束（npc_constraints）或玩家待续状态（player_pending），在下一次选行动时开始，要结束谁的
行动就经工作集打断他（working.interrupt），不在结算里嵌套另一次结算。
排下的打断在 ApplyEffects 里随 working.flush 生效，事件交回空效果即可。
每个条件都带"还没挂起"的检查，挂起之后不再成立。

内核不保证同时成立的事件的先后，要先等另一个事件的，前提写在触发函数里：
每个事件等这一分钟的跨日结算（NewDay，time_hooks.clock_settled）；给玩家排结束的 PlayerSpent、HEnd、GroupExit
等 ArtsBreak（time_hooks.arts_settled）；结束干员 H 的 HEnd、GroupExit、HLeftBehind
等玩家力竭（PlayerSpent）；StopFollowing 等同一干员的 BecomeTired；
HLeftBehind 等同一干员力竭的收场（tired_case）。
"""

from collections.abc import Callable, Mapping
from types import FunctionType

from Script.Core import constant, get_text, num
from Script.Kernel import core
from Script.Modules.gameplay_resolution import (
    actions,
    narrative_hooks,
    time_hooks,
)
from Script.Modules.domains import activity, flags, modes, needs
from Script.Modules.domains import npc_constraints, player_ability
from Script.Modules.domains import identity, player_pending
from Script.Protocol.narrative_payloads import StoryPayload, Text
from plugins import working_buffer as working

_: FunctionType = get_text._
""" 翻译api """

_BECOME_TIRED_TABLES: tuple[str, ...] = (
    needs.KEY,
    flags.KEY,
    activity.DEAD,
    modes.TIME_STOP,
    time_hooks.SETTLED_DAY,
)
_PLAYER_SPENT_TABLES: tuple[str, ...] = (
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
    identity.KEY,
    modes.TIME_STOP,
    time_hooks.SETTLED_DAY,
    working.OFFSTAGE,
)
_H_END_TABLES: tuple[str, ...] = (
    *_PLAYER_SPENT_TABLES,
    npc_constraints.KEY,
    activity.DEAD,
)
_STOP_FOLLOWING_TABLES: tuple[str, ...] = (
    flags.KEY,
    needs.KEY,
    npc_constraints.KEY,
    activity.BEHAVIOR,
    activity.DEAD,
    modes.GROUP_SEX,
    modes.TIME_STOP,
    time_hooks.SETTLED_DAY,
)
_H_LEFT_BEHIND_TABLES: tuple[str, ...] = (
    *_PLAYER_SPENT_TABLES,
    npc_constraints.KEY,
    activity.POSITION,
    activity.DEAD,
)
_GROUP_INVITE_END_TABLES: tuple[str, ...] = (
    flags.KEY,
    modes.GROUP_SEX,
    modes.SEX_CLASS,
    time_hooks.SETTLED_DAY,
)


def _npc_event(
    name: str,
    trigger: Callable[[working.StateView, str], str | None],
    *,
    read_tables: tuple[str, ...],
    read_clock: bool = True,
) -> Callable[[Callable[[str], core.Effects]], core.Event[str]]:
    return core.event(
        name,
        trigger,
        scope="per-protagonist",
        order_key=int,
        world_trigger=trigger,
        read_tables=read_tables,
        read_clock=read_clock,
    )


def _npc_active_settled(cid: int, game: working.StateView) -> bool:
    """该干员未死亡、不在时停中，且这一分钟时钟的结算已跑完"""
    return (
        not activity.dead(cid, game)
        and not modes.time_stop(game)
        and time_hooks.clock_settled(game)
    )


def _becomes_tired(character_id: int, game: working.StateView) -> bool:
    """
    BecomeTired 对这个干员成立：game 里这个干员的体力到 1，而还没疲劳
    Keyword arguments:
    character_id -- 干员id
    game -- 触发函数收到的 GameState 或只读世界视图，体力与疲劳标记从它读
    Return arguments:
    bool -- 成立时为真
    """
    hit = needs.get(character_id, "hit", game)
    return hit <= num.SCALE and not flags.get(character_id, "tired", game)


def tired_case(
    character_id: int,
    game: working.StateView,
    stored: Mapping[str, bool | int] | None = None,
) -> str | None:
    """
    疲劳或困倦的干员在 H 或跟随中时该怎么收场
    Keyword arguments:
    character_id -- 干员id
    game -- 触发函数收到的 GameState 或只读世界视图，疲劳、体力、标记、群交模式、计划队列与当前行为从它读
    stored -- 可选，已读出的非默认标记映射，避免热路径重复查找
    Return arguments:
    str | None -- "follow" 停止跟随，"group" 退出群交，"h" 结束 H，None 不用收场。
    已排上力竭退出群交的干员也是 None，因为退出开始前群交可能已经转成普通 H
    """
    if stored is None:
        is_h = flags.get(character_id, "is_h", game)
        is_follow = flags.get(character_id, "is_follow", game)
    else:
        if not stored:
            return None
        is_h = bool(stored.get("is_h", False))
        is_follow = stored.get("is_follow", 0)
    if not (is_h or is_follow):
        return None
    if npc_constraints.is_exiting_group_sex(character_id, game):
        return None
    from Script.Design import attr_calculation

    tired_flag = (
        flags.get(character_id, "tired", game)
        if stored is None
        else stored.get("tired", False)
    )
    if not (
        tired_flag
        or attr_calculation.get_tired_level(
            num.from_int(num.whole(needs.get(character_id, "tired", game)))
        )
        >= 2
    ):
        return None
    if (
        is_follow
        and activity.behavior_id(character_id, game) != constant.Behavior.WAIT
    ):
        return "follow"
    if modes.group_sex(game) and is_h:
        return "group"
    unconscious = (
        flags.get(character_id, "unconscious_h", game)
        if stored is None
        else stored.get("unconscious_h", 0)
    )
    if is_h and (
        not unconscious or needs.get(character_id, "hit", game) <= num.SCALE
    ):
        return "h"
    return None


def _become_tired_for(game: working.StateView, who: str) -> str | None:
    """BecomeTired 的单主角触发：干员体力到 1 且未疲劳、未死亡、不在时停且时钟已结算"""
    if who == actions.PLAYER:
        return None
    cid = int(who)
    if _becomes_tired(cid, game) and _npc_active_settled(cid, game):
        return who
    return None


@_npc_event(
    "gameplay_resolution.events.BecomeTired",
    _become_tired_for,
    read_tables=_BECOME_TIRED_TABLES,
)
def become_tired(who: str) -> core.Effects:
    """
    R1 BecomeTired：干员疲劳
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 空
    """
    character_id = int(who)
    flags.set(character_id, tired=True)
    return ()


def _player_spent(game: working.StateView) -> bool:
    """
    玩家力竭：game 里玩家的体力到 1，而还在 H 或群交中，玩家尚未挂起任何 H 或群交的结束
    （已挂起别的结束时 plan_h_end 与 plan_group_sex_end 什么也不写，所以已挂起就算已收场）
    Keyword arguments:
    game -- 当前的 GameState 或只读世界视图，体力、标记、群交模式、玩家待续状态与交互对象从它读
    Return arguments:
    bool -- 成立时为真
    """
    if needs.get(0, "hit", game) > num.SCALE:
        return False
    target_id = activity.target(0, game)
    if not (modes.group_sex(game) or flags.get(target_id, "is_h", game)):
        return False
    return not player_pending.has_h_end(game)


def _player_spent_when(game: working.StateView) -> str | None:
    """
    R5 的触发：玩家力竭，在这一分钟时钟的结算与源石技艺中断之后
    Keyword arguments:
    game -- 当前的 GameState 或只读世界视图
    Return arguments:
    str | None -- 成立时为玩家的键
    """
    if (
        _player_spent(game)
        and time_hooks.clock_settled(game)
        and time_hooks.arts_settled(game)
    ):
        return actions.PLAYER
    return None


@core.event(
    "gameplay_resolution.events.PlayerSpent",
    _player_spent_when,
    world_trigger=_player_spent_when,
    read_tables=_PLAYER_SPENT_TABLES,
    read_clock=True,
)
def player_spent(who: str) -> core.Effects:
    """
    R5 PlayerSpent：玩家力竭，群交或 H 结束；玩家的结束行动排进队列
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 交互对象们的打断
    """
    from Script.System.Instruct_System import handle_instruct

    character_id = int(who)
    character_data: identity.Identity = identity.of(character_id)
    if flags.get(character_id, "is_h"):
        _notice(character_data.name + _("太累了，无法继续H\n"))
    flags.set(character_id, tired=False)
    if modes.group_sex():
        return handle_instruct.plan_group_sex_end(
            constant.Behavior.GROUP_SEX_PL_HP_0_END
        )
    return handle_instruct.plan_h_end(constant.Behavior.H_HP_0)


def _h_end_for(game: working.StateView, who: str) -> str | None:
    """R4 单主角触发：H 中干员疲劳且玩家未排 T_H_HP_0，在源石技艺中断与玩家力竭之后"""
    if who == actions.PLAYER:
        return None
    cid = int(who)
    if not flags.get(cid, "is_h", game):
        return None
    if (
        tired_case(cid, game) == "h"
        and _npc_active_settled(cid, game)
        and time_hooks.arts_settled(game)
        and not _player_spent(game)
        and not player_pending.has_h_end(game)
    ):
        return who
    return None


@_npc_event(
    "gameplay_resolution.events.HEnd",
    _h_end_for,
    read_tables=_H_END_TABLES,
)
def h_end(who: str) -> core.Effects:
    """
    R4 HEnd：干员太累，H 结束；玩家的 T_H_HP_0 排进队列
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 交互对象的打断
    """
    from Script.System.Instruct_System import handle_instruct

    character_id = int(who)
    character_data: identity.Identity = identity.of(character_id)
    flags.set(character_id, is_h=False)
    _notice(character_data.name + _("太累了，H 结束\n"))
    return handle_instruct.plan_h_end(constant.Behavior.T_H_HP_0)


def _group_exit_for(game: working.StateView, who: str) -> str | None:
    """R3 单主角触发：群交中干员疲劳且未排退出，在源石技艺中断与玩家力竭之后"""
    if who == actions.PLAYER or not modes.group_sex(game):
        return None
    cid = int(who)
    if not flags.get(cid, "is_h", game):
        return None
    if (
        tired_case(cid, game) == "group"
        and _npc_active_settled(cid, game)
        and time_hooks.arts_settled(game)
        and not _player_spent(game)
    ):
        return who
    return None


@_npc_event(
    "gameplay_resolution.events.GroupExit",
    _group_exit_for,
    read_tables=_H_END_TABLES,
)
def group_exit(who: str) -> core.Effects:
    """
    R3 GroupExit 与 R7 GroupShrinks：干员力竭退出群交，剩下的人数决定群交是转成普通 H 还是结束
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 空（排给别人的打断由计划队列交回内核）
    """
    from Script.Design import handle_npc_ai

    character_id = int(who)
    handle_npc_ai.commit_group_sex_tired_exit(character_id)
    return ()


def _stop_following_for(game: working.StateView, who: str) -> str | None:
    """R2 单主角触发：跟随中干员疲劳或困倦，且 BecomeTired 已结算"""
    if who == actions.PLAYER:
        return None
    cid = int(who)
    if not flags.get(cid, "is_follow", game):
        return None
    if (
        not _becomes_tired(cid, game)
        and tired_case(cid, game) == "follow"
        and _npc_active_settled(cid, game)
    ):
        return who
    return None


@_npc_event(
    "gameplay_resolution.events.StopFollowing",
    _stop_following_for,
    read_tables=_STOP_FOLLOWING_TABLES,
)
def stop_following(who: str) -> core.Effects:
    """
    R2 StopFollowing：干员太累或太困，不再跟随
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 空
    """
    character_id = int(who)
    character_data: identity.Identity = identity.of(character_id)
    text = (
        _("太累了，无法继续跟随\n")
        if flags.get(character_id, "tired")
        else _("太困了，无法继续跟随\n")
    )
    _notice(character_data.name + text)
    flags.set(character_id, is_follow=0)
    return ()


def _h_left_behind_for(game: working.StateView, who: str) -> str | None:
    """HLeftBehind 单主角触发：玩家离开后干员仍在 H 或性爱模式中，在玩家力竭与疲劳收场之后"""
    if who == actions.PLAYER:
        return None
    cid = int(who)
    if (
        _left_behind(cid, game)
        and _npc_active_settled(cid, game)
        and not _player_spent(game)
    ):
        return who
    return None


def _left_behind(character_id: int, game: working.StateView) -> bool:
    """
    这个干员被留在 H 里：玩家离开了场景，干员还在 H 或某种性爱模式中，且没有要先收场的疲劳
    Keyword arguments:
    character_id -- 干员id
    game -- 触发函数收到的 GameState 或只读世界视图，交给 tired_case，标记、干员位置与空气催眠位置也从它读
    Return arguments:
    bool -- 成立时为真
    """
    hidden = flags.get(character_id, "hidden_sex_mode", game)
    if hidden == 5:
        return False
    unconscious = flags.get(character_id, "unconscious_h", game)
    is_h = flags.get(character_id, "is_h", game)
    exhib = flags.get(character_id, "exhibitionism_sex_mode", game)
    if not (
        is_h or unconscious == 1 or unconscious == 5 or hidden > 0 or exhib > 0
    ):
        return False
    if tired_case(character_id, game) is not None:
        return False
    if (
        unconscious == 5
        and not (is_h or hidden > 0 or exhib > 0)
        and activity.position(character_id, game)
        == player_ability.get(0, "air_hypnosis_position", game)
    ):
        return False
    from Script.Design import handle_premise

    return bool(handle_premise.handle_not_in_player_scene(character_id))


@_npc_event(
    "gameplay_resolution.events.HLeftBehind",
    _h_left_behind_for,
    read_tables=_H_LEFT_BEHIND_TABLES,
)
def h_left_behind(who: str) -> core.Effects:
    """
    HLeftBehind：玩家离开后，留下的干员的 H 与各种性爱模式结束
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 空（H 中的干员排上结束 H 并被打断，由计划队列交给内核）
    """
    from Script.Design import handle_npc_ai_in_h

    handle_npc_ai_in_h.end_h_left_behind(int(who))
    return ()


def _group_invite_end_for(game: working.StateView, who: str) -> str | None:
    """
    GroupInviteEnd 单主角触发：群交与性技实操课均已关闭，干员仍带受邀前往标记且时钟已结算
    Keyword arguments:
    game -- 触发函数收到的 GameState 或只读世界视图
    who -- 角色键
    Return arguments:
    str | None -- 成立时交回角色键，否则为 None
    """
    if who == actions.PLAYER:
        return None
    if (
        flags.get(int(who), "go_to_join_group_sex", game)
        and not modes.group_sex(game)
        and not modes.sex_class(game)
        and time_hooks.clock_settled(game)
    ):
        return who
    return None


@_npc_event(
    "gameplay_resolution.events.GroupInviteEnd",
    _group_invite_end_for,
    read_tables=_GROUP_INVITE_END_TABLES,
)
def group_invite_end(who: str) -> core.Effects:
    """
    GroupInviteEnd：群交与性技实操课均已结束，清理干员的受邀前往标记
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 空
    """
    flags.set(int(who), go_to_join_group_sex=False)
    return ()


def _notice(text: str) -> None:
    """
    把事件流程提示按配置文本宽度发成一个纯提示剧情载荷。
    Keyword arguments:
    text -- str，提示文本
    Return arguments:
    None -- 无返回值
    """
    notice = Text(text, use_text_width=True)
    narrative_hooks.emit_story(StoryPayload(notice=(notice,)))
