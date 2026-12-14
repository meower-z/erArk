"""
gameplay_resolution 时钟：两步 TimeElapse 连续演化、0 点 NewDay 与边界夹紧钩子
==============================================================================
游戏只有一个时钟，就是内核的 clock（游戏日历上的分钟数，game_time.now() 读它）。
随时间变化的数值直接由两步时间流逝结算：
- ClampTimeElapse（stop_at_boundary）：无条件将单步时间推进夹紧至最多 5 分钟，同时夹紧到
  下一个 0 点、最早到期的进行中委托与已知 NPC 提前结束时刻，保证休息/睡觉/淋浴等中途检查
  至少每 5 分钟执行一次，且 NewDay、外勤委托与预约时刻准时触发。
- TimeElapse（evolve_time）：clock 更新后，将每个在编存活角色从 ticked 连续演化到此刻，
  到点该提前结束的干员发 Interrupt，刷新外勤委托，让被吵醒的角色（needs.sleep_noise）
  同一步醒来（_wake_the_woken），更新 ticked，以 CommitCause == "time_elapse" 提交；
  未推进时间（clock <= ticked）时不写任何值。数值按分钟精确累加，怎样切段合计都一样。
- 时停中玩家 0 分钟行动时钟不前进，收尾时经 settle_time_stop_action 按名义时长补结算；
  其余行动已由 time_elapse 结算到此刻，actions.wrap_up 不再重复结算。
本模块不在顶层导入 gameplay_resolution 的模块：actions 先导入本模块，NewDay 排在事件表最前面。
NewDay、ArtsBreak、OrphanClass 为全局事件；先后由条件写明：别的事件等跨日结算（clock_settled），
给玩家排结束的事件等 ArtsBreak（arts_settled）。
"""

from typing import Any, cast

from plugins import clock_beat_registry
from Script.Design import game_time
from Script.Kernel import contract, core
from Script.Modules.domains import (
    _store,
    activity,
    commission,
    flags,
    identity,
    modes,
    needs,
    player_ability,
    player_pending,
)

PERIODIC_STOP_MINUTES = 5
""" 单步时间流逝的最大分钟数：无论场上是否安静，至少每 5 分钟止钟一次做连续演化与中途提前结束检查 """
TICKED = "ticked"
""" GameState 的全局键：上一次连续时间演化结算到的时钟（同 actions.TICKED） """
SETTLED_DAY = "settled_day"
""" GameState 的全局键：已跑过新一天结算的游戏日（同 actions.SETTLED_DAY） """
LEGACY_REALTIME_SETTLE_BEAT = "legacy.realtime_settle"
""" 旧版 realtime_settle 在 clock_beat_registry 登记表中的节拍名称 """
LEGACY_REALTIME_POST_SETTLE_BEAT = "legacy.realtime_settle_post"
""" 旧版 realtime_settle 在主节拍之后执行的收尾节拍名称 """


def _active_minutes(key: str, character_id: int, since: int, until: int) -> int:
    raw_start = activity.start_datetime.field.get(key)
    start = raw_start if type(raw_start) is int else None
    return clock_beat_registry.overlap_minutes(
        start, activity.duration(character_id), since, until
    )


def _legacy_realtime_settle_beat(
    _handle: contract.WriteHandle, beat: clock_beat_registry.CharacterBeat
) -> None:
    from Script.Settle import realtime_settle

    character_id = int(beat.who)
    since_dt = game_time.at(beat.since)
    until_dt = game_time.at(beat.until)
    realtime_settle.character_aotu_change_value(
        character_id, until_dt, since_dt
    )
    realtime_settle.change_character_persistent_state(character_id)


def _legacy_realtime_post_settle_beat(
    handle: contract.WriteHandle, beat: clock_beat_registry.CharacterBeat
) -> None:
    from Script.Settle import realtime_settle

    realtime_settle.settle_post_beat(handle, beat)


clock_beat_registry.register_beat(
    LEGACY_REALTIME_SETTLE_BEAT,
    _legacy_realtime_settle_beat,
    owner=__name__,
    phase=-1,
)
clock_beat_registry.register_beat(
    LEGACY_REALTIME_POST_SETTLE_BEAT,
    _legacy_realtime_post_settle_beat,
    owner=__name__,
    phase=1,
)


@core.output_hook(core.reset)
def mark_clock(game: core.GameState) -> core.GameState:
    """
    kernel.Reset 的输出钩子：换进来的 GameState 没有 ticked / settled_day 时（没有这两项的旧内核状态），
    从它的时钟记起
    Keyword arguments:
    game -- 新的 GameState
    Return arguments:
    GameState -- 带上两项的 GameState
    """
    if TICKED in game.data and SETTLED_DAY in game.data:
        return game
    updates: dict[str, core.JSON] = {}
    if TICKED not in game.data:
        updates[TICKED] = game.clock
    if SETTLED_DAY not in game.data:
        updates[SETTLED_DAY] = game_time.day(game.clock)
    return core.with_data(game, updates)


def _current_view(game: _store.StateView | None) -> _store.StateView:
    return _store.reader(game)


