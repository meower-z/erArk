"""
gameplay_resolution 的行动开始（StartAction）
=============================================
每种行动 gameplay_resolution.<kind> 由 starter(kind, after_end=...) 登记开始与结束函数（默认 actions.wrap_up，
传入 after_end 时在 wrap_up 后调用 after_end(who, act)），内核按 action_id 分派。开始函数经 behave 跑：
0. 选择时的写入（Intent.effects）经 working.replay 放进本步缓冲区，排下的打断（Intent.interrupts）重新排上。
1. begin：写 Behavior（此刻开始、时长）、状态、交互对象与 fields；移动；绘制 say。
2. 本种类自己的开始代码 extra(who, intent)，没有时跳过。
3. character_behavior.settle_start：结算状态与事件（judge_character_status），玩家另有记录、前置结算与睡觉刷新。
内核在调用开始函数前就定下时长；要换行动的（例如食物或病人已被拿走）用 check(kind) 登记复查，
它在开始门后、定下行动前运行，交回的新行动换掉原来的。通用种类 Behavior 也登记在这里。
"""

from collections.abc import Callable, Mapping
import os
from typing import cast

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import action_info, activity, chara_key, flags
from Script.Modules.gameplay_resolution import (
    actions,
    behavior_effects,
    intent,
    narrative_hooks,
    ui_hooks,
)
from plugins import walking_movement, working_buffer as working

type Extra = Callable[[int, intent.Intent], None]
""" 一种行动自己的开始代码：角色id、意图 """
type Check = Callable[[int, intent.Intent], core.Action | None]
""" 一种行动开始前的复查：角色id、意图；交回换上的行动，照旧开始时交回 None """
type EndHook = Callable[[int, core.Action], None]
""" 一种行动通用收尾后的附加收尾：角色id、结束的行动 """

FIELD_ROOTS = ("behavior", "sp_flag", "action_info", "life")
""" Intent.fields 的路径可以用的根：角色自己身上的这几个对象，life 下是 chara_life 的角色键 """
OPEN_MAP = "open_map"
""" Intent.args 的键：玩家这一段移动开始后仍打开地图面板 """

_checks: dict[str, Check] = {}
""" action_id 到它开始前的复查 """


def _register_action(
    kind: str,
    extra: Extra | None = None,
    *,
    after_end: EndHook | None = None,
) -> core.Start:
    """
    统一登记一种行动的开始与结束钩子：内核开始 gameplay_resolution.<kind> 时调用 behave，
    用完时间时调用 actions.wrap_up；若指定 after_end，则在 wrap_up 后追加调用。
    Keyword arguments:
    kind -- 行动的种类
    extra -- 本种类自己的开始代码，为 None 时直接登记 behave
    after_end -- 通用收尾后运行的附加收尾钩子，为 None 时直接登记 actions.wrap_up
    Return arguments:
    Start -- 已登记的行动句柄
    """
    if extra is None:
        handle = core.action(intent.KIND_PREFIX + kind)(behave)
    else:

        def start(act: core.Action) -> core.Effects:
            return behave(act, extra)

        handle = core.action(intent.KIND_PREFIX + kind)(start)
    if after_end is None:
        core.action_end(handle)(actions.wrap_up)
    else:

        def end(act: core.Action) -> core.Effects:
            actions.wrap_up(act)
            after_end(int(act.who), act)
            return ()

        core.action_end(handle)(end)
    return handle


def starter(
    kind: str, *, after_end: EndHook | None = None
) -> Callable[[Extra], Extra]:
    """
    登记一种行动的开始与结束：内核开始 gameplay_resolution.<kind> 时调用 behave(act, fn)，
    它用完时间时调用 actions.wrap_up；若指定 after_end，则在 actions.wrap_up 之后调用
    after_end(int(act.who), act)
    Keyword arguments:
    kind -- 行动的种类
    after_end -- 通用收尾后运行的附加收尾钩子，为 None 时直接登记 actions.wrap_up
    Return arguments:
    Callable -- 装饰器，原样交回被装饰的 fn(who, intent)
    """

    def register(fn: Extra) -> Extra:
        _register_action(kind, fn, after_end=after_end)
        return fn

    return register


