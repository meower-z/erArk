# -*- coding: UTF-8 -*-
"""
静态检查系统 - 行为/时间/状态机/主循环完整性相关检查
覆盖角色行为(Behavior)、全局时钟(内核时钟与ticked/settled_day)与模式开关相关的
15条不变式(BEHAV-02,04,05,07..12,14..18,22)。

生命周期事实：
1. activity.state整数取值与行为配表cid已漂移，不做映射断言。
2. 时停模式下玩家合法领先当前时间，NPC数据合法陈旧。
3. H中NPC可合法持有已过期行为；新开局尚无结算。
4. BEHAV-07字段类型先于时间比较；BEHAV-10/11/12/22复用_behavior_type_ok()防类型损坏抛异常。
"""

from __future__ import annotations

import datetime

from Script.Config import game_config
from Script.Design import game_time
from Script.Modules.domains import (
    action_info,
    activity,
    flags,
    h_state,
    history,
    identity,
    modes,
)
from ..check_registry import (
    CharacterUniverse,
    CheckDeps,
    CheckFailure,
    CheckScope,
    Severity,
    make_failure,
    register_check,
)
from ..context import CheckContext, resolve_ctx, run_per_char_check

_SENTINEL = datetime.datetime(1, 1, 1)
_SEASONAL_MONTHS = frozenset({3, 6, 9, 12})


def _end(ctx: CheckContext, cid: int) -> datetime.datetime:
    """与生产代码同源地调用game_time.get_sub_date计算行为结束时间。"""
    behavior = ctx.behavior(cid)
    return game_time.get_sub_date(
        minute=behavior.duration,
        old_date=behavior.start_time,
    )


def _behavior_type_ok(ctx: CheckContext, cid: int) -> bool:
    """校验behavior核心字段类型合法性，供BEHAV-07及BEHAV-10/11/12/22复用。"""
    try:
        behavior = ctx.behavior(cid)
        return (
            isinstance(behavior.behavior_id, str)
            and isinstance(behavior.start_time, datetime.datetime)
            and behavior.start_time.tzinfo is None
            and type(behavior.duration) is int
        )
    except Exception:
        return False


def _decode_action_time(raw: object) -> object:
    """将action_info中的原始时间戳分钟数还原为datetime，异常值原样返回。"""
    if raw is None:
        return action_info.SENTINEL
    if type(raw) is int:
        return game_time.at(raw)
    return raw


