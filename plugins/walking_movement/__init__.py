"""
步行移动外环插件（plugins.walking_movement）
===========================================
基于 plugins.graph 的版本化全点对路由表与 plugins.character_location 的原子地点迁移，
提供仅存最终目的地（walking_movement.destination）的无队列状态模型、单步步行行动
walking_movement.walk、通行校验钩子 walking_movement.CheckPassability、
决策交接钩子 walking_movement.ShouldHandToDecider 与纯快照续行助手 continuation_action。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from Script.Kernel import core
from Script.Kernel._native import load_native
from plugins import character_location
from plugins.walking_movement._routing import (
    CHECK_PASSABILITY_HOOK as CHECK_PASSABILITY_HOOK,
    DEFAULT_HOP_DURATION as DEFAULT_HOP_DURATION,
    DESTINATION_KEY as DESTINATION_KEY,
    PLUGIN_ID as PLUGIN_ID,
    SHOULD_HAND_TO_DECIDER_HOOK as SHOULD_HAND_TO_DECIDER_HOOK,
    WALK_ACTION_ID as WALK_ACTION_ID,
    AdjacencyInput as AdjacencyInput,
    RoutingTable as RoutingTable,
    build_routing_table as build_routing_table,
    clear_map_graph as clear_map_graph,
    get_routing_table as get_routing_table,
    normalize_non_empty_str as _normalize_non_empty_str,
    normalize_positive_int as _normalize_positive_int,
    plugin_info as plugin_info,
    set_map_graph as set_map_graph,
)


@dataclass(frozen=True, slots=True)
class _PendingStart:
    who: str
    action_id: str
    force_clear: bool
    clear_reason: str | None
    verified_hop: tuple[str, str, str | None] | None


_rust = load_native()
_RUST_GAME_STATE = _rust.GameState if _rust is not None else None
_FALLBACK_SENTINEL = object()
_pending_starts: list[_PendingStart] = []


def _norm_optional_loc(raw: object) -> str | None:
    if type(raw) is str:
        return raw if raw else None
    if isinstance(raw, str):
        text = str.__str__(raw)
        return text if text else None
    return None


def destination_of(game: core.GameState, who: str) -> str | None:
    """在显式快照上以 O(1) 查询角色当前记录的步行最终目的地，无目的地或非活跃角色返回 None。"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        if type(who) is str:
            raw = game.char_value(who, DESTINATION_KEY)
            return raw if type(raw) is str and raw else _norm_optional_loc(raw)
        if not isinstance(who, str):
            return None
        return _norm_optional_loc(
            game.char_value(str.__str__(who), DESTINATION_KEY)
        )
    if not isinstance(who, str):
        return None
    char = game.characters.get(who)
    if char is None:
        return None
    return _norm_optional_loc(char.data.get(DESTINATION_KEY))


def set_destination(
    who: str,
    dest: str | None,
    *,
    reason: core.JSON = None,
) -> core.Change:
    """构造设置或清空角色最终目的地（walking_movement.destination）的规则变更效果。"""
    who_key = _normalize_non_empty_str(who, "who")
    if dest is None:
        return core.Change(who_key, DESTINATION_KEY, "clear", None, reason)
    dest_key = _normalize_non_empty_str(dest, "dest")
    return core.Change(who_key, DESTINATION_KEY, "set", dest_key, reason)


def clear_destination(
    who: str,
    *,
    reason: core.JSON = None,
) -> core.Change:
    """构造清空角色最终目的地（walking_movement.destination）的规则变更效果。"""
    who_key = _normalize_non_empty_str(who, "who")
    return core.Change(who_key, DESTINATION_KEY, "clear", None, reason)


def _clear_dest_in_state(game: core.GameState, who: str) -> core.GameState:
    char = game.characters.get(who)
    if char is None:
        return game
    if char.data.get(DESTINATION_KEY) is None:
        return game
    return core.with_value(game, who, DESTINATION_KEY, None)