def check(kind: str) -> Callable[[Check], Check]:
    """
    登记一种行动开始前的复查：行动开始时（开始门之后、内核定下行动之前）调用 fn(who, intent)
    Keyword arguments:
    kind -- 行动的种类
    Return arguments:
    Callable -- 装饰器，原样交回被装饰的 fn
    """

    def register(fn: Check) -> Check:
        action_id = intent.KIND_PREFIX + kind
        if action_id in _checks:
            raise RuntimeError(f"{action_id} already has a check")
        _checks[action_id] = fn
        return fn

    return register


@core.input_hook(core.start_action)
def recheck(act: core.Action) -> tuple[core.Action]:
    """
    StartAction 的输入钩子：行动有复查时跑复查，复查交回的行动换掉原来的
    Keyword arguments:
    act -- 要开始的行动
    Return arguments:
    tuple -- 交给内层的行动
    """
    fn = _checks.get(act.action_id)
    if fn is None or not isinstance(act.action_data, Mapping):
        return (act,)
    replaced = fn(int(act.who), cast(intent.Intent, dict(act.action_data)))
    return (act if replaced is None else replaced,)


def plain(value: core.JSON) -> object:
    """
    冻结的 JSON 值换回可变 Python 值：元组换成列表，映射换成 dict
    Keyword arguments:
    value -- 行动数据里的值
    Return arguments:
    object -- 换回后的值
    """
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [plain(item) for item in value]
    return value


def write_field(who: int, path: str, value: core.JSON) -> None:
    """
    把一个值写在角色自己身上
    Keyword arguments:
    who -- 角色id
    path -- 路径，根是 FIELD_ROOTS 之一，例如 "behavior.move_target"
    value -- JSON 值
    """
    root, *names = path.split(".")
    if root not in FIELD_ROOTS or not names:
        raise ValueError(f"Intent.fields 不能写 {path}")
    if path in chara_key.BY_KEY:
        chara_key.BY_KEY[path].set(who, plain(value))
        return
    if root == "sp_flag" and len(names) == 1:
        name = names[0]
        if name not in flags.DEFAULTS:
            raise AttributeError(f"{path} 不是角色身上已有的字段")
        flags.set(who, **{name: cast(int, plain(value))})
        return
    if root == "action_info" and len(names) == 1:
        name = names[0]
        if name not in action_info.FIELDS:
            raise AttributeError(f"{path} 不是角色身上已有的字段")
        action_info.set(who, name, plain(value))
        return
    if root == "behavior" and len(names) == 1:
        activity.update_behavior(who, **{names[0]: plain(value)})
        return
    raise AttributeError(f"{path} 不是角色身上已有的字段")


