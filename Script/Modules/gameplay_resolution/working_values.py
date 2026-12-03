"""
工作集存值的冻结与结构相等比较
==============================
将可写入 GameState 的 JSON 值冻结为不可变视图，并提供区分键顺序与标量类型的结构相等比较。
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from fractions import Fraction
from types import MappingProxyType
from typing import Any

from immutables import Map

from Script.Kernel import core, state as kernel_state

_ATOMS = frozenset((int, bool, float, str, Fraction, type(None)))
""" same 里不用再往下比的值的类型 """
_MAPPINGS = frozenset((dict, MappingProxyType, Map))
""" same 里直接按具体映射路径比对的类型 """
_SEQUENCES = frozenset((tuple, list))
""" same 里直接按具体序列路径比对的类型 """
_MISSING = object()
""" same 比对无序持久化映射时用于区分缺键的哨兵对象 """
_empty_offstage: Any = kernel_state.EMPTY_DATA
EMPTY_OFFSTAGE: Map[str, core.StateData] = _empty_offstage
""" 空持久化离场表 """


def _who_order(who: str) -> tuple[int, int, str]:
    """
    为角色键生成稳定排序键，十进制正整数按数值升序排在非数字键之前
    Keyword arguments:
    who -- 角色键
    Return arguments:
    tuple[int, int, str] -- 排序键
    """
    if who.isascii() and who.isdigit():
        return (0, int(who), who)
    return (1, 0, who)


def staged_roster_effects(
    roster_ops: Mapping[str, bool], given: core.Effects
) -> tuple[core.Effect, ...]:
    """
    把缓冲区里暂存的角色进出名册操作换为 AddCharacter / RemoveCharacter 效果，
    跳过 given 里已有同角色进出效果的项，按角色键稳定顺序先加后删
    Keyword arguments:
    roster_ops -- 角色键到是否加入（True 加入，False 离开）的映射
    given -- 本步已给出的效果
    Return arguments:
    tuple[core.Effect, ...] -- 补齐的角色加入与移除效果
    """
    given_who = {
        e.who
        for e in given
        if isinstance(e, core.AddCharacter | core.RemoveCharacter)
    }
    added = [
        core.AddCharacter(who)
        for who in sorted(
            (k for k, on in roster_ops.items() if on and k not in given_who),
            key=_who_order,
        )
    ]
    gone = [
        core.RemoveCharacter(who)
        for who in sorted(
            (
                k
                for k, on in roster_ops.items()
                if not on and k not in given_who
            ),
            key=_who_order,
        )
    ]
    return (*added, *gone)


def merged_character_keys(
    characters: Mapping[str, object], roster_ops: Mapping[str, bool]
) -> Iterable[str]:
    """
    将基准角色表与缓冲区暂存的进出名册操作合并为当前可见的角色键迭代视图；
    无暂存操作时直接返回 characters 本身，不分配副本
    Keyword arguments:
    characters -- 基准 GameState.characters
    roster_ops -- 暂存进出操作（True 为待加入，False 为待移除）
    Return arguments:
    Iterable[str] -- 当前可见角色键
    """
    if not roster_ops:
        return characters

    def _iter() -> Iterator[str]:
        for who in characters:
            if roster_ops.get(who, True):
                yield who
        for who, on in roster_ops.items():
            if on and who not in characters:
                yield who

    return _iter()


def carried_roster_ops(roster_ops: Mapping[str, bool]) -> list[core.JSON]:
    """
    将缓冲区暂存的进出名册操作按稳定顺序编码为可随行动携带的 JSON 条目列表
    Keyword arguments:
    roster_ops -- 角色键到是否加入的映射
    Return arguments:
    list[core.JSON] -- {"join": 角色键} 或 {"leave": 角色键} 条目列表
    """
    out: list[core.JSON] = []
    for who in sorted(roster_ops, key=_who_order):
        out.append({"join": who} if roster_ops[who] else {"leave": who})
    return out


def stage_roster_op(
    roster_ops: dict[str, bool],
    characters: Mapping[str, object],
    who: str,
    joining: bool,
) -> bool:
    """
    按基准角色表更新暂存进出名册差量，返回可见成员状态是否发生变化
    Keyword arguments:
    roster_ops -- 当前缓冲区的暂存进出映射
    characters -- 基准 GameState.characters
    who -- 角色键
    joining -- True 表示加入，False 表示离开
    Return arguments:
    bool -- 发生变化时返回 True
    """
    in_base = who in characters
    if joining == in_base:
        return roster_ops.pop(who, None) is not None
    if roster_ops.get(who) is not joining:
        roster_ops[who] = joining
        return True
    return False


def move_character_effect(
    game: core.GameState,
    e: core.Effect,
    pending_updates: Callable[[str], Iterable[tuple[str, core.JSON]]],
    read_identity: Callable[[], core.JSON],
    offstage: kernel_state.MapBatch,
    parked: dict[str, kernel_state.MapBatch],
    moved: set[str],
    check_eligible: Callable[[int], object],
) -> core.Effect:
    """
    处理单个 AddCharacter / RemoveCharacter 效果的资格校验与离场数据搬动
    Keyword arguments:
    game -- 基准 GameState
    e -- 待处理效果
    pending_updates -- 按角色键返回本缓冲区待提交 (键, 值) 的回调
    read_identity -- 读取当前身份表（identity.characters）的回调
    offstage -- 当前瞬态离场表批量修改器
    parked -- 离场角色待提交写入的瞬态映射
    moved -- 本步已搬动数据的角色键集合
    check_eligible -- 校验正整数干员资格的回调
    Return arguments:
    core.Effect -- 搬动数据后的效果
    """
    if isinstance(e, core.AddCharacter):
        if e.who.isdigit() and int(e.who) != 0:
            check_eligible(int(e.who))
        if e.who in offstage or e.who in parked:
            if e.data:
                raise RuntimeError(f"{e.who} joins with data and parked data")
            pending_mut = parked.pop(e.who, None)
            if pending_mut is not None:
                data = pending_mut.finish()
            else:
                parked_entry: Any = offstage[e.who]
                data = core.frozen_data(parked_entry)
            offstage.pop(e.who, None)
            moved.add(e.who)
            return core.AddCharacter(e.who, data)
        return e
    if isinstance(e, core.RemoveCharacter) and e.who in game.characters:
        kept = merge_character_data(
            game.characters[e.who].data, pending_updates(e.who)
        )
        moved.add(e.who)
        present: Any = read_identity() or {}
        if kept and e.who in present:
            offstage[e.who] = kept
    return e


def reconcile_offstage(
    game: core.GameState, offstage_key: str
) -> core.GameState:
    """
    Reset 步骤用：把离场表里已在 GameState.characters 中的角色数据搬入角色数据，
    身份表里仍有记录的其余角色留在离场表，身份表里没有的角色数据丢弃。
    同一键在两处同时存在时抛 RuntimeError
    Keyword arguments:
    game -- 换入的状态
    offstage_key -- 离场表在全局数据中的键名
    Return arguments:
    core.GameState -- 每个角色数据只在一处的状态
    """
    from Script.Modules.domains import identity

    stored = core.value(game, None, offstage_key)
    raw = offstage_map(stored)
    if not raw:
        return ensure_empty_offstage(game, offstage_key, stored)
    batch = core.StateBatch(game)
    offstage_mut = kernel_state.MapBatch()
    for who, data in raw.items():
        if who in game.characters:
            held = game.characters[who].data
            if set(held) & set(data):
                raise RuntimeError(f"{who}'s data is in two places")
            for key, value in data.items():
                batch.set_value(who, key, value)
        elif identity.exists(int(who), game):
            offstage_mut[who] = core.frozen_data(data)
    batch.set_value(None, offstage_key, offstage_mut.finish())
    return batch.finish()


def offstage_map(raw: core.JSON) -> Map[str, core.StateData]:
    """
    将原始离场表值转为已校验的持久化 Map[str, StateData]，已是已校验 Map 时 O(1) 原样沿用
    Keyword arguments:
    raw -- 从 GameState.data 读取的离场表值
    Return arguments:
    Map[str, core.StateData] -- 持久化离场表
    """
    if raw is None:
        return EMPTY_OFFSTAGE
    if type(raw) is Map:
        frozen_raw: Any = kernel_state.frozen_data(raw)
        return frozen_raw
    table: Any = raw
    batch = kernel_state.MapBatch()
    for who, entry in table.items():
        batch[who] = kernel_state.frozen_data(entry)
    finished: Any = batch.finish()
    return finished


def ensure_empty_offstage(
    game: core.GameState, key: str, stored: core.JSON
) -> core.GameState:
    """
    空离场表仍为非持久化映射时归一化为空 Map，已是 None 或 Map 时原样返回
    Keyword arguments:
    game -- 当前 GameState
    key -- 离场表在全局数据中的键名
    stored -- 当前存储的离场表值
    Return arguments:
    core.GameState -- 归一化后的 GameState
    """
    if stored is None or type(stored) is Map:
        return game
    return core.with_value(game, None, key, EMPTY_OFFSTAGE)


def merge_character_data(
    base: core.StateData, updates: Iterable[tuple[str, core.JSON]]
) -> core.StateData:
    """
    将单个角色的待提交写入按瞬态批量合并到其持久化数据表上
    Keyword arguments:
    base -- 角色原持久化数据表
    updates -- (键, 值) 更新序列
    Return arguments:
    core.StateData -- 合并后的已校验持久化数据表
    """
    items = list(updates)
    if not items:
        return kernel_state.frozen_data(base)
    batch = kernel_state.MapBatch(base)
    for key, val in items:
        batch[key] = val
    return batch.finish()


def park_pending(
    base: Map[str, core.StateData],
    items: Iterable[tuple[str, str, core.JSON]],
) -> dict[str, kernel_state.MapBatch]:
    """
    为各离场角色的待提交写入懒创建持久化 MapBatch 并写入对应键值
    Keyword arguments:
    base -- 原持久化离场表
    items -- (角色键, 数据键, 值) 三元组序列
    Return arguments:
    dict -- 角色键到其持久化 MapBatch 的映射
    """
    parked: dict[str, kernel_state.MapBatch] = {}
    for who, key, val in items:
        batch = parked.get(who)
        if batch is None:
            existing = base.get(who, core.EMPTY_DATA)
            batch = kernel_state.MapBatch(existing)
            parked[who] = batch
        batch[key] = val
    return parked


def offstage_changed(
    before: Map[str, core.StateData],
    after: Map[str, core.StateData],
    touched: Iterable[str],
) -> bool:
    """
    只针对 touched 集合判断新旧离场表是否存在真实差异
    Keyword arguments:
    before -- 变更前持久化离场表
    after -- 变更后持久化离场表
    touched -- 本步触碰的角色键集合
    Return arguments:
    bool -- 存在差异时为 True
    """
    return any(
        (who in after) != (who in before)
        or (who in after and not same(after[who], before[who]))
        for who in touched
    )


def finish_offstage(
    base: Map[str, core.StateData],
    offstage_mut: kernel_state.MapBatch,
    parked: dict[str, kernel_state.MapBatch],
    forgotten: Iterable[str],
    moved: Iterable[str],
) -> Map[str, core.StateData] | None:
    """
    收口本步离场表的瞬态写入与遗忘项；若本步触碰集合与原表无差异则返回 None
    Keyword arguments:
    base -- 原持久化离场表
    offstage_mut -- 当前瞬态离场表批量修改器
    parked -- 离场角色待提交写入的瞬态映射
    forgotten -- 本步遗忘的角色键
    moved -- 本步进出花名册的角色键
    Return arguments:
    Map[str, core.StateData] | None -- 有变化时返回新已校验持久化离场表，否则为 None
    """
    forgotten_set = set(forgotten)
    for who in forgotten_set:
        offstage_mut.pop(who, None)
        parked.pop(who, None)
    for who, char_mut in parked.items():
        offstage_mut[who] = char_mut.finish()
    new_offstage: Any = offstage_mut.finish()
    touched = {*parked, *moved, *forgotten_set}
    return (
        new_offstage if offstage_changed(base, new_offstage, touched) else None
    )


def frozen(value: core.JSON) -> core.JSON:
    """将工作集写入值冻结为不可变表示，直接复用内核冻结校验与归一化语义"""
    return kernel_state.frozen(value)


def same(a: object, b: object) -> bool:
    """
    两个 JSON 值是否相同。持久化 Map 按键值无序比对，普通映射与只读视图要求键与顺序均相同。
    元组与列表要求长度与各项相同且两者不区分；其余值要求类型与值都相同
    Keyword arguments:
    a -- 值
    b -- 值
    Return arguments:
    bool -- 相同时为 True
    """
    if a is b:
        return True
    ta = type(a)
    tb = type(b)
    if ta in _ATOMS:
        return ta is tb and a == b
    if tb in _ATOMS:
        return False
    if ta in _MAPPINGS and tb in _MAPPINGS:
        ma: Any = a
        mb: Any = b
        if len(ma) != len(mb):
            return False
        if ta is Map or tb is Map:
            missing = _MISSING
            for k, va in ma.items():
                vb = mb.get(k, missing)
                if vb is missing or (va is not vb and not same(va, vb)):
                    return False
            return True
        for (ka, va), (kb, vb) in zip(ma.items(), mb.items(), strict=True):
            if ka != kb or (va is not vb and not same(va, vb)):
                return False
        return True
    if ta in _SEQUENCES and tb in _SEQUENCES:
        sa: Any = a
        sb: Any = b
        if len(sa) != len(sb):
            return False
        for x, y in zip(sa, sb, strict=True):
            if x is not y and not same(x, y):
                return False
        return True
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if len(a) != len(b):
            return False
        if isinstance(a, Map) or isinstance(b, Map):
            missing = _MISSING
            for k, va in a.items():
                vb = b.get(k, missing)
                if vb is missing or (va is not vb and not same(va, vb)):
                    return False
            return True
        for (ka, va), (kb, vb) in zip(a.items(), b.items(), strict=True):
            if ka != kb or (va is not vb and not same(va, vb)):
                return False
        return True
    if isinstance(a, tuple | list) and isinstance(b, tuple | list):
        if len(a) != len(b):
            return False
        for x, y in zip(a, b, strict=True):
            if x is not y and not same(x, y):
                return False
        return True
    return ta is tb and a == b
