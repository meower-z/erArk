"""
玩家 0 强制待续状态领域存储（Character.data["player.*"]）
========================================================
以十个封闭类型的玩家专属角色键记录结算途中挂给玩家 0 的强制后续行动：
源石技艺中断解除（催眠/时停）、被吵醒、无意识H两步退出、H/群交结束与转普通H、
定时等待、寻路路段、脚本行为以及指令后续。
所有读写均在边界拒绝非玩家 0，不提供多角色共享队列。
"""

from collections.abc import Mapping, Sequence
from typing import cast

from Script.Core import constant
from Script.Kernel import core, schema
from plugins import working_buffer as working

ARTS_HYPNOSIS_CANCEL = "player.arts_hypnosis_cancel"
""" 玩家理智耗尽待执行的解除催眠槽位键名 """
ARTS_TIME_STOP_OFF = "player.arts_time_stop_off"
""" 玩家理智耗尽待执行的解除时停槽位键名 """
WAKE_BY_NOISE = "player.wake_by_noise"
""" 玩家睡眠中被吵醒的槽位键名 """
UNCONSCIOUS_H_EXIT = "player.unconscious_h_exit"
""" 玩家无意识H恢复拒绝继续的两步退出槽位键名 """
H_END = "player.h_end"
""" 玩家H或群交强制结束槽位键名 """
GROUP_SEX_TO_H = "player.group_sex_to_h"
""" 群交缩减至单人时玩家转为普通H的槽位键名 """
WAIT_HOLD = "player.wait_hold"
""" 玩家定时等待保持槽位键名 """
ROUTE_LEG = "player.route_leg"
""" 玩家结算途中挂起的单段移动槽位键名 """
SCRIPT = "player.script"
""" 玩家结算途中挂起的 FIFO 脚本行为元组槽位键名 """
THEN_INSTRUCT = "player.then_instruct"
""" 玩家指令开始或隐奸切换后挂起的单条后续指令槽位键名 """

KEYS: tuple[str, ...] = (
    ARTS_HYPNOSIS_CANCEL,
    ARTS_TIME_STOP_OFF,
    WAKE_BY_NOISE,
    UNCONSCIOUS_H_EXIT,
    H_END,
    GROUP_SEX_TO_H,
    WAIT_HOLD,
    ROUTE_LEG,
    SCRIPT,
    THEN_INSTRUCT,
)
""" 玩家 0 全部强制待续状态键名元组 """

ARTS_BREAK_KEYS: Mapping[str, str] = {
    constant.Behavior.HYPNOSIS_CANCEL: ARTS_HYPNOSIS_CANCEL,
    constant.Behavior.TIME_STOP_OFF: ARTS_TIME_STOP_OFF,
}
""" 源石技艺中断解除行为到对应槽位键名的封闭映射 """

H_END_BEHAVIORS = frozenset(
    {
        constant.Behavior.END_H,
        constant.Behavior.GROUP_SEX_END,
        *constant.special_end_H_list,
    }
)
""" H/群交结束槽位允许的行为id封闭集合 """

UNCONSCIOUS_H_REACTIONS = frozenset(
    {
        constant.Behavior.LOW_OBSCENITY_ANUS,
        constant.Behavior.HIGH_OBSCENITY_ANUS,
        constant.Behavior.DO_H_FAIL,
    }
)
""" 无意识H退出第一步允许的玩家反应行为id封闭集合 """

ROUTE_LEG_BEHAVIORS = frozenset(
    {
        constant.Behavior.MOVE,
        constant.Behavior.CARRY_MOVE,
    }
)
""" 寻路移动槽位允许的行为id封闭集合 """

for _key in KEYS:
    working.register(_key, None)
    schema.declare_bag(_key, "character", default=None)


def _require_player(who: int = 0) -> str:
    """校验角色编号 who(int) 为玩家 0 并返回 '0'，非玩家 0 抛 ValueError。"""
    if int(who) != 0:
        raise ValueError("player_pending 仅限玩家 0 使用")
    return "0"


