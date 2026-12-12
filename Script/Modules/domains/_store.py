"""
领域直连列式 World 与离场停放门面（domains._store）
==================================================
为 Script/Modules/domains 与后续 DT-4a/4b/4c 迁移模块提供直接操作 core.world() /
ReadOnlyWorldView 的表级、结构体字段级、族表子键级读写与 roster.offstage 离场停放、
对账原语，并复用内核 JSON 语义结构相等比较（same）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from Script.Kernel import core, schema, state as kernel_state

OFFSTAGE = "roster.offstage"
""" 不在活跃角色表里的角色持久化数据停放表：角色键 -> 持久化数据映射 """

type StateView = core.GameState | core.ReadOnlyWorldView | core.World
""" 领域只读接口接受的统一状态视图（实时 World、只读世界视图或冷快照 GameState） """
type IdentityChecker = Callable[[str, core.World], bool]
""" Reset 对账时判断离场角色是否仍具身份的回调 """

_UNSET = object()
same = core.same_json


def reader(game: StateView | None = None) -> StateView:
    """解析当前只读视图：优先显式传入对象，其次活跃 World 触发器视图或读追踪视图，否则返回 core.world()"""
    if game is not None:
        return game
    if (view := core.world_read_view()) is not None:
        return view
    if core.has_read_view():
        return core.read_state()
    return core.world()


def default_for(key: str) -> core.JSON:
    """查询 Schema 中已声明表的默认值，未声明表返回 None"""
    reg = schema.default_schema()
    return reg.table(key).default if reg.has(key) else None


def has_character(who: str, game: StateView | None = None) -> bool:
    """判断角色键是否存在于活跃角色集合中"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        return cast(Any, view).has_character(who)
    return who in view.characters


def character_keys(game: StateView | None = None) -> Iterable[str]:
    """返回活跃角色键的确定性只读序列或映射视图"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        return cast(Iterable[str], cast(Any, view).character_keys())
    return view.characters


def _offstage_table(view: core.WorldReader) -> Mapping[str, Any] | None:
    w = cast(Any, view)
    if not w.has_table(None, OFFSTAGE):
        return None
    raw = w.get_table(None, OFFSTAGE)
    return raw if isinstance(raw, Mapping) else None


def _offstage_get(view: core.WorldReader, who: str, key: str) -> core.JSON:
    offstage = _offstage_table(view)
    if offstage is None:
        return None
    entry = offstage.get(who)
    return (
        cast(core.JSON, entry.get(key)) if isinstance(entry, Mapping) else None
    )


def _offstage_set_key(
    w: core.World, who: str, key: str, value: core.JSON
) -> None:
    raw = w.get_table(None, OFFSTAGE) if w.has_table(None, OFFSTAGE) else None
    off_map = (
        cast(Mapping[str, core.JSON], raw)
        if isinstance(raw, Mapping)
        else kernel_state.EMPTY_DATA
    )
    existing = off_map.get(who)
    char_map = (
        cast(Mapping[str, core.JSON], existing)
        if isinstance(existing, Mapping)
        else kernel_state.EMPTY_DATA
    )
    w.set_table(
        None,
        OFFSTAGE,
        kernel_state.map_set(
            off_map, who, kernel_state.map_set(char_map, key, value)
        ),
    )


def _offstage_delete_key(w: core.World, who: str, key: str) -> None:
    raw = _offstage_table(w)
    if raw is None or who not in raw:
        return
    entry = raw[who]
    if not isinstance(entry, Mapping) or key not in entry:
        return
    updated_char = kernel_state.map_delete(
        cast(Mapping[str, core.JSON], entry), key
    )
    off_map = cast(Mapping[str, core.JSON], raw)
    updated_off = (
        kernel_state.map_set(off_map, who, updated_char)
        if updated_char
        else kernel_state.map_delete(off_map, who)
    )
    w.set_table(None, OFFSTAGE, updated_off)


def stored_value(
    who: str | None, key: str, game: StateView | None = None
) -> core.JSON:
    """读取全局、活跃角色或离场停放表的原始存值，缺失返回 None"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        w = cast(Any, view)
        if who is None:
            return w.get_table(None, key) if w.has_table(None, key) else None
        if w.has_character(who):
            return w.get_table(who, key) if w.has_table(who, key) else None
        return _offstage_get(view, who, key)
    if who is None:
        return view.data.get(key)
    char = view.characters.get(who)
    if char is not None:
        return char.data.get(key)
    raw_off = view.data.get(OFFSTAGE)
    if not isinstance(raw_off, Mapping):
        return None
    entry = raw_off.get(who)
    return (
        cast(core.JSON, entry.get(key)) if isinstance(entry, Mapping) else None
    )


