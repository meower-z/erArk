"""
工作集存值的冻结与结构相等比较
==============================
将可写入 GameState 的 JSON 值冻结为不可变视图，并提供区分键顺序与标量类型的结构相等比较。
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from fractions import Fraction
from typing import cast

from immutables import Map

from Script.Kernel import core, state as kernel_state

_ATOMS = frozenset((int, bool, float, str, Fraction, type(None)))
""" same 里不用再往下比的值的类型 """
EMPTY_OFFSTAGE: Map[str, core.StateData] = cast(
    Map[str, core.StateData], kernel_state.EMPTY_DATA
)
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
            data = (
                pending_mut.finish()
                if pending_mut is not None
                else core.frozen_data(
                    cast(Mapping[str, core.JSON], offstage[e.who])
                )
            )
            offstage.pop(e.who, None)
            moved.add(e.who)
            return core.AddCharacter(e.who, data)
        return e
    if isinstance(e, core.RemoveCharacter) and e.who in game.characters:
        kept = merge_character_data(
            game.characters[e.who].data, pending_updates(e.who)
        )
        moved.add(e.who)
        present = read_identity() or {}
        if kept and e.who in cast(Mapping[str, core.JSON], present):
            offstage[e.who] = kept
    return e


def normalize_by_default(value: core.JSON, default: core.JSON) -> core.JSON:
    """按登记默认值的持久化 Map 深度归一化普通映射，已是合规形状时原样返回"""
    if type(default) is not Map or not isinstance(value, Mapping):
        return value
    nested = any(type(item) is Map for item in default.values())
    if not nested:
        return kernel_state.frozen_data(cast(Mapping[str, core.JSON], value))
    batch = kernel_state.MapBatch()
    for key, item in value.items():
        batch[key] = (
            kernel_state.frozen_data(cast(Mapping[str, core.JSON], item))
            if isinstance(item, Mapping)
            else item
        )
    return batch.finish()


def reconcile_offstage(
    game: core.GameState,
    offstage_key: str,
    normalize: Callable[[str, core.JSON], core.JSON] = lambda _k, v: v,
) -> core.GameState:
    """Reset 用：把离场表里在编角色数据搬入角色数据并归一化持久化子表，丢弃无身份角色"""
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
                batch.set_value(who, key, normalize(key, value))
        elif identity.exists(int(who), game):
            entry_mut = kernel_state.MapBatch()
            for key, value in data.items():
                entry_mut[key] = normalize(key, value)
            offstage_mut[who] = entry_mut.finish()
    batch.set_value(None, offstage_key, offstage_mut.finish())
    return batch.finish()


def offstage_map(raw: core.JSON) -> Map[str, core.StateData]:
    """将原始离场表值转为已校验的持久化 Map[str, StateData]，已校验时 O(1) 原样沿用"""
    if raw is None:
        return EMPTY_OFFSTAGE
    if type(raw) is Map:
        return cast(Map[str, core.StateData], kernel_state.frozen_data(raw))
    table = cast(Mapping[str, Mapping[str, core.JSON]], raw)
    batch = kernel_state.MapBatch()
    for who, entry in table.items():
        batch[who] = kernel_state.frozen_data(entry)
    return cast(Map[str, core.StateData], batch.finish())


def ensure_empty_offstage(
    game: core.GameState, key: str, stored: core.JSON
) -> core.GameState:
    """空离场表仍为非持久化映射时归一化为空 Map，已是 None 或 Map 时原样返回"""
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
    new_offstage = cast(Map[str, core.StateData], offstage_mut.finish())
    touched = {*parked, *moved, *forgotten_set}
    return (
        new_offstage if offstage_changed(base, new_offstage, touched) else None
    )


def settle_offstage(
    game: core.GameState,
    offstage_key: str,
    given: core.Effects,
    roster_ops: Mapping[str, bool],
    pending_items: Sequence[tuple[str | None, str, core.JSON]],
    forgotten: Iterable[str],
    read_identity: Callable[[], core.JSON],
    check_eligible: Callable[[int], object],
) -> tuple[list[core.Effect], set[str], core.Effect | None]:
    """
    收口含离场或名册进出的本步效果：合并暂存名册变更、搬动进出角色数据并计算离场表增量
    Keyword arguments:
    game -- 基准 GameState
    offstage_key -- 离场表在全局数据中的键名
    given -- 本步已给出的效果
    roster_ops -- 暂存的角色进出映射
    pending_items -- 待提交的 (角色键, 数据键, 新值) 三元组序列
    forgotten -- 本步遗忘的角色键
    read_identity -- 读取当前身份表的回调
    check_eligible -- 校验正整数干员资格的回调
    Return arguments:
    tuple -- (改写后的效果列表, 已搬动角色键集合, 离场表 StateChange 或 None)
    """
    all_given = (
        (*given, *staged_roster_effects(roster_ops, given))
        if roster_ops
        else given
    )
    raw_offstage = core.value(game, None, offstage_key)
    base_offstage = offstage_map(raw_offstage)
    offstage_mut = kernel_state.MapBatch(base_offstage)
    parked = park_pending(
        base_offstage,
        (
            (who, key, val)
            for who, key, val in pending_items
            if who is not None and who not in game.characters
        ),
    )
    moved: set[str] = set()
    rewritten = [
        move_character_effect(
            game,
            e,
            lambda target: (
                (key, val) for who, key, val in pending_items if who == target
            ),
            read_identity,
            offstage_mut,
            parked,
            moved,
            check_eligible,
        )
        for e in all_given
    ]
    new_offstage = finish_offstage(
        base_offstage, offstage_mut, parked, forgotten, moved
    )
    offstage_change = (
        core.StateChange(None, offstage_key, raw_offstage, new_offstage)
        if new_offstage is not None
        else None
    )
    return rewritten, moved, offstage_change


def apply_folded_change(
    game: core.GameState,
    change: core.Change,
    fold_all_fn: Callable[[str, core.JSON, Sequence[core.JSON]], core.JSON],
) -> core.GameState:
    """
    规则套用工作集发出的 Change：op 为 commit 时校验旧值并直接写入已折叠值；
    op 为 ops 时调用 fold_all_fn 依次重放操作
    Keyword arguments:
    game -- 当前 GameState
    change -- 工作集或外部发出的 Change 效果
    fold_all_fn -- 键名、旧值与操作序列的折叠函数
    Return arguments:
    core.GameState -- 更新后的 GameState
    """
    current = core.value(game, change.who, change.key)
    if change.op == "commit":
        if not isinstance(change.operand, tuple) or len(change.operand) != 2:
            raise RuntimeError(f"{change} has invalid commit payload")
        expected_old, new = change.operand
        if current is not expected_old and not same(current, expected_old):
            raise RuntimeError(f"{change} does not follow {current!r}")
        return core.with_value(game, change.who, change.key, new)
    if change.op == "ops":
        ops = cast(Sequence[core.JSON], change.operand)
        return core.with_value(
            game, change.who, change.key, fold_all_fn(change.key, current, ops)
        )
    raise RuntimeError(f"{change.key} got unsupported change op {change.op!r}")


def same_fast(a: object, b: object) -> bool:
    """
    O(1) 判断两值是否同一对象或同类型且相等的不可变标量，不遍历容器
    Keyword arguments:
    a -- 值
    b -- 值
    Return arguments:
    bool -- 可在 O(1) 内判定相同时为 True
    """
    return a is b or (type(a) is type(b) and type(a) in _ATOMS and a == b)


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
    if type(a) is type(b) and type(a) in _ATOMS:
        return a == b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if isinstance(a, Map) or isinstance(b, Map):
            return len(a) == len(b) and all(
                k in b and same(a[k], b[k]) for k in a
            )
        return list(a) == list(b) and all(same(a[k], b[k]) for k in a)
    if isinstance(a, tuple | list) and isinstance(b, tuple | list):
        return len(a) == len(b) and all(map(same, a, b))
    return type(a) is type(b) and a == b
