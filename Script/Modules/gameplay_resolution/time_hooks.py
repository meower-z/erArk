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
  同一步醒来（_wake_the_woken），更新 ticked，以 CommitDelta.cause == "time_elapse" 提交；
  未推进时间（clock <= ticked）时不写任何值。数值按分钟精确累加，怎样切段合计都一样。
- 时停中玩家 0 分钟行动时钟不前进，收尾时经 settle_time_stop_action 按名义时长补结算；
  其余行动已由 time_elapse 结算到此刻，actions.wrap_up 不再重复结算。
本模块不在顶层导入 gameplay_resolution 的模块：actions 先导入本模块，NewDay 排在事件表最前面。
NewDay、ArtsBreak、OrphanClass 为全局事件；先后由条件写明：别的事件等跨日结算（clock_settled），
给玩家排结束的事件等 ArtsBreak（arts_settled）。
"""

from collections.abc import Mapping
from fractions import Fraction
from types import FunctionType
from typing import Any, cast

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    commission,
    dirty,
    flags,
    h_state,
    identity,
    modes,
    needs,
    player_ability,
    player_pending,
    playthrough,
    scene_state,
)
from plugins import expr, working_buffer as working

PERIODIC_STOP_MINUTES = 5
""" 单步时间流逝的最大分钟数：无论场上是否安静，至少每 5 分钟止钟一次做连续演化与中途提前结束检查 """
TICKED = "ticked"
""" GameState 的全局键：上一次连续时间演化结算到的时钟（同 actions.TICKED） """
SETTLED_DAY = "settled_day"
""" GameState 的全局键：已跑过新一天结算的游戏日（同 actions.SETTLED_DAY） """

_TIRED_PER_MINUTE_NPC = Fraction(7, 72)
_URINE_PER_MINUTE = Fraction(4, 5)
_HUNGER_PER_MINUTE = Fraction(3, 4)
_MILK_PER_MINUTE = Fraction(3, 8)

_BEH_START = expr.FormulaExpr.map_attr(
    "char.activity.behavior", ("start_time",), 0
)
_BEH_DURATION = expr.FormulaExpr.map_attr(
    "char.activity.behavior", ("duration",), 0
)
_TRUE_ADD_TIME = expr.FormulaExpr.max(
    expr.FormulaExpr.const(0),
    expr.FormulaExpr.sub(
        expr.FormulaExpr.min(
            expr.FormulaExpr.add(_BEH_START, _BEH_DURATION),
            expr.FormulaExpr.attr("end"),
        ),
        expr.FormulaExpr.max(_BEH_START, expr.FormulaExpr.attr("start")),
    ),
)

FAST_NEEDS_COND = expr.BoolExpr.and_(
    expr.BoolExpr.not_(expr.BoolExpr.attr_eq("who", "0")),
    expr.BoolExpr.not_(expr.BoolExpr.attr_eq("global.ticked", None)),
    expr.BoolExpr.cmp(
        "eq",
        expr.FormulaExpr.attr("global.ticked"),
        expr.FormulaExpr.attr("start"),
    ),
    expr.BoolExpr.cmp(
        "eq",
        expr.FormulaExpr.attr("clock"),
        expr.FormulaExpr.attr("end"),
    ),
    expr.BoolExpr.map_has_attr_key("global.identity.characters", "who"),
    expr.BoolExpr.not_(expr.BoolExpr.attr_eq("char.activity.dead", True)),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_eq("char.activity.behavior", ("start_time",), None)
    ),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_in(
            "char.activity.behavior",
            ("behavior_id",),
            (constant.Behavior.REST, constant.Behavior.SLEEP),
        )
    ),
    expr.BoolExpr.cmp(
        "le",
        expr.FormulaExpr.map_attr("char.body.needs", ("drunk",), 0),
        expr.FormulaExpr.const(0),
    ),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_present("char.body.dirty", ("body_semen",))
    ),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_present("char.body.dirty", ("semen_flow",))
    ),
    expr.BoolExpr.cmp(
        "gt",
        expr.FormulaExpr.map_attr("char.body.needs", ("hit_max",), 0),
        expr.FormulaExpr.const(0),
    ),
    expr.BoolExpr.cmp(
        "gt",
        expr.FormulaExpr.map_attr("char.body.needs", ("mana_max",), 0),
        expr.FormulaExpr.const(0),
    ),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_eq(
            "global.save.settings", (playthrough.DIFFICULTY, "11"), None
        )
    ),
    expr.BoolExpr.cmp("gt", _TRUE_ADD_TIME, expr.FormulaExpr.const(0)),
)
""" 干员连续生理需求编译快路径判定条件（与 evolve_time Python 慢路径严格互斥） """

_TIRED_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="tired",
    formula=expr.FormulaExpr.mul(
        _TRUE_ADD_TIME,
        expr.FormulaExpr.const(_TIRED_PER_MINUTE_NPC),
        expr.FormulaExpr.if_else(
            expr.BoolExpr.map_eq("char.chara.flags", ("aromatherapy",), 8),
            expr.FormulaExpr.const(Fraction(4, 5)),
            expr.FormulaExpr.const(1),
        ),
    ),
    condition=expr.BoolExpr.and_(
        FAST_NEEDS_COND,
        expr.BoolExpr.not_(
            expr.BoolExpr.attr_eq("global.mode.time_stop", True)
        ),
    ),
    scope="character",
    mode="add",
    round_mode="exact",
    max_value=160,
    skip_unchanged=True,
    op="patch",
)

_URINE_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="urine",
    formula=expr.FormulaExpr.mul(
        expr.FormulaExpr.jitter(
            expr.FormulaExpr.mul(
                _TRUE_ADD_TIME, expr.FormulaExpr.const(_URINE_PER_MINUTE)
            ),
            80,
            120,
            "urine",
        ),
        expr.FormulaExpr.div(
            expr.FormulaExpr.map_attr(
                "global.save.settings", (playthrough.DIFFICULTY, "11"), 2
            ),
            expr.FormulaExpr.const(2),
        ),
    ),
    condition=FAST_NEEDS_COND,
    scope="character",
    mode="add",
    round_mode="exact",
    max_value=300,
    skip_unchanged=True,
    op="patch",
)

_HIT_ADJUST = expr.FormulaExpr.sub(
    expr.FormulaExpr.const(2),
    expr.FormulaExpr.div(
        expr.FormulaExpr.floor(
            expr.FormulaExpr.map_attr("char.body.needs", ("hit",), 0)
        ),
        expr.FormulaExpr.map_attr("char.body.needs", ("hit_max",), 1),
    ),
)

_MANA_ADJUST = expr.FormulaExpr.sub(
    expr.FormulaExpr.const(2),
    expr.FormulaExpr.div(
        expr.FormulaExpr.floor(
            expr.FormulaExpr.map_attr("char.body.needs", ("mana",), 0)
        ),
        expr.FormulaExpr.map_attr("char.body.needs", ("mana_max",), 1),
    ),
)

_HUNGER_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="hunger",
    formula=expr.FormulaExpr.mul(
        expr.FormulaExpr.jitter(
            expr.FormulaExpr.mul(
                _TRUE_ADD_TIME, expr.FormulaExpr.const(_HUNGER_PER_MINUTE)
            ),
            80,
            120,
            "hunger",
        ),
        _HIT_ADJUST,
        _MANA_ADJUST,
    ),
    condition=FAST_NEEDS_COND,
    scope="character",
    mode="add",
    round_mode="exact",
    max_value=240,
    skip_unchanged=True,
    op="patch",
)

_MILK_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="milk",
    formula=expr.FormulaExpr.min(
        expr.FormulaExpr.add(
            expr.FormulaExpr.map_attr("char.body.needs", ("milk",), 0),
            expr.FormulaExpr.jitter(
                expr.FormulaExpr.mul(
                    _TRUE_ADD_TIME, expr.FormulaExpr.const(_MILK_PER_MINUTE)
                ),
                80,
                120,
                "milk",
            ),
        ),
        expr.FormulaExpr.map_attr("char.body.pregnancy", ("milk_max",), 200),
    ),
    condition=expr.BoolExpr.and_(
        FAST_NEEDS_COND,
        expr.BoolExpr.map_present("char.abilities.talent", ("27",)),
    ),
    scope="character",
    mode="value",
    round_mode="exact",
    skip_unchanged=True,
    op="patch",
)

FAST_NEEDS_RULES: tuple[expr.ChangeRule, ...] = (
    _TIRED_RULE,
    _URINE_RULE,
    _HUNGER_RULE,
    _MILK_RULE,
)
""" 干员生理需求编译演化规则集（tired / urine / hunger / milk） """

_FAST_NEEDS_HOOK = expr.compile_time_elapse_hook(
    FAST_NEEDS_RULES,
    name="time_hooks.fast_needs",
)
""" 干员生理需求原生时间演化钩子句柄（紧随 evolve_time 注册） """

_orig_aotu_change: Any = None
_orig_true_add_time: Any = None
_orig_persistent_state: Any = None
_orig_early_end: Any = None
_orig_student_leave: Any = None


def _is_orig_fn(fn: Any, module: str, qualname: str) -> bool:
    return (
        type(fn) is FunctionType
        and fn.__module__ == module
        and fn.__qualname__ == qualname
    )


def _has_urine_difficulty_setting(global_data: Mapping[str, Any]) -> bool:
    settings_tbl = global_data.get(playthrough.SETTINGS)
    if not isinstance(settings_tbl, Mapping):
        return False
    diff_tbl = settings_tbl.get(playthrough.DIFFICULTY)
    if not isinstance(diff_tbl, Mapping):
        return False
    return diff_tbl.get("11") is not None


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


def ticked(game: core.GameState | None = None) -> int:
    """
    上一次连续时间演化结算到的时钟；未记录时返回当前时钟
    Keyword arguments:
    game -- GameState，缺省时读取当前只读状态
    Return arguments:
    int -- 内核时钟上的分钟数
    """
    current = core.read_state() if game is None else game
    raw = core.value(current, None, TICKED)
    return raw if type(raw) is int else current.clock


def settled_day(game: core.GameState | None = None) -> int:
    """
    已跑过新一天结算的游戏日；未记录时返回当前时钟所在游戏日
    Keyword arguments:
    game -- GameState，缺省时读取当前只读状态
    Return arguments:
    int -- 游戏日序号（game_time.day）
    """
    current = core.read_state() if game is None else game
    raw = core.value(current, None, SETTLED_DAY)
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
    game = core.state()
    if not modes.time_stop(game):
        return
    character_data = identity.get(0, game)
    if character_data is None or activity.dead(character_data.cid):
        return
    behavior = activity.behavior(0)
    if (
        game_time.minutes(behavior.start_time) == game.clock
        and behavior.duration > 0
    ):
        from Script.Settle import realtime_settle

        since_dt = game_time.at(game.clock)
        until_dt = game_time.at(game.clock + behavior.duration)
        realtime_settle.character_aotu_change_value(0, until_dt, since_dt)
        realtime_settle.change_character_persistent_state(0)
        _wake_the_woken()


@core.output_hook(core.time_elapse)
def evolve_time(effects: core.Effects) -> core.Effects:
    """
    kernel.TimeElapse 的输出钩子：时钟从 ticked 推进到当前 clock 后，
    把每个在编存活角色从 ticked 连续演化到此刻；常规清醒干员的生理需求交由紧随其后的
    原生编译钩子 time_hooks.fast_needs 批量结算，本钩子仅执行慢路径角色与 O(1) 预筛后的
    独立辅助、提前结束判定、外勤委托刷新与吵醒结算，最后把 ticked 更新为此刻。
    未推进时间（clock <= ticked）时不做任何写入，原样返回已有效果
    Keyword arguments:
    effects -- 内层 TimeElapse 钩子已产出的效果
    Return arguments:
    Effects -- 合并后的效果（原有效果、提前结束打断与 ticked 水位更新）
    """
    global _orig_aotu_change, _orig_true_add_time
    global _orig_persistent_state, _orig_early_end, _orig_student_leave

    game = core.state()
    since = ticked(game)
    clock = game.clock
    if clock <= since:
        return effects
    from Script.Design import handle_npc_ai, handle_premise
    from Script.Settle import realtime_settle
    from Script.System.Education_System import class_ai
    from Script.System.Field_Commission_System import field_commission_function

    aotu_fn = realtime_settle.character_aotu_change_value
    true_add_fn = realtime_settle.get_true_add_time
    pers_fn = realtime_settle.change_character_persistent_state
    early_fn = handle_npc_ai.early_end
    student_leave_fn = class_ai.get_student_leave_time

    if _orig_aotu_change is None and _is_orig_fn(
        aotu_fn, "Script.Settle.realtime_settle", "character_aotu_change_value"
    ):
        _orig_aotu_change = aotu_fn
    if _orig_true_add_time is None and _is_orig_fn(
        true_add_fn, "Script.Settle.realtime_settle", "get_true_add_time"
    ):
        _orig_true_add_time = true_add_fn
    if _orig_persistent_state is None and _is_orig_fn(
        pers_fn,
        "Script.Settle.realtime_settle",
        "change_character_persistent_state",
    ):
        _orig_persistent_state = pers_fn
    if _orig_early_end is None and _is_orig_fn(
        early_fn, "Script.Design.handle_npc_ai", "early_end"
    ):
        _orig_early_end = early_fn
    if _orig_student_leave is None and _is_orig_fn(
        student_leave_fn,
        "Script.System.Education_System.class_ai",
        "get_student_leave_time",
    ):
        _orig_student_leave = student_leave_fn

    patched_settle = (
        aotu_fn is not _orig_aotu_change
        or true_add_fn is not _orig_true_add_time
    )
    patched_persistent = pers_fn is not _orig_persistent_state
    patched_early_end = (
        early_fn is not _orig_early_end
        or student_leave_fn is not _orig_student_leave
    )

    window = core.current_time_window()
    global_fast_ok = (
        not patched_settle
        and window is not None
        and window[0] == since
        and window[1] == clock
        and _has_urine_difficulty_setting(game.data)
    )
    if _FAST_NEEDS_HOOK.enabled != global_fast_ok:
        _FAST_NEEDS_HOOK.set_enabled(global_fast_ok)

    identity_table = identity.records(game)
    by_room_raw = core.index_value(game, scene_state.BY_ROOM)
    by_room: Mapping[str, Any] | None = (
        by_room_raw if isinstance(by_room_raw, Mapping) else None
    )

    now_dt = game_time.at(clock)
    since_dt = game_time.at(since)
    stops: list[core.Effect] = []
    fast_npcs: list[tuple[str, int, int, bool]] = []
    mid_loop_fallback = False
    characters = game.characters
    for key in sorted(characters, key=int):
        if key not in identity_table:
            continue
        ch = characters[key]
        ch_data = cast(Mapping[str, Any], ch.data)
        pending_dead = working.pending_values(activity.DEAD)
        if (
            pending_dead[key]
            if key in pending_dead
            else ch_data.get(activity.DEAD, False)
        ):
            continue
        character_id = int(key)
        pending_beh = working.pending_values(activity.BEHAVIOR)
        pending_flags = working.pending_values(flags.KEY)
        pending_h_state = working.pending_values(h_state.KEY)
        pending_needs = working.pending_values(needs.KEY)
        pending_dirty = working.pending_values(dirty.KEY)
        mid_loop_mutated = (
            key in pending_needs
            or key in pending_beh
            or key in pending_dirty
            or key in pending_flags
        )
        beh_map = cast(
            Mapping[str, Any] | None,
            (
                pending_beh[key]
                if key in pending_beh
                else ch_data.get(activity.BEHAVIOR)
            ),
        )
        beh_start = beh_map.get("start_time") if beh_map is not None else None
        beh_dur = beh_map.get("duration", 0) if beh_map is not None else 0
        beh_id = (
            beh_map.get("behavior_id", "share_blankly")
            if beh_map is not None
            else "share_blankly"
        )
        ch_flags = cast(
            Mapping[str, Any] | None,
            (
                pending_flags[key]
                if key in pending_flags
                else ch_data.get(flags.KEY)
            ),
        )
        ch_h_state = cast(
            Mapping[str, Any] | None,
            (
                pending_h_state[key]
                if key in pending_h_state
                else ch_data.get(h_state.KEY)
            ),
        )

        if global_fast_ok and character_id != 0 and not mid_loop_mutated:
            if beh_start is None:
                true_add_time = 0
            else:
                t_start = beh_start if beh_start > since else since
                beh_end = beh_start + beh_dur
                t_end = beh_end if beh_end < clock else clock
                true_add_time = t_end - t_start if t_end > t_start else 0

            if true_add_time == 0:
                target_id = ch_data.get(activity.TARGET, 0)
                if str(target_id) not in identity_table:
                    activity.set_target(character_id, character_id)
            else:
                ch_needs = cast(
                    Mapping[str, Any] | None, ch_data.get(needs.KEY)
                )
                ch_dirty = cast(
                    Mapping[str, Any] | None, ch_data.get(dirty.KEY)
                )
                is_fast_npc = (
                    beh_id != constant.Behavior.REST
                    and beh_id != constant.Behavior.SLEEP
                    and ch_needs is not None
                    and ch_needs.get("hit_max", 0) > 0
                    and ch_needs.get("mana_max", 0) > 0
                    and ch_needs.get("drunk", 0) <= 0
                    and not (
                        ch_dirty
                        and (
                            ch_dirty.get("body_semen")
                            or ch_dirty.get("semen_flow")
                        )
                    )
                )
                if is_fast_npc:
                    target_id = ch_data.get(activity.TARGET, 0)
                    if str(target_id) not in identity_table:
                        activity.set_target(character_id, character_id)
                    may_conscious = (
                        realtime_settle.may_need_conscious_continuous(
                            ch_data,
                            ch_flags,
                            ch_dirty,
                            ch_h_state,
                            clock,
                            by_room,
                        )
                    )
                    fast_npcs.append(
                        (key, character_id, true_add_time, may_conscious)
                    )
                else:
                    aotu_fn(character_id, now_dt, since_dt)
        else:
            if global_fast_ok and character_id != 0 and mid_loop_mutated:
                mid_loop_fallback = True
            aotu_fn(character_id, now_dt, since_dt)

        if patched_persistent or realtime_settle.may_need_persistent_state(
            ch_h_state
        ):
            pers_fn(character_id)

        if character_id:
            act = ch.action
            if (
                act.status is core.ActionStatus.IN_PROGRESS
                and act.end_time > clock
            ):
                if patched_early_end or mid_loop_mutated:
                    if early_fn(character_id):
                        stops.append(core.Interrupt(key))
                elif handle_npc_ai.may_need_early_end(
                    ch_data, beh_id, beh_start, ch_flags, clock
                ) and early_fn(character_id):
                    stops.append(core.Interrupt(key))

    field_commission_function.update_field_commission()
    _wake_the_woken()

    if mid_loop_fallback or fast_npcs:
        post_needs = working.pending_values(needs.KEY)
        post_beh = working.pending_values(activity.BEHAVIOR)
        post_dead = working.pending_values(activity.DEAD)
        post_dirty = working.pending_values(dirty.KEY)
        post_flags = working.pending_values(flags.KEY)
        has_conflict = mid_loop_fallback or any(
            k in post_needs
            or k in post_beh
            or k in post_dead
            or k in post_dirty
            or k in post_flags
            for k, _, _, _ in fast_npcs
        )
        if has_conflict:
            _FAST_NEEDS_HOOK.set_enabled(False)
            for _, character_id, _, _ in fast_npcs:
                aotu_fn(character_id, now_dt, since_dt)
        else:
            for _, character_id, true_add_time, may_conscious in fast_npcs:
                if may_conscious and (
                    handle_premise.handle_unconscious_flag_0(character_id)
                    and handle_premise.handle_normal_1(character_id)
                    and handle_premise.handle_normal_5(character_id)
                    and handle_premise.handle_normal_6(character_id)
                ):
                    realtime_settle.settle_conscious_continuous(
                        character_id, true_add_time
                    )
    return (*effects, *stops, core.StateChange(None, TICKED, since, clock))


_FAST_NEEDS_HOOK.register_output(core.time_elapse)


def _new_day_due(game: core.GameState) -> int | None:
    """
    NewDay 的触发：时钟进了 settled_day 之后的一天
    Keyword arguments:
    game -- GameState
    Return arguments:
    int | None -- 该跑新一天的结算时为今天的游戏日，否则为 None
    """
    today = game_time.day(game.clock)
    if today > settled_day(game):
        return today
    return None


def _new_day_world(view: core.ReadOnlyWorldView) -> int | None:
    """NewDay 的 World 原生触发：时钟进了 settled_day 之后的一天"""
    today = game_time.day(view.clock)
    raw = view.get_table(None, SETTLED_DAY)
    settled = (
        raw if isinstance(raw, int) and not isinstance(raw, bool) else today
    )
    return today if today > settled else None


def clock_settled_world(view: core.ReadOnlyWorldView) -> bool:
    """这一分钟的跨日结算（NewDay）在只读 World 视图中是否已跑完"""
    return _new_day_world(view) is None


@core.event(
    "gameplay_resolution.time_hooks.NewDay",
    _new_day_due,
    world_trigger=_new_day_world,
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

    settled = settled_day(core.state())
    past_day_settle.update_new_day()
    return (core.StateChange(None, SETTLED_DAY, settled, today),)


def clock_settled(game: core.GameState) -> bool:
    """
    这一分钟的跨日结算（NewDay）是否已跑完；别的事件以此为前提
    Keyword arguments:
    game -- GameState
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

        early = handle_npc_ai.next_early_end_after(core.state(), start, bound)
        if early is not None and early < bound:
            bound = early
    return (start, bound)


