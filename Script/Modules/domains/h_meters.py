"""
角色的射精与精液数值（h.meters）与全局射精位置（h.shoot_position）
================================================================
h.meters 存每个角色的射精槽上限、当前射精槽、精液槽上限、当前精液槽与临时额外精液量。
角色没有这一项时读默认值 DEFAULT（各项为 0）。
这个键归本模块的规则 apply 所有：通过 add 或 set 记一次操作，规则按顺序把操作套到当前值上，
eja 与 semen 为四位定点整数 Num（×10_000），上限与 extra_semen 为未缩放 int。
全局键 h.shoot_position 记当前射精位置（int），默认 0，整值替换，值未变时不写。
"""

from collections.abc import Mapping
from typing import Any, Literal, TypedDict, Unpack, cast, overload

from Script.Core import num
from Script.Core.num import Num
from Script.Kernel import core, schema, state as kernel_state
from plugins import working_buffer as working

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


def _same_num(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b


def fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    套用一次持久化局部更新；无实际变化时原样返回 old。
    add 给 stat 加 by 并按 max、min 夹住；set 把给出各项换成新值。
    Keyword arguments:
    old -- 当前数值表
    op -- "add" 或 "set"，别的名字报 ValueError
    operand -- add 时为 {"stat", "by", 可选 "max"/"min"}，set 时为 {项名: 新值}
    Return arguments:
    JSON -- 新的数值表或原表 old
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
working.register(SHOOT_POSITION, 0)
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


@core.rule(KEY)
@working.direct_rule
def apply(game: core.GameState, change: core.Change) -> core.GameState:
    """
    h.meters 的规则：经 working.apply_folded 直接提交折叠值或重放操作
    Keyword arguments:
    game -- 状态
    change -- working.flush 给的 Change
    Return arguments:
    GameState -- 新状态
    """
    return working.apply_folded(game, change)


def of(cid: int, game: working.StateView | None = None) -> HMeters:
    """
    读取角色的射精与精液数值
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    HMeters -- 数值表，没有这一项时为 DEFAULT
    """
    return cast(HMeters, working.get(str(cid), KEY, game))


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
    """读取角色的单项射精或精液数值（实时 World / 只读视图按列直读）"""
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
    给一项数值加 by，再按给出的 max、min 夹住，记进当前缓冲区
    Keyword arguments:
    cid -- 角色id
    stat -- 项名
    by -- 增量，可以为负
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


def set(cid: int, **values: Unpack[HMetersUpdate]) -> None:
    """
    把给出的项换成新值，记进当前缓冲区
    Keyword arguments:
    cid -- 角色id
    values -- 项名到新值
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


def shoot_position(game: working.StateView | None = None) -> int:
    """
    读取全局射精位置
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 射精位置
    """
    return cast(int, working.get(None, SHOOT_POSITION, game))


def set_shoot_position(value: int) -> None:
    """
    写入全局射精位置，值未变时不写
    Keyword arguments:
    value -- 射精位置
    """
    if shoot_position() != value:
        working.put(None, SHOOT_POSITION, value)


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
        not _same_num(current_map[k], v) for k, v in DEFAULT.items()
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