def ticked(
    game: _store.StateView | None = None, *, at_boundary: bool = False
) -> int:
    """
    上一次连续时间演化结算到的时钟；未记录时返回当前时钟
    Keyword arguments:
    game -- GameState 或只读世界视图，缺省时读取当前只读状态
    at_boundary -- 未指定视图时读取本步结算前的值
    Return arguments:
    int -- 内核时钟上的分钟数
    """
    current = None if game is None and at_boundary else _current_view(game)
    if current is None:
        raw = core.boundary_value(None, TICKED)
    elif isinstance(current, core.WorldReader):
        raw = cast(Any, current).get_table(None, TICKED)
    else:
        raw = core.value(current, None, TICKED)
    if type(raw) is int:
        return raw
    return core.clock() if current is None else current.clock


def settled_day(game: _store.StateView | None = None) -> int:
    """
    已跑过新一天结算的游戏日；未记录时返回当前时钟所在游戏日
    Keyword arguments:
    game -- GameState 或只读世界视图，缺省时读取当前只读状态
    Return arguments:
    int -- 游戏日序号（game_time.day）
    """
    current = _current_view(game)
    raw = (
        cast(Any, current).get_table(None, SETTLED_DAY)
        if isinstance(current, core.WorldReader)
        else core.value(current, None, SETTLED_DAY)
    )
    return raw if type(raw) is int else game_time.day(current.clock)


def _wake_the_woken() -> None:
    """时间结算里被吵醒的角色（needs.sleep_noise）在这一步醒来：按角色id依次结算，取出各自的记录"""
    woken = needs.noise_woken()
    if not woken:
        return
    from Script.Design import handle_npc_ai_in_h

    for cid in sorted(woken):
        handle_npc_ai_in_h.wake_by_noise(needs.take_woken(cid), cid)


def settle_time_stop_action() -> None:
    """
    时停中玩家 0 分钟行动收尾时的名义时长结算：
    时钟未推进（未经过 time_elapse），按 activity.behavior 的名义分钟数结算玩家随时间变化的数值与持续状态，
    被吵醒的角色随即醒来
    """
    game = core.world()
    if not modes.time_stop(game):
        return
    character_data = identity.get(0, game)
    if character_data is None or activity.dead(character_data.cid):
        return
    duration = activity.duration(0)
    if (
        game_time.minutes(activity.start_datetime(0)) == game.clock
        and duration > 0
    ):
        clock_beat_registry.run_character_beat(
            contract.WriteHandle(game, core.state()),
            clock_beat_registry.CharacterBeat(
                who="0",
                since=game.clock,
                until=game.clock + duration,
                active_minutes=duration,
                time_stop=True,
            ),
        )
        _wake_the_woken()


@core.output_hook(core.time_elapse)
def evolve_time(effects: core.Effects) -> core.Effects:
    """
    kernel.TimeElapse 的输出钩子：时钟从 ticked 推进到当前 clock 后，
    把每个在编存活角色从 ticked 连续演化到此刻；仍在进行中且到点该提前结束的干员发出 Interrupt；
    再刷新外勤委托并让本步被吵醒的角色醒来，最后把 ticked 更新为此刻。
    未推进时间（clock <= ticked）时不做任何写入，原样返回已有效果
    Keyword arguments:
    effects -- 内层 TimeElapse 钩子已产出的效果
    Return arguments:
    Effects -- 合并后的效果（原有效果、提前结束打断与 ticked 水位更新）
    """
    world = core.world()
    since = ticked(world)
    clock = world.clock
    if clock <= since:
        return effects
    from Script.Design import handle_npc_ai
    from Script.System.Field_Commission_System import field_commission_function

    stops: list[core.Effect] = []
    handle = contract.WriteHandle(world, core.state())
    for key in sorted(world.character_keys(), key=int):
        character_id = int(key)
        character_data = identity.get(character_id)
        if character_data is None or activity.dead(character_data.cid):
            continue
        clock_beat_registry.run_character_beat(
            handle,
            clock_beat_registry.CharacterBeat(
                who=key,
                since=since,
                until=clock,
                active_minutes=_active_minutes(key, character_id, since, clock),
                time_stop=False,
            ),
        )
        if character_id:
            act = world.action(key)
            if (
                act.status is core.ActionStatus.IN_PROGRESS
                and act.end_time > clock
                and handle_npc_ai.early_end(character_id)
            ):
                stops.append(core.Interrupt(key))
    field_commission_function.update_field_commission()
    _wake_the_woken()
    return (*effects, *stops, core.StateChange(None, TICKED, since, clock))


def _new_day_due(game: _store.StateView) -> int | None:
    """
    NewDay 的触发：时钟进了 settled_day 之后的一天
    Keyword arguments:
    game -- GameState 或只读世界视图
    Return arguments:
    int | None -- 该跑新一天的结算时为今天的游戏日，否则为 None
    """
    today = game_time.day(game.clock)
    if today > settled_day(game):
        return today
    return None


