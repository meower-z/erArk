"""
npc_action_choice 的原生步行续行桥（walking_bridge）
====================================================
在 PickNextAction 上（位于 npc_reactions 内侧、npc_hook 外侧）以 O(1) 纯只读资格校验拦截
常规在途 NPC 步行续行（第 2..N 跳），直接返回 plugins.walking_movement 的原生单步步行行动
walking_movement.walk，绕过状态机竞价与 legacy starts.behave，使步行核心路径完全在 Rust 中执行。
任何边界情况（进入/离开玩家所在房间、锁门、私密/满员房间、强制约束、私有目标、跟随、H/身体道具/
精液流动、Tier-0 紧急阈值、特殊角色非玩家场景移动事件、文职/访客子图路径权兼容）均透明放行至
choose.choose，由既有 CONTINUE_MOVE 与事件系统无缝接管，保持 100% 行为等价。
"""

from __future__ import annotations

from collections.abc import Mapping
import os
from typing import Any, cast

from Script.Config import game_config
from Script.Core import constant
from Script.Design import game_time, handle_premise, map_handle
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    chara_life,
    dirty,
    flags,
    h_state,
    hypnosis,
    identity,
    modes,
    needs,
    npc_constraints,
    relations,
    scene_state,
)
from Script.Modules.gameplay_resolution import actions
from Script.Modules.npc_action_choice import goals
from plugins import (
    character_location,
    walking_movement,
    working_buffer as working,
)

_EXCLUDED_LOC_PREFIXES: tuple[str, str] = (
    "文职" + os.sep,
    "访客" + os.sep,
)
""" 沿用 dijkstra.py:39 既定边权行为的子图前缀，位于其中时放行给 legacy CONTINUE_MOVE """

_move_event_cache: (
    tuple[object, int, object, int, bool, frozenset[int]] | None
) = None
""" 动态缓存非玩家场景 NPC 移动事件配置：(事件列表引用, 长度, 事件表引用, 长度, 是否存在全局事件, 排除 adv 集合) """


def _non_player_scene_move_event_info() -> tuple[bool, frozenset[int]]:
    """
    动态扫描 Behavior.MOVE 绑定的事件配置，返回 (是否存在 adv_id==0 的非玩家场景 NPC 移动事件, 需回退的专属 adv_id 集合)。
    底层配置表或事件列表变化时自动刷新缓存，确保 Mod 新增全局 NPC 移动事件时安全退回 legacy 路径。
    """
    global _move_event_cache
    event_ids = game_config.config_event_status_data.get(
        constant.Behavior.MOVE, ()
    )
    config_table = game_config.config_event
    cached = _move_event_cache
    if (
        cached is not None
        and cached[0] is event_ids
        and cached[1] == len(event_ids)
        and cached[2] is config_table
        and cached[3] == len(config_table)
    ):
        return (cached[4], cached[5])

    has_global_npc_event = False
    excluded_advs: set[int] = set()
    for eid in event_ids:
        ev = config_table.get(eid)
        if ev is None:
            continue
        premise = ev.premise
        if (
            "sys_0" in premise
            or "option_son" in premise
            or "place_0" in premise
        ):
            continue
        raw_adv = ev.adv_id
        if raw_adv in {"", "0", 0}:
            has_global_npc_event = True
            break
        try:
            excluded_advs.add(int(raw_adv))
        except (TypeError, ValueError):
            has_global_npc_event = True
            break

    frozen_advs = frozenset(excluded_advs)
    _move_event_cache = (
        event_ids,
        len(event_ids),
        config_table,
        len(config_table),
        has_global_npc_event,
        frozen_advs,
    )
    return (has_global_npc_event, frozen_advs)


def _has_active_body_item(h_raw: Mapping[str, Any]) -> bool:
    bi = h_raw.get("body_item")
    if not bi or not isinstance(bi, Mapping):
        return False
    return any(entry[0] for entry in bi.values())


def _has_restricted_dirty(d_raw: Mapping[str, Any]) -> bool:
    if d_raw.get("semen_flow"):
        return True
    bs = d_raw.get("body_semen")
    if not bs or not isinstance(bs, Mapping):
        return False
    e8 = bs.get("8")
    if e8 is not None and e8[0] > 0:
        return True
    e15 = bs.get("15")
    if e15 is not None and e15[0] > 0:
        return True
    return False