def get(
    who: str | None,
    key: str,
    game: StateView | None = None,
    *,
    default: object = _UNSET,
) -> core.JSON:
    """读取指定表值（缺失时回退显式 default 或 Schema 声明默认值）"""
    raw = stored_value(who, key, game)
    if raw is None:
        return (
            default_for(key) if default is _UNSET else cast(core.JSON, default)
        )
    return raw


def writable_world() -> core.World:
    """校验当前处于可写结算、选择草稿或活跃事务上下文并返回实时 World"""
    w = core.world()
    if w.read_only_depth > 0:
        raise core.ReadOnlyViolationError(
            "World is read-only inside read_only_guard"
        )
    if core.in_settlement() or core.in_pick_draft() or w.journal.mark_depth > 0:
        return w
    raise RuntimeError(
        "GameState data is written outside a step, a pick or a Reset"
    )


def absent_at_boundary(who: str | None, key: str) -> bool:
    if who is None or core.boundary_has_character(who):
        return core.boundary_missing(who, key)
    offstage = core.boundary_value(None, OFFSTAGE)
    entry = offstage.get(who) if isinstance(offstage, Mapping) else None
    return not isinstance(entry, Mapping) or entry.get(key) is None


def _reverts_absent_default(
    who: str | None,
    key: str,
    frozen_new: core.JSON,
    fallback: core.JSON,
) -> bool:
    if not same(frozen_new, fallback):
        return False
    if core.in_settlement() or core.in_pick_draft():
        return absent_at_boundary(who, key)
    return frozen_new is None


def put(
    who: str | None,
    key: str,
    new: core.JSON,
    *,
    default: object = _UNSET,
) -> None:
    """冻结并整表写入当前活跃 World（离场角色写入 roster.offstage），值未变时短路跳过"""
    w = writable_world()
    frozen_new = core.frozen(new)
    fallback = (
        default_for(key) if default is _UNSET else cast(core.JSON, default)
    )
    if who is None or w.has_character(who):
        raw = w.get_table(who, key) if w.has_table(who, key) else None
        if same(frozen_new, fallback if raw is None else raw):
            return
        if _reverts_absent_default(who, key, frozen_new, fallback):
            w.delete_table(who, key)
            return
        w.set_table(who, key, frozen_new)
        return
    raw = _offstage_get(w, who, key)
    if same(frozen_new, fallback if raw is None else raw):
        return
    if _reverts_absent_default(who, key, frozen_new, fallback):
        _offstage_delete_key(w, who, key)
        return
    _offstage_set_key(w, who, key, frozen_new)


def update_sparse(
    who: str,
    key: str,
    values: Mapping[str, core.JSON],
    fields: Iterable[str],
) -> None:
    w = writable_world()
    encoded = kernel_state.frozen_data(values)
    table = key if w.has_character(who) else OFFSTAGE
    before = w.table_rev(table)
    for name in fields:
        if name in encoded:
            set_field(who, key, name, encoded[name])
        else:
            delete_field(who, key, name)
    if (
        not encoded
        and before != w.table_rev(table)
        and (core.in_settlement() or core.in_pick_draft())
        and absent_at_boundary(who, key)
        and (
            w._struct_is_empty(who, key)
            if table == key
            else same(_offstage_get(w, who, key), core.EMPTY_DATA)
        )
    ):
        delete_table(who, key)