def _write(
    key: str,
    record: core.JSON,
    *,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """写入玩家 0 槽位 key(str) 为 record(JSON)，interrupt(bool) 为真时暂存打断。"""
    player = _require_player(who)
    working.put(player, key, record)
    if interrupt:
        working.interrupt(0)


def script_records(
    game: working.StateView | None = None,
    *,
    who: int = 0,
) -> tuple[Mapping[str, core.JSON], ...]:
    """只读查询玩家 0(who: int) 在 game(GameState|None) 中按 FIFO 挂起的全部脚本记录元组。"""
    raw = working.get(_require_player(who), SCRIPT, game)
    if raw is None:
        return ()
    if isinstance(raw, Mapping):
        return (cast(Mapping[str, core.JSON], raw),)
    return tuple(cast(Sequence[Mapping[str, core.JSON]], raw))


def slot_record(
    key: str,
    game: working.StateView | None = None,
    *,
    who: int = 0,
) -> Mapping[str, core.JSON] | None:
    """只读查询玩家 0(who: int) 在 game(GameState|None) 中槽位 key(str) 的队首或单条记录，返回 Mapping|None。"""
    if key not in KEYS:
        raise ValueError(f"未知玩家待续槽位: {key!r}")
    if key == SCRIPT:
        items = script_records(game, who=who)
        return items[0] if items else None
    raw = working.get(_require_player(who), key, game)
    if raw is None:
        return None
    return cast(Mapping[str, core.JSON], raw)


def clear_slot(key: str, *, who: int = 0) -> None:
    """清空玩家 0(who: int) 指定槽位 key(str)，本就为空时不写入，返回 None。"""
    if key not in KEYS:
        raise ValueError(f"未知玩家待续槽位: {key!r}")
    player = _require_player(who)
    if working.get(player, key) is not None:
        working.put(player, key, None)


def clear_all(*, who: int = 0) -> None:
    """清空玩家 0(who: int) 全部待续槽位，返回 None。"""
    player = _require_player(who)
    for key in KEYS:
        if working.get(player, key) is not None:
            working.put(player, key, None)


def request_arts_break(
    behavior_id: str,
    minutes: int,
    target: int,
    *,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """挂起玩家 0(who: int) 源石技艺解除行为 behavior_id(str)、minutes(int)、target(int)，返回 None。"""
    key = ARTS_BREAK_KEYS.get(behavior_id)
    if key is None:
        raise ValueError(f"非法源石技艺解除行为: {behavior_id!r}")
    _write(
        key,
        {"minutes": int(minutes), "target": int(target)},
        who=who,
        interrupt=interrupt,
    )


def has_arts_break(
    behavior_id: str,
    game: working.StateView | None = None,
    *,
    who: int = 0,
) -> bool:
    """查询玩家 0(who: int) 在 game(GameState|None) 中是否已挂起解除行为 behavior_id(str)，返回 bool。"""
    key = ARTS_BREAK_KEYS.get(behavior_id)
    if key is None:
        raise ValueError(f"非法源石技艺解除行为: {behavior_id!r}")
    return slot_record(key, game, who=who) is not None


def request_h_end(
    behavior_id: str,
    state: int | str,
    *,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """挂起玩家 0(who: int) 5分钟H/群交结束 behavior_id(str) 与 state(int|str)，并清空转普通H槽位。"""
    if behavior_id not in H_END_BEHAVIORS:
        raise ValueError(f"非法H结束行为: {behavior_id!r}")
    clear_slot(GROUP_SEX_TO_H, who=who)
    _write(
        H_END,
        {"behavior_id": behavior_id, "state": state},
        who=who,
        interrupt=interrupt,
    )


def has_h_end(game: working.StateView | None = None, *, who: int = 0) -> bool:
    """查询玩家 0(who: int) 在 game(GameState|None) 中是否已挂起H/群交结束、源石技艺解除或结束H脚本，返回 bool。"""
    if (
        slot_record(H_END, game, who=who) is not None
        or slot_record(ARTS_HYPNOSIS_CANCEL, game, who=who) is not None
        or slot_record(ARTS_TIME_STOP_OFF, game, who=who) is not None
    ):
        return True
    return any(
        str(record["behavior_id"]) in H_END_BEHAVIORS
        for record in script_records(game, who=who)
    )


def request_group_sex_to_h(
    target: int, *, who: int = 0, interrupt: bool = False
) -> None:
    """挂起玩家 0(who: int) 群交转普通H，对象为 target(int)，interrupt(bool) 控制打断，返回 None。"""
    _write(
        GROUP_SEX_TO_H, {"target": int(target)}, who=who, interrupt=interrupt
    )


def request_unconscious_h_exit(
    target: int,
    reaction: str | None = None,
    *,
    who: int = 0,
    interrupt: bool = True,
) -> None:
    """挂起玩家 0(who: int) 无意识H两步退出：对象 target(int)，可选反应 reaction(str|None)，返回 None。"""
    if reaction is not None and reaction not in UNCONSCIOUS_H_REACTIONS:
        raise ValueError(f"非法无意识H退出反应行为: {reaction!r}")
    _write(
        UNCONSCIOUS_H_EXIT,
        {"target": int(target), "reaction": reaction},
        who=who,
        interrupt=interrupt,
    )


def advance_unconscious_h_exit(*, who: int = 0) -> None:
    """推进玩家 0(who: int) 无意识H两步退出：清掉已执行反应步或清空整槽，返回 None。"""
    record = slot_record(UNCONSCIOUS_H_EXIT, who=who)
    if record is None:
        return
    if record["reaction"] is not None:
        _write(
            UNCONSCIOUS_H_EXIT,
            {"target": cast(int, record["target"]), "reaction": None},
            who=who,
        )
        return
    clear_slot(UNCONSCIOUS_H_EXIT, who=who)


def request_wake_by_noise(
    source: int, *, who: int = 0, interrupt: bool = True
) -> None:
    """挂起玩家 0(who: int) 睡眠被吵醒行动，动静来源 source(int)，interrupt(bool) 控制打断。"""
    _write(WAKE_BY_NOISE, {"source": int(source)}, who=who, interrupt=interrupt)


def request_wait_hold(
    minutes: int,
    *,
    target_self: bool = False,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """挂起玩家 0(who: int) 定时等待 minutes(int)，target_self(bool) 控制显式自指目标，返回 None。"""
    _write(
        WAIT_HOLD,
        {"minutes": int(minutes), "target_self": bool(target_self)},
        who=who,
        interrupt=interrupt,
    )


def request_route_leg(
    behavior_id: str,
    minutes: int,
    state: int,
    move_target: Sequence[str],
    move_final_target: Sequence[str],
    *,
    move_src: Sequence[str] | None = None,
    ask_close_door: bool = False,
    open_map: bool = False,
    target_self: bool = False,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """挂起玩家 0(who: int) 单段移动 behavior_id(str)、minutes(int)、state(int) 与路径参数，返回 None。"""
    if behavior_id not in ROUTE_LEG_BEHAVIORS:
        raise ValueError(f"非法玩家移动行为: {behavior_id!r}")
    _write(
        ROUTE_LEG,
        {
            "behavior_id": behavior_id,
            "minutes": int(minutes),
            "state": int(state),
            "move_target": tuple(str(part) for part in move_target),
            "move_final_target": tuple(str(part) for part in move_final_target),
            "move_src": (
                None
                if move_src is None
                else tuple(str(part) for part in move_src)
            ),
            "ask_close_door": bool(ask_close_door),
            "open_map": bool(open_map),
            "target_self": bool(target_self),
        },
        who=who,
        interrupt=interrupt,
    )


def has_route_leg(game: core.GameState | None = None, *, who: int = 0) -> bool:
    """查询玩家 0(who: int) 在 game(GameState|None) 中是否已挂起未开始的移动路段，返回 bool。"""
    return slot_record(ROUTE_LEG, game, who=who) is not None


def request_script(
    behavior_id: str,
    minutes: int,
    target: int,
    *,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """按 FIFO 追加玩家 0(who: int) 脚本行为 behavior_id(str)、minutes(int)、target(int)，返回 None。"""
    existing = script_records(who=who)
    record: dict[str, core.JSON] = {
        "behavior_id": str(behavior_id),
        "minutes": int(minutes),
        "target": int(target),
    }
    _write(
        SCRIPT,
        (*existing, record),
        who=who,
        interrupt=interrupt,
    )


def advance_script(*, who: int = 0) -> None:
    """消费玩家 0(who: int) 脚本队列队首记录，剩余为空时清空整槽，返回 None。"""
    items = script_records(who=who)
    if len(items) <= 1:
        clear_slot(SCRIPT, who=who)
        return
    _write(SCRIPT, items[1:], who=who)


def request_then_instruct(
    behavior_id: str,
    minutes: int,
    target: int,
    *,
    kind: str = "Behavior",
    target_wait: bool = False,
    who: int = 0,
    interrupt: bool = False,
) -> None:
    """挂起玩家 0(who: int) 单条后续指令 behavior_id(str)、minutes(int)、target(int)、kind(str)。"""
    _write(
        THEN_INSTRUCT,
        {
            "behavior_id": str(behavior_id),
            "minutes": int(minutes),
            "target": int(target),
            "kind": str(kind),
            "target_wait": bool(target_wait),
        },
        who=who,
        interrupt=interrupt,
    )
