"""
角色的射精与精液数值（h.meters）与全局射精位置（h.shoot_position）
================================================================
h.meters 存每个角色的射精槽上限、当前射精槽、精液槽上限、当前精液槽与临时额外精液量。
角色没有这一项时读默认值 DEFAULT（各项为 0）。
本模块经 domains._store 直接读写列式 World 的对应结构体列与标量列，
eja 与 semen 为四位定点整数 Num（×10_000），上限与 extra_semen 为未缩放 int。
全局键 h.shoot_position 记当前射精位置（int），默认 0，整值替换，值未变时不写。
"""

from collections.abc import Mapping
from typing import Any, Literal, TypedDict, Unpack, cast, overload

from Script.Core import num
from Script.Core.num import Num
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store

KEY = "h.meters"
""" 射精与精液数值在角色数据里的键 """
SHOOT_POSITION = "h.shoot_position"
""" 当前射精位置在全局数据里的键 """

OLD_CHARA_FIELDS: Mapping[str, str] = {
    "eja_point_max": "eja_max",
    "eja_point": "eja",
    "semen_point_max": "semen_max",
    "semen_point": "semen",
    "tem_extra_semen_point": "extra_semen",
}
""" 旧角色对象上的五个属性名到 h.meters 项名 """
EXACT_FIELDS = frozenset({"eja_point", "semen_point"})
""" 旧档导入时需经 num.exact 转为四位定点整数的属性 """


class HMeters(TypedDict):
    """一个角色的射精与精液数值"""

    eja_max: int
    """ 射精槽上限 """
    eja: Num
    """ 当前射精槽 """
    semen_max: int
    """ 精液槽上限 """
    semen: Num
    """ 当前精液槽 """
    extra_semen: int
    """ 临时额外精液量 """


NumField = Literal["eja", "semen"]
""" 连续四位定点字段名 """

IntField = Literal["eja_max", "semen_max", "extra_semen"]
""" 未缩放整数字段名 """


class HMetersUpdate(TypedDict, total=False):
    """h_meters.set 可选更新字段集"""

    eja_max: int
    eja: Num
    semen_max: int
    semen: Num
    extra_semen: int


DEFAULT: HMeters = {
    "eja_max": 0,
    "eja": Num(0),
    "semen_max": 0,
    "semen": Num(0),
    "extra_semen": 0,
}
""" 角色没有 h.meters 时读到的值 """


_DEFAULT_MAP = kernel_state.frozen_data(cast(Mapping[str, core.JSON], DEFAULT))
""" 角色没有 h.meters 时读到的持久化映射默认值 """

schema.declare_struct(
    KEY,
    "character",
    {
        "eja_max": schema.Int(0),
        "eja": schema.Num(0, scale=num.SCALE),
        "semen_max": schema.Int(0),
        "semen": schema.Num(0, scale=num.SCALE),
        "extra_semen": schema.Int(0),
    },
    default=_DEFAULT_MAP,
    sparse=False,
    fold=True,
)
schema.declare_scalar(SHOOT_POSITION, "global", schema.Int(0))


def of(cid: int, game: _store.StateView | None = None) -> HMeters:
    """
    读取角色的射精与精液数值
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    HMeters -- 数值表，没有这一项时为 DEFAULT
    """
    return cast(HMeters, _store.get(str(cid), KEY, game))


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
    """读取角色的单项射精或精液数值（实时 World / 只读视图按列直读）"""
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
    给一项数值加 by，再按给出的 max、min 夹住并直接写入实时 World
    Keyword arguments:
    cid -- 角色id
    stat -- 项名
    by -- 增量，可以为负
    max -- 上限，None 时不夹
    min -- 下限，None 时不夹
    """
    who = str(cid)
    default = cast(Mapping[str, core.JSON], DEFAULT)[stat]
    prev = cast(int, _store.get_field(who, KEY, stat, default))
    value = prev + by
    if max is not None and value > max:
        value = max
    if min is not None and value < min:
        value = min
    _store.set_field(who, KEY, stat, value)


def set(cid: int, **values: Unpack[HMetersUpdate]) -> None:
    """
    把给出的项换成新值并直接写入实时 World
    Keyword arguments:
    cid -- 角色id
    values -- 项名到新值
    """
    _store.writable_world()
    who = str(cid)
    for stat, val in cast(Mapping[str, int], values).items():
        _store.set_field(who, KEY, stat, val)


def shoot_position(game: _store.StateView | None = None) -> int:
    """
    读取全局射精位置
    Keyword arguments:
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    int -- 射精位置
    """
    return cast(int, _store.get(None, SHOOT_POSITION, game))


def set_shoot_position(value: int) -> None:
    """
    写入全局射精位置，值未变时不写
    Keyword arguments:
    value -- 射精位置
    """
    if shoot_position() != value:
        _store.put(None, SHOOT_POSITION, value)


def copy_replaced(old: object, new: object, old_id: int, new_id: int) -> None:
    """
    角色替换迁移时复制五个数值：旧档抄属性到新对象，v16+ 写入内核缓冲区
    Keyword arguments:
    old -- 旧角色对象
    new -- 新角色对象
    old_id -- 旧角色id
    new_id -- 新角色id
    """
    if hasattr(old, "eja_point"):
        for attr in OLD_CHARA_FIELDS:
            if hasattr(old, attr):
                setattr(new, attr, getattr(old, attr))
        return
    current = of(old_id)
    current_map = cast(Mapping[str, int], current)
    if current is not _DEFAULT_MAP and any(
        not _store.same(current_map[k], v) for k, v in DEFAULT.items()
    ):
        set(new_id, **current)


def adopt_world(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时搬走旧缓存上的 shoot_position，写入全局键 h.shoot_position
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档版本，旧档为 0
    Return arguments:
    int -- 20 之前缺失时计 1，其余为 0
    """
    if "shoot_position" not in loaded_dict:
        return 1 if version < 20 else 0
    value = loaded_dict.pop("shoot_position")
    set_shoot_position(value)
    return 0


def adopt_old_save(loaded_dict: dict[str, Any]) -> int:
    """
    读档重建角色后，把旧角色对象上的五个数值属性迁入 h.meters 并删除原属性
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    Return arguments:
    int -- 更新条数（恒为 0）
    """
    for cid, character in loaded_dict["character_data"].items():
        attrs = vars(character)
        found = {
            attr: attrs.pop(attr) for attr in OLD_CHARA_FIELDS if attr in attrs
        }
        if not found:
            continue
        values: dict[str, int] = {}
        for attr, stat in OLD_CHARA_FIELDS.items():
            raw = found.get(attr, 0)
            values[stat] = num.exact(raw) if attr in EXACT_FIELDS else raw
        if any(
            values[k] != v or type(values[k]) is not int
            for k, v in DEFAULT.items()
        ):
            set(cid, **cast(HMetersUpdate, values))
    return 0