def delete_table(who: str | None, key: str) -> None:
    """从当前活跃 World 或 roster.offstage 移除指定表"""
    w = writable_world()
    if who is None or w.has_character(who):
        w.delete_table(who, key)
        return
    _offstage_delete_key(w, who, key)


def get_field(
    who: str | None,
    key: str,
    field: str,
    default: core.JSON,
    game: StateView | None = None,
) -> core.JSON:
    """按列直读结构体单字段（离场角色与冷快照回退映射读取，缺失返回 default）"""
    view = reader(game)
    if isinstance(view, core.WorldReader):
        w = cast(Any, view)
        if who is None or w.has_character(who):
            try:
                return cast(core.JSON, w.get_struct_field(who, key, field))
            except KeyError:
                return default
        raw = _offstage_get(view, who, key)
        return (
            cast(core.JSON, raw.get(field, default))
            if isinstance(raw, Mapping)
            else default
        )
    raw = stored_value(who, key, view)
    return (
        cast(core.JSON, raw.get(field, default))
        if isinstance(raw, Mapping)
        else default
    )


def set_field(who: str | None, key: str, field: str, value: core.JSON) -> None:
    """按列直写结构体单字段（非稀疏缺失表自动以默认值初始化，离场角色 O(log N) 更新）"""
    w = writable_world()
    frozen_val = core.frozen(value)
    if who is None or w.has_character(who):
        if w.has_table(who, key):
            try:
                if same(w.get_struct_field(who, key, field), frozen_val):
                    return
            except KeyError:
                pass
            w.set_struct_field(who, key, field, frozen_val)
            return
        reg = schema.default_schema()
        spec = reg.table(key) if reg.has(key) else None
        if (
            spec is not None
            and not spec.sparse
            and isinstance(spec.default, Mapping)
        ):
            if field in spec.default and same(spec.default[field], frozen_val):
                return
            w.set_table(
                who,
                key,
                kernel_state.map_set(
                    cast(Mapping[str, core.JSON], spec.default),
                    field,
                    frozen_val,
                ),
            )
            return
        w.set_struct_field(who, key, field, frozen_val)
        return
    raw = _offstage_get(w, who, key)
    base = (
        cast(Mapping[str, core.JSON], raw)
        if isinstance(raw, Mapping)
        else cast(
            Mapping[str, core.JSON],
            (
                dflt
                if isinstance(dflt := default_for(key), Mapping)
                else kernel_state.EMPTY_DATA
            ),
        )
    )
    if field in base and same(base[field], frozen_val):
        return
    _offstage_set_key(
        w, who, key, kernel_state.map_set(base, field, frozen_val)
    )


def delete_field(who: str | None, key: str, field: str) -> None:
    """清除结构体表的单个字段（离场角色同步更新 roster.offstage 对应映射）"""
    w = writable_world()
    if who is None or w.has_character(who):
        w.delete_struct_field(who, key, field)
        return
    raw = _offstage_get(w, who, key)
    if isinstance(raw, Mapping) and field in raw:
        _offstage_set_key(
            w,
            who,
            key,
            kernel_state.map_delete(cast(Mapping[str, core.JSON], raw), field),
        )


def set_family_entry(
    who: str | None, key: str, subkey: str, value: core.JSON
) -> None:
    """以 O(log N) 更新族表单个子键（离场角色同步更新 roster.offstage 对应族表映射）"""
    w = writable_world()
    frozen_val = core.frozen(value)
    if who is None or w.has_character(who):
        if w.has_table(who, key):
            raw = w.get_table(who, key)
            if (
                isinstance(raw, Mapping)
                and subkey in raw
                and same(raw[subkey], frozen_val)
            ):
                return
        w.set_family_entry(who, key, subkey, frozen_val)
        return
    raw = _offstage_get(w, who, key)
    base = (
        cast(Mapping[str, core.JSON], raw)
        if isinstance(raw, Mapping)
        else kernel_state.EMPTY_DATA
    )
    if subkey in base and same(base[subkey], frozen_val):
        return
    _offstage_set_key(
        w, who, key, kernel_state.map_set(base, subkey, frozen_val)
    )


