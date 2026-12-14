"""
角色的生理需求与体力等数值：平铺角色键 body_needs.<stat>
=======================================================
值的各项见 Needs：疲劳、尿意、乳汁，体力、气力、理智与它们的上限，愤怒、熟睡、欲望、醉酒。
各字段由 plugins/body_needs 逐项声明为平铺角色标量表，缺失时读默认值 0。
全局键 needs.sleep_noise 记睡中被吵醒、还没结算的角色：{被吵醒的角色id的字符串: 产生动静的角色id}，没有这一项时为空。
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal, TypedDict, Unpack, cast, overload

from Script.Core import num
from Script.Core.num import Num
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store, identity, modes
from Script.Modules.save_load import pickled, reset

LEGACY_KEY = "body.needs"
""" 旧存档里打包生理需求映射表的遗留键名 """
NOISE = "needs.sleep_noise"
""" 睡中被吵醒、还没结算的角色的全局键 """


class Needs(TypedDict):
    """一个角色的生理需求，连续项为四位定点整数 Num（×10_000），上限、愤怒与欲望为未缩放 int"""

    tired: Num
    """ 疲劳 """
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
""" 角色缺少平铺需求字段时读到的默认值 """

KEYS: Mapping[str, str] = MappingProxyType(
    {stat: f"body_needs.{stat}" for stat in DEFAULT}
)
""" 生理需求项名到平铺角色表键名（body_needs.<stat>）的只读映射 """

ALL_KEYS: tuple[str, ...] = tuple(KEYS.values())
""" 全部 13 项生理需求平铺表键名元组 """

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
    Needs -- 生理需求，缺项取 DEFAULT 对应 0
    """
    who = str(cid)
    return cast(
        Needs,
        {
            stat: _store.get(who, key, game, default=0)
            for stat, key in KEYS.items()
        },
    )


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
    """读取角色的单项生理需求（直读对应平铺标量表）"""
    return cast(int, _store.get(str(cid), KEYS[stat], game, default=0))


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
    who = str(cid)
    key = KEYS[stat]
    prev = cast(int, _store.get(who, key, default=0))
    value = prev + by
    if max is not None and value > max:
        value = max
    if min is not None and value < min:
        value = min
    _store.put(who, key, value, default=0)


def set(cid: int, **values: Unpack[NeedsUpdate]) -> None:
    """
    把给出的需求项换成新值并直接写入实时 World，别的项不变
    Keyword arguments:
    cid -- 角色id
    values -- 需求项到新值
    """
    who = str(cid)
    for stat, val in cast(Mapping[str, core.JSON], values).items():
        _store.put(who, KEYS[stat], val, default=0)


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
    _store.set_family_entry(None, NOISE, str(cid), by)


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
    by = stored[key]
    _store.delete_family_entry(None, NOISE, key)
    return by


def _put_woken(woken: Mapping[int, int]) -> None:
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
    ("sleep", num.from_int(100)),
    ("drunk", num.from_int(100)),
)
""" 读档修补检查的生理需求项及其定点上界 """


@reset.repair
def repair_need_bounds() -> None:
    """读档时把疲劳、熟睡、醉酒拉回各自定点合法区间，非整数与布尔值归零；debug 模式跳过"""
    if modes.debug():
        return
    for cid in identity.ids():
        who = str(cid)
        updates: dict[str, Num] = {}
        for field, upper in _NEED_UPPER_BOUNDS:
            value = _store.stored_value(who, KEYS[field])
            if value is None:
                continue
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
        value = _store.stored_value(str(cid), KEYS["angry"])
        if value is None or (type(value) is int and value >= 0):
            continue
        set(cid, angry=0)
