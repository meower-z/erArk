"""
在编名册、禁用名单与已用干员姓名
================================
在编干员以内核 GameState.characters（排除 0 号玩家）为唯一数据源，不再在全局数据中维护冗余副本。
全局键 roster.forbidden 存按角色 id 升序排列的禁用角色元组，新周目沿用。
全局键 roster.names 存按字典序排列的已用干员姓名元组，新周目沿用。
两个全局键缺省时均读空元组，写入整值替换对应键，值未变时不写。
0 号玩家及 101（婴儿）、102（幼女）阶段角色禁止进入在编名册，由 require_eligible 统一把关。
"""

import bisect
from collections.abc import Collection, Iterable, Mapping
from typing import Any, NewType, cast

from Script.Kernel import core, schema
from Script.Modules.domains import _store, identity
from Script.Modules.gameplay_resolution import derived_registry

ActiveNpcId = NewType("ActiveNpcId", int)
""" 通过成长阶段边界校验、允许进入在编名册的角色 id """

ACTIVE = "roster.active"
""" 历史存档键名与运行态派生索引键名 """
OFFSTAGE = _store.OFFSTAGE
""" 不在活跃角色表里的角色持久化数据停放表键名 """
ACTIVE_INDEX = ACTIVE
""" 存放在 GameState.index 中的升序在编干员 id 元组索引键 """
FORBIDDEN = "roster.forbidden"
""" 禁用干员名单在全局数据里的键 """
NAMES = "roster.names"
""" 已用干员姓名在全局数据里的键 """
KEYS = (FORBIDDEN, NAMES)
""" 本模块拥有的全局数据键 """

PICKLED_TYPES: Mapping[str, type] = {
    "npc_id_got": set,
    "forbidden_npc_id": set,
    "npc_name_data": set,
}
""" 版本 18 之前的存档里，旧缓存上三项名册属性名与应有类型 """


def _check_eligible(who: str) -> None:
    """供工作缓冲区回调的动态资格校验入口：跳过玩家 0 与非 ASCII 数字键，便于测试 patch require_eligible"""
    if who.isascii() and who.isdigit() and int(who) != 0:
        require_eligible(int(who))


schema.declare_scalar(
    FORBIDDEN, "global", schema.Vec(schema.ColumnKind.INT, None, ())
)
schema.declare_scalar(
    NAMES, "global", schema.Vec(schema.ColumnKind.ENUM, None, ())
)


def _writable_world() -> core.World:
    w = core.world()
    if w.read_only_depth > 0:
        raise core.ReadOnlyViolationError(
            "World is locked read-only: mutation is forbidden"
        )
    if not (
        core.in_settlement() or core.in_pick_draft() or w.journal.mark_depth > 0
    ):
        raise RuntimeError(
            "World data is written outside a step, a pick or a Reset"
        )
    return w


def add_character(who: str) -> None:
    """校验资格并将角色加入当前活跃 World，同时从 roster.offstage 取回其停放数据"""
    w = _writable_world()
    _check_eligible(who)
    _store.unpark_character(w, who)


def remove_character(who: str) -> None:
    """将角色移出当前活跃 World；仍具身份时将其持久化数据停放到 roster.offstage"""
    w = _writable_world()
    _store.park_character(w, who, keep_data=who in identity.records(w))


def forget(cid: int) -> None:
    """从当前活跃 World 的 roster.offstage 中彻底清除指定离场角色的停放记录"""
    w = _writable_world()
    _store.forget_offstage(w, str(cid))


def reconcile(world: core.World) -> core.World:
    """在给定 World 上就地对齐 roster.offstage：在编角色搬回数据，无身份离场项丢弃"""
    _store.reconcile_world(world, lambda who, w: who in identity.records(w))
    return world


def is_npc_key(who: str) -> bool:
    """判断角色键是否为有效的在编干员正整数键（排除 0 号玩家与非数字测试键）"""
    return bool(who) and who[0] != "0" and who.isascii() and who.isdigit()


_is_npc_key = is_npc_key