def delete_family_entry(who: str | None, key: str, subkey: str) -> None:
    """以 O(log N) 删除族表单个子键（离场角色同步更新 roster.offstage 对应族表映射）"""
    w = writable_world()
    if who is None or w.has_character(who):
        w.delete_family_entry(who, key, subkey)
        return
    raw = _offstage_get(w, who, key)
    if isinstance(raw, Mapping) and subkey in raw:
        _offstage_set_key(
            w,
            who,
            key,
            kernel_state.map_delete(cast(Mapping[str, core.JSON], raw), subkey),
        )


def park_character(
    world: core.World, who: str, *, keep_data: bool = True
) -> None:
    """将活跃角色移除出 World；keep_data 为真且存在数据时停放到 roster.offstage"""
    if not world.has_character(who):
        return
    if keep_data:
        kept = world.character_data(who)
        if kept:
            raw = (
                world.get_table(None, OFFSTAGE)
                if world.has_table(None, OFFSTAGE)
                else None
            )
            off_map = (
                cast(Mapping[str, core.JSON], raw)
                if isinstance(raw, Mapping)
                else kernel_state.EMPTY_DATA
            )
            world.set_table(
                None, OFFSTAGE, kernel_state.map_set(off_map, who, kept)
            )
    world.remove_character(who)


def unpark_character(
    world: core.World, who: str, action: core.Action | None = None
) -> None:
    """将角色加入活跃 World 并从 roster.offstage 取回并迁入全部停放数据"""
    if world.has_character(who):
        return
    act = (
        action
        if action is not None
        else core.Action(
            who,
            core.idle.name,
            None,
            world.clock,
            0,
            core.ActionStatus.FINISHED,
            None,
            True,
        )
    )
    world.add_character(who, act)
    raw = _offstage_table(world)
    if raw is None or who not in raw:
        return
    parked = raw[who]
    world.set_table(
        None,
        OFFSTAGE,
        kernel_state.map_delete(cast(Mapping[str, core.JSON], raw), who),
    )
    if isinstance(parked, Mapping):
        for key, val in parked.items():
            world.set_table(who, str(key), val)


def forget_offstage(world: core.World, who: str) -> None:
    """从 World 的 roster.offstage 中彻底清除指定离场角色的停放记录"""
    raw = _offstage_table(world)
    if raw is None or who not in raw:
        return
    world.set_table(
        None,
        OFFSTAGE,
        kernel_state.map_delete(cast(Mapping[str, core.JSON], raw), who),
    )


def reconcile_world(
    world: core.World, has_identity: IdentityChecker | None = None
) -> None:
    """在 World 上就地对齐 roster.offstage：在编角色搬回行数据，无身份离场项丢弃，双处重键报错"""
    if not world.has_table(None, OFFSTAGE):
        return
    stored = world.get_table(None, OFFSTAGE)
    if not isinstance(stored, Mapping) or not stored:
        if stored is not None and not kernel_state.is_persistent_map(stored):
            world.set_table(None, OFFSTAGE, kernel_state.EMPTY_DATA)
        return
    offstage_mut = kernel_state.MapBatch()
    for raw_who, raw_data in stored.items():
        who = str(raw_who)
        data = kernel_state.frozen_data(cast(Mapping[str, core.JSON], raw_data))
        if world.has_character(who):
            held = world.character_data(who)
            if set(held) & set(data):
                raise RuntimeError(f"{who}'s data is in two places")
            for key, val in data.items():
                world.set_table(who, key, val)
        elif has_identity is None or has_identity(who, world):
            offstage_mut[who] = data
    world.set_table(None, OFFSTAGE, offstage_mut.finish())
