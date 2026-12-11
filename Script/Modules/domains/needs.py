"""
角色的生理需求与体力等数值：角色的键 body.needs
===============================================
值的各项见 Needs：疲劳、饥饿、尿意、乳汁，体力、气力、理智与它们的上限，愤怒、熟睡、欲望、醉酒。
角色没有这一项时读默认值 DEFAULT（饥饿 240 × 10_000 = 2_400_000，其余 0）。
本模块经 domains._store 直接按列读写实时 World 的结构体字段。
全局键 needs.sleep_noise 记睡中被吵醒、还没结算的角色：{被吵醒的角色id的字符串: 产生动静的角色id}，没有这一项时为空。
"""

from collections.abc import Mapping
from typing import Any, Literal, TypedDict, Unpack, cast, overload

from Script.Core import num
from Script.Core.num import Num
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store, identity, modes
from Script.Modules.save_load import pickled, reset

KEY = "body.needs"
""" 生理需求在角色数据里的键 """
NOISE = "needs.sleep_noise"
""" 睡中被吵醒、还没结算的角色的全局键 """


class Needs(TypedDict):
    """一个角色的生理需求，连续项为四位定点整数 Num（×10_000），上限、愤怒与欲望为未缩放 int"""

    tired: Num
    """ 疲劳 """
    hunger: Num
    """ 饥饿 """
    urine: Num
    """ 尿意 """
    milk: Num
    """ 乳汁 """
    hit: Num
    """ 体力 """
    hit_max: int
    """ 体力上限 """
    mana: Num
    """ 气力 """
    mana_max: int
    """ 气力上限 """
    sanity: Num
    """ 理智 """
    sanity_max: int
    """ 理智上限 """
    angry: int
    """ 愤怒值 """
    sleep: Num
    """ 熟睡值，0 到 100，越大睡得越深 """
    desire: int
    """ 欲望值，不设上限 """
    drunk: Num
    """ 醉酒值，0 到 100 """


NumField = Literal[
    "tired",
    "hunger",
    "urine",
    "milk",
    "hit",
    "mana",
    "sanity",
    "sleep",
    "drunk",
]
""" 连续四位定点字段名 """

IntField = Literal["hit_max", "mana_max", "sanity_max", "angry", "desire"]
""" 未缩放整数字段名 """


class NeedsUpdate(TypedDict, total=False):
    """needs.set 可选更新字段集"""

    tired: Num
    hunger: Num
    urine: Num
    milk: Num
    hit: Num
    hit_max: int
    mana: Num
    mana_max: int
    sanity: Num
    sanity_max: int
    angry: int
    sleep: Num
    desire: int
    drunk: Num


DEFAULT: Needs = {
    "tired": Num(0),
    "hunger": num.from_int(240),
    "urine": Num(0),
    "milk": Num(0),
    "hit": Num(0),
    "hit_max": 0,
    "mana": Num(0),
    "mana_max": 0,
    "sanity": Num(0),
    "sanity_max": 0,
    "angry": 0,
    "sleep": Num(0),
    "desire": 0,
    "drunk": Num(0),
}
""" 角色没有 body.needs 时读到的值 """


_DEFAULT_MAP = kernel_state.frozen_data(cast(Mapping[str, core.JSON], DEFAULT))
""" 角色没有 body.needs 时读到的持久化映射默认值 """


