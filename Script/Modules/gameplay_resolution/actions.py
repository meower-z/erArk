"""
gameplay_resolution 的行为收尾与角色行动投影
============================================
游戏数据存在内核的 GameState 里，经 domains 下的领域模块读写。GameState 给每个角色记下当前的行动：
action_id 是行动的种类，action_data 是意图（intent.Intent），开始分钟与时长同角色的当前行为
（activity.behavior）。内核时钟是游戏日历上的分钟数（game_time.minutes）。
一个行为的一生是三步，玩家与干员一样：
- PickNextAction：只读，交回一个行动（队首、玩家的选择或状态机）。
- StartAction：开始门（start_gate）、开始前的复查（starts.recheck）、时停（time_stop，最里层），
  再由 starts.behave 照着意图写游戏状态并结算。
- 行为的结束（wrap_up，由 starts.starter 登记）：行为用完时间或被打断后，内核在事件后、选行动前运行一次。
  正常数值已由 time_elapse 结算到此刻，仅时停中玩家 0 分钟行动经 settle_time_stop_action 补结算，
  随后收掉行为（end_action）并跑选行动前的检查。
0 分钟的编辑（edits.EDIT）与 kernel.Idle 没有结束函数，所以不收尾。
事件 TargetLeft：干员的交互对象离开了它所在的场景，它的行为在此刻结束。
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import cast, overload

from immutables import Map

from Script.Core import constant, get_text
from Script.Design import game_time
from Script.Kernel import core, schema
from Script.Modules.gameplay_resolution import time_hooks
from Script.Modules.gameplay_resolution import intent
from Script.Modules.domains import (
    _store,
    activity,
    flags,
    modes,
    roster as roster_domain,
)

PLAYER = "0"
""" 玩家在 GameState.characters 里的键 """

_ = get_text._
""" 翻译api """

OPEN = "open"
""" 存档的内核状态里可能带的角色数据键：为真表示行为开始了、还没收尾；读档时由 project 换掉 """
TICKED = "ticked"
""" 全局数据的键：上一次连续时间演化结算到的时钟；缺省（None）表示未写入，读取时回退为当前 game.clock """
SETTLED_DAY = "settled_day"
""" 全局数据的键：已结算新一天的游戏日序号；缺省（None）表示未写入，读取时回退为 game_time.day(game.clock) """

schema.declare_scalar(TICKED, "global", schema.Time(None), sparse=True)
schema.declare_scalar(
    SETTLED_DAY, "global", schema.Int(0), default=None, sparse=True
)
schema.declare_scalar(OPEN, "character", schema.Bool(False))

ticked = time_hooks.ticked
settled_day = time_hooks.settled_day

behave = core.Start(intent.KIND_PREFIX + "Behavior")
""" 通用种类 Behavior 的行动；开始函数由 starts 登记 """

minutes = game_time.minutes
""" 游戏时间换成内核时钟的分钟数 """


@core.input_hook(core.start_action)
def time_stop(act: core.Action) -> tuple[core.Action]:
    """
    StartAction 最里层的输入钩子：时停中玩家的行动在内核里是 0 分钟，名义分钟数留在行动数据里。
    它在开始门与开始前的复查（starts.recheck）之后运行，门或复查换上的行动同样是 0 分钟，时钟不动。
    开始的是解除时停（TIME_STOP_OFF）时不换：它的结算关掉时停，时钟照名义分钟数前进
    Keyword arguments:
    act -- 要开始的行动
    Return arguments:
    tuple -- 交给内层的行动
    """
    data = act.action_data
    if (
        act.who == PLAYER
        and modes.time_stop()
        and isinstance(data, Mapping)
        and "behavior_id" in data
        and data["behavior_id"] != constant.Behavior.TIME_STOP_OFF
    ):
        return (replace(act, duration=0),)
    return (act,)


def wrap_up(act: core.Action) -> core.Effects:
    """
    行为的结束函数：收掉行为（时停中玩家的 0 分钟行动先按名义时长结算）；
    玩家另跑寻路的下一段、交互对象、实时数据、自动存档与成就，
    干员另跑选行动前的检查（handle_npc_ai.before_pick）
    Keyword arguments:
    act -- 结束的行动
    Return arguments:
    Effects -- 空
    """
    from Script.Design import character_behavior, handle_npc_ai

    who = int(act.who)
    if who == 0 and act.duration == 0 and modes.time_stop():
        time_hooks.settle_time_stop_action()
    character_behavior.end_action(who)
    if who == 0:
        character_behavior.player_after_end()
    else:
        handle_npc_ai.before_pick(who)
    return ()


def _target_left_for(game: _store.StateView, who: str) -> str | None:
    """
    TargetLeft 的单主角触发：该干员的行为还在进行，交互对象已不在同场景，且这一分钟时钟已结算
    Keyword arguments:
    game -- 当前状态或只读世界视图，交给 character_behavior.target_left
    who -- 干员角色键
    Return arguments:
    str | None -- 该提前结束时返回 who，否则为 None
    """
    if who == PLAYER:
        return None
    act = (
        cast(core.ReadOnlyWorldView, game).action(who)
        if isinstance(game, core.WorldReader)
        else game.characters[who].action
    )
    if not core.has_end(act) or act.status is not core.ActionStatus.IN_PROGRESS:
        return None
    from Script.Design import character_behavior

    if not character_behavior.target_left(int(who), game):
        return None
    if act.end_time <= game.clock or not time_hooks.clock_settled(game):
        return None
    return who


@core.event(
    "gameplay_resolution.actions.TargetLeft",
    _target_left_for,
    scope="per-protagonist",
    order_key=int,
    world_trigger=_target_left_for,
    read_tables=(
        activity.TARGET,
        flags.KEY,
        activity.POSITION,
        time_hooks.SETTLED_DAY,
        _store.OFFSTAGE,
    ),
    read_clock=True,
    read_actions=True,
    read_roster=True,
)
def target_left(who: str) -> core.Effects:
    """
    交互对象离开了：干员的行为在此刻结束，随后由它的结束函数（wrap_up）收尾
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Effects -- 结束行动的 Interrupt
    """
    return (core.Interrupt(who),)


def _intent_of(behavior: activity.Behavior) -> intent.Intent:
    """
    角色的当前行为写成意图（新游戏、没有内核状态的旧存档）
    Keyword arguments:
    behavior -- 读出的当前行为
    Return arguments:
    Intent -- 行为id与分钟数
    """
    return intent.Intent(
        behavior_id=behavior.behavior_id, minutes=int(behavior.duration)
    )


def state_from_cache(
    clock: int | None = None, base: core.GameState | None = None
) -> core.GameState:
    """
    由在编名单与角色的当前行为在 clock 这一分钟投影出新的 GameState（新游戏、新周目、没有内核状态的旧存档）
    名单上每个角色（玩家与 roster.active_sorted(base) 里的干员）的行动取 activity.behavior 的开始时间与分钟数，
    开始时间没设过时从 clock 开始，已有角色数据沿用 base.characters 中的条目。
    干员的行动按 intent.action_id_for(behavior_id) 定下种类，到时由 wrap_up 收尾；玩家的是同样起止的 kernel.Idle，到时不收尾，直接选下一个行动。
    全局数据的 ticked 是 clock，settled_day 是 clock 所在的游戏日
    Keyword arguments:
    clock -- 投影的时钟（分钟），None 时为内核此刻的时钟
    base -- 已有角色表来源，None 时读取当前缓冲区且新角色数据为空
    Return arguments:
    GameState -- 投影出的 GameState
    """
    if clock is None:
        clock = minutes(game_time.now())
    existing = base.characters if base is not None else core.EMPTY_CHARACTERS
    npcs = [
        str(int(roster_domain.require_eligible(cid)))
        for cid in roster_domain.active_sorted(base)
    ]
    characters_mut = core.EMPTY_CHARACTERS.mutate()
    for who in (PLAYER, *npcs):
        behavior = activity.behavior(int(who))
        start = clock
        if behavior.start_time.year > 1:
            start = minutes(behavior.start_time)
        act = core.Action(
            who,
            intent.action_id_for(behavior.behavior_id),
            cast(core.JSON, dict(_intent_of(behavior))),
            start,
            int(behavior.duration),
        )
        if who == PLAYER:
            act = _idle(act)
        held = existing[who].data if who in existing else core.EMPTY_DATA
        characters_mut[who] = core.Character(act, held)
    data: core.StateData = Map(
        {
            TICKED: clock,
            SETTLED_DAY: game_time.day(clock),
        }
    )
    return core.GameState(clock, characters_mut.finish(), data)


def _idle(act: core.Action) -> core.Action:
    """
    同样起止的 kernel.Idle：到时不收尾
    Keyword arguments:
    act -- 行动
    Return arguments:
    Action -- 换成 kernel.Idle 的行动
    """
    return core.Action(act.who, core.idle.name, None, act.start, act.duration)


def _active_npc_keys(world: core.World) -> list[str]:
    ids = sorted(
        int(who)
        for who in world.character_keys()
        if who and who[0] != "0" and who.isascii() and who.isdigit()
    )
    return [str(int(roster_domain.require_eligible(cid))) for cid in ids]


def world_from_cache(world: core.World, clock: int | None = None) -> core.World:
    """在 World 上直接由在编名单与角色当前行为投影玩家与干员行动，并补齐缺失的全局时钟水位"""
    target_clock = minutes(game_time.now()) if clock is None else clock
    npcs = _active_npc_keys(world)
    keep = {PLAYER, *npcs}
    for who in list(world.character_keys()):
        if who not in keep:
            world.remove_character(who)
    for who in (PLAYER, *npcs):
        behavior = activity.behavior(int(who))
        start = target_clock
        if behavior.start_time.year > 1:
            start = minutes(behavior.start_time)
        act = core.Action(
            who,
            intent.action_id_for(behavior.behavior_id),
            cast(core.JSON, dict(_intent_of(behavior))),
            start,
            int(behavior.duration),
        )
        if who == PLAYER:
            act = _idle(act)
        if world.has_character(who):
            world.set_action(who, act)
        else:
            world.add_character(who, act)
    if not world.has_table(None, TICKED):
        world.set_table(None, TICKED, target_clock)
    if not world.has_table(None, SETTLED_DAY):
        world.set_table(None, SETTLED_DAY, game_time.day(target_clock))
    return world


def drifted() -> list[int]:
    """
    行为还在进行（有结束函数且为进行中、未到结束时刻）的角色里，activity.behavior 的开始或分钟数与
    World 里的行动不一致的角色。已结束、被打断或已收尾的行动不比
    Return arguments:
    list -- 角色id
    """
    world = core.read_only_world()
    found = []
    for who in world.character_keys():
        act = world.action(who)
        if (
            not core.has_end(act)
            or act.status is not core.ActionStatus.IN_PROGRESS
            or act.end_time <= world.clock
        ):
            continue
        behavior = activity.behavior(int(who))
        if (
            minutes(behavior.start_time) != act.start
            or behavior.duration != act.duration
        ):
            found.append(int(who))
    found.sort()
    return found


def project_world(world: core.World) -> core.World:
    """
    Reset 步骤（World 直操作）：不含玩家 0 时由领域数据与已有在编角色在 world.clock 就地投影；
    已有玩家 0 时校验在编干员资格并清理历史 open 键（open 非真者换为同起止 kernel.Idle）
    """
    keys = world.character_keys()
    if world.has_character(PLAYER):
        for who in keys:
            if who != PLAYER and who.isdigit():
                roster_domain.require_eligible(int(who))
        if not any(world.has_table(who, OPEN) for who in keys):
            return world
        for who in keys:
            has_open = world.has_table(who, OPEN)
            opened = world.get_table(who, OPEN) if has_open else None
            if opened is not True:
                world.set_action(who, _idle(world.action(who)))
            if has_open:
                world.delete_table(who, OPEN)
        return world
    return world_from_cache(world, world.clock)


@overload
def project(new: core.World) -> core.World: ...


@overload
def project(new: core.GameState) -> core.GameState: ...


def project(new: core.World | core.GameState) -> core.World | core.GameState:
    """
    Reset 步骤：支持 World 就地投影与冷快照 GameState 投影；
    不含玩家 0 时投影角色并补齐缺失水位，已有玩家 0 时校验资格并清理历史 open 键
    Keyword arguments:
    new -- 换入的 World 或 GameState
    Return arguments:
    World | GameState -- 带角色的 World 或 GameState
    """
    if isinstance(new, core.World):
        return project_world(new)
    if PLAYER in new.characters:
        for who in new.characters:
            if who != PLAYER and who.isdigit():
                roster_domain.require_eligible(int(who))
        if not any(OPEN in c.data for c in new.characters.values()):
            return new
        characters_mut = core.EMPTY_CHARACTERS.mutate()
        for who, c in new.characters.items():
            act = c.action if c.data.get(OPEN) is True else _idle(c.action)
            cleaned = c.data.delete(OPEN) if OPEN in c.data else c.data
            characters_mut[who] = core.Character(act, cleaned)
        return core.GameState(
            new.clock, characters_mut.finish(), new.data, new.index
        )
    projected = state_from_cache(new.clock, new)
    return core.with_data(projected, new.data)
