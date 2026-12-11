"""
角色的生理需求与体力等数值：角色的键 body.needs
===============================================
值的各项见 Needs：疲劳、饥饿、尿意、乳汁，体力、气力、理智与它们的上限，愤怒、熟睡、欲望、醉酒。
角色没有这一项时读默认值 DEFAULT（饥饿 240 × 10_000 = 2_400_000，其余 0）。
这个键归本模块的规则 apply 所有。代码不整值替换它，而是用 add 或 set 记一次操作，规则按顺序把操作套到当前值上。
全局键 needs.sleep_noise 记睡中被吵醒、还没结算的角色：{被吵醒的角色id的字符串: 产生动静的角色id}，没有这一项时为空。
它整值替换，值没变时不写。
"""

from collections.abc import Mapping
from typing import Any, Literal, TypedDict, Unpack, cast, overload

from Script.Core import num
from Script.Core.num import Num
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import identity, modes
from plugins import working_buffer as working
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


working.register(KEY, _DEFAULT_MAP, fold, direct_commit=True)
working.register(NOISE, kernel_state.EMPTY_DATA)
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


@core.rule(KEY)
@working.direct_rule
def apply(game: core.GameState, change: core.Change) -> core.GameState:
    """
    body.needs 的规则：经 working.apply_folded 直接提交折叠值或重放操作
    Keyword arguments:
    game -- 状态
    change -- working.flush 给的 Change
    Return arguments:
    GameState -- 新状态
    """
    return working.apply_folded(game, change)


def of(cid: int, game: working.StateView | None = None) -> Needs:
    """
    角色的生理需求
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区，含还没套用的写入
    Return arguments:
    Needs -- 生理需求，没有这一项时为 DEFAULT
    """
    return cast(Needs, working.get(str(cid), KEY, game))


@overload
def get(
    cid: int, stat: NumField, game: working.StateView | None = None
) -> Num: ...


@overload
def get(
    cid: int, stat: IntField, game: working.StateView | None = None
) -> int: ...


@overload
def get(cid: int, stat: str, game: working.StateView | None = None) -> int: ...


def get(cid: int, stat: str, game: working.StateView | None = None) -> int:
    """读取角色的单项生理需求（实时 World / 只读视图按列直读）"""
    default = cast(Mapping[str, core.JSON], DEFAULT)[stat]
    return cast(int, working.get_field(str(cid), KEY, stat, default, game))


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
    给一项需求加 by，再按给出的 max、min 夹住，作为一次操作记进当前缓冲区
    Keyword arguments:
    cid -- 角色id
    stat -- 需求项
    by -- 加的量，可以为负
    max -- 上限，None 时不夹
    min -- 下限，None 时不夹
    """
    who = str(cid)
    defaults = cast(Mapping[str, core.JSON], DEFAULT)
    if working.active() and not working.picking() and stat in defaults:
        prev = cast(int, working.get_field(who, KEY, stat, defaults[stat]))
        value = prev + by
        if max is not None and value > max:
            value = max
        if min is not None and value < min:
            value = min
        if _same_num(prev, value):
            return
    operand: dict[str, core.JSON] = {"stat": stat, "by": by}
    if max is not None:
        operand["max"] = max
    if min is not None:
        operand["min"] = min
    working.change(who, KEY, "add", operand)


def set(cid: int, **values: Unpack[NeedsUpdate]) -> None:
    """
    把给出的需求项换成新值，作为一次操作记进当前缓冲区，别的项不变
    Keyword arguments:
    cid -- 角色id
    values -- 需求项到新值
    """
    who = str(cid)
    defaults = cast(Mapping[str, core.JSON], DEFAULT)
    if working.active() and not working.picking():
        changed: dict[str, core.JSON] = {}
        for stat, val in values.items():
            if stat not in defaults:
                changed[stat] = cast(core.JSON, val)
                continue
            cur = working.get_field(who, KEY, stat, defaults[stat])
            if not _same_num(cur, val):
                changed[stat] = cast(core.JSON, val)
        if not changed:
            return
        working.change(who, KEY, "set", cast(core.JSON, changed))
        return
    working.change(who, KEY, "set", cast(core.JSON, values))


def noise_woken() -> dict[int, int]:
    """
    睡中被吵醒、还没结算的角色
    Return arguments:
    dict -- 被吵醒的角色id 到产生动静的角色id，键为 int 的新字典
    """
    woken = cast(Mapping[str, int], working.get(None, NOISE))
    return {int(cid): by for cid, by in woken.items()}


def note_woken(cid: int, by: int) -> None:
    """
    记下 cid 被 by 的动静吵醒，写进当前缓冲区
    Keyword arguments:
    cid -- 被吵醒的角色id
    by -- 产生动静的角色id
    """
    stored = cast(Mapping[str, int], working.get(None, NOISE))
    key = str(cid)
    if key in stored and type(stored[key]) is type(by) and stored[key] == by:
        return
    working.put(
        None,
        NOISE,
        kernel_state.map_set(cast(Mapping[str, core.JSON], stored), key, by),
    )


def take_woken(cid: int) -> int:
    """
    取出 cid 的记录，同 dict.pop(cid)，写进当前缓冲区
    Keyword arguments:
    cid -- 被吵醒的角色id，没有记录时报 KeyError
    Return arguments:
    int -- 产生动静的角色id
    """
    stored = cast(Mapping[str, int], working.get(None, NOISE))
    key = str(cid)
    if key not in stored:
        raise KeyError(cid)
    by = stored[key]
    working.put(
        None,
        NOISE,
        kernel_state.map_delete(cast(Mapping[str, core.JSON], stored), key),
    )
    return by


def _put_woken(woken: Mapping[int, int]) -> None:
    if not woken:
        working.put(None, NOISE, kernel_state.EMPTY_DATA)
        return
    batch = kernel_state.MapBatch()
    for cid, by in woken.items():
        batch[str(cid)] = by
    working.put(None, NOISE, batch.finish())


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