def _can_use_native_walk_hop(
    game: core.GameState,
    who: str,
    dest: str,
) -> str | None:
    """
    纯只读判定干员 who 续行前往 dest 是否满足全部原生步行安全条件。
    全部满足时返回下一跳地点字符串 nxt，否则返回 None 交由 choose.choose 走 legacy 路径。
    """
    table = walking_movement.get_routing_table()
    if table is None:
        return None
    cur_loc = character_location.location_of(game, who)
    if cur_loc is None or cur_loc == dest:
        return None
    if cur_loc.startswith(_EXCLUDED_LOC_PREFIXES):
        return None
    player_loc = character_location.location_of(game, actions.PLAYER)
    if player_loc is None or cur_loc == player_loc:
        return None
    nxt = table.next_hop(cur_loc, dest)
    if nxt is None or nxt == player_loc:
        return None
    if modes.time_stop(game):
        return None
    if scene_state.close_flag(cur_loc, game) != 0:
        return None

    has_global_evt, excluded_advs = _non_player_scene_move_event_info()
    if has_global_evt:
        return None

    cid = int(who)
    if cid <= 0 or activity.dead(cid, game):
        return None
    if relations.assistant_character_id(0, game) == cid:
        return None
    if (
        npc_constraints.get(cid, game) is not None
        or goals.get(cid, game) is not None
    ):
        return None
    if activity.target(cid, game) != cid:
        return None

    ident = identity.get(cid, game)
    if ident is None or ident.adv in excluded_advs:
        return None

    char_flags = flags.of(cid, game)
    if (
        char_flags.get("is_follow", 0) != 0
        or char_flags.get("is_h", False)
        or char_flags.get("exhibitionism_sex_mode", 0) != 0
        or char_flags.get("imprisonment", False)
        or char_flags.get("sleep_h_awake", False)
        or char_flags.get("go_to_join_group_sex", False)
        or char_flags.get("rest", False)
        or char_flags.get("sleep", False)
        or char_flags.get("pee", False)
        or char_flags.get("eat_food", 0) >= 1
        or char_flags.get("shower", 0) in (1, 2, 3)
        or char_flags.get("milk", False)
        or char_flags.get("masturebate", 0) > 0
    ):
        return None

    hyp_raw = cast(Mapping[str, Any], working.get(who, hypnosis.KEY, game))
    if hyp_raw.get("blockhead", False):
        return None

    tal_raw = cast(Mapping[str, Any], working.get(who, abilities.TALENT, game))
    if (
        tal_raw.get("22", 0) != 0
        or tal_raw.get("23", 0) != 0
        or tal_raw.get("27", 0) != 0
    ):
        return None

    if working.get(who, activity.SECOND, game):
        return None

    h_raw = cast(Mapping[str, Any], working.get(who, h_state.KEY, game))
    if (
        h_raw.get("insert_position", -1) != -1
        or h_raw.get("bondage", 0) != 0
        or _has_active_body_item(h_raw)
    ):
        return None

    d_raw = cast(Mapping[str, Any], working.get(who, dirty.KEY, game))
    if _has_restricted_dirty(d_raw):
        return None

    char_needs = needs.of(cid, game)
    if char_needs["tired"] >= 160 or char_needs["urine"] >= 360:
        return None
    if char_needs["drunk"] > 0:
        from Script.System.Sex_System import drunk_sex_common

        if drunk_sex_common.get_drunk_level(cid)[0] >= 3:
            return None

    if not char_flags.get("sleep", False) and cur_loc == chara_life.dormitory(
        cid, game
    ):
        now_dt = game_time.at(game.clock)
        wake_dt = action_info.get(cid, "wake_time", game)
        if (
            wake_dt.day != now_dt.day
            and wake_dt.day != activity.behavior(cid, game).start_time.day
        ):
            return None

    if not handle_premise.handle_normal_123467(cid):
        return None

    if nxt == dest:
        if scene_state.close_flag(nxt, game) != 0:
            return None
        if (
            map_handle.judge_scene_accessible(nxt, cid, draw_flag=False)
            != "open"
        ):
            return None

    return nxt


@core.input_hook(core.pick_next_action)
def pick_walking_hop(
    who: str,
) -> tuple[str] | core.Intercept[core.Action]:
    """
    PickNextAction 输入钩子（位于 npc_reactions 内侧、npc_hook 外侧）：
    干员持有未抵达目的地且满足全部原生步行安全条件时，直接截下并交回 walking_movement.walk。
    """
    if who == actions.PLAYER:
        return (who,)
    game = core.read_state()
    dest = walking_movement.destination_of(game, who)
    if dest is None:
        return (who,)
    nxt = _can_use_native_walk_hop(game, who, dest)
    if nxt is None:
        return (who,)
    return core.Intercept(
        walking_movement.make_walk_action(game, who, nxt, destination=dest)
    )