@register_check(
    "BEHAV-02",
    "全局时钟健全性",
    deps=CheckDeps(
        scope=CheckScope.GLOBAL,
        global_keys=frozenset({"ticked", "settled_day"}),
        reads_clock=True,
    ),
)
def check_global_clock_sanity(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验GameState的时钟记账ticked与settled_day均为整数。"""
    c = resolve_ctx(ctx)
    ticked, settled_day = c.clock_marks()
    if isinstance(ticked, int) and isinstance(settled_day, int):
        return []
    return [
        make_failure(
            "BEHAV-02",
            "全局时钟健全性",
            f"ticked={ticked!r}或settled_day={settled_day!r}不是整数；clock={c.clock}",
            [],
        )
    ]


@register_check(
    "BEHAV-04",
    "上一循环时间不得晚于当前时间",
    deps=CheckDeps(
        scope=CheckScope.GLOBAL,
        global_keys=frozenset({"ticked", "settled_day", modes.TIME_STOP}),
        reads_clock=True,
    ),
)
def check_pre_game_time_not_after_game_time(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验ticked不晚于内核时钟、settled_day不晚于今天，探测时钟倒流。"""
    c = resolve_ctx(ctx)
    ticked, settled_day = c.clock_marks()
    if not isinstance(ticked, int) or not isinstance(settled_day, int):
        return []
    today = game_time.day(c.clock)
    if ticked <= c.clock and settled_day <= today:
        return []
    return [
        make_failure(
            "BEHAV-04",
            "上一循环时间不得晚于当前时间",
            f"ticked={ticked}或settled_day={settled_day}晚于clock={c.clock}(day={today})，"
            f"时钟疑似倒流；time_stop_mode={c.time_stop}",
            [],
        )
    ]


@register_check(
    "BEHAV-05",
    "跨日刷新已经完成",
    deps=CheckDeps(
        scope=CheckScope.GLOBAL,
        global_keys=frozenset({"settled_day", history.TODAY}),
        reads_clock=True,
    ),
)
def check_daily_refresh_completed(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验settled_day等于今天，确保跨日刷新在玩家行动钩子前已执行。"""
    c = resolve_ctx(ctx)
    _, settled_day = c.clock_marks()
    today = game_time.day(c.clock)
    if not isinstance(settled_day, int) or settled_day == today:
        return []
    return [
        make_failure(
            "BEHAV-05",
            "跨日刷新已经完成",
            f"settled_day={settled_day}不是今天(day={today}, game_time={c.now!r})，"
            f"跨日刷新疑似尚未执行；events.triggered_today长度={c.history_today_count()}",
            [],
        )
    ]


def _check_behavior_07_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if _behavior_type_ok(ctx, cid):
        return []
    behavior = ctx.behavior(cid)
    return [
        make_failure(
            "BEHAV-07",
            "行为核心字段类型正确",
            (
                f"角色cid={cid}(name={ctx.char_name(cid)!r})的behavior字段类型损坏："
                f"behavior类型={type(behavior).__name__}, behavior_id={getattr(behavior, 'behavior_id', None)!r}, "
                f"start_time={getattr(behavior, 'start_time', None)!r}, "
                f"duration={getattr(behavior, 'duration', None)!r}；"
                f"类型损坏必须先于时间比较类检查被识别，BEHAV-10/11/12/22对该角色本轮跳过判定"
            ),
            [cid],
        )
    ]


@register_check(
    "BEHAV-07",
    "行为核心字段类型正确",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR}),
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_07_char,
)
def check_behavior_core_field_types(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个被调度角色的behavior具备字符串id、朴素datetime起时与非布尔整数时长。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_07_char
    )


def _check_behavior_08_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    config_behavior = getattr(game_config, "config_behavior", None)
    if not config_behavior:
        return []
    behavior_id = ctx.behavior_raw(cid).get("behavior_id", "share_blankly")
    if behavior_id in config_behavior:
        return []
    return [
        make_failure(
            "BEHAV-08",
            "当前行为id必须已注册",
            f"角色cid={cid}(name={ctx.char_name(cid)!r})的behavior.behavior_id={behavior_id!r}"
            f"未在game_config.config_behavior中注册，直接下标会KeyError；state={ctx.state(cid)!r}, "
            f"last_behavior_id_list={list(ctx.last_behaviors(cid))!r}",
            [cid],
        )
    ]


@register_check(
    "BEHAV-08",
    "当前行为id必须已注册",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR, activity.STATE, activity.LAST}),
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_08_char,
)
def check_behavior_id_registered(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个被调度角色的behavior_id已在game_config.config_behavior中注册。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_08_char
    )


def _check_behavior_09_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    duration = ctx.behavior_raw(cid).get("duration", 0)
    if type(duration) is int and duration >= 0:
        return []
    behavior = ctx.behavior(cid)
    wake_time = _decode_action_time(ctx.action_info_raw(cid).get("wake_time"))
    return [
        make_failure(
            "BEHAV-09",
            "运行中行为时长为非负整数",
            f"角色cid={cid}(name={ctx.char_name(cid)!r})的behavior.duration={duration!r}不是非负整数"
            f"(不设上界)；behavior_id={getattr(behavior, 'behavior_id', None)!r}, "
            f"start_time={getattr(behavior, 'start_time', None)!r}, action_info.wake_time={wake_time!r}",
            [cid],
        )
    ]


@register_check(
    "BEHAV-09",
    "运行中行为时长为非负整数",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR, action_info.KEY}),
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_09_char,
)
def check_behavior_duration_non_negative_int(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个被调度角色的behavior.duration是非负整数(不设上界，允许0)。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_09_char
    )


def _check_behavior_10_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not _behavior_type_ok(ctx, cid):
        return []
    behavior = ctx.behavior(cid)
    if behavior.start_time != _SENTINEL:
        return []
    return [
        make_failure(
            "BEHAV-10",
            "活动角色的行为起时不得是哨兵",
            (
                f"角色cid={cid}(name={ctx.char_name(cid)!r})的behavior.start_time仍是哨兵0001-01-01，"
                f"说明该角色被主循环跳过未处理；behavior_id={behavior.behavior_id!r}, "
                f"game_time={ctx.now!r}"
            ),
            [cid],
        )
    ]


@register_check(
    "BEHAV-10",
    "活动角色的行为起时不得是哨兵",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR}),
        reads_clock=True,
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_10_char,
)
def check_behavior_start_time_not_sentinel(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验每个被调度角色的behavior.start_time不是哨兵0001-01-01。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_10_char
    )


def _check_behavior_11_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.time_stop or not _behavior_type_ok(ctx, cid):
        return []
    behavior = ctx.behavior(cid)
    game_t = ctx.now
    try:
        ok = behavior.start_time <= game_t
    except Exception:
        return []
    if ok:
        return []
    return [
        make_failure(
            "BEHAV-11",
            "行为起时不得晚于游戏时间",
            (
                f"角色cid={cid}(name={ctx.char_name(cid)!r})的behavior.start_time={behavior.start_time!r}"
                f"晚于game_time.now()={game_t!r}；behavior_id={behavior.behavior_id!r}, "
                f"duration={behavior.duration!r}, time_stop_mode={ctx.time_stop}"
            ),
            [cid],
        )
    ]


@register_check(
    "BEHAV-11",
    "行为起时不得晚于游戏时间",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR}),
        global_keys=frozenset({modes.TIME_STOP}),
        reads_clock=True,
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_11_char,
)
def check_behavior_start_time_not_future(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非时停模式下每个被调度角色的behavior.start_time不晚于当前游戏时间。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_11_char
    )


def _check_behavior_12_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.time_stop or not _behavior_type_ok(ctx, cid):
        return []
    is_h = ctx.flag(cid, "is_h")
    if is_h:
        return []
    behavior = ctx.behavior(cid)
    if behavior.duration <= 0:
        return []
    game_t = ctx.now
    try:
        end_time = _end(ctx, cid)
        ok = end_time >= game_t
    except Exception:
        return []
    if ok:
        return []
    return [
        make_failure(
            "BEHAV-12",
            "不得残留已过期的行为",
            (
                f"角色cid={cid}(name={ctx.char_name(cid)!r})的行为已过期未被结算："
                f"behavior_id={behavior.behavior_id!r}, "
                f"start_time={behavior.start_time!r}, duration={behavior.duration!r}, END={end_time!r} < "
                f"game_time={game_t!r}；"
                f"is_h={is_h}, unconscious_h={ctx.flag(cid, 'unconscious_h')}, "
                f"time_stop_mode={ctx.time_stop}, group_sex_mode={ctx.group_sex}, "
                f"target_character_id={ctx.target(cid)}"
            ),
            [cid],
        )
    ]


@register_check(
    "BEHAV-12",
    "不得残留已过期的行为",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR, activity.TARGET, flags.KEY}),
        global_keys=frozenset({modes.TIME_STOP, modes.GROUP_SEX}),
        reads_clock=True,
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_12_char,
)
def check_no_stale_expired_behavior(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非时停、非H、duration>0的被调度角色，其行为结束时间不早于当前游戏时间。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_12_char
    )


def _check_behavior_14_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if ctx.behavior_raw(cid).get("behavior_id", "share_blankly") != "move":
        return []
    behavior = ctx.behavior(cid)
    is_h = ctx.flag(cid, "is_h")
    duration = getattr(behavior, "duration", None)
    move_target = getattr(behavior, "move_target", None)
    move_src = getattr(behavior, "move_src", None)
    problems = []
    target_ok = (
        isinstance(move_target, list)
        and len(move_target) >= 1
        and all(isinstance(x, str) for x in move_target)
    )
    if not target_ok:
        problems.append(f"move_target非法: {move_target!r}")
    if not (is_h or (type(duration) is int and duration > 0)):
        problems.append(f"非H角色但duration不为正: duration={duration!r}")
    if (
        target_ok
        and isinstance(move_target, list)
        and move_target[-1] == "0"
        and len(move_target) < 2
    ):
        problems.append(
            f"move_target末项为哨兵'0'且长度不足2，取[-2]会IndexError: move_target={move_target!r}"
        )
    if cid == 0:
        src_ok = isinstance(move_src, list) and len(move_src) >= 1
        if not src_ok:
            problems.append(f"玩家move_src非法: {move_src!r}")
        elif (
            isinstance(move_src, list)
            and move_src[-1] == "0"
            and len(move_src) < 2
        ):
            problems.append(
                f"玩家move_src末项为哨兵'0'且长度不足2: move_src={move_src!r}"
            )
    if not problems:
        return []
    return [
        make_failure(
            "BEHAV-14",
            "移动行为必须带着可执行的路径",
            (
                f"角色cid={cid}(name={ctx.char_name(cid)!r})的move行为快照非法：{'; '.join(problems)}；"
                f"position={ctx.position(cid)!r}, "
                f"move_final_target={getattr(behavior, 'move_final_target', None)!r}, "
                f"duration={duration!r}, state={ctx.state(cid)!r}, "
                f"is_follow={ctx.flag(cid, 'is_follow')!r}"
            ),
            [cid],
        )
    ]


@register_check(
    "BEHAV-14",
    "移动行为必须带着可执行的路径",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset(
            {activity.BEHAVIOR, activity.POSITION, activity.STATE, flags.KEY}
        ),
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_14_char,
)
def check_move_behavior_has_executable_path(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验behavior_id为move的角色具备合法move_target(玩家另检move_src)与正时长(H豁免)。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_14_char
    )


@register_check(
    "BEHAV-15",
    '"谁在跟我互动"的记录必须指向真实角色',
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({action_info.KEY}),
        global_keys=frozenset({identity.KEY}),
        reads_clock=True,
        reads_roster=True,
        reads_identity_fields=True,
    ),
)
def check_interacting_character_end_info_valid(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验action_info.interacting_character_end_info[0]为-1或指向身份表中存在的角色。"""
    c = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for cid in c.live_cids:
        info = c.action_info_raw(cid).get("interacting_character_end_info")
        if not (isinstance(info, (list, tuple)) and len(info) >= 1):
            continue
        other_id = info[0]
        if other_id == -1 or c.exists(other_id):
            continue
        decoded = (
            [other_id, _decode_action_time(info[1])]
            if len(info) >= 2
            else list(info)
        )
        failures.append(
            make_failure(
                "BEHAV-15",
                '"谁在跟我互动"的记录必须指向真实角色',
                (
                    f"角色cid={cid}(name={c.char_name(cid)!r})的action_info.interacting_character_end_info="
                    f"{decoded!r}指向的角色id={other_id!r}既不是哨兵-1也不在character_data中；"
                    f"game_time={c.now!r}, "
                    f"character_data键(前20个)={list(c.all_cids[:20])}"
                ),
                [cid],
            )
        )
    return failures


def _check_behavior_16_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    time_stop = ctx.time_stop
    if time_stop and cid != 0:
        return []
    if not ctx.h_state_raw(cid).get("body_item"):
        return []
    hs = ctx.h_state_view(cid)
    body_item = getattr(hs, "body_item", None)
    if not isinstance(body_item, dict):
        return []
    is_h = ctx.flag(cid, "is_h")
    game_t = ctx.now
    indices = range(len(body_item)) if is_h else (8, 9)
    failures: list[CheckFailure] = []
    for i in indices:
        if i not in body_item:
            continue
        item = body_item[i]
        try:
            item_name, active, end_time = item[0], item[1], item[2]
        except Exception:
            continue
        if not active or end_time is None or end_time > game_t:
            continue
        failures.append(
            make_failure(
                "BEHAV-16",
                "生效中的身体道具不得已过期",
                f"角色cid={cid}(name={ctx.char_name(cid)!r})部位{i}({item_name!r})生效中(active=True)"
                f"但结束时间{end_time!r}已<=当前game_time={game_t!r}，说明该角色本轮未被结算到；"
                f"is_h={is_h}, unconscious_h={ctx.flag(cid, 'unconscious_h')}, time_stop_mode={time_stop}",
                [cid],
            )
        )
    return failures


@register_check(
    "BEHAV-16",
    "生效中的身体道具不得已过期",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({h_state.KEY, flags.KEY}),
        global_keys=frozenset({modes.TIME_STOP}),
        reads_clock=True,
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_16_char,
)
def check_active_body_item_not_expired(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验生效中的身体道具(非H仅查8/9号、时停仅查玩家)结束时间为None或晚于当前游戏时间。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_16_char
    )


def _check_behavior_17_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    config_effect = getattr(game_config, "config_behavior_effect_data", None)
    second_behavior = ctx.second_behaviors(cid)
    try:
        values = list(second_behavior.values())
    except Exception:
        values = []
    must_settle = ctx.must_settle(cid)
    must_show = ctx.must_show(cid)
    failures: list[CheckFailure] = []
    bad_vals = [v for v in values if not (type(v) is int and v in (0, 1))]
    bad_bids = (
        [bid for bid in (*must_settle, *must_show) if bid not in config_effect]
        if config_effect
        else []
    )
    if not bad_vals and not bad_bids:
        return failures
    name = ctx.char_name(cid)
    behavior_id = ctx.behavior_raw(cid).get("behavior_id", "share_blankly")
    is_h = ctx.flag(cid, "is_h")
    ms_list = list(must_settle)
    msh_list = list(must_show)
    for v in bad_vals:
        failures.append(
            make_failure(
                "BEHAV-17",
                "二段行为取值与待结算id合法",
                (
                    f"角色cid={cid}(name={name!r})的second_behavior存在非法取值v={v!r}"
                    f"(type={type(v).__name__})，要求type是int且取值只能是0或1；"
                    f"must_settle_second_behavior_id_list={ms_list!r}, "
                    f"must_show_second_behavior_id_list={msh_list!r}, "
                    f"behavior_id={behavior_id!r}, is_h={is_h}"
                ),
                [cid],
            )
        )
    for bid in bad_bids:
        failures.append(
            make_failure(
                "BEHAV-17",
                "二段行为取值与待结算id合法",
                f"角色cid={cid}(name={name!r})的待处理二段行为id={bid!r}不在"
                f"game_config.config_behavior_effect_data中，must_settle_check()/must_show_talk_check()会"
                f"无保护KeyError；must_settle_second_behavior_id_list={ms_list!r}, "
                f"must_show_second_behavior_id_list={msh_list!r}, behavior_id={behavior_id!r}, is_h={is_h}",
                [cid],
            )
        )
    return failures


@register_check(
    "BEHAV-17",
    "二段行为取值与待结算id合法",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset(
            {
                activity.SECOND,
                activity.MUST_SETTLE,
                activity.MUST_SHOW,
                activity.BEHAVIOR,
                flags.KEY,
            }
        ),
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_17_char,
)
def check_second_behavior_values_and_pending_ids(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验二段行为取值为0或1的int，且must_settle/must_show中的id均在效果配表中。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_17_char
    )


def _check_behavior_18_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    lst = ctx.last_behaviors(cid)
    ok = (
        isinstance(lst, (list, tuple))
        and 1 <= len(lst) <= 5
        and all(x == 0 or isinstance(x, str) for x in lst)
    )
    if ok:
        return []
    behavior_id = ctx.behavior_raw(cid).get("behavior_id", "share_blankly")
    length = len(lst) if isinstance(lst, (list, tuple)) else None
    shown = list(lst) if isinstance(lst, tuple) else lst
    return [
        make_failure(
            "BEHAV-18",
            "行为历史队列有界且条目可比",
            f"角色cid={cid}(name={ctx.char_name(cid)!r})的last_behavior_id_list={shown!r}"
            f"(长度{length})不满足'非空列表、长度<=5、元素为0或字符串'；"
            f"behavior_id={behavior_id!r}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "BEHAV-18",
    "行为历史队列有界且条目可比",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.LAST, activity.BEHAVIOR}),
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_18_char,
)
def check_last_behavior_id_list_bounded(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验last_behavior_id_list长度在[1,5]且元素均为0或字符串(warning级)。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_18_char
    )


def _check_behavior_22_char(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    if not _behavior_type_ok(ctx, cid):
        return []
    behavior = ctx.behavior(cid)
    if (
        behavior.start_time == _SENTINEL
        or behavior.start_time.month in _SEASONAL_MONTHS
    ):
        return []
    return [
        make_failure(
            "BEHAV-22",
            "行为起时落在四季月上",
            f"角色cid={cid}(name={ctx.char_name(cid)!r})的behavior.start_time="
            f"{behavior.start_time!r}月份不属于四季月{{3,6,9,12}}，疑似旧存档迁移带入的历史月份；"
            f"behavior_id={behavior.behavior_id!r}, game_time={ctx.now!r}",
            [cid],
            severity=Severity.WARNING,
        )
    ]


@register_check(
    "BEHAV-22",
    "行为起时落在四季月上",
    deps=CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=CharacterUniverse.LIVE,
        char_keys=frozenset({activity.BEHAVIOR}),
        reads_clock=True,
        reads_identity_fields=True,
    ),
    per_char=_check_behavior_22_char,
)
def check_behavior_start_time_seasonal_month(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非哨兵behavior.start_time月份属于四季月{3,6,9,12}(warning级)。"""
    return run_per_char_check(
        ctx, CharacterUniverse.LIVE, _check_behavior_22_char
    )