def begin(who: int, act: core.Action, chosen: intent.Intent) -> None:
    """
    行动开始时按意图写入游戏状态。
    写入新的 Behavior，开始时间为此刻且时长同内核（时停中玩家的 0 分钟行动取名义分钟数），
    并保留原移动来源与最终目标。
    同时写入状态，仅在意图指定 target 时更新交互对象。
    随后写入 fields 并在含 move 时执行移动。
    意图含 say 时把 say 作为纯提示剧情包发出，
    args 中的 say_style 为字符串时用作样式，say_wait 键会被忽略。
    角色为玩家时经 ui_hooks.switch_panel 切换面板，args 的 open_map 为真时切到地图面板，否则切到场景主面板。
    Keyword arguments:
    who -- int，角色 id
    act -- core.Action，开始的行动
    chosen -- intent.Intent，行动的意图
    Return arguments:
    None -- 无返回值
    """
    old = activity.behavior(who)
    start_time = game_time.at(act.start)
    activity.set_behavior(
        who,
        behavior_id=chosen["behavior_id"],
        duration=act.duration or chosen["minutes"],
        start_time=start_time,
        move_src=old.move_src,
        move_final_target=old.move_final_target,
    )
    activity.set_state(who, chosen.get("state", chosen["behavior_id"]))
    if "target" in chosen:
        activity.set_target(who, chosen["target"])
    fields = chosen.get("fields")
    if fields:
        for path, value in fields.items():
            write_field(who, path, value)
    move = chosen.get("move")
    if move is not None:
        from Script.StateMachine import default as state_machine_default

        state_machine_default.general_movement_module(
            who, list(move["to"]), show_info_flag=move["show"]
        )
        activity.update_behavior(
            who, start_time=start_time, duration=act.duration
        )
        action_info.set(who, "last_move_time", start_time)
    say = chosen.get("say")
    if say is not None:
        args = chosen.get("args")
        style = args.get("say_style") if args else None
        narrative_hooks.emit_notice_text(
            say, style=style if isinstance(style, str) else None
        )
    if who == 0:
        args = chosen.get("args")
        ui_hooks.switch_panel(
            constant.Panel.SEE_MAP
            if args and args.get(OPEN_MAP)
            else constant.Panel.IN_SCENE
        )


def _sync_walk_destination(
    who: int, act: core.Action, pos_before: tuple[str, ...]
) -> None:
    """在干员多跳常规移动开始并实际位移后写入 walking_movement.destination，以便后续跳点走原生步行通道。"""
    if (
        who == 0
        or act.action_id == intent.KIND_PREFIX + "move_leg"
        or walking_movement.__name__ not in core.loaded_plugins()
    ):
        return
    beh = activity.behavior(who)
    if (
        beh.behavior_id == constant.Behavior.MOVE
        and flags.get(who, "is_follow") != 2
    ):
        pos_after = activity.position_tuple(who)
        final = beh.move_final_target
        if pos_after != pos_before and final and tuple(final) != pos_after:
            dest_str = os.sep.join(final)
            if dest_str:
                working.emit(
                    walking_movement.set_destination(str(who), dest_str)
                )


def behave(act: core.Action, extra: Extra | None = None) -> core.Effects:
    """
    一个行动的开始：重放选择时的写入并排上打断，begin，本种类的开始代码，结算。
    携带 behavior_effects 时在 behavior_effects.carrying 上下文中结算，使结算可读取行动携带的效果列表。
    Keyword arguments:
    act -- 开始的行动，action_data 是 Intent
    extra -- 本种类自己的开始代码，没有时为 None
    Return arguments:
    Effects -- 规则拥有的 walking_movement.destination 变更效果（无变更时为空）
    """
    from Script.Design import character_behavior

    working.note_actor(act)
    who = int(act.who)
    if not isinstance(act.action_data, Mapping):
        raise TypeError(f"{act.action_id} 的行动数据不是 Intent")
    pos_before = activity.position_tuple(who) if who != 0 else ()
    chosen = cast(intent.Intent, dict(act.action_data))
    working.replay(chosen.get("effects", ()), chosen.get("interrupts", ()))
    begin(who, act, chosen)
    if extra is not None:
        extra(who, chosen)
    with behavior_effects.carrying(who, chosen):
        character_behavior.settle_start(who, act.duration)
    _sync_walk_destination(who, act, pos_before)
    return working.take_emitted(walking_movement.DESTINATION_KEY)


for _routine_kind in dict.fromkeys(intent.ROUTINE_BEHAVIOR_KINDS.values()):
    _register_action(_routine_kind)


@starter(intent.GENERIC_KIND)
def general(who: int, chosen: intent.Intent) -> None:
    """
    通用种类 Behavior：没有自己的开始代码，begin 与结算就是全部
    Keyword arguments:
    who -- 角色id
    chosen -- 行动的意图
    """
