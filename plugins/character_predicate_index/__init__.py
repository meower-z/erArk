"""
角色稀疏谓词索引插件（character_predicate_index）
=================================================
面向纯 Python 与原生混合后端提供领域无关的角色稀疏激活集合索引：
- 调用方通过 register(...) 声明命名谓词及监听的角色数据键 / 全局数据键；
- 每次提交由内核 @core.on_commit 稀疏键路由仅对受影响的少量角色增量重算桶成员，
  桶清空时通过 core.DELETE 从 GameState.index 移除，零持久化落盘；
- Reset 换入新状态时经 @core.output_hook(core.reset) 按已载入模块确定性全量重建；
- 查询方通过 members(...) / active_members(...) / non_empty_buckets(...) 以 O(1)
  只读读取非空激活角色集合，消除逐帧全员扫描。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
import sys
from types import MappingProxyType, TracebackType
from typing import Any, Self, cast

from Script.Kernel import core, state as kernel_state

INDEX_KEY = "character_predicate_index.buckets"
""" 存放在 GameState.index 中的非持久化稀疏谓词桶映射键 """

BUILT_KEY = "character_predicate_index.built"
""" 存放在 GameState.index 中的已建桶谓词注册代次映射键（非持久化） """

type PredicateFn = Callable[[str, core.Character, core.GameState], bool]
""" 角色谓词函数签名：(角色键, Character 快照, GameState 快照) -> 是否激活 """

type OrderKeyFn = Callable[[str], Any]
""" 桶内角色键排序键函数签名 """


@dataclass(frozen=True, slots=True)
class PredicateSpec:
    """批量登记稀疏角色谓词的不可变规格说明。"""

    name: str
    predicate: PredicateFn
    char_keys: tuple[str, ...] = ()
    global_keys: tuple[str, ...] = ()
    exclude_ids: tuple[str, ...] = ()
    order_key: OrderKeyFn | None = None


@dataclass(slots=True)
class _Entry:
    name: str
    predicate: PredicateFn
    char_keys: tuple[str, ...]
    global_keys: tuple[str, ...]
    exclude_ids: frozenset[str]
    owner: str
    order_key: OrderKeyFn | None
    generation: int
    active: bool = True
    verified_built: Any = None
    verified_epoch: int = -1


_entries: dict[str, _Entry] = {}
""" 已登记的活跃谓词条目表，按唯一谓词名索引 """

_next_generation: int = 0
""" 递增注册代次计数器，用于区分同名注销后的重新注册 """

_registry_epoch: int = 0
""" 谓词登记表变更代次，每次注册或注销递增 """


def _alloc_generation() -> int:
    global _next_generation
    _next_generation += 1
    return _next_generation


def _is_map(raw: Any) -> bool:
    return kernel_state.is_mapping(raw)


def _caller_module(depth: int = 2) -> str:
    """获取调用 register 的模块名，作为该谓词提交维护钩子的默认归属模块。"""
    try:
        frame = sys._getframe(depth)
        mod = frame.f_globals.get("__name__")
        if isinstance(mod, str) and mod:
            return mod
    except ValueError:
        pass
    return __name__


def _sort_members(
    members: Iterable[str], order_key: OrderKeyFn | None
) -> tuple[str, ...]:
    if order_key is None:
        return tuple(sorted(members))
    return tuple(sorted(members, key=order_key))


def _evaluate_full(entry: _Entry, game: core.GameState) -> tuple[str, ...]:
    matched: list[str] = []
    excluded = entry.exclude_ids
    pred = entry.predicate
    for who, ch in game.characters.items():
        if who in excluded:
            continue
        if pred(who, ch, game):
            matched.append(who)
    if not matched:
        return ()
    return _sort_members(matched, entry.order_key)


def _normalize_keys(keys: Iterable[str], label: str) -> tuple[str, ...]:
    if isinstance(keys, (str, bytes)):
        raise TypeError(
            f"{label} must be an iterable of str, not {type(keys).__name__}"
        )
    out: list[str] = []
    seen: set[str] = set()
    for raw in keys:
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"{label} must contain non-empty str, got {raw!r}")
        if raw not in seen:
            seen.add(raw)
            out.append(raw)
    return tuple(out)


def _compute_entry_update(
    entry: _Entry,
    raw: Mapping[str, Any],
    after: core.GameState,
    delta: core.CommitDelta,
) -> tuple[bool, Any]:
    if not entry.active:
        return (False, None)
    existing_raw = raw.get(entry.name)
    existing: tuple[str, ...] = (
        existing_raw if type(existing_raw) is tuple else ()
    )
    if entry.global_keys and any(
        k in delta.global_keys for k in entry.global_keys
    ):
        new_bucket = _evaluate_full(entry, after)
        if new_bucket == existing:
            return (False, None)
        if not new_bucket:
            return (True, core.DELETE)
        return (True, new_bucket)

    touched_seq: Collection[str]
    if not delta.roster_touched and len(entry.char_keys) == 1:
        who_list = delta.char_keys.get(entry.char_keys[0])
        if not who_list:
            return (False, None)
        touched_seq = who_list
    else:
        touched: set[str] = set()
        if delta.roster_touched:
            touched.update(delta.roster_touched)
        for key in entry.char_keys:
            who_list = delta.char_keys.get(key)
            if who_list:
                touched.update(who_list)
        if not touched:
            return (False, None)
        touched_seq = touched

    chars = after.characters
    excluded = entry.exclude_ids
    pred = entry.predicate
    if not existing:
        added: list[str] = []
        for who in touched_seq:
            if who in excluded:
                continue
            ch = chars.get(who)
            if ch is not None and pred(who, ch, after):
                added.append(who)
        if not added:
            return (False, None)
        return (True, _sort_members(added, entry.order_key))

    if len(touched_seq) == 1:
        who = next(iter(touched_seq))
        if who in excluded:
            if who not in existing:
                return (False, None)
            member_set = set(existing)
            member_set.remove(who)
            if not member_set:
                return (True, core.DELETE)
            return (True, _sort_members(member_set, entry.order_key))
        ch = chars.get(who)
        now_match = ch is not None and bool(pred(who, ch, after))
        was_match = who in existing
        if now_match == was_match:
            return (False, None)
        member_set = set(existing)
        if now_match:
            member_set.add(who)
        else:
            member_set.remove(who)
        if not member_set:
            return (True, core.DELETE)
        return (True, _sort_members(member_set, entry.order_key))

    member_set = set(existing)
    changed = False
    for who in touched_seq:
        if who in excluded:
            if who in member_set:
                member_set.remove(who)
                changed = True
            continue
        ch = chars.get(who)
        now_match = ch is not None and bool(pred(who, ch, after))
        was_match = who in member_set
        if now_match != was_match:
            changed = True
            if now_match:
                member_set.add(who)
            else:
                member_set.remove(who)
    if not changed:
        return (False, None)
    if not member_set:
        return (True, core.DELETE)
    return (True, _sort_members(member_set, entry.order_key))


def _make_group_maintainer(
    entries: tuple[_Entry, ...], owner: str, label: str
) -> core.CommitMaintainer:
    by_char: dict[str, list[_Entry]] = {}
    by_global: dict[str, list[_Entry]] = {}
    for entry in entries:
        for key in entry.char_keys:
            by_char.setdefault(key, []).append(entry)
        for key in entry.global_keys:
            by_global.setdefault(key, []).append(entry)
    char_map = {k: tuple(v) for k, v in by_char.items()}
    global_map = {k: tuple(v) for k, v in by_global.items()}
    single_entry = entries[0] if len(entries) == 1 else None
    verified_built: Any = None
    verified_epoch = -1

    def _update_single_who(
        entry: _Entry,
        raw_map: Any,
        after: core.GameState,
        who: str,
        ch: core.Character | None,
    ) -> tuple[bool, Any]:
        existing_raw = raw_map.get(entry.name)
        existing: tuple[str, ...] = (
            existing_raw if type(existing_raw) is tuple else ()
        )
        if who in entry.exclude_ids:
            if not existing or who not in existing:
                return (False, None)
            member_set = set(existing)
            member_set.remove(who)
            if not member_set:
                return (True, core.DELETE)
            return (True, _sort_members(member_set, entry.order_key))
        now_match = ch is not None and bool(entry.predicate(who, ch, after))
        if not existing:
            if not now_match:
                return (False, None)
            return (True, (who,))
        was_match = who in existing
        if now_match == was_match:
            return (False, None)
        member_set = set(existing)
        if now_match:
            member_set.add(who)
        else:
            member_set.remove(who)
        if not member_set:
            return (True, core.DELETE)
        return (True, _sort_members(member_set, entry.order_key))

    def _maintain(
        _before: core.GameState,
        after: core.GameState,
        delta: core.CommitDelta,
    ) -> core.GameState:
        nonlocal verified_built, verified_epoch
        idx = after.index
        raw: Any = idx.get(INDEX_KEY)
        built: Any = idx.get(BUILT_KEY)
        if not kernel_state.is_persistent_map(
            raw
        ) or not kernel_state.is_persistent_map(built):
            if any(e.active for e in entries):
                return rebuild_all(after, loaded_only=True)
            return after
        all_ready = (
            verified_epoch == _registry_epoch
            and verified_built is not None
            and kernel_state.same_map(built, verified_built)
        )
        if all_ready:
            if (
                not delta.roster_touched
                and not delta.global_keys
                and len(delta.char_keys) == 1
            ):
                only_key, who_list = next(iter(delta.char_keys.items()))
                hit = char_map.get(only_key)
                if hit is None or not who_list:
                    return after
                if len(who_list) == 1:
                    (who,) = who_list
                    ch = after.characters.get(who)
                    fast_updates: dict[str, Any] | None = None
                    for entry in hit:
                        did_change, val = _update_single_who(
                            entry, raw, after, who, ch
                        )
                        if did_change:
                            if fast_updates is None:
                                fast_updates = {}
                            fast_updates[entry.name] = val
                    if fast_updates is None:
                        return after
                    return core.with_index_updates(
                        after, INDEX_KEY, fast_updates
                    )
                fast_updates = None
                for entry in hit:
                    did_change, val = _compute_entry_update(
                        entry, raw, after, delta
                    )
                    if did_change:
                        if fast_updates is None:
                            fast_updates = {}
                        fast_updates[entry.name] = val
                if fast_updates is None:
                    return after
                return core.with_index_updates(after, INDEX_KEY, fast_updates)
            if single_entry is not None:
                if (
                    not delta.roster_touched
                    and not any(k in char_map for k in delta.char_keys)
                    and not any(k in global_map for k in delta.global_keys)
                ):
                    return after
                did_change, val = _compute_entry_update(
                    single_entry, raw, after, delta
                )
                if not did_change:
                    return after
                return core.with_index_updates(
                    after, INDEX_KEY, {single_entry.name: val}
                )
        raw_map: Any = raw
        built_map: Any = built
        unbuilt: list[_Entry] | None = None
        stale_inactive: list[_Entry] | None = None
        all_active = True
        if not all_ready:
            for entry in entries:
                if not entry.active:
                    all_active = False
                    if built_map.get(entry.name) == entry.generation:
                        if stale_inactive is None:
                            stale_inactive = []
                        stale_inactive.append(entry)
                elif built_map.get(entry.name) != entry.generation:
                    if unbuilt is None:
                        unbuilt = []
                    unbuilt.append(entry)
            if all_active and unbuilt is None and stale_inactive is None:
                verified_built = built
                verified_epoch = _registry_epoch
        if delta.roster_touched:
            candidates: Iterable[_Entry] = entries
        else:
            seen: dict[str, _Entry] = {}
            for key in delta.char_keys:
                hit = char_map.get(key)
                if hit is not None:
                    for e in hit:
                        seen[e.name] = e
            for key in delta.global_keys:
                hit = global_map.get(key)
                if hit is not None:
                    for e in hit:
                        seen[e.name] = e
            candidates = seen.values()
        if not candidates and unbuilt is None and stale_inactive is None:
            return after
        updates: dict[str, Any] = {}
        built_updates: dict[str, Any] = {}
        if stale_inactive is not None:
            for entry in stale_inactive:
                built_updates[entry.name] = core.DELETE
                if entry.name in raw_map:
                    updates[entry.name] = core.DELETE
        unbuilt_names: set[str] | None = None
        if unbuilt is not None:
            unbuilt_names = set()
            for entry in unbuilt:
                unbuilt_names.add(entry.name)
                built_updates[entry.name] = entry.generation
                new_bucket = _evaluate_full(entry, after)
                if new_bucket:
                    updates[entry.name] = new_bucket
                elif entry.name in raw_map:
                    updates[entry.name] = core.DELETE
        for entry in candidates:
            if not entry.active or (
                unbuilt_names is not None and entry.name in unbuilt_names
            ):
                continue
            did_change, val = _compute_entry_update(
                entry, raw_map, after, delta
            )
            if did_change:
                updates[entry.name] = val
        next_state = after
        if updates:
            next_state = core.with_index_updates(next_state, INDEX_KEY, updates)
        if built_updates:
            next_state = core.with_index_updates(
                next_state, BUILT_KEY, built_updates
            )
        return next_state

    _maintain.__module__ = owner
    _maintain.__name__ = f"maintain_predicate_group_{label}"
    return _maintain


def _make_maintainer(entry: _Entry) -> core.CommitMaintainer:
    return _make_group_maintainer(
        (entry,), entry.owner, entry.name.replace(".", "_")
    )


class PredicateHandle:
    """已登记稀疏角色谓词的句柄，支持幂等注销与上下文管理。"""

    __slots__ = ("_entry",)

    def __init__(self, entry: _Entry) -> None:
        self._entry = entry

    @property
    def name(self) -> str:
        """返回本谓词的唯一注册名。"""
        return self._entry.name

    @property
    def active(self) -> bool:
        """返回本谓词当前是否仍处于激活状态。"""
        return self._entry.active

    def unregister(self) -> bool:
        """注销本谓词（幂等安全），停用其提交维护回调并从登记表移除。"""
        global _registry_epoch
        if not self._entry.active:
            return False
        self._entry.active = False
        if _entries.get(self._entry.name) is self._entry:
            del _entries[self._entry.name]
        _registry_epoch += 1
        return True

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        self.unregister()


def register(
    name: str,
    *,
    predicate: PredicateFn,
    char_keys: Iterable[str] = (),
    global_keys: Iterable[str] = (),
    exclude_ids: Iterable[str] = (),
    order_key: OrderKeyFn | None = None,
    owner: str | None = None,
) -> PredicateHandle:
    """
    登记一个角色稀疏谓词并绑定对应的内核 @core.on_commit 稀疏键维护钩子。
    Keyword arguments:
    name -- 全局唯一的非空谓词标识名
    predicate -- 纯只读谓词函数 (who, character, game) -> bool
    char_keys -- 影响该谓词的角色数据键集合
    global_keys -- 影响该谓词的全局数据键集合（变动时重算该桶）
    exclude_ids -- 始终不收入该桶的角色键集合（如玩家 "0"）
    order_key -- 可选桶内排序键函数；省略时按字符串字典序
    owner -- 可选归属插件模块名；省略时默认取调用方模块名
    Return arguments:
    PredicateHandle -- 可查询状态与注销的谓词句柄
    """
    if not isinstance(name, str) or not name:
        raise ValueError(f"predicate name must be non-empty str, got {name!r}")
    if name in _entries:
        raise ValueError(f"predicate {name!r} is already registered")
    if not callable(predicate):
        raise TypeError("predicate must be callable")
    ck = _normalize_keys(char_keys, "char_keys")
    gk = _normalize_keys(global_keys, "global_keys")
    excl = frozenset(_normalize_keys(exclude_ids, "exclude_ids"))
    owner_mod = _caller_module() if owner is None else owner
    if not isinstance(owner_mod, str) or not owner_mod:
        raise ValueError(f"owner must be non-empty str, got {owner_mod!r}")
    entry = _Entry(
        name=name,
        predicate=predicate,
        char_keys=ck,
        global_keys=gk,
        exclude_ids=excl,
        owner=owner_mod,
        order_key=order_key,
        generation=_alloc_generation(),
    )
    global _registry_epoch
    _entries[name] = entry
    _registry_epoch += 1
    maintainer = _make_maintainer(entry)
    core.on_commit(char_keys=ck, global_keys=gk, roster=True)(maintainer)
    return PredicateHandle(entry)


def register_group(
    specs: Iterable[PredicateSpec],
    *,
    owner: str | None = None,
) -> tuple[PredicateHandle, ...]:
    """
    将一组角色稀疏谓词合并登记到单个内核 @core.on_commit 维护钩子中，
    减少多键同时提交时的重复回调与索引合并次数。
    """
    spec_list = tuple(specs)
    if not spec_list:
        return ()
    owner_mod = _caller_module() if owner is None else owner
    if not isinstance(owner_mod, str) or not owner_mod:
        raise ValueError(f"owner must be non-empty str, got {owner_mod!r}")
    seen_names: set[str] = set()
    entries: list[_Entry] = []
    all_ck: list[str] = []
    all_gk: list[str] = []
    for spec in spec_list:
        if not isinstance(spec.name, str) or not spec.name:
            raise ValueError(
                f"predicate name must be non-empty str, got {spec.name!r}"
            )
        if spec.name in _entries or spec.name in seen_names:
            raise ValueError(f"predicate {spec.name!r} is already registered")
        if not callable(spec.predicate):
            raise TypeError("predicate must be callable")
        seen_names.add(spec.name)
        ck = _normalize_keys(spec.char_keys, "char_keys")
        gk = _normalize_keys(spec.global_keys, "global_keys")
        excl = frozenset(_normalize_keys(spec.exclude_ids, "exclude_ids"))
        all_ck.extend(ck)
        all_gk.extend(gk)
        entries.append(
            _Entry(
                name=spec.name,
                predicate=spec.predicate,
                char_keys=ck,
                global_keys=gk,
                exclude_ids=excl,
                owner=owner_mod,
                order_key=spec.order_key,
                generation=_alloc_generation(),
            )
        )
    global _registry_epoch
    for entry in entries:
        _entries[entry.name] = entry
    _registry_epoch += 1
    merged_ck = _normalize_keys(all_ck, "char_keys")
    merged_gk = _normalize_keys(all_gk, "global_keys")
    label = entries[0].name.replace(".", "_")
    maintainer = _make_group_maintainer(tuple(entries), owner_mod, label)
    core.on_commit(char_keys=merged_ck, global_keys=merged_gk, roster=True)(
        maintainer
    )
    return tuple(PredicateHandle(e) for e in entries)


def rebuild_all(
    game: core.GameState, *, loaded_only: bool = False
) -> core.GameState:
    """
    基于给定 GameState 确定性全量重建 GameState.index 中所有活跃谓词的非空桶与代次记录。
    Keyword arguments:
    game -- 待重建索引的 GameState
    loaded_only -- 为真时仅重建归属模块已载入内核（或归属本插件）的谓词
    Return arguments:
    GameState -- 写入新稀疏谓词桶映射与已建代次映射的 GameState
    """
    loaded = core.loaded_plugins() if loaded_only else None
    buckets_batch = kernel_state.MapBatch()
    built_batch = kernel_state.MapBatch()
    for entry in _entries.values():
        if not entry.active:
            continue
        if (
            loaded is not None
            and entry.owner != __name__
            and entry.owner not in loaded
        ):
            continue
        built_batch[entry.name] = entry.generation
        bucket = _evaluate_full(entry, game)
        if bucket:
            buckets_batch[entry.name] = bucket
    next_game = core.with_index(game, INDEX_KEY, buckets_batch.finish())
    return core.with_index(next_game, BUILT_KEY, built_batch.finish())


def is_indexed(game: core.GameState, name: str | None = None) -> bool:
    """O(1) 判断给定 GameState 是否已建立稀疏谓词索引；指定 name 时同时校验当前注册代次。"""
    raw = core.index_value(game, INDEX_KEY)
    built = core.index_value(game, BUILT_KEY)
    if not _is_map(raw) or not _is_map(built):
        return False
    if name is None:
        return True
    entry = _entries.get(name)
    if entry is None or not entry.active:
        return False
    return cast(Mapping[str, Any], built).get(name) == entry.generation


def members(game: core.GameState, name: str) -> tuple[str, ...] | None:
    """
    O(1) 读取指定谓词在 GameState.index 中的已索引激活角色元组；
    当索引尚未按该谓词当前注册代次建立时返回 None，
    已建立但桶为空（已被 core.DELETE 移除）或谓词未激活时返回 ()。
    """
    entry = _entries.get(name)
    if entry is None or not entry.active:
        return ()
    idx = game.index
    raw: Any = idx.get(INDEX_KEY)
    built: Any = idx.get(BUILT_KEY)
    if not kernel_state.is_mapping(raw) or not kernel_state.is_mapping(built):
        return None
    if not (
        entry.verified_epoch == _registry_epoch
        and entry.verified_built is not None
        and kernel_state.same_map(built, entry.verified_built)
    ):
        if built.get(name) != entry.generation:
            return None
        if kernel_state.is_persistent_map(built):
            entry.verified_built = built
            entry.verified_epoch = _registry_epoch
    bucket = raw.get(name)
    if type(bucket) is tuple:
        return bucket
    return ()


def active_members(game: core.GameState, name: str) -> tuple[str, ...]:
    """
    读取指定谓词的激活角色元组：索引已按当前注册代次建立时 O(1) 返回；
    未建索引时透明回退至按已登记谓词现场求值，未登记时返回 ()。
    """
    hit = members(game, name)
    if hit is not None:
        return hit
    entry = _entries.get(name)
    if entry is None or not entry.active:
        return ()
    return _evaluate_full(entry, game)


def non_empty_buckets(
    game: core.GameState,
) -> Mapping[str, tuple[str, ...]] | None:
    """返回当前 GameState 中全部已激活且代次匹配的非空谓词桶只读映射视图；未建索引时返回 None。"""
    raw = core.index_value(game, INDEX_KEY)
    built = core.index_value(game, BUILT_KEY)
    if not _is_map(raw) or not _is_map(built):
        return None
    raw_map = cast(Mapping[str, Any], raw)
    built_map = cast(Mapping[str, Any], built)
    out: dict[str, tuple[str, ...]] = {}
    for k, v in raw_map.items():
        if not isinstance(k, str) or type(v) is not tuple or not v:
            continue
        entry = _entries.get(k)
        if (
            entry is not None
            and entry.active
            and built_map.get(k) == entry.generation
        ):
            out[k] = cast(tuple[str, ...], v)
    return MappingProxyType(out)


@core.output_hook(core.reset)
def _rebuild_on_reset(game: core.GameState) -> core.GameState:
    """Reset 换入 GameState 后确定性重建已载入模块的稀疏角色谓词索引。"""
    return rebuild_all(game, loaded_only=True)


__all__ = [
    "BUILT_KEY",
    "INDEX_KEY",
    "OrderKeyFn",
    "PredicateFn",
    "PredicateHandle",
    "PredicateSpec",
    "active_members",
    "is_indexed",
    "members",
    "non_empty_buckets",
    "rebuild_all",
    "register",
    "register_group",
]
