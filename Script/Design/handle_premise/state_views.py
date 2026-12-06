"""
房间作用域只读视角查询集合
==========================
将房间级扫描与具体发起角色解耦，对外暴露以 room 为键的纯只读查询（最多收集
1~3 位见证者或房间级摘要），由各前提与调度函数在 O(1) 内排除自身或目标。
"""

import datetime
from collections.abc import Callable, Mapping
from types import MappingProxyType

from Script.Config import game_config
from Script.Core import constant
from Script.Design import attr_calculation, game_time
from Script.Design.handle_premise.view_cache import (
    cached_query as _cached_query,
    clear_cache as clear_cache,
    global_lover_and_pet_witnesses as global_lover_and_pet_witnesses,
    global_work_today_0 as global_work_today_0,
    room_of as room_of,
)
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    chara_life,
    flags,
    h_state,
    needs,
    scene_state,
    wardrobe,
)
from Script.Modules.gameplay_resolution import working

_ROOM_BASE = (activity.POSITION, working.ROSTER_REVISION)
_DEPS_ROOM_FLAGS = (*_ROOM_BASE, flags.KEY)
_DEPS_ROOM_BEHAVIOR = (*_ROOM_BASE, activity.BEHAVIOR)
_DEPS_ROOM_CONSCIOUS = (*_ROOM_BASE, flags.KEY, activity.BEHAVIOR)
_DEPS_ROOM_EXHAUSTED = (*_ROOM_BASE, needs.KEY, flags.KEY)
_DEPS_ROOM_TALENT = (*_ROOM_BASE, abilities.TALENT)
_DEPS_ROOM_WORK = (*_ROOM_BASE, chara_life.work_type.key)
_DEPS_ROOM_WARDROBE = (*_ROOM_BASE, wardrobe.KEY)
_DEPS_ROOM_SEX_TOY = (*_ROOM_BASE, h_state.KEY, flags.KEY)
_DEPS_ROOM_ENTERTAIN = (*_ROOM_BASE, chara_life.entertainment_type.key)
_DEPS_ROOM_FREE = (*_ROOM_BASE, flags.KEY, activity.BEHAVIOR, action_info.KEY)
_BATHHOUSE_ENTERTAIN_IDS = frozenset((171, 172, 173, 174))

type FreeCandidatesView = tuple[
    tuple[int, ...], frozenset[int], Mapping[int, tuple[int, ...]]
]


def _collect_witnesses(
    room: str, limit: int, pred: Callable[[int], bool]
) -> tuple[int, ...]:
    """扫描房间成员，收集最多 limit 位满足 pred 的角色 id 并提前截断。"""
    found: list[int] = []
    for cid in scene_state.occupants_view(room):
        if pred(cid):
            found.append(cid)
            if len(found) == limit:
                break
    return tuple(found)


def room_h_npcs(room: str) -> tuple[int, ...]:
    """返回房间内处于 H 状态的非玩家干员见证者（最多 2 人）。"""
    return _cached_query(
        _DEPS_ROOM_FLAGS,
        ("room_h", room),
        lambda: _collect_witnesses(
            room, 2, lambda cid: cid != 0 and bool(flags.get(cid, "is_h"))
        ),
    )


def room_non_hidden_h_npcs(room: str) -> tuple[int, ...]:
    """返回房间内处于非隐奸 H 状态的非玩家干员见证者（最多 2 人）。"""
    return _cached_query(
        _DEPS_ROOM_FLAGS,
        ("room_non_hidden_h", room),
        lambda: _collect_witnesses(
            room,
            2,
            lambda cid: cid != 0
            and bool(flags.get(cid, "is_h"))
            and flags.get(cid, "hidden_sex_mode") == 0,
        ),
    )


def room_conscious_awake_npcs(room: str) -> tuple[int, ...]:
    """返回房间内有意识且未睡眠的非玩家干员见证者（最多 3 人）。"""
    sleep_id = constant.Behavior.SLEEP
    return _cached_query(
        _DEPS_ROOM_CONSCIOUS,
        ("room_conscious_awake", room),
        lambda: _collect_witnesses(
            room,
            3,
            lambda cid: cid != 0
            and not flags.get(cid, "unconscious_h")
            and activity.behavior(cid).behavior_id != sleep_id,
        ),
    )


