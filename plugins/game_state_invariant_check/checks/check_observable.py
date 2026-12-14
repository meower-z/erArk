# -*- coding: UTF-8 -*-
"""
静态检查系统 - 可观察矛盾检查（OBS-01~09、12、13、16~18）
基于纯 CheckContext 不可变快照只读检查界面可观察矛盾，禁止调用 handle_premise，
已知命中当前版本缺陷的探测器以结构化 Severity.WARNING 标出。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import functools
from typing import TYPE_CHECKING, Protocol

from Script.Core import constant, num
from Script.Design import attr_calculation, map_handle
from Script.Modules.domains import (
    abilities,
    activity,
    flags,
    h_state,
    history,
    identity,
    modes,
    needs,
    player_ability,
    prison,
    relations,
    work,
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

if TYPE_CHECKING:
    from types import ModuleType
    from Script.Core import game_type

game_config: ModuleType | None
try:
    from Script.Config import game_config as _game_config_module

    game_config = _game_config_module
except Exception:
    game_config = None


_P = map_handle.get_map_system_path_str_for_list
_PL = CharacterUniverse.PLAYER
_LIVE = CharacterUniverse.LIVE
_NPC = CharacterUniverse.ACTIVE_NPCS
_ALL = CharacterUniverse.ALL
_ASSISTANT_SERVICE_KEYS = (2, 3, 4, 5, 6, 7, 8, 10)
_BATH_BEHAVIOR_TAGS = {
    constant.Behavior.SWIMMING: "Swimming_Pool",
    constant.Behavior.TAKE_SHOWER: "Bathroom",
    constant.Behavior.SOAK_FEET: "Foot_Bath",
    constant.Behavior.STEAM_SAUNA: "Sauna",
    constant.Behavior.HYDROTHERAPY_TREATMENT: "Spa_Room",
    constant.Behavior.ONSEN_BATH: "Onsen",
}


class _CheckFn(Protocol):
    """兼容无参实时入口与纯 CheckContext 入口的检查函数协议。"""

    def __call__(
        self, ctx: CheckContext | None = None
    ) -> list[CheckFailure]: ...


def _per_char_check(
    check_id: str,
    check_name: str,
    universe: CharacterUniverse,
    char_keys: Iterable[str],
    global_keys: Iterable[str] = (),
    *,
    identity_fields: bool = False,
) -> Callable[[Callable[[CheckContext, int], list[CheckFailure]]], _CheckFn]:
    """将单角色检查函数包装为可无参/带参调用并注册 PER_CHARACTER 依赖元数据。"""
    deps = CheckDeps(
        scope=CheckScope.PER_CHARACTER,
        universe=universe,
        char_keys=frozenset(char_keys),
        global_keys=frozenset(global_keys),
        reads_identity_fields=identity_fields,
    )

    def decorator(
        fn: Callable[[CheckContext, int], list[CheckFailure]],
    ) -> _CheckFn:
        @functools.wraps(fn)
        def wrapper(ctx: CheckContext | None = None) -> list[CheckFailure]:
            return run_per_char_check(ctx, universe, fn)

        register_check(check_id, check_name, deps=deps, per_char=fn)(wrapper)
        return wrapper

    return decorator


def _cross_deps(
    universe: CharacterUniverse,
    char_keys: Iterable[str],
    global_keys: Iterable[str] = (),
    *,
    roster: bool = False,
    scene: bool = False,
    player_keys: Iterable[str] = (),
    identity_fields: bool = False,
) -> CheckDeps:
    """构造 CROSS_CHARACTER 依赖元数据。"""
    return CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=universe,
        char_keys=frozenset(char_keys),
        global_keys=frozenset(global_keys),
        reads_roster=roster,
        reads_scene_index=scene,
        reads_player_keys=frozenset(player_keys),
        reads_identity_fields=identity_fields,
    )


def _warn(
    check_id: str, check_name: str, message: str, ids: list[int]
) -> list[CheckFailure]:
    """构造单条 Severity.WARNING 失败列表。"""
    return [
        make_failure(
            check_id, check_name, message, ids, severity=Severity.WARNING
        )
    ]


_OBS12_BOOL_FLAGS = (
    "rest",
    "sleep",
    "pee",
    "milk",
    "npc_masturebate_for_player",
    "is_h",
    "be_bagged",
    "field_commission",
    "escaping",
    "in_diplomatic_visit",
)
_OBS12_POS_FLAGS = (
    "help_buy_food",
    "help_make_food",
    "shower",
    "masturebate",
)
_OBS12_EAT_PHASE_KEY = "hunger.eat_phase"


def _int_ne(value: object, sentinel: int) -> bool:
    """判断 value 是否为非 bool 整数且不等于 sentinel。"""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value != sentinel
    )


def _fully_out_of_h(ctx: CheckContext, cid: int) -> bool:
    """判断角色是否完全脱离普通 H、无意识 H、隐奸与露出四类状态。"""
    return not (
        ctx.flag(cid, "is_h")
        or ctx.flag(cid, "unconscious_h") != 0
        or ctx.flag(cid, "hidden_sex_mode") != 0
        or ctx.flag(cid, "exhibitionism_sex_mode") != 0
    )


def _scene(position: object) -> game_type.Scene | None:
    """使用游戏路径助手防御式解析角色当前位置对应的场景对象。"""
    scene_data = constant.scene_data
    if (
        not isinstance(scene_data, dict)
        or not isinstance(position, (list, tuple))
        or not position
        or not all(isinstance(x, str) for x in position)
    ):
        return None
    return scene_data.get(_P(list(position)))


def _sleep_level(ctx: CheckContext, cid: int) -> int | None:
    """由熟睡值计算睡眠等级，配置未载入或无法计算时返回 None。"""
    if not getattr(game_config, "config_sleep_level", None):
        return None
    value = ctx.needs_raw(cid)["sleep"]
    if type(value) is not int:
        return None
    try:
        return attr_calculation.get_sleep_level(num.Num(value))[0]
    except Exception:
        return None


def _positive_number(value: object) -> bool:
    """判断 value 是否为非 bool 数值且大于零。"""
    return (type(value) is int or type(value) is float) and value > 0


def _offline_context(ctx: CheckContext, cid: int) -> str:
    """生成装袋、外勤、外交访问、逃跑与访客离线来源标记摘要。"""
    return (
        f"be_bagged={ctx.flag(cid, 'be_bagged')}, "
        f"field_commission={ctx.flag(cid, 'field_commission')}, "
        f"in_diplomatic_visit={ctx.flag(cid, 'in_diplomatic_visit')}, "
        f"escaping={ctx.flag(cid, 'escaping')}, "
        f"vistor={ctx.flag(cid, 'vistor')}"
    )


@register_check(
    "OBS-01",
    "玩家不在H时同场不得有在H的NPC",
    deps=_cross_deps(
        _LIVE,
        (activity.POSITION, flags.KEY, activity.TARGET),
        (modes.DEBUG, modes.TIME_STOP, modes.GROUP_SEX),
        roster=True,
        player_keys=(flags.KEY, activity.POSITION, activity.TARGET),
        identity_fields=True,
    ),
)
def check_observable_01(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """玩家完全退出普通 H 且不在隐奸/群交/时停时，同场 NPC 的 is_h 应已清零（warning 级）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0) or c.debug_mode or c.time_stop or c.group_sex:
        return []
    if c.flag(0, "is_h") or c.flag(0, "hidden_sex_mode") != 0:
        return []
    pl_pos_t = c.position_tuple(0)
    bad = [
        cid
        for cid in c.active_cids
        if c.position_tuple(cid) == pl_pos_t and c.flag(cid, "is_h")
    ]
    if not bad:
        return []
    details = [
        f"cid={cid}({c.char_name(cid)}) target={c.target(cid)}" for cid in bad
    ]
    return _warn(
        "OBS-01",
        "玩家不在H时同场不得有在H的NPC",
        (
            f"已知缺陷机制：效果404按执行时target重置双方，错对象收尾会让真伙伴同场残留is_h；"
            f"玩家已不在H但同场NPC仍在H：{details}；玩家target={c.target(0)} "
            f"position={list(pl_pos_t)}"
        ),
        [0] + bad,
    )