@core.rule(DESTINATION_KEY, native_id="walking_movement.apply_destination")
def apply_destination_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """作为 walking_movement.destination 唯一所有者规则，维护目的地设置、清空与抵达自动清零。"""
    if change.who is None:
        raise ValueError(f"{DESTINATION_KEY} requires a character key")
    who = _normalize_non_empty_str(change.who, "who")
    if who not in game.characters:
        return game
    if change.op == "clear":
        return _clear_dest_in_state(game, who)
    if change.op != "set":
        raise ValueError(
            f"unsupported walking_movement destination op {change.op!r}"
        )
    if change.operand is None:
        return _clear_dest_in_state(game, who)
    target = _normalize_non_empty_str(change.operand, "dest")
    if character_location.location_of(game, who) == target:
        return _clear_dest_in_state(game, who)
    if destination_of(game, who) == target:
        return game
    return core.with_value(game, who, DESTINATION_KEY, target)


@core.on_commit(
    char_keys=(character_location.LOCATION_KEY,),
    native_id="walking_movement.clear_destination_on_arrival",
)
def _clear_destination_on_arrival(
    _before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    """任意地点迁移提交后，若角色当前位置已等于其最终目的地则自动清空目的地。"""
    touched = delta.char_keys.get(character_location.LOCATION_KEY, ())
    if not touched:
        return after
    updated = after
    for who in touched:
        dest = destination_of(updated, who)
        if (
            dest is not None
            and character_location.location_of(updated, who) == dest
        ):
            updated = _clear_dest_in_state(updated, who)
    return updated


@core.export(CHECK_PASSABILITY_HOOK)
def check_passability(
    game: core.GameState,
    who: str,
    from_loc: str,
    to_loc: str,
) -> tuple[bool, core.Action | None]:
    """通行校验洋葱钩子点：判定角色能否从 from_loc 步入相邻地点 to_loc，默认可通行。"""
    return (True, None)


@core.export(SHOULD_HAND_TO_DECIDER_HOOK)
def should_hand_to_decider(game: core.GameState, who: str) -> bool:
    """决策交接洋葱钩子点：判定续行前是否应交由决策器重新竞价，默认 False 自动完成路线。"""
    return False


def _parse_walk_target(act: core.Action) -> tuple[str | None, str | None]:
    if not isinstance(act.action_data, Mapping):
        return (None, None)
    to_loc = _norm_optional_loc(act.action_data.get("to"))
    dest = _norm_optional_loc(act.action_data.get("destination"))
    return (to_loc, dest)


def make_walk_action(
    game: core.GameState,
    who: str,
    to_loc: str,
    *,
    destination: str | None = None,
    duration: int | None = None,
) -> core.Action:
    """在显式快照上构造单步步行行动 walking_movement.walk，缺省耗时取全局路由表对应边权。"""
    if _rust is not None and core._engine is not None:
        fast = _rust.walking_movement_make_walk_action_fast(
            core._engine,
            game,
            who,
            to_loc,
            destination,
            duration,
            _FALLBACK_SENTINEL,
        )
        if fast is not _FALLBACK_SENTINEL:
            return fast
    who_key = _normalize_non_empty_str(who, "who")
    to_key = _normalize_non_empty_str(to_loc, "to_loc")
    payload: dict[str, core.JSON] = {"to": to_key}
    if destination is not None:
        payload["destination"] = _normalize_non_empty_str(
            destination, "destination"
        )
    if duration is None:
        table = get_routing_table()
        from_loc = character_location.location_of(game, who_key)
        if (
            table is not None
            and from_loc is not None
            and table.has_edge(from_loc, to_key)
        ):
            resolved_duration = table.hop_duration(from_loc, to_key)
        else:
            resolved_duration = DEFAULT_HOP_DURATION
    else:
        resolved_duration = _normalize_positive_int(duration, "duration")
    return core.Action(
        who=who_key,
        action_id=WALK_ACTION_ID,
        action_data=core.frozen_data(payload),
        start=game.clock,
        duration=resolved_duration,
    )


@core.action(WALK_ACTION_ID, native_id="walking_movement.walk")
def walk(act: core.Action) -> core.Effects:
    """单步步行行动开始函数：校验后立即迁至相邻地点，抵达真实目的地时由提交钩子清空目的地。"""
    state = core.state()
    to_loc_opt, action_dest = _parse_walk_target(act)
    verified = (
        _pending_starts[-1].verified_hop
        if _pending_starts and _pending_starts[-1].who == act.who
        else None
    )
    if (
        verified is not None
        and verified[1] == to_loc_opt
        and verified[2] == action_dest
    ):
        from_loc, to_loc, _ = verified
    else:
        from_loc_opt = character_location.location_of(state, act.who)
        table = get_routing_table()
        if (
            to_loc_opt is None
            or from_loc_opt is None
            or table is None
            or not table.has_edge(from_loc_opt, to_loc_opt)
        ):
            if destination_of(state, act.who) is not None:
                return (clear_destination(act.who, reason="unreachable"),)
            return ()
        passable, _ = check_passability(
            state, act.who, from_loc_opt, to_loc_opt
        )
        if not passable:
            if destination_of(state, act.who) is not None:
                return (clear_destination(act.who, reason="blocked"),)
            return ()
        from_loc = from_loc_opt
        to_loc = to_loc_opt

    relocate_effects = character_location.relocate(state, act.who, to_loc)
    current_dest = destination_of(state, act.who)
    if from_loc != to_loc and not relocate_effects:
        if current_dest is not None:
            return (clear_destination(act.who, reason="relocate_vetoed"),)
        return ()
    if (
        not relocate_effects
        and current_dest is not None
        and to_loc == current_dest
    ):
        return (clear_destination(act.who, reason="arrived"),)
    return relocate_effects


_MAX_PASSABILITY_DETOURS = 4


@core.input_hook(
    core.start_action, native_id="walking_movement.prepare_started_action"
)
def _prepare_started_action(act: core.Action) -> tuple[core.Action]:
    """在行动开始前校验步行邻接与通行性（支持改道步行递归校验，遇阻则回退），并追踪非步行行动。"""
    if act.action_id != WALK_ACTION_ID:
        _pending_starts.append(
            _PendingStart(
                who=act.who,
                action_id=act.action_id,
                force_clear=False,
                clear_reason="non_walk_action",
                verified_hop=None,
            )
        )
        return (act,)

    state = core.state()
    if act.who not in state.characters:
        _pending_starts.append(
            _PendingStart(
                who=act.who,
                action_id=act.action_id,
                force_clear=False,
                clear_reason=None,
                verified_hop=None,
            )
        )
        return (act,)

    from_loc = character_location.location_of(state, act.who)
    table = get_routing_table()
    current_act = act
    seen_targets: set[str] = set()
    is_detour = False

    for _ in range(_MAX_PASSABILITY_DETOURS + 1):
        to_loc, action_dest = _parse_walk_target(current_act)
        if (
            to_loc is None
            or from_loc is None
            or table is None
            or not table.has_edge(from_loc, to_loc)
            or to_loc in seen_targets
        ):
            idle_act = core.new_action(core.idle, act.who, DEFAULT_HOP_DURATION)
            _pending_starts.append(
                _PendingStart(
                    who=act.who,
                    action_id=idle_act.action_id,
                    force_clear=True,
                    clear_reason="blocked" if is_detour else "unreachable",
                    verified_hop=None,
                )
            )
            return (idle_act,)
        seen_targets.add(to_loc)

        passable, sub_action = check_passability(
            state, act.who, from_loc, to_loc
        )
        if passable:
            _pending_starts.append(
                _PendingStart(
                    who=act.who,
                    action_id=WALK_ACTION_ID,
                    force_clear=False,
                    clear_reason=None,
                    verified_hop=(from_loc, to_loc, action_dest),
                )
            )
            return (current_act,)

        if sub_action is None:
            idle_act = core.new_action(core.idle, act.who, DEFAULT_HOP_DURATION)
            _pending_starts.append(
                _PendingStart(
                    who=act.who,
                    action_id=idle_act.action_id,
                    force_clear=True,
                    clear_reason="blocked",
                    verified_hop=None,
                )
            )
            return (idle_act,)

        if not isinstance(sub_action, core.Action):
            raise TypeError(
                "CheckPassability substitute must be Action or None, "
                f"got {type(sub_action).__name__}"
            )
        if sub_action.who != act.who:
            raise ValueError(
                f"CheckPassability substitute targets {sub_action.who!r}, "
                f"expected {act.who!r}"
            )
        if sub_action.action_id != WALK_ACTION_ID:
            _pending_starts.append(
                _PendingStart(
                    who=act.who,
                    action_id=sub_action.action_id,
                    force_clear=True,
                    clear_reason="blocked",
                    verified_hop=None,
                )
            )
            return (sub_action,)
        current_act = sub_action
        is_detour = True

    idle_act = core.new_action(core.idle, act.who, DEFAULT_HOP_DURATION)
    _pending_starts.append(
        _PendingStart(
            who=act.who,
            action_id=idle_act.action_id,
            force_clear=True,
            clear_reason="blocked",
            verified_hop=None,
        )
    )
    return (idle_act,)


@core.output_hook(
    core.start_action, native_id="walking_movement.finalize_started_action"
)
def _finalize_started_action(effects: core.Effects) -> core.Effects:
    """在非步行行动开始或步行受阻回退后自动清空残留目的地，且不覆盖行动自身新设的目的地。"""
    if not _pending_starts:
        return effects
    pending = _pending_starts.pop()
    if not pending.force_clear and pending.action_id == WALK_ACTION_ID:
        return effects
    if destination_of(core.state(), pending.who) is None:
        return effects
    for eff in effects:
        if (
            isinstance(eff, core.Change)
            and eff.who == pending.who
            and eff.key == DESTINATION_KEY
        ):
            return effects
    return (
        *effects,
        clear_destination(pending.who, reason=pending.clear_reason),
    )


@core.input_hook(
    core.step_failed, native_id="walking_movement.clear_pending_on_failure"
)
def _clear_pending_on_failure() -> tuple[()]:
    """单步异常回滚时清空未配对的行动开始追踪栈。"""
    _pending_starts.clear()
    return ()


@core.output_hook(
    core.reset, native_id="walking_movement.clear_pending_on_reset"
)
def _clear_pending_on_reset(game: core.GameState) -> core.GameState:
    """状态换入时清空行动开始追踪栈并原样返回状态。"""
    _pending_starts.clear()
    return game


@core.on_unload
def _clear_pending_on_unload() -> None:
    """插件卸载时清空行动开始追踪栈。"""
    _pending_starts.clear()
    if _rust is not None:
        _rust.walking_movement_clear_pending()


def continuation_action(
    game: core.GameState,
    who: str,
) -> core.Action | None:
    """纯快照续行助手：有未抵达目的地且无需交由决策器时，查全局路由表并校验通行后返回下一跳步行或替代行动。"""
    if _rust is not None and core._engine is not None:
        fast = _rust.walking_movement_continuation_action_fast(
            core._engine, game, who, _FALLBACK_SENTINEL
        )
        if fast is not _FALLBACK_SENTINEL:
            return fast
    if not isinstance(who, str) or not who:
        return None
    who_key = who if type(who) is str else str.__str__(who)
    dest = destination_of(game, who_key)
    if dest is None:
        return None
    current_loc = character_location.location_of(game, who_key)
    if current_loc is None or current_loc == dest:
        return None
    if should_hand_to_decider(game, who_key):
        return None
    table = get_routing_table()
    if table is None:
        return None
    nxt = table.next_hop(current_loc, dest)
    if nxt is None:
        return None
    passable, sub_action = check_passability(game, who_key, current_loc, nxt)
    if not passable:
        if sub_action is None:
            return None
        if not isinstance(sub_action, core.Action):
            raise TypeError(
                "CheckPassability substitute must be Action or None, "
                f"got {type(sub_action).__name__}"
            )
        if sub_action.who != who_key:
            raise ValueError(
                f"CheckPassability substitute targets {sub_action.who!r}, "
                f"expected {who_key!r}"
            )
        return sub_action
    duration = table.hop_duration(current_loc, nxt)
    return core.Action(
        who=who_key,
        action_id=WALK_ACTION_ID,
        action_data=core.frozen_data({"to": nxt, "destination": dest}),
        start=game.clock,
        duration=duration,
    )


__all__ = [
    "AdjacencyInput",
    "CHECK_PASSABILITY_HOOK",
    "DEFAULT_HOP_DURATION",
    "DESTINATION_KEY",
    "PLUGIN_ID",
    "RoutingTable",
    "SHOULD_HAND_TO_DECIDER_HOOK",
    "WALK_ACTION_ID",
    "apply_destination_change",
    "build_routing_table",
    "check_passability",
    "clear_destination",
    "clear_map_graph",
    "continuation_action",
    "destination_of",
    "get_routing_table",
    "make_walk_action",
    "plugin_info",
    "set_destination",
    "set_map_graph",
    "should_hand_to_decider",
    "walk",
]