def _parse_npc_id(who: str) -> int | None:
    return int(who) if _is_npc_key(who) else None


def _build_active_sorted(game: core.GameState) -> tuple[int, ...]:
    return tuple(
        sorted(int(who) for who in game.characters if _is_npc_key(who))
    )


def _apply_roster_delta(
    base: tuple[int, ...], changes: Iterable[tuple[int, bool]]
) -> tuple[int, ...]:
    added: set[int] = set()
    removed: set[int] = set()
    for cid, present in changes:
        if present:
            removed.discard(cid)
            added.add(cid)
        else:
            added.discard(cid)
            removed.add(cid)
    if not added and not removed:
        return base
    if len(added) + len(removed) == 1:
        if added:
            cid = next(iter(added))
            pos = bisect.bisect_left(base, cid)
            if pos < len(base) and base[pos] == cid:
                return base
            return (*base[:pos], cid, *base[pos:])
        cid = next(iter(removed))
        pos = bisect.bisect_left(base, cid)
        if pos >= len(base) or base[pos] != cid:
            return base
        return (*base[:pos], *base[pos + 1 :])
    kept = (
        [cid for cid in base if cid not in removed] if removed else list(base)
    )
    if added:
        existing = set(kept)
        new_ids = [cid for cid in added if cid not in existing]
        if new_ids:
            kept.extend(new_ids)
            kept.sort()
    updated = tuple(kept)
    return base if updated == base else updated


def _build_active_sorted_world(
    view: core.ReadOnlyWorldView | core.World,
) -> tuple[int, ...]:
    return tuple(
        sorted(int(who) for who in view.character_keys() if _is_npc_key(who))
    )


def rebuild_world(world: core.World) -> None:
    """在 World 上就地重建 ACTIVE_INDEX 升序在编干员派生索引"""
    world.set_index(ACTIVE_INDEX, _build_active_sorted_world(world))


def rebuild_state(game: core.GameState) -> core.GameState:
    """返回基于给定 GameState.characters 重建 GameState.index[ACTIVE_INDEX] 后的新状态"""
    return core.with_index(game, ACTIVE_INDEX, _build_active_sorted(game))


derived_registry.register_derived(ACTIVE_INDEX, rebuild_world)


@core.on_world_commit(roster=True)
def _maintain_active_roster(
    world: core.World,
    _feed: tuple[tuple[int, int, int], ...],
    roster_touched: frozenset[str],
    _cause: core.CommitCause,
) -> None:
    """提交期增量维护 World 派生索引中的升序在编干员名单"""
    touched = [
        cid for who in roster_touched if (cid := _parse_npc_id(who)) is not None
    ]
    if not touched:
        return
    raw = world.get_index(ACTIVE_INDEX)
    if not isinstance(raw, tuple):
        world.set_index(
            ACTIVE_INDEX,
            tuple(
                sorted(
                    int(who)
                    for who in world.character_keys()
                    if _is_npc_key(who)
                )
            ),
        )
        return
    current = cast(tuple[int, ...], raw)
    updated = _apply_roster_delta(
        current, ((cid, world.has_character(str(cid))) for cid in touched)
    )
    if updated != current:
        world.set_index(ACTIVE_INDEX, updated)


def _active_sorted_in_state(game: core.GameState) -> tuple[int, ...]:
    raw = core.index_value(game, ACTIVE_INDEX)
    if type(raw) is tuple:
        return cast(tuple[int, ...], raw)
    return _build_active_sorted(game)