def _same_num(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b


def fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    一次持久化局部更新；无实际变化时原样返回 old。
    add 给 stat 加 by 并按 max、min 夹住；set 把给出各项换成新值。
    Keyword arguments:
    old -- 当前的需求
    op -- "add" 或 "set"，别的名字报 ValueError
    operand -- add 时为 {"stat", "by", 可选 "max" 与 "min"}，set 时为 {需求项: 新值}
    Return arguments:
    JSON -- 新的需求或原表 old
    """
    table = cast(Mapping[str, int], old)
    args = cast(Mapping[str, Any], operand)
    if op == "set":
        if len(args) == 1:
            ((stat, val),) = args.items()
            if stat in table and _same_num(table[stat], val):
                return old
            return kernel_state.map_set(
                cast(Mapping[str, core.JSON], table), stat, val
            )
        batch: kernel_state.MapBatch | None = None
        for stat, val in args.items():
            if stat in table and _same_num(table[stat], val):
                continue
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], table)
                )
            batch[stat] = val
        return old if batch is None else batch.finish()
    if op == "add":
        stat = str(args["stat"])
        prev = table[stat]
        value = prev + args["by"]
        if "max" in args:
            value = min(value, args["max"])
        if "min" in args:
            value = max(value, args["min"])
        if _same_num(prev, value):
            return old
        return kernel_state.map_set(
            cast(Mapping[str, core.JSON], table), stat, value
        )
    raise ValueError(f"{KEY} has no op {op}")


def _require_writable() -> core.World:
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


schema.declare_struct(
    KEY,
    "character",
    {
        "tired": schema.Num(0, scale=num.SCALE),
        "hunger": schema.Num(2_400_000, scale=num.SCALE),
        "urine": schema.Num(0, scale=num.SCALE),
        "milk": schema.Num(0, scale=num.SCALE),
        "hit": schema.Num(0, scale=num.SCALE),
        "hit_max": schema.Int(0),
        "mana": schema.Num(0, scale=num.SCALE),
        "mana_max": schema.Int(0),
        "sanity": schema.Num(0, scale=num.SCALE),
        "sanity_max": schema.Int(0),
        "angry": schema.Int(0),
        "sleep": schema.Num(0, scale=num.SCALE),
        "desire": schema.Int(0),
        "drunk": schema.Num(0, scale=num.SCALE),
    },
    default=_DEFAULT_MAP,
    sparse=False,
    fold=True,
)
schema.declare_family(
    NOISE, "global", schema.Int(0), default=kernel_state.EMPTY_DATA, sparse=True
)


def of(cid: int, game: _store.StateView | None = None) -> Needs:
    """
    角色的生理需求
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    Needs -- 生理需求，没有这一项时为 DEFAULT
    """
    return cast(Needs, _store.get(str(cid), KEY, game))


@overload
def get(
    cid: int, stat: NumField, game: _store.StateView | None = None
) -> Num: ...


@overload
def get(
    cid: int, stat: IntField, game: _store.StateView | None = None
) -> int: ...


@overload
def get(cid: int, stat: str, game: _store.StateView | None = None) -> int: ...


def get(cid: int, stat: str, game: _store.StateView | None = None) -> int:
    """读取角色的单项生理需求（实时 World / 只读视图按列直读）"""
    default = cast(Mapping[str, core.JSON], DEFAULT)[stat]
    return cast(int, _store.get_field(str(cid), KEY, stat, default, game))


@overload
def add(
    cid: int,
    stat: NumField,
    by: Num,
    *,
    max: Num | None = None,
    min: Num | None = None,
) -> None: ...


@overload
def add(
    cid: int,
    stat: IntField,
    by: int,
    *,
    max: int | None = None,
    min: int | None = None,
) -> None: ...


def add(
    cid: int,
    stat: str,
    by: int,
    *,
    max: int | None = None,
    min: int | None = None,
) -> None:
    """
    给一项需求加 by，再按给出的 max、min 夹住并直接写入实时 World
    Keyword arguments:
    cid -- 角色id
    stat -- 需求项
    by -- 加的量，可以为负
    max -- 上限，None 时不夹
    min -- 下限，None 时不夹
    """
    w = _require_writable()
    who = str(cid)
    default = cast(Mapping[str, core.JSON], DEFAULT)[stat]
    prev = cast(int, _store.get_field(who, KEY, stat, default))
    value = prev + by
    if max is not None and value > max:
        value = max
    if min is not None and value < min:
        value = min
    if _same_num(prev, value):
        return
    if w.has_character(who) and not w.has_table(who, KEY):
        _store.put(
            who,
            KEY,
            kernel_state.map_set(
                cast(Mapping[str, core.JSON], _DEFAULT_MAP), stat, value
            ),
        )
        return
    _store.set_field(who, KEY, stat, value)


def set(cid: int, **values: Unpack[NeedsUpdate]) -> None:
    """
    把给出的需求项换成新值并直接写入实时 World，别的项不变
    Keyword arguments:
    cid -- 角色id
    values -- 需求项到新值
    """
    w = _require_writable()
    if not values:
        return
    who = str(cid)
    items = cast(Mapping[str, int], values)
    if w.has_character(who):
        if not w.has_table(who, KEY):
            updated = fold(_DEFAULT_MAP, "set", cast(core.JSON, items))
            if updated is not _DEFAULT_MAP:
                _store.put(who, KEY, updated)
            return
        defaults = cast(Mapping[str, core.JSON], DEFAULT)
        for stat, val in items.items():
            cur = _store.get_field(who, KEY, stat, defaults.get(stat, 0))
            if _same_num(cur, val):
                continue
            _store.set_field(who, KEY, stat, val)
        return
    cur_map = _store.get(who, KEY)
    updated = fold(cur_map, "set", cast(core.JSON, items))
    if updated is not cur_map:
        _store.put(who, KEY, updated)


def noise_woken() -> dict[int, int]:
    """
    睡中被吵醒、还没结算的角色
    Return arguments:
    dict -- 被吵醒的角色id 到产生动静的角色id，键为 int 的新字典
    """
    woken = cast(Mapping[str, int], _store.get(None, NOISE))
    return {int(cid): by for cid, by in woken.items()}


def note_woken(cid: int, by: int) -> None:
    """
    记下 cid 被 by 的动静吵醒并直接写入实时 World
    Keyword arguments:
    cid -- 被吵醒的角色id
    by -- 产生动静的角色id
    """
    stored = cast(Mapping[str, int], _store.get(None, NOISE))
    key = str(cid)
    if key in stored and type(stored[key]) is type(by) and stored[key] == by:
        return
    _require_writable()
    _store.set_family_entry(None, NOISE, key, by)


def take_woken(cid: int) -> int:
    """
    取出 cid 的记录，同 dict.pop(cid)，直接更新实时 World
    Keyword arguments:
    cid -- 被吵醒的角色id，没有记录时报 KeyError
    Return arguments:
    int -- 产生动静的角色id
    """
    stored = cast(Mapping[str, int], _store.get(None, NOISE))
    key = str(cid)
    if key not in stored:
        raise KeyError(cid)
    _require_writable()
    by = stored[key]
    _store.delete_family_entry(None, NOISE, key)
    return by


def _put_woken(woken: Mapping[int, int]) -> None:
    _require_writable()
    if not woken:
        _store.put(None, NOISE, kernel_state.EMPTY_DATA)
        return
    batch = kernel_state.MapBatch()
    for cid, by in woken.items():
        batch[str(cid)] = by
    _store.put(None, NOISE, batch.finish())


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从存档缓存里删掉 noise_woken，记录写进当前缓冲区
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 补上或换掉的项数，计法同 save_handle.update_dict_with_default
    """
    found, count = pickled.take(loaded_dict, {"noise_woken": {}}, version)
    if found and noise_woken() != found["noise_woken"]:
        _put_woken(found["noise_woken"])
    return count


_NEED_UPPER_BOUNDS: tuple[tuple[str, Num], ...] = (
    ("tired", num.from_int(160)),
    ("hunger", num.from_int(240)),
    ("sleep", num.from_int(100)),
    ("drunk", num.from_int(100)),
)
""" 读档修补检查的生理需求项及其定点上界 """


@reset.repair
def repair_need_bounds() -> None:
    """读档时把疲劳、饥饿、熟睡、醉酒拉回各自定点合法区间，非整数与布尔值归零；debug 模式跳过"""
    if modes.debug():
        return
    for cid in identity.ids():
        stats = cast(Mapping[str, object], of(cid))
        if not isinstance(stats, Mapping):
            continue
        updates: dict[str, Num] = {}
        for field, upper in _NEED_UPPER_BOUNDS:
            if field not in stats:
                continue
            value = stats[field]
            if type(value) is int:
                if 0 <= value <= upper:
                    continue
                updates[field] = min(max(Num(value), Num(0)), upper)
            else:
                updates[field] = Num(0)
        if updates:
            set(cid, **cast(NeedsUpdate, updates))


@reset.repair
def repair_angry_lower_bound() -> None:
    """读档时把非整数或负值的愤怒值拉回 0；debug 模式跳过"""
    if modes.debug():
        return
    for cid in identity.ids():
        stats = cast(Mapping[str, object], of(cid))
        if not isinstance(stats, Mapping) or "angry" not in stats:
            continue
        value = stats["angry"]
        if type(value) is int and value >= 0:
            continue
        set(cid, angry=0)
