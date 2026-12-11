"""
基地计数的全局键 base.tallies
=============================
值是 {计数名: 数}，计数名见 NAMES，缺失项读 0。
favorability 为上次日结后的好感度增量，由 character_handle.add_favorability 在涉及玩家时记下，
日结按百分之一折成粉红凭证并清零。
semen 为上次日结后的精液量（ml），日结入仓库资源 12 并清零。
aromatherapy 为当日剩余香薰疗愈次数，日结与新游戏按疗养庭院定额重置，
疗养庭院升级加定额差，读档仅在未记录时补填定额。
fallen_certificates 为陷落角色未入库的粉红凭证，每周日结累加、入库后清零。
本模块经 domains._store 直接读写实时 World。
add 加 0 与 set 同值短路跳过，adopt_old_save 会将旧存档存在的各项直接写入。
"""

from collections.abc import Mapping
from typing import Any, cast

from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store

KEY = "base.tallies"
""" 基地计数在全局数据里的键 """
FAVORABILITY = "favorability"
""" 上次日结之后好感度上升总量的计数名 """
SEMEN = "semen"
""" 上次日结之后记下的精液量（ml）的计数名 """
AROMATHERAPY = "aromatherapy"
""" 剩下的调香次数的计数名 """
FALLEN = "fallen_certificates"
""" 陷落角色提供、还没入库的粉红凭证的计数名 """
NAMES = (FAVORABILITY, SEMEN, AROMATHERAPY, FALLEN)
""" 全部计数名 """
PICKLED = {
    "total_favorability_increased": FAVORABILITY,
    "total_semen_count": SEMEN,
    "remaining_aromatherapy_sessions_today": AROMATHERAPY,
    "week_fall_chara_pink_certificate_add": FALLEN,
}
""" 版本 13 之前的存档里，罗德岛对象上的属性名到计数名 """


def fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    base.tallies 的一次持久化局部更新；无实际变化时原样返回 old。
    add 给一项计数加 by，set 把给出各项换成新值
    Keyword arguments:
    old -- 当前的 {计数名: 数}
    op -- "add" 或 "set"，别的名字报 ValueError
    operand -- add 时为 {"name": 计数名, "by": 加的量}，set 时为 {计数名: 新值}
    Return arguments:
    JSON -- 新的计数表或原表 old
    """
    table = cast(Mapping[str, int], old)
    if op == "add":
        args = cast(Mapping[str, Any], operand)
        name = str(args["name"])
        by = cast(int, args["by"])
        if by == 0 and name in table and type(table[name]) is int:
            return old
        return kernel_state.map_set(
            cast(Mapping[str, core.JSON], table),
            name,
            table.get(name, 0) + by,
        )
    if op == "set":
        updates = cast(Mapping[str, int], operand)
        if len(updates) == 1:
            ((name, val),) = updates.items()
            if (
                name in table
                and type(table[name]) is type(val)
                and table[name] == val
            ):
                return old
            return kernel_state.map_set(
                cast(Mapping[str, core.JSON], table), name, val
            )
        batch: kernel_state.MapBatch | None = None
        for name, val in updates.items():
            if (
                name in table
                and type(table[name]) is type(val)
                and table[name] == val
            ):
                continue
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], table)
                )
            batch[name] = val
        return old if batch is None else batch.finish()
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


schema.declare_family(
    KEY,
    "global",
    schema.Int(0),
    default=kernel_state.EMPTY_DATA,
    sparse=True,
    fold=True,
)


def get(name: str, game: _store.StateView | None = None) -> int:
    """
    一项计数
    Keyword arguments:
    name -- 计数名
    game -- 给出时只读这个状态视图，没有时读实时 World
    Return arguments:
    int -- 计数，没有记过时为 0
    """
    return cast(Mapping[str, int], _store.get(None, KEY, game)).get(name, 0)


def add(name: str, by: int) -> None:
    """
    给一项计数加 by 并直接写入实时 World。by 为 0 时跳过
    Keyword arguments:
    name -- 计数名
    by -- 加的量，可以为负
    """
    if by != 0:
        _require_writable()
        table = cast(Mapping[str, int], _store.get(None, KEY))
        _store.set_family_entry(None, KEY, name, table.get(name, 0) + by)


def set(name: str, value: int) -> None:
    """
    把一项计数换成 value 并直接写入实时 World。值不变时跳过
    Keyword arguments:
    name -- 计数名
    value -- 新值
    """
    if get(name) != value:
        _require_writable()
        _store.set_family_entry(None, KEY, name, value)


def recorded(name: str) -> bool:
    """
    当前计数表里是否已记录这一项，值为 0 也视为已记录
    Keyword arguments:
    name -- 计数名
    Return arguments:
    bool -- 已记录时为 True
    """
    return name in cast(Mapping[str, int], _store.get(None, KEY))


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从罗德岛对象上删掉 PICKLED 里存在的属性，并把其值（含 0）直接写入实时 World
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 计入跨版本更新的条数：版本 13 之前的存档里缺一个属性记 1
    """
    attrs = vars(loaded_dict["rhodes_island"])
    count = 0
    for old, name in PICKLED.items():
        if old in attrs:
            _require_writable()
            val = attrs.pop(old)
            table = cast(Mapping[str, int], _store.get(None, KEY))
            if not (
                name in table
                and type(table[name]) is type(val)
                and table[name] == val
            ):
                _store.set_family_entry(None, KEY, name, val)
        elif version < 13:
            count += 1
    return count