def room_unconscious_flags(room: str) -> tuple[bool, bool, bool]:
    """汇总房间内非玩家干员状态：(有人无意识, 有人清醒, 有人非隐奸且清醒)。"""

    def compute() -> tuple[bool, bool, bool]:
        has_unconscious = has_conscious = has_visible = False
        for cid in scene_state.occupants_view(room):
            if cid == 0:
                continue
            if flags.get(cid, "unconscious_h"):
                has_unconscious = True
            else:
                has_conscious = True
                if not has_visible and flags.get(cid, "hidden_sex_mode") == 0:
                    has_visible = True
            if has_unconscious and has_conscious and has_visible:
                break
        return (has_unconscious, has_conscious, has_visible)

    return _cached_query(
        _DEPS_ROOM_FLAGS, ("room_unconscious_flags", room), compute
    )


def room_has_sleeping_npc(room: str) -> bool:
    """判断房间内是否存在正在睡眠的非玩家干员。"""
    sleep_id = constant.Behavior.SLEEP
    return _cached_query(
        _DEPS_ROOM_BEHAVIOR,
        ("room_sleeping_npc", room),
        lambda: any(
            cid != 0 and activity.behavior(cid).behavior_id == sleep_id
            for cid in scene_state.occupants_view(room)
        ),
    )


def room_masturbating_npcs(room: str) -> tuple[int, ...]:
    """返回房间内正在自慰的非玩家干员见证者（最多 2 人）。"""
    mast_id = constant.Behavior.MASTUREBATE
    return _cached_query(
        _DEPS_ROOM_BEHAVIOR,
        ("room_masturbating", room),
        lambda: _collect_witnesses(
            room,
            2,
            lambda cid: cid != 0
            and activity.behavior(cid).behavior_id == mast_id,
        ),
    )


def room_has_exhausted_npc(room: str) -> bool:
    """判断房间内是否存在力竭、疲劳或重度困倦的非玩家干员。"""

    def compute() -> bool:
        for cid in scene_state.occupants_view(room):
            if cid == 0:
                continue
            chara_needs = needs.of(cid)
            if (
                chara_needs["hit"] <= 1
                or flags.get(cid, "tired")
                or attr_calculation.get_tired_level(chara_needs["tired"]) >= 2
            ):
                return True
        return False

    return _cached_query(
        _DEPS_ROOM_EXHAUSTED, ("room_exhausted", room), compute
    )


def room_fall_summary(room: str) -> tuple[bool, bool]:
    """汇总房间内非玩家干员的陷落状态：(存在未陷落干员, 存在陷落等级≤1干员)。"""

    def compute() -> tuple[bool, bool]:
        has_fall_le_1 = False
        for cid in scene_state.occupants_view(room):
            if cid == 0:
                continue
            t = abilities.talent(cid)
            if not (
                t[201]
                or t[202]
                or t[203]
                or t[204]
                or t[211]
                or t[212]
                or t[213]
                or t[214]
            ):
                return (True, True)
            if not has_fall_le_1 and (t[201] or t[211]):
                has_fall_le_1 = True
        return (False, has_fall_le_1)

    return _cached_query(_DEPS_ROOM_TALENT, ("room_fall", room), compute)


def room_has_multi_masturbate_to_pl(room: str) -> bool:
    """判断房间内是否有至少两名要逆推玩家来自慰的非玩家干员。"""
    return (
        len(
            _cached_query(
                _DEPS_ROOM_FLAGS,
                ("room_multi_masturbate_pl", room),
                lambda: _collect_witnesses(
                    room,
                    2,
                    lambda cid: cid != 0
                    and bool(flags.get(cid, "npc_masturebate_for_player")),
                ),
            )
        )
        >= 2
    )


def room_has_non_massage_therapist(room: str) -> bool:
    """判断房间内是否存在非按摩师工作的非玩家干员。"""
    return _cached_query(
        _DEPS_ROOM_WORK,
        ("room_non_massage_therapist", room),
        lambda: any(
            cid != 0 and chara_life.work_type(cid) != 171
            for cid in scene_state.occupants_view(room)
        ),
    )


