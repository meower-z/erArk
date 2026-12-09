"""
主角上下文插件（player_context）
==============================
仅硬依赖事件内核（Script.Kernel.core），严格限定主角自身上下文，不包含泛化 NPC 交互目标或双人锁定。
在不可变 GameState.data["player_context.protagonist"] 中经所有者规则维护主角标识，
在 GameState.index["player_context.same_room"] 中通过 @core.on_commit 增量维护非持久化同房索引，
并导出可钩挂的可见性通道 player_context.CanSee 与玩家行动输入路由点 player_context.RequestPlayerAction。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Kernel._native import load_native
from plugins.player_context._index import (
    FIELD_ALL,
    FIELD_DEFAULT_TARGET,
    FIELD_LOCATION,
    FIELD_MEMBERS,
    FIELD_OTHERS,
    FIELD_PROTAGONIST,
    PlayerContextIndex as PlayerContextIndex,
    apply_same_room_delta,
    build_empty_index,
    build_same_room_from_bucket,
    build_same_room_index,
    index_from_map,
    is_valid_index_map,
    make_index,
)

PLUGIN_ID = "player_context"
""" 插件逻辑标识 """
PROTAGONIST_KEY = "player_context.protagonist"
""" 存放在全局 GameState.data 中的主角角色键 """
SAME_ROOM_INDEX_KEY = "player_context.same_room"
""" 存放在 GameState.index 中的非持久化主角同房增量索引键 """
CAN_SEE_HOOK = "player_context.CanSee"
""" 主角可见性判定标准内核导出钩子点名 """
REQUEST_PLAYER_ACTION_HOOK = "player_context.RequestPlayerAction"
""" 玩家行动输入标准内核导出钩子点名 """
LOCATION_KEY = "character_location.location"
""" 与 character_location 零硬依赖惰性对接的角色地点键 """
BY_LOCATION_INDEX_KEY = "character_location.by_location"
""" 与 character_location 零硬依赖惰性对接的反向在场索引键 """

_CHARACTER_LOCATION_MODULE = "plugins.character_location"
_MISSING = object()
_rust = load_native()
_RUST_GAME_STATE = _rust.GameState if _rust is not None else None
_RUST_PERSISTENT_MAP = _rust.PersistentMap if _rust is not None else None


def _norm_non_empty_str(raw: object) -> str | None:
    if type(raw) is str:
        return raw if raw else None
    if isinstance(raw, str):
        text = str.__str__(raw)
        return text if text else None
    return None


def _validate_protagonist_arg(who: object) -> str | None:
    if who is None:
        return None
    if not isinstance(who, str):
        raise TypeError(
            f"protagonist must be str or None, got {type(who).__name__}"
        )
    normalized = who if type(who) is str else str.__str__(who)
    if not normalized:
        raise ValueError("protagonist must be a non-empty string or None")
    return normalized


def _location_of(game: core.GameState, who: str) -> str | None:
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        if not game.contains_character(who):
            return None
        return _norm_non_empty_str(game.value(who, LOCATION_KEY))
    char = game.characters.get(who)
    if char is None:
        return None
    return _norm_non_empty_str(char.data.get(LOCATION_KEY))


def protagonist(game: core.GameState) -> str | None:
    """在显式快照上以 O(1) 读取当前活跃主角角色键，未设置或不在活跃名册时返回 None。"""
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        raw = _norm_non_empty_str(game.value(None, PROTAGONIST_KEY))
        if raw is None or not game.contains_character(raw):
            return None
        return raw
    raw = _norm_non_empty_str(game.data.get(PROTAGONIST_KEY))
    if raw is None or raw not in game.characters:
        return None
    return raw


def is_protagonist(game: core.GameState, who: str) -> bool:
    """在显式快照上以 O(1) 判断给定角色键是否为当前活跃主角。"""
    if type(who) is str:
        if not who:
            return False
        if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
            raw = game.value(None, PROTAGONIST_KEY)
            if type(raw) is str:
                return raw == who and game.contains_character(who)
            return protagonist(game) == who
        raw = game.data.get(PROTAGONIST_KEY)
        if type(raw) is str:
            return raw == who and who in game.characters
        return protagonist(game) == who
    if not isinstance(who, str) or not who:
        return False
    return protagonist(game) == who


def set_protagonist(who: str | None) -> core.Change:
    """构造经 player_context.protagonist 所有者规则设置或清空主角的不可变 Change 效果。"""
    normalized = _validate_protagonist_arg(who)
    return core.Change(None, PROTAGONIST_KEY, "set", normalized)


def same_room_characters(
    game: core.GameState, *, include_protagonist: bool = False
) -> tuple[str, ...]:
    """在显式快照上以 O(1) 返回与主角同房的活跃角色升序元组，未建索引时自动精确回退。"""
    idx = core.index_value(game, SAME_ROOM_INDEX_KEY)
    if isinstance(idx, Mapping):
        field = FIELD_ALL if include_protagonist else FIELD_OTHERS
        bucket = idx.get(field)
        if isinstance(bucket, tuple):
            return cast(tuple[str, ...], bucket)
    protag = protagonist(game)
    if protag is None:
        return ()
    protag_loc = _location_of(game, protag)
    if protag_loc is None:
        return tuple(
            sorted(
                who
                for who in game.characters
                if include_protagonist or who != protag
            )
        )
    return tuple(
        sorted(
            who
            for who in game.characters
            if (who == protag and include_protagonist)
            or (who != protag and _location_of(game, who) == protag_loc)
        )
    )


def in_same_room(game: core.GameState, who: str) -> bool:
    """在显式快照上以 O(1) 判断角色是否与主角处于同一房间（无地点定位时同属活跃世界）。"""
    if not isinstance(who, str) or not who:
        return False
    if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE:
        idx = game.index_value(SAME_ROOM_INDEX_KEY)
        if (
            _RUST_PERSISTENT_MAP is not None
            and type(idx) is _RUST_PERSISTENT_MAP
        ):
            members = idx.get(FIELD_MEMBERS)
            if type(members) is _RUST_PERSISTENT_MAP:
                return who in members
    else:
        idx = core.index_value(game, SAME_ROOM_INDEX_KEY)
        if isinstance(idx, Mapping):
            members = idx.get(FIELD_MEMBERS)
            if isinstance(members, Mapping):
                return who in members
    protag = protagonist(game)
    if protag is None or (
        not game.contains_character(who)
        if _RUST_GAME_STATE is not None and type(game) is _RUST_GAME_STATE
        else who not in game.characters
    ):
        return False
    if who == protag:
        return True
    protag_loc = _location_of(game, protag)
    if protag_loc is None:
        return True
    return _location_of(game, who) == protag_loc


def default_room_target(game: core.GameState) -> str | None:
    """在显式快照上以 O(1) 返回确定性首位同房非主角活跃角色键，独处或无主角时返回 None。"""
    idx = core.index_value(game, SAME_ROOM_INDEX_KEY)
    if isinstance(idx, Mapping):
        target = idx.get(FIELD_DEFAULT_TARGET, _MISSING)
        if target is not _MISSING:
            return target if isinstance(target, str) and target else None
    others = same_room_characters(game, include_protagonist=False)
    return others[0] if others else None


def same_room_index(game: core.GameState) -> Any:
    """返回与给定快照对应的同房索引快照对象（原生可用时为 RustPlayerContextIndex）。"""
    raw = game.index.get(SAME_ROOM_INDEX_KEY)
    if isinstance(raw, Mapping):
        decoded = index_from_map(raw)
        if decoded is not None:
            return decoded
    protag = protagonist(game)
    if protag is None:
        return make_index(None, None, ())
    protag_loc = _location_of(game, protag)
    entries = ((who, _location_of(game, who)) for who in game.characters)
    return make_index(protag, protag_loc, entries)


def rebuild_index(game: core.GameState) -> core.GameState:
    """基于给定快照确定性重建非持久化同房索引并返回新快照。"""
    protag = protagonist(game)
    if protag is None:
        return core.with_index(game, SAME_ROOM_INDEX_KEY, build_empty_index())
    protag_loc = _location_of(game, protag)
    entries = ((who, _location_of(game, who)) for who in game.characters)
    built = build_same_room_index(protag, protag_loc, entries)
    return core.with_index(game, SAME_ROOM_INDEX_KEY, built)


def _fresh_by_location(
    after: core.GameState,
) -> Mapping[str, core.JSON] | None:
    loaded = core.loaded_plugins()
    try:
        loc_order = loaded.index(_CHARACTER_LOCATION_MODULE)
        self_order = loaded.index(__name__)
    except ValueError:
        return None
    if loc_order >= self_order:
        return None
    raw = after.index.get(BY_LOCATION_INDEX_KEY)
    if not kernel_state.is_persistent_map(raw):
        return None
    return raw


def _rebuild_for_protagonist(
    after: core.GameState,
    protag: str,
    protag_loc: str | None,
) -> core.GameState:
    if protag_loc is not None:
        by_loc = _fresh_by_location(after)
        if by_loc is not None:
            raw_bucket = by_loc.get(protag_loc)
            bucket = (
                tuple(
                    who
                    for who in raw_bucket
                    if isinstance(who, str) and who in after.characters
                )
                if isinstance(raw_bucket, tuple)
                else ()
            )
            built = build_same_room_from_bucket(protag, protag_loc, bucket)
            return core.with_index(after, SAME_ROOM_INDEX_KEY, built)
    entries = ((who, _location_of(after, who)) for who in after.characters)
    built = build_same_room_index(protag, protag_loc, entries)
    return core.with_index(after, SAME_ROOM_INDEX_KEY, built)


@core.export(CAN_SEE_HOOK, native_id="player_context.can_see")
def can_see(game: core.GameState, who: str) -> bool:
    """标准可见性导出通道：主角存在且目标与主角同房（或无地点定位）时为真，支持外部钩子覆写。"""
    return in_same_room(game, who)


@core.export(REQUEST_PLAYER_ACTION_HOOK)
def request_player_action(who: str) -> core.Action:
    """标准玩家行动输入钩子点：默认返回 1 分钟 kernel.Idle，由 UI 或测试夹具经 input_hook 拦截。"""
    if not isinstance(who, str):
        raise TypeError(f"who must be str, got {type(who).__name__}")
    who_key = who if type(who) is str else str.__str__(who)
    if not who_key:
        raise ValueError("who must be a non-empty string")
    return core.new_action(core.idle, who_key, 1)


@core.rule(PROTAGONIST_KEY, native_id="player_context.apply_protagonist")
def apply_protagonist(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """player_context.protagonist 唯一所有者规则：校验并应用主角设置与清空操作。"""
    if change.who is not None:
        raise ValueError(f"{PROTAGONIST_KEY} is a global-only key")
    if change.op == "clear":
        if game.data.get(PROTAGONIST_KEY) is None:
            return game
        return core.with_value(game, None, PROTAGONIST_KEY, None)
    if change.op != "set":
        raise ValueError(f"unsupported player_context op {change.op!r}")
    target = _validate_protagonist_arg(change.operand)
    if target is None:
        if game.data.get(PROTAGONIST_KEY) is None:
            return game
        return core.with_value(game, None, PROTAGONIST_KEY, None)
    if target not in game.characters:
        raise KeyError(target)
    if game.data.get(PROTAGONIST_KEY) == target:
        return game
    return core.with_value(game, None, PROTAGONIST_KEY, target)


@core.on_commit(
    char_keys=(LOCATION_KEY,),
    global_keys=(PROTAGONIST_KEY,),
    roster=True,
    native_id="player_context.maintain_same_room",
)
def _maintain_same_room(
    _before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    """提交期自动清理已离场主角并按地点、主角与名册差量增量维护同房索引。"""
    current = after
    raw_protag = current.data.get(PROTAGONIST_KEY)
    after_protag = protagonist(current)
    if raw_protag is not None and after_protag is None:
        current = core.with_value(current, None, PROTAGONIST_KEY, None)

    raw_idx = current.index.get(SAME_ROOM_INDEX_KEY)
    if not is_valid_index_map(raw_idx):
        return rebuild_index(current)
    assert isinstance(raw_idx, Mapping)

    idx_protag = _norm_non_empty_str(raw_idx.get(FIELD_PROTAGONIST))
    idx_loc = _norm_non_empty_str(raw_idx.get(FIELD_LOCATION))

    if after_protag is None:
        if (
            idx_protag is None
            and idx_loc is None
            and not raw_idx.get(FIELD_OTHERS)
            and not raw_idx.get(FIELD_ALL)
        ):
            return current
        return core.with_index(
            current, SAME_ROOM_INDEX_KEY, build_empty_index()
        )

    after_loc = _location_of(current, after_protag)
    if idx_protag != after_protag or idx_loc != after_loc:
        return _rebuild_for_protagonist(current, after_protag, after_loc)

    touched = (
        set(delta.char_keys.get(LOCATION_KEY, ())) | set(delta.roster_touched)
    ) - {after_protag}
    if not touched:
        return current

    transitions = [
        (
            who,
            (who in current.characters)
            and (after_loc is None or _location_of(current, who) == after_loc),
        )
        for who in touched
    ]
    updates = apply_same_room_delta(raw_idx, transitions)
    if not updates:
        return current
    return core.with_index_updates(current, SAME_ROOM_INDEX_KEY, updates)


@core.output_hook(core.reset, native_id="player_context.rebuild_on_reset")
def _rebuild_on_reset(game: core.GameState) -> core.GameState:
    """换入 GameState 后清理悬空主角键并确定性重建非持久化同房索引。"""
    current = game
    if (
        current.data.get(PROTAGONIST_KEY) is not None
        and protagonist(current) is None
    ):
        current = core.with_value(current, None, PROTAGONIST_KEY, None)
    return rebuild_index(current)


@core.input_hook(
    core.pick_next_action, native_id="player_context.route_protagonist_pick"
)
def _route_protagonist_pick(
    who: str,
) -> tuple[str] | core.Intercept[core.Action]:
    """主角选择下一行动时经 RequestPlayerAction 路由，非主角原样透传。"""
    if is_protagonist(core.state(), who):
        return core.Intercept(request_player_action(who))
    return (who,)


__all__ = [
    "BY_LOCATION_INDEX_KEY",
    "CAN_SEE_HOOK",
    "LOCATION_KEY",
    "PLUGIN_ID",
    "PROTAGONIST_KEY",
    "PlayerContextIndex",
    "REQUEST_PLAYER_ACTION_HOOK",
    "SAME_ROOM_INDEX_KEY",
    "apply_protagonist",
    "can_see",
    "default_room_target",
    "in_same_room",
    "is_protagonist",
    "protagonist",
    "rebuild_index",
    "request_player_action",
    "same_room_characters",
    "same_room_index",
    "set_protagonist",
]