def _arts_break_due(game: core.GameState) -> bool | None:
    """
    ArtsBreak 的触发：这一分钟跨日结算跑完了，玩家理智耗尽，还有源石技艺开着、解除还没排上
    Keyword arguments:
    game -- 当前的 GameState
    Return arguments:
    bool | None -- 该中断技艺时为 True，否则为 None
    """
    from Script.Settle import realtime_settle

    if realtime_settle.arts_break_due(game) and clock_settled(game):
        return True
    return None


def arts_settled(game: core.GameState) -> bool:
    """
    源石技艺中断是否已结算；给玩家排结束的事件以此为前提，玩家的解除技艺排在这些结束之前
    Keyword arguments:
    game -- 当前的 GameState
    Return arguments:
    bool -- ArtsBreak 不成立时为真
    """
    return _arts_break_due(game) is None


def _world_struct_field(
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


def _world_char_get(
    view: core.ReadOnlyWorldView, who: str, key: str, default: object
) -> object:
    if view.has_character(who):
        return view.get_table(who, key) if view.has_table(who, key) else default
    return working.get_world(view, who, key)


def arts_break_due_world(view: core.ReadOnlyWorldView) -> bool:
    """在只读 World 视图上判定玩家是否理智耗尽、源石技艺开启且未排解除"""
    from Script.Settle import realtime_settle

    fn = realtime_settle.arts_break_due
    if not _is_orig_fn(fn, "Script.Settle.realtime_settle", "arts_break_due"):
        return bool(fn(view.snapshot()))
    sanity = cast(
        int | Fraction, _world_struct_field(view, "0", needs.KEY, "sanity", 0)
    )
    if sanity > 0:
        return False
    beh_id = _world_struct_field(
        view, "0", activity.BEHAVIOR, "behavior_id", "share_blankly"
    )
    if beh_id in realtime_settle.ARTS_BREAK_EXEMPT:
        return False
    if _world_struct_field(view, "0", player_ability.KEY, "visual", False):
        return True
    raw_target = _world_char_get(view, "0", activity.TARGET, 0)
    target = (
        raw_target
        if isinstance(raw_target, int) and not isinstance(raw_target, bool)
        else 0
    )
    if _world_struct_field(
        view, str(target), flags.KEY, "unconscious_h", 0
    ) in (4, 5, 6, 7):
        if (
            _world_char_get(
                view, "0", player_pending.ARTS_HYPNOSIS_CANCEL, None
            )
            is None
        ):
            return True
    if view.get_table(None, modes.TIME_STOP):
        if (
            _world_char_get(view, "0", player_pending.ARTS_TIME_STOP_OFF, None)
            is None
        ):
            return True
    return False


def _arts_break_world(view: core.ReadOnlyWorldView) -> bool | None:
    """ArtsBreak 的 World 原生触发：玩家理智耗尽且跨日结算已跑完"""
    if arts_break_due_world(view) and clock_settled_world(view):
        return True
    return None


def arts_settled_world(view: core.ReadOnlyWorldView) -> bool:
    """源石技艺中断在只读 World 视图中是否已结算"""
    return _arts_break_world(view) is None


@core.event(
    "gameplay_resolution.time_hooks.ArtsBreak",
    _arts_break_due,
    world_trigger=_arts_break_world,
    read_tables=(
        needs.KEY,
        activity.BEHAVIOR,
        player_ability.KEY,
        activity.TARGET,
        flags.KEY,
        modes.TIME_STOP,
        player_pending.ARTS_HYPNOSIS_CANCEL,
        player_pending.ARTS_TIME_STOP_OFF,
        SETTLED_DAY,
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


def _orphan_class_due(game: core.GameState) -> bool | None:
    """
    OrphanClass 的触发：这一分钟跨日结算跑完了，课堂模式开着，玩家却已不在 H（课堂 H 以别的方式结束了）
    Keyword arguments:
    game -- 当前的 GameState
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


def _orphan_class_world(view: core.ReadOnlyWorldView) -> bool | None:
    """OrphanClass 的 World 原生触发：课堂模式开启、玩家已不在 H 且跨日已结算"""
    if not view.get_table(None, modes.SEX_CLASS):
        return None
    ident = view.get_family(None, identity.KEY)
    if (
        isinstance(ident, Mapping)
        and "0" in ident
        and not _world_struct_field(view, "0", flags.KEY, "is_h", False)
        and clock_settled_world(view)
    ):
        return True
    return None


@core.event(
    "gameplay_resolution.time_hooks.OrphanClass",
    _orphan_class_due,
    world_trigger=_orphan_class_world,
    read_tables=(modes.SEX_CLASS, identity.KEY, flags.KEY, SETTLED_DAY),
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