def room_underwear_wearers(
    room: str,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """返回房间内穿着内裤与穿着袜子的非玩家干员见证者（各项最多 2 人）。"""

    def compute() -> tuple[tuple[int, ...], tuple[int, ...]]:
        pan: list[int] = []
        socks: list[int] = []
        for cid in scene_state.occupants_view(room):
            if cid == 0:
                continue
            cloth_wear = wardrobe.of(cid).cloth_wear
            if len(pan) < 2 and len(cloth_wear[9]):
                pan.append(cid)
            if len(socks) < 2 and len(cloth_wear[10]):
                socks.append(cid)
            if len(pan) == 2 and len(socks) == 2:
                break
        return (tuple(pan), tuple(socks))

    return _cached_query(_DEPS_ROOM_WARDROBE, ("room_underwear", room), compute)


def room_sex_toy_summary(
    room: str,
) -> tuple[bool, bool, bool, bool, bool, bool]:
    """汇总房间内情趣玩具状态：(≥2人佩戴, 关机, 开启, 非弱, 弱或强, 弱或中)。"""
    body_items = game_config.config_body_item

    def compute() -> tuple[bool, bool, bool, bool, bool, bool]:
        toy_ids = tuple(
            bid for bid, item in body_items.items() if item.type == 2
        )
        count = 0
        off = on = not_weak = weak_strong = weak_mid = False
        for cid in scene_state.occupants_view(room):
            if not any(h_state.body_item_on(cid, bid) for bid in toy_ids):
                continue
            count += 1
            lvl = flags.get(cid, "sex_toy_level")
            if lvl == 0:
                off = not_weak = True
            else:
                on = True
                if lvl == 1:
                    weak_strong = weak_mid = True
                elif lvl == 2:
                    not_weak = weak_mid = True
                elif lvl == 3:
                    not_weak = weak_strong = True
                else:
                    not_weak = True
            if (
                count >= 2
                and off
                and on
                and not_weak
                and weak_strong
                and weak_mid
            ):
                break
        return (count >= 2, off, on, not_weak, weak_strong, weak_mid)

    return _cached_query(
        _DEPS_ROOM_SEX_TOY,
        ("room_sex_toy", room, id(body_items), len(body_items)),
        compute,
    )


def room_bathhouse_entertainment_npcs(room: str, slot: int) -> tuple[int, ...]:
    """返回房间内指定娱乐时段安排了大浴场类娱乐的角色见证者（最多 2 人）。"""
    return _cached_query(
        _DEPS_ROOM_ENTERTAIN,
        ("room_bathhouse_ent", room, slot),
        lambda: _collect_witnesses(
            room,
            2,
            lambda cid: chara_life.entertainment_type(cid)[slot]
            in _BATHHOUSE_ENTERTAIN_IDS,
        ),
    )


def room_baby_ids(room: str) -> tuple[int, ...]:
    """返回房间内带婴儿素质（talent[101]）的角色见证者（最多 2 人）。"""
    return _cached_query(
        _DEPS_ROOM_TALENT,
        ("room_babies", room),
        lambda: _collect_witnesses(
            room, 2, lambda cid: bool(abilities.talent(cid)[101])
        ),
    )


def room_work_type_witnesses(room: str) -> Mapping[int, tuple[int, ...]]:
    """按工作类型汇总房间内升序前 1~2 位在岗角色 id，供实习带教与课程地点查询。"""

    def compute() -> Mapping[int, tuple[int, ...]]:
        grouped: dict[int, list[int]] = {}
        for cid in scene_state.occupants(room):
            wt = chara_life.work_type(cid)
            bucket = grouped.get(wt)
            if bucket is None:
                grouped[wt] = [cid]
            elif len(bucket) < 2:
                bucket.append(cid)
        return MappingProxyType({wt: tuple(ids) for wt, ids in grouped.items()})

    return _cached_query(_DEPS_ROOM_WORK, ("room_work_types", room), compute)


def room_free_candidates(
    room: str, ref_time: datetime.datetime
) -> FreeCandidatesView:
    """按房间与参考时刻计算可交互空闲候选视角，解耦为纯房间查询。"""

    def compute() -> FreeCandidatesView:
        move_id = constant.Behavior.MOVE
        sleep_id = constant.Behavior.SLEEP
        uncond: list[int] = []
        busy_by_partner: dict[int, list[int]] = {}
        for cid in scene_state.occupants(room):
            if flags.get(cid, "is_h"):
                continue
            beh_id = activity.behavior(cid).behavior_id
            if beh_id == move_id or beh_id == sleep_id:
                continue
            hidden = flags.get(cid, "hidden_sex_mode")
            if (
                hidden == 4
                or (cid == 0 and hidden == 3)
                or (cid != 0 and hidden == 2)
            ):
                continue
            end_info = action_info.get(cid, "interacting_character_end_info")
            partner = end_info[0]
            if (
                partner != -1
                and end_info[1] is not None
                and game_time.judge_date_big_or_small(ref_time, end_info[1])
                == 0
            ):
                busy_by_partner.setdefault(partner, []).append(cid)
            else:
                uncond.append(cid)
        uncond_tuple = tuple(uncond)
        return (
            uncond_tuple,
            frozenset(uncond_tuple),
            MappingProxyType({k: tuple(v) for k, v in busy_by_partner.items()}),
        )

    return _cached_query(
        _DEPS_ROOM_FREE, ("room_free", room, ref_time), compute
    )