def require_eligible(
    cid: int, characters: Mapping[int, Any] | None = None
) -> ActiveNpcId:
    """
    校验干员是否允许进入在编名册与内核角色表，玩家 0、101/102 阶段角色或非法 id 报 ValueError
    Keyword arguments:
    cid -- 角色 id
    characters -- 给出时按这份角色表检查 101/102 阶段（读档未覆盖缓存时使用），缺省查当前缓存
    Return arguments:
    ActiveNpcId -- 通过校验的干员 id
    """
    if type(cid) is not int or cid <= 0:
        raise ValueError(f"非法的名册角色 id：{cid!r}")
    from Script.Design import child_stage_gate

    if characters is not None:
        chara = characters.get(cid)
        if chara is not None:
            from Script.Modules.domains import abilities

            talent: Any = getattr(chara, "talent", None)
            if not isinstance(talent, Mapping):
                talent = abilities.talent(cid)
            if any(
                talent.get(tid, 0)
                for tid in child_stage_gate.CHILD_STAGE_TALENTS
            ):
                raise ValueError(f"101/102 阶段角色 {cid} 不能进入在编名册")
    elif child_stage_gate.is_child_stage(cid):
        raise ValueError(f"101/102 阶段角色 {cid} 不能进入在编名册")
    return ActiveNpcId(cid)


def active_sorted(game: _store.StateView | None = None) -> tuple[int, ...]:
    """按角色 id 升序排列的在编名单只读元组，优先直接读取 World/GameState 派生索引避免重扫排序"""
    if game is None:
        if (view := core.world_read_view()) is None:
            if core.has_read_view():
                return _active_sorted_in_state(core.read_state())
            if core.world().read_only_depth == 0:
                core.sync_world_derived()
            view = core.read_only_world()
        raw = view.get_index(ACTIVE_INDEX)
        if isinstance(raw, tuple):
            return cast(tuple[int, ...], raw)
        return _build_active_sorted_world(view)
    if isinstance(game, core.WorldReader):
        raw = game.get_index(ACTIVE_INDEX)
        if isinstance(raw, tuple):
            return cast(tuple[int, ...], raw)
        return _build_active_sorted_world(game)
    return _active_sorted_in_state(game)


def active(game: _store.StateView | None = None) -> set[int]:
    """在编名单的集合副本，按角色 id 升序插入以保证跨进程迭代顺序确定（不含 0 号玩家）"""
    return set(active_sorted(game))


def has(cid: int, game: _store.StateView | None = None) -> bool:
    """常数时间判断角色是否在在编名单里（0 号玩家恒为 False）"""
    if type(cid) is not int or cid <= 0:
        return False
    return _store.has_character(str(cid), game)


def count(game: _store.StateView | None = None) -> int:
    """在编名单人数（不含 0 号玩家），优先直接读取派生索引长度"""
    return len(active_sorted(game))


def set_active(
    cids: Iterable[int], *, characters: Mapping[int, Any] | None = None
) -> None:
    """整表替换在编名单，先逐项校验 101/102 禁入边界，再把差量同步到当前 World 的角色进出"""
    target = {int(require_eligible(cid, characters)) for cid in cids}
    current = active()
    removed = sorted(current - target)
    added = sorted(target - current)
    if not removed and not added:
        return
    for cid in removed:
        remove_character(str(cid))
    for cid in added:
        add_character(str(cid))


def add(cid: int) -> None:
    """把一名通过边界校验的角色加入在编名单"""
    checked = int(require_eligible(cid))
    if has(checked):
        return
    add_character(str(checked))


def remove(cid: int) -> None:
    """从在编名单移除角色，不在名单里时报 KeyError"""
    if not has(cid):
        raise KeyError(cid)
    remove_character(str(cid))


def discard(cid: int) -> None:
    """若角色在在编名单里则移除，不在时什么也不做（0 号玩家恒为无操作）"""
    if not has(cid):
        return
    remove_character(str(cid))


def drop_active(cids: Collection[int]) -> int:
    """从在编名单批量移除 cids 中的角色，返回实际移除人数"""
    if not cids:
        return 0
    leaving = sorted(cid for cid in set(cids) if has(cid))
    if not leaving:
        return 0
    for cid in leaving:
        remove_character(str(cid))
    return len(leaving)


def clear_active() -> None:
    """清空在编干员名单，不影响 0 号玩家"""
    current = active_sorted()
    if not current:
        return
    for cid in current:
        remove_character(str(cid))


def forbidden(game: _store.StateView | None = None) -> set[int]:
    """禁用角色 id 集合副本"""
    return set(cast(tuple[int, ...], _store.get(None, FORBIDDEN, game)))