@register_check(
    "OBS-02",
    "玩家有性交体位时场内必须真有人被对应插入",
    deps=_cross_deps(
        _LIVE,
        (activity.POSITION, h_state.KEY, flags.KEY),
        (modes.DEBUG, modes.TIME_STOP),
        roster=True,
        player_keys=(h_state.KEY, flags.KEY, activity.POSITION),
    ),
)
def check_observable_02(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验玩家独占体位字段与场内 NPC 插入位置相互支撑。"""
    c = resolve_ctx(ctx)
    if not c.exists(0) or c.debug_mode or c.time_stop:
        return []
    pl_hs = c.h_state_raw(0)
    sex_position = pl_hs.get("current_sex_position", -1)
    womb_position = pl_hs.get("current_womb_sex_position", 0)
    sex_active = _int_ne(sex_position, -1)
    womb_active = _int_ne(womb_position, 0)
    if not sex_active and not womb_active:
        return []
    pl_pos_t = c.position_tuple(0)
    insertions: list[tuple[int, int]] = []
    h_in_scene: list[int] = []
    for cid in c.active_cids:
        if c.position_tuple(cid) != pl_pos_t:
            continue
        pos = c.h_state_raw(cid).get("insert_position", -1)
        if isinstance(pos, int) and not isinstance(pos, bool):
            insertions.append((cid, pos))
        if c.flag(cid, "is_h"):
            h_in_scene.append(cid)
    bad: list[str] = []
    if sex_active and not any(pos in {6, 7, 8, 9} for _, pos in insertions):
        bad.append(
            f"current_sex_position={sex_position}但场内无人insert_position∈{{6,7,8,9}}"
        )
    if womb_active and not any(pos == 7 for _, pos in insertions):
        bad.append(
            f"current_womb_sex_position={womb_position}但场内无人insert_position=7"
        )
    if _fully_out_of_h(c, 0):
        bad.append("玩家已完全脱离H但体位字段仍非空")
    if not bad:
        return []
    return [
        make_failure(
            "OBS-02",
            "玩家有性交体位时场内必须真有人被对应插入",
            f"{'; '.join(bad)}；场内插入={insertions}，场内is_h角色={h_in_scene}",
            [0],
        )
    ]


@_per_char_check(
    "OBS-03",
    "完全脱离H的角色不得残留口球",
    _LIVE,
    (flags.KEY, h_state.KEY),
    (modes.DEBUG,),
)
def check_observable_03(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """检查完全脱离 H 的角色 body_item[14] 未仍处于装备状态（warning 级）。"""
    if ctx.debug_mode or not _fully_out_of_h(ctx, cid):
        return []
    bi = ctx.h_state_raw(cid).get("body_item")
    if not isinstance(bi, Mapping):
        return []
    entry = bi.get("14")
    if entry is None:
        entry = bi.get(14)
    if isinstance(entry, (list, tuple)) and len(entry) >= 1 and bool(entry[0]):
        return _warn(
            "OBS-03",
            "完全脱离H的角色不得残留口球",
            f"已知配表缺陷机制：口球(14)被标为type=0，H重置会原样保留；以下角色出现非H口球残留：{[cid]}",
            [cid],
        )
    return []


@_per_char_check(
    "OBS-04",
    "透视或信息素开关开启时玩家必须持有对应素质",
    _PL,
    (player_ability.KEY, abilities.TALENT),
    (modes.DEBUG,),
)
def check_observable_04(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """校验透视/信息素开关开启时玩家持有对应基础素质（warning 级）。"""
    if ctx.debug_mode:
        return []
    bad: list[str] = []
    if ctx.player_ability_get("visual") and not ctx.talent_int(cid, 307):
        bad.append("透视开关visual=True但基础透视素质307缺失，关闭指令不可用")
    if ctx.player_ability_get("hormone") and not ctx.talent_int(cid, 304):
        bad.append(
            "信息素开关hormone=True但基础信息素素质304缺失，关闭指令不可用"
        )
    if not bad:
        return []
    return _warn(
        "OBS-04",
        "透视或信息素开关开启时玩家必须持有对应素质",
        f"已知缺陷机制：旧档迁移或mod可让开关保留而素质消失；{'; '.join(bad)}",
        [cid],
    )


@register_check(
    "OBS-05",
    "玩家的交互对象必须在当前场景名册里",
    deps=_cross_deps(
        _ALL,
        (activity.POSITION, flags.KEY),
        (modes.DEBUG, identity.KEY, history.LOG),
        scene=True,
        player_keys=(activity.TARGET, flags.KEY, activity.POSITION),
        identity_fields=True,
    ),
)
def check_observable_05(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非装袋交互对象位于玩家当前场景名册中（warning 级）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0) or c.debug_mode:
        return []
    target_id = c.target(0)
    if (
        not isinstance(target_id, int)
        or isinstance(target_id, bool)
        or target_id == 0
        or not c.exists(target_id)
        or target_id == c.flag(0, "bagging_chara_id")
    ):
        return []
    pl_pos = c.position(0)
    scene = _scene(pl_pos)
    if scene is None:
        return []
    if target_id in c.room_occupants(scene.scene_path):
        return []
    pre = c.history_recent()
    last_pre = pre[-1] if pre else None
    return _warn(
        "OBS-05",
        "玩家的交互对象必须在当前场景名册里",
        (
            f"target cid={target_id}({c.char_name(target_id)})不在玩"
            f"家当前场景名册，pl.position={pl_pos}，"
            f"target.position={c.position(target_id)}，离线来源={_offline_context(c, target_id)}，"
            f"上一玩家指令={last_pre}"
        ),
        [0, target_id],
    )


@_per_char_check(
    "OBS-06",
    "同一角色不得同时处于隐奸模式与露出模式",
    _LIVE,
    (flags.KEY,),
    (modes.DEBUG,),
    identity_fields=True,
)
def check_observable_06(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """检查同一角色的隐奸与露出模式不会同时大于零（warning 级）。"""
    if ctx.debug_mode:
        return []
    hidden = ctx.flag(cid, "hidden_sex_mode")
    exhibitionism = ctx.flag(cid, "exhibitionism_sex_mode")
    if (
        isinstance(hidden, (int, float))
        and not isinstance(hidden, bool)
        and isinstance(exhibitionism, (int, float))
        and not isinstance(exhibitionism, bool)
        and hidden > 0
        and exhibitionism > 0
    ):
        detail = (
            f"cid={cid}({ctx.char_name(cid)}) hidden={hidden} "
            f"exhibitionism={exhibitionism}({'玩家侧已知可达' if cid == 0 else 'NPC侧模式泄漏'})"
        )
        return _warn(
            "OBS-06",
            "同一角色不得同时处于隐奸模式与露出模式",
            f"已知缺陷机制：隐奸1/2清玩家is_h后可经NOT_H入口叠加露出模式；{[detail]}",
            [cid],
        )
    return []


@register_check(
    "OBS-07",
    "性爱助手结算必须满足监狱长约束",
    deps=_cross_deps(
        _ALL,
        (h_state.KEY,),
        (
            modes.DEBUG,
            modes.TIME_STOP,
            modes.GROUP_SEX,
            prison.SETTINGS,
            work.WARDEN,
            identity.KEY,
        ),
        identity_fields=True,
    ),
)
def check_observable_07(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验群交调教现场有非零监狱长，且 sex_assist 只落在该监狱长身上（warning 级）。"""
    c = resolve_ctx(ctx)
    if c.debug_mode or c.time_stop:
        return []
    warden = work.warden(c.game)
    bad_ids: list[int] = []
    bad: list[str] = []
    if (
        _positive_number(prison.setting(12, 0, c.game))
        and warden == 0
        and c.group_sex
    ):
        bad.append(
            "群交现场已开启调教助手设置但没有监狱长(work.warden()=0)，结算会把玩家当助手"
        )
        bad_ids.append(0)
    for cid in c.all_cids:
        if c.h_state_raw(cid).get("sex_assist", False) is True and (
            warden == 0 or cid != warden
        ):
            bad.append(
                f"{'玩家' if cid == 0 else '角色'}cid={cid}({c.char_name(cid)}) "
                f"sex_assist=True但当前监狱长={warden}"
            )
            bad_ids.append(cid)
    if not bad:
        return []
    return _warn(
        "OBS-07",
        "性爱助手结算必须满足监狱长约束",
        f"已知缺陷机制：助手结算直接把warden行为覆盖为助手行为，空监狱长会落到cid=0；{'; '.join(bad)}",
        sorted(set(bad_ids)),
    )


@_per_char_check(
    "OBS-08",
    "醉酒型无意识H不得在醉酒值耗尽后残留",
    _LIVE,
    (flags.KEY, needs.KEYS["drunk"]),
    (modes.DEBUG, modes.TIME_STOP),
    identity_fields=True,
)
def check_observable_08(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """报出 unconscious_h=2 且醉酒值 <=0 的角色（warning 级）。"""
    if ctx.debug_mode or ctx.time_stop or ctx.flag(cid, "unconscious_h") != 2:
        return []
    drunk = ctx.needs_raw(cid)["drunk"]
    if drunk > 0:
        return []
    shown = num.shown(num.Num(drunk)) if type(drunk) is int else drunk
    detail = f"cid={cid}({ctx.char_name(cid)}) drunk_point={shown}"
    return _warn(
        "OBS-08",
        "醉酒型无意识H不得在醉酒值耗尽后残留",
        f"已知缺陷机制：当前代码没有以酒醒为触发的unconscious_h清零路径；{[detail]}",
        [cid],
    )


@register_check(
    "OBS-09",
    "非群交下至多一名NPC处于阴茎插入中",
    deps=_cross_deps(
        _NPC,
        (h_state.KEY,),
        (modes.DEBUG, modes.TIME_STOP, modes.GROUP_SEX),
        roster=True,
        identity_fields=True,
    ),
)
def check_observable_09(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """校验非群交下至多一名已登场 NPC 有非 -1 的 insert_position（warning 级）。"""
    c = resolve_ctx(ctx)
    if c.debug_mode or c.time_stop or c.group_sex:
        return []
    bad: list[tuple[int, int]] = []
    for cid in c.active_cids:
        pos = c.h_state_raw(cid).get("insert_position", -1)
        if isinstance(pos, int) and not isinstance(pos, bool) and pos != -1:
            bad.append((cid, pos))
    if len(bad) < 2:
        return []
    details = [
        f"cid={cid}({c.char_name(cid)}) insert_position={pos}"
        for cid, pos in bad
    ]
    return _warn(
        "OBS-09",
        "非群交下至多一名NPC处于阴茎插入中",
        f"已知低频残留机制：普通H换位仅有少数复位点，旧对象可能保留insert_position；{details}",
        [cid for cid, _ in bad],
    )


@register_check(
    "OBS-12",
    "助理跟随服务开启时恢复正常的空闲助理必须在跟随",
    deps=_cross_deps(
        _LIVE,
        (
            relations.assistant_services.key,
            flags.KEY,
            _OBS12_EAT_PHASE_KEY,
            activity.BEHAVIOR,
            needs.KEYS["sleep"],
        ),
        (modes.DEBUG, modes.TIME_STOP, identity.KEY),
        roster=True,
        player_keys=(relations.assistant_character_id.key,),
        identity_fields=True,
    ),
)
def check_observable_12(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """检查服务 2 开启后恢复正常的空闲在线助理不会丢失跟随（warning 级）。"""
    c = resolve_ctx(ctx)
    if not c.exists(0) or c.debug_mode or c.time_stop:
        return []
    assistant_id = c.assistant_id(0)
    if (
        not isinstance(assistant_id, int)
        or isinstance(assistant_id, bool)
        or not c.exists(assistant_id)
        or not c.in_roster(assistant_id)
        or assistant_id == 0
    ):
        return []
    service_2 = c.assistant_services_raw(assistant_id).get("2", 0)
    if not service_2:
        return []
    follow = c.flag(assistant_id, "is_follow")
    beh_id = c.behavior_raw(assistant_id).get("behavior_id", "share_blankly")
    if (
        follow in {2, 3, 4}
        or follow != 0
        or beh_id != constant.Behavior.SHARE_BLANKLY
    ):
        return []
    sleep_level = _sleep_level(c, assistant_id)
    if sleep_level is None or c.flag(assistant_id, "tired") or sleep_level >= 2:
        return []
    if (
        c.flag(assistant_id, "unconscious_h") != 0
        or _positive_number(c.char_stored(assistant_id, _OBS12_EAT_PHASE_KEY))
        or any(c.flag(assistant_id, k) for k in _OBS12_BOOL_FLAGS)
        or any(
            _positive_number(c.flag(assistant_id, k)) for k in _OBS12_POS_FLAGS
        )
    ):
        return []
    return _warn(
        "OBS-12",
        "助理跟随服务开启时恢复正常的空闲助理必须在跟随",
        (
            f"已知缺陷机制：疲劳/困倦会清is_follow，而白天恢复后没有重挂路径，只有跨日睡眠恢复；"
            f"助理cid={assistant_id}({c.char_name(assistant_id)}) services[2]={service_2!r} "
            f"is_follow={follow} sleep_level={sleep_level}"
        ),
        [0, assistant_id],
    )


@register_check(
    "OBS-13",
    "非当前助理的角色助理服务位必须全为0",
    deps=_cross_deps(
        _ALL,
        (relations.assistant_services.key,),
        (identity.KEY,),
        player_keys=(relations.assistant_character_id.key,),
        identity_fields=True,
    ),
)
def check_observable_13(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """全量检查非玩家、非当前助理角色的已实装服务位均归零。"""
    c = resolve_ctx(ctx)
    if not c.exists(0):
        return []
    assistant_id = c.assistant_id(0)
    if not isinstance(assistant_id, int) or isinstance(assistant_id, bool):
        return []
    bad: list[int] = []
    details: list[str] = []
    for cid in c.all_cids:
        if cid == 0 or cid == assistant_id:
            continue
        services = c.assistant_services_raw(cid)
        if not services:
            continue
        active = {
            key: services[str(key)]
            for key in _ASSISTANT_SERVICE_KEYS
            if services.get(str(key))
        }
        if active:
            bad.append(cid)
            details.append(
                f"cid={cid}({c.char_name(cid)}) active_services={active}"
            )
    if not bad:
        return []
    return [
        make_failure(
            "OBS-13",
            "非当前助理的角色助理服务位必须全为0",
            f"当前助理cid={assistant_id}，但以下非助理角色仍持有会被AI消费的服务位：{details}",
            bad,
        )
    ]


@_per_char_check(
    "OBS-16",
    "洗浴和游泳类行为必须发生在对应设施",
    _NPC,
    (activity.BEHAVIOR, activity.POSITION),
    (modes.DEBUG, modes.TIME_STOP),
    identity_fields=True,
)
def check_observable_16(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """校验已登场 NPC 当前洗浴/游泳行为与所在场景设施标签匹配。"""
    if ctx.debug_mode or ctx.time_stop:
        return []
    behavior_id = ctx.behavior_raw(cid).get("behavior_id", "share_blankly")
    expected = (
        _BATH_BEHAVIOR_TAGS.get(behavior_id)
        if isinstance(behavior_id, str)
        else None
    )
    if expected is None:
        return []
    pos = ctx.position(cid)
    scene = _scene(pos)
    tags = getattr(scene, "scene_tag", None) if scene is not None else None
    if not isinstance(tags, (list, set, tuple)) or expected in tags:
        return []
    detail = (
        f"cid={cid}({ctx.char_name(cid)}) behavior={behavior_id} "
        f"position={pos} scene_tags={tags} 期望={expected}"
    )
    return [
        make_failure(
            "OBS-16",
            "洗浴和游泳类行为必须发生在对应设施",
            f"行为与设施标签矛盾：{[detail]}",
            [cid],
        )
    ]


@_per_char_check(
    "OBS-17",
    "移动行为中的NPC必须带非空最终目的地",
    _NPC,
    (activity.BEHAVIOR, activity.POSITION, flags.KEY),
    (modes.DEBUG, modes.TIME_STOP),
    identity_fields=True,
)
def check_observable_17(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """检查移动行为中的已登场 NPC 携带非空 move_final_target（warning 级）。"""
    if ctx.debug_mode or ctx.time_stop:
        return []
    raw = ctx.behavior_raw(cid)
    if raw.get("behavior_id", "share_blankly") != constant.Behavior.MOVE:
        return []
    if raw.get("move_final_target", ()) not in ((), []):
        return []
    behavior = ctx.behavior(cid)
    detail = (
        f"cid={cid}({ctx.char_name(cid)}) position={ctx.position(cid)} "
        f"move_src={getattr(behavior, 'move_src', None)} "
        f"move_target={getattr(behavior, 'move_target', None)} "
        f"duration={getattr(behavior, 'duration', None)} "
        f"start_time={getattr(behavior, 'start_time', None)} "
        f"is_follow={ctx.flag(cid, 'is_follow')} is_h={ctx.flag(cid, 'is_h')}"
    )
    return _warn(
        "OBS-17",
        "移动行为中的NPC必须带非空最终目的地",
        f"已知缺陷机制：抵达清空或cancel_movement_plan可留下原作者标注BUG的移动空目的地尾态；{[detail]}",
        [cid],
    )


@_per_char_check(
    "OBS-18",
    "绳缚值必须是合法配置键",
    _ALL,
    (h_state.KEY,),
    identity_fields=True,
)
def check_observable_18(ctx: CheckContext, cid: int) -> list[CheckFailure]:
    """校验所有非零 bondage 值均可索引 config_bondage 配置表。"""
    bondage_config = (
        getattr(game_config, "config_bondage", None)
        if game_config is not None
        else None
    )
    if not bondage_config:
        return []
    bondage = ctx.h_state_raw(cid).get("bondage", 0)
    if bondage == 0:
        return []
    try:
        invalid = bondage not in bondage_config
    except TypeError:
        invalid = True
    if not invalid:
        return []
    detail = f"cid={cid}({ctx.char_name(cid)}) bondage={bondage!r}"
    return [
        make_failure(
            "OBS-18",
            "绳缚值必须是合法配置键",
            f"非法绳缚值会在realtime_settle直接索引config_bondage并崩溃：{[detail]}",
            [cid],
        )
    ]