@core.event(
    "gameplay_resolution.time_hooks.NewDay",
    _new_day_due,
    read_tables=(SETTLED_DAY,),
    read_clock=True,
)
def new_day(today: int) -> core.Effects:
    """
    新一天的结算（past_day_settle.update_new_day），settled_day 记成今天
    Keyword arguments:
    today -- 今天的游戏日
    Return arguments:
    Effects -- settled_day 的变化
    """
    from Script.Settle import past_day_settle

    settled = settled_day(core.world())
    if today <= settled:
        return ()
    past_day_settle.update_new_day()
    return (core.StateChange(None, SETTLED_DAY, settled, today),)


def clock_settled(game: _store.StateView) -> bool:
    """
    这一分钟的跨日结算（NewDay）是否已跑完；别的事件以此为前提
    Keyword arguments:
    game -- GameState 或只读世界视图
    Return arguments:
    bool -- NewDay 不成立时为真
    """
    return _new_day_due(game) is None


@core.input_hook(core.clamp_time_elapse)
def stop_at_boundary(start: int, end: int) -> tuple[int, int]:
    """
    时钟单步最多推进 PERIODIC_STOP_MINUTES（5 分钟），并夹紧到下一个 0 点、
    最早到期的进行中外勤委托以及最早的已知 NPC 提前结束时刻（学生上课退场、助理早安问候），
    保证中途提前结束检查至少每 5 分钟执行一次，且 NewDay、外勤委托与已知时刻准时触发
    Keyword arguments:
    start -- 流逝前的时钟
    end -- 流逝到的时钟（内核里最早的行动结束）
    Return arguments:
    tuple -- 交给内层的 (start, 终点)
    """
    bound = min(
        end, start + PERIODIC_STOP_MINUTES, game_time.next_midnight(start)
    )
    due = commission.next_end_after(start)
    if due is not None and due < bound:
        bound = due
    if bound > start + 1:
        from Script.Design import handle_npc_ai

        early = handle_npc_ai.next_early_end_after(core.world(), start, bound)
        if early is not None and early < bound:
            bound = early
    return (start, bound)


def _arts_break_due(game: _store.StateView) -> bool | None:
    """
    ArtsBreak 的触发：这一分钟跨日结算跑完了，玩家理智耗尽，还有源石技艺开着、解除还没排上
    Keyword arguments:
    game -- 当前的 GameState 或只读世界视图
    Return arguments:
    bool | None -- 该中断技艺时为 True，否则为 None
    """
    from Script.Settle import realtime_settle

    if realtime_settle.arts_break_due(game) and clock_settled(game):
        return True
    return None


def arts_settled(game: _store.StateView) -> bool:
    """
    源石技艺中断是否已结算；给玩家排结束的事件以此为前提，玩家的解除技艺排在这些结束之前
    Keyword arguments:
    game -- 当前的 GameState 或只读世界视图
    Return arguments:
    bool -- ArtsBreak 不成立时为真
    """
    return _arts_break_due(game) is None


@core.event(
    "gameplay_resolution.time_hooks.ArtsBreak",
    _arts_break_due,
    read_tables=(
        needs.KEY,
        activity.BEHAVIOR,
        player_ability.KEY,
        activity.TARGET,
        flags.KEY,
        identity.KEY,
        modes.TIME_STOP,
        player_pending.ARTS_HYPNOSIS_CANCEL,
        player_pending.ARTS_TIME_STOP_OFF,
        SETTLED_DAY,
        _store.OFFSTAGE,
    ),
    read_clock=True,
)
def arts_break(_due: bool) -> core.Effects:
    """
    源石技艺中断：关透视，给玩家排上解除催眠与解除时停，在玩家接下来的选择里开始
    Keyword arguments:
    _due -- 触发交回的 True
    Return arguments:
    Effects -- 排行动时要交回内核的打断
    """
    from Script.Settle import realtime_settle

    return realtime_settle.break_arts()


def _orphan_class_due(game: _store.StateView) -> bool | None:
    """
    OrphanClass 的触发：这一分钟跨日结算跑完了，课堂模式开着，玩家却已不在 H（课堂 H 以别的方式结束了）
    Keyword arguments:
    game -- 当前的 GameState 或只读世界视图
    Return arguments:
    bool | None -- 该下课时为 True，否则为 None
    """
    if not modes.sex_class(game):
        return None
    player = identity.get(0, game)
    if (
        player is not None
        and not flags.get(player.cid, "is_h", game)
        and clock_settled(game)
    ):
        return True
    return None


@core.event(
    "gameplay_resolution.time_hooks.OrphanClass",
    _orphan_class_due,
    read_tables=(
        modes.SEX_CLASS,
        identity.KEY,
        flags.KEY,
        SETTLED_DAY,
        _store.OFFSTAGE,
    ),
    read_clock=True,
)
def orphan_class(_due: bool) -> core.Effects:
    """
    幽灵课堂下课（sex_class_handle.settle_orphan_class）
    Keyword arguments:
    _due -- 触发交回的 True
    Return arguments:
    Effects -- 无
    """
    from Script.System.Education_System import sex_class_handle

    sex_class_handle.settle_orphan_class()
    return ()
