"""
内核 World 级原子换世（reset_world / reset_state）执行器
========================================================
协调换入列式 World 的校验、临时安装、Reset 钩子链执行、直接写入同步、
异常或改时钟原子回滚与旧世界句柄失效，全模块严格保持零领域知识。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from Script.Kernel._contract_runtime import RUNTIME as _contract_rt
from Script.Kernel._world_commit import sync_world_by_diff
from Script.Kernel._world_draft import (
    discard_draft,
    restore_active_draft,
    suspend_active_draft,
)
from Script.Kernel.effects import check_game
from Script.Kernel.state import JSON, Action, Data, GameState, frozen_data
from Script.Kernel.world import World

if TYPE_CHECKING:
    from Script.Kernel._world_runtime import WorldRuntime


@dataclass(frozen=True, slots=True)
class ResetHost:
    """内核换世执行器持有的 core 运行时引用束"""

    context: Any
    rt: WorldRuntime
    lifecycle: Any
    actions: Collection[str]
    ends: set[str]
    loop_calls: Callable[..., Any]
    reset_hook: Any
    pick_aborted_cls: type[BaseException]


type _ResetToken = tuple[GameState, GameState, bool, Collection[str]]
_reset_state_token: list[_ResetToken] = []


def world_snapshot_with_index(world: World) -> GameState:
    """将 World 物化为不可变 GameState 并携带其运行态派生索引"""
    return world.snapshot_with_index()


def check_world_actions(world: World, actions: Collection[str]) -> None:
    """校验 World 时钟为精确整数且全部活跃角色的行动均已登记并合法"""
    if not isinstance(world, World) or type(world.clock) is not int:
        raise RuntimeError(f"{world!r} is not a World with an int clock")
    for who in world.character_keys():
        act = world.action(who)
        if not isinstance(act, Action) or act.who != who:
            raise RuntimeError(f"{who!r} holds an action of {act!r}")
        if act.action_id not in actions:
            raise RuntimeError(f"{act.action_id} is not a registered action")
        try:
            act.__post_init__()
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"{who}'s action is invalid: {exc}") from exc


def _install_reset_world(
    rt: WorldRuntime, world: World, snap: GameState
) -> None:
    world.journal.clear_feed()
    world._pending_roster_keys.clear()
    world._dirty_index_slots.clear()
    rt._world = world
    rt._read_only_depth = 0
    rt._schema_version = rt._schema.version
    rt._mark_synced(snap, world)


def _has_reset_mutations(rt: WorldRuntime) -> bool:
    w = rt._world
    if w is None or rt._synced_state is None:
        return False
    return (
        w.journal.pending_feed_count != rt._synced_feed_len
        or bool(w._dirty_index_slots)
        or bool(w._pending_roster_keys)
        or w.clock != rt._synced_state.clock
        or w._epoch != rt._synced_epoch
    )


def _commit_reset_world(
    rt: WorldRuntime, world: World, game: GameState
) -> None:
    rt._read_only_depth = 0
    rt._world = world
    rt._schema_version = rt._schema.version
    rt._mark_synced(game, world)


def reset_hook_body(new: GameState, rt: WorldRuntime) -> GameState:
    """kernel.Reset 本体：同步输入钩子对 World 或 GameState 的修改，并返回一致快照给输出钩子"""
    w = rt._world
    if _reset_state_token:
        incoming_snap, _, _, actions = _reset_state_token[-1]
        if w is not None:
            if new is incoming_snap:
                out = (
                    w.snapshot_with_index() if _has_reset_mutations(rt) else new
                )
            else:
                out = check_game(new, actions)
                sync_world_by_diff(w, w.snapshot_with_index(), out)
            _reset_state_token[-1] = (incoming_snap, out, True, actions)
            return out
        _reset_state_token[-1] = (incoming_snap, new, True, actions)
    return new


def run_reset_world(
    host: ResetHost,
    incoming: World,
    why: Mapping[str, JSON],
    caller_name: str = "reset_world",
) -> None:
    """以 incoming 作为活跃 World 原子执行 kernel.Reset 钩子链，异常或改时钟时完整恢复旧世界"""
    context = host.context
    rt = host.rt
    if host.lifecycle.in_transition:
        raise RuntimeError(f"{caller_name}() inside a lifecycle callback")
    if context.phase == "settle":
        raise RuntimeError(f"{caller_name} is forbidden during settlement")
    if not isinstance(incoming, World):
        raise RuntimeError(f"{incoming!r} is not a World with an int clock")
    incoming._require_writable()
    check_world_actions(incoming, host.actions)
    if (
        incoming._schema is not rt._schema
        or incoming._schema_version != rt._schema.version
    ):
        incoming = World.from_game_state(
            incoming.snapshot_with_index(), rt._schema
        )
    frozen_why: Data = frozen_data(why)
    in_pick, context.phase = context.phase == "pick", "settle"
    before = context.state, context.boundary
    before_action = context.current_action
    before_window = context.current_time_window
    before_world = rt.snapshot_handle()
    before_draft = suspend_active_draft()
    context.current_action = None
    context.current_time_window = None
    start_clock = incoming.clock
    incoming_snap = world_snapshot_with_index(incoming)
    mark_id = -1
    pushed_token = False
    try:
        context.state = context.boundary = incoming_snap
        _install_reset_world(rt, incoming, incoming_snap)
        mark_id = incoming.journal.mark()
        _reset_state_token.append(
            (incoming_snap, incoming_snap, False, host.actions)
        )
        pushed_token = True
        returned = host.loop_calls(host.reset_hook, incoming_snap, frozen_why)
        _, body_snap, body_ran, _ = _reset_state_token.pop()
        pushed_token = False
        game = check_game(returned, host.actions)
        check_world_actions(incoming, host.actions)
        if incoming.clock != start_clock or game.clock != start_clock:
            raise RuntimeError("a Reset hook changed the clock")
        if not body_ran:
            if (
                incoming.journal.mark_depth > 0
                and incoming.journal._marks[-1].mark_id == mark_id
            ):
                incoming.journal.rollback_to(mark_id, incoming)
            mark_id = incoming.journal.mark()
            sync_world_by_diff(incoming, incoming_snap, game)
            incoming.journal.commit_mark(mark_id)
            final_game = game
        else:
            if returned is not body_snap:
                sync_world_by_diff(
                    incoming, incoming.snapshot_with_index(), game
                )
            if (
                incoming.journal.mark_depth > 0
                and incoming.journal._marks[-1].mark_id == mark_id
            ):
                incoming.journal.commit_mark(mark_id)
            final_game = (
                incoming.snapshot_with_index()
                if returned is not body_snap or _has_reset_mutations(rt)
                else game
            )
        incoming.journal.clear()
        incoming.clear_dirty()
        final_world = incoming
    except BaseException:
        if pushed_token:
            _reset_state_token.pop()
        if mark_id > 0:
            while (
                incoming.journal.mark_depth > 0
                and incoming.journal._marks[-1].mark_id >= mark_id
            ):
                top_id = incoming.journal._marks[-1].mark_id
                incoming.journal.rollback_to(top_id, incoming)
        incoming.bump_epoch()
        context.state, context.boundary = before
        context.current_action = before_action
        context.current_time_window = before_window
        rt.restore_handle(before_world, detach_current=False)
        restore_active_draft(before_draft)
        raise
    finally:
        context.phase = "pick" if in_pick else "idle"
    old_w = before_world[0]
    if old_w is not None and old_w is not final_world:
        old_w.bump_epoch()
        old_w.mark_detached()
    _commit_reset_world(rt, final_world, final_game)
    _contract_rt.clear_pending()
    discard_draft(before_draft)
    context.current_action = None
    context.current_time_window = None
    context.state = context.boundary = final_game
    context.scheduler.rebuild(final_game, host.ends)
    context.triggers.invalidate()
    context.sub = 0
    context.unsettled = 0
    if in_pick:
        raise host.pick_aborted_cls


def run_reset_state(
    host: ResetHost,
    new: GameState,
    why: Mapping[str, JSON],
) -> None:
    """将 GameState 转为列式 World 并经统一的 reset_world 路径原子换入"""
    if host.lifecycle.in_transition:
        raise RuntimeError("reset_state() inside a lifecycle callback")
    if host.context.phase == "settle":
        raise RuntimeError("reset_state is forbidden during settlement")
    checked = check_game(new, host.actions)
    incoming = World.from_game_state(checked, host.rt._schema)
    run_reset_world(host, incoming, why, "reset_state")