def is_forbidden(cid: int, game: _store.StateView | None = None) -> bool:
    """角色是否在禁用名单里"""
    return cid in cast(tuple[int, ...], _store.get(None, FORBIDDEN, game))


def set_forbidden(cids: Iterable[int]) -> None:
    """整表替换禁用名单"""
    normalized = tuple(sorted({int(cid) for cid in cids}))
    if normalized != cast(tuple[int, ...], _store.get(None, FORBIDDEN)):
        _store.put(None, FORBIDDEN, cast(core.JSON, normalized))


def forbid(cid: int) -> None:
    """把角色加入禁用名单"""
    current = cast(tuple[int, ...], _store.get(None, FORBIDDEN))
    if cid in current:
        return
    _store.put(None, FORBIDDEN, cast(core.JSON, tuple(sorted((*current, cid)))))


def unforbid(cid: int) -> None:
    """从禁用名单移除角色"""
    current = cast(tuple[int, ...], _store.get(None, FORBIDDEN))
    if cid not in current:
        return
    updated = tuple(item for item in current if item != cid)
    _store.put(None, FORBIDDEN, cast(core.JSON, updated))


def names(game: _store.StateView | None = None) -> set[str]:
    """已用干员姓名集合副本"""
    return set(cast(tuple[str, ...], _store.get(None, NAMES, game)))


def has_name(name: str, game: _store.StateView | None = None) -> bool:
    """姓名是否已被使用"""
    return name in cast(tuple[str, ...], _store.get(None, NAMES, game))


def set_names(values: Iterable[str]) -> None:
    """整表替换已用干员姓名"""
    normalized = tuple(sorted({str(name) for name in values}))
    if normalized != cast(tuple[str, ...], _store.get(None, NAMES)):
        _store.put(None, NAMES, cast(core.JSON, normalized))


def add_name(name: str) -> None:
    """登记一个已用干员姓名"""
    current = cast(tuple[str, ...], _store.get(None, NAMES))
    if name in current:
        return
    _store.put(None, NAMES, cast(core.JSON, tuple(sorted((*current, name)))))


def remap(
    old_to_new: Mapping[int, int],
    *,
    characters: Mapping[int, Any] | None = None,
) -> None:
    """角色换号时重映射在编名单与禁用名单里的角色 id"""
    if not old_to_new:
        return
    cur_active = active()
    if any(cid in old_to_new for cid in cur_active):
        set_active(
            (old_to_new.get(cid, cid) for cid in cur_active),
            characters=characters,
        )
    cur_forbidden = cast(tuple[int, ...], _store.get(None, FORBIDDEN))
    if any(cid in old_to_new for cid in cur_forbidden):
        set_forbidden(old_to_new.get(cid, cid) for cid in cur_forbidden)


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从旧缓存字典里删掉 PICKLED_TYPES 中的三项属性，类型相符的值写进当前缓冲区，
    并剔除旧存档在编名册中残留的 0 号玩家 id。
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档版本，旧存档为 0
    Return arguments:
    int -- 版本 18 之前的存档里缺了或类型不符的属性个数，版本 18 及以后为 0
    """
    found: dict[str, Any] = {
        name: loaded_dict.pop(name)
        for name in PICKLED_TYPES
        if name in loaded_dict
    }
    kept: dict[str, Any] = {
        name: val
        for name, val in found.items()
        if type(val) is PICKLED_TYPES[name]
    }
    if "npc_id_got" in kept:
        chars = loaded_dict.get("character_data")
        set_active(
            (
                cid
                for cid in kept["npc_id_got"]
                if cid != 0 or type(cid) is not int
            ),
            characters=chars if isinstance(chars, Mapping) else None,
        )
    if "forbidden_npc_id" in kept:
        set_forbidden(kept["forbidden_npc_id"])
    if "npc_name_data" in kept:
        set_names(kept["npc_name_data"])
    return len(PICKLED_TYPES) - len(kept) if version < 18 else 0
