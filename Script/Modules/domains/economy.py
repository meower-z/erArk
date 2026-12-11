"""
基地经济与贸易的七个全局键
==========================
base.income_today 是今日各部门的龙门币总收入。base.traded_today 是 {资源id: 今日买入与卖出的总量}。
这两个键与其余五个键均经 domains._store 直接读写列式 World。
base.shops_open 是已开放的贸易区商店名，按开放的先后排列。
base.food_shelves 是 {商店: {食谱id: {食物uid: 品质}}}。餐馆的商店名是餐馆id的字符串，地摊小贩的是 STALL。
base.supply_demand 是 {资源id: 供需系数}。表里没有的资源，调用方按系数 1 算。
base.main_traders 是 {资源类型: 主交易员的角色id}。表里没有的类型读 0，即空缺。
base.auto_trade 是 {资源id: 自动交易设置}。表里没有的资源读 DEFAULT_AUTO_TRADE。
各表的键在状态里存成字符串，读函数交出的资源id是 int。
交易员名单不存，由岗位名册 work.roster(TRADER_WORK) 算出。
"""

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from Script.Core import game_type
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import _store, work
from Script.Config import game_config

INCOME = "base.income_today"
""" 今日总收入在全局数据里的键 """
SHOPS = "base.shops_open"
""" 已开放商店名在全局数据里的键 """
SHELVES = "base.food_shelves"
""" 餐馆与地摊小贩的货架在全局数据里的键 """
SUPPLY = "base.supply_demand"
""" 供需系数在全局数据里的键 """
TRADED = "base.traded_today"
""" 今日各资源买卖总量在全局数据里的键 """
TRADERS = "base.main_traders"
""" 各资源类型的主交易员在全局数据里的键 """
AUTO_TRADE = "base.auto_trade"
""" 自动交易设置在全局数据里的键 """
STALL = "Stall_Vendor"
""" 地摊小贩在 base.food_shelves 里的商店名 """
TRADER_WORK = 111
""" 交易员的职位id """
AUTO_TRADE_KEYS = (
    "buy_on",
    "buy_stock",
    "buy_price_percent",
    "sell_on",
    "sell_stock",
    "sell_price_percent",
)
""" 一项自动交易设置的六个键 """
DEFAULT_AUTO_TRADE: Mapping[str, bool | int] = {
    "buy_on": False,
    "buy_stock": 0,
    "buy_price_percent": 100,
    "sell_on": False,
    "sell_stock": 0,
    "sell_price_percent": 100,
}
""" 没有设置过的资源读到的自动交易设置 """

type Shelf = Mapping[str, Mapping[str, int]]
""" 一家商店的食物：食谱id的字符串 -> 食物uid的字符串 -> 品质 """


def fold_income(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    今日总收入的一次操作。add 加上 operand，set 换成 operand；无变化时原样返回 old
    Keyword arguments:
    old -- 当前收入
    op -- "add" 或 "set"，别的操作名报 ValueError
    operand -- 金额
    Return arguments:
    JSON -- 新收入或原值 old
    """
    if op == "add":
        delta = cast(int, operand)
        if delta == 0 and type(old) is int:
            return old
        return cast(int, old) + delta
    if op == "set":
        if type(old) is type(operand) and old == operand:
            return old
        return operand
    raise ValueError(f"{INCOME} has no op {op}")


def _update_int_map(old: core.JSON, updates: Mapping[str, int]) -> core.JSON:
    table = cast(Mapping[str, int], old)
    batch: kernel_state.MapBatch | None = None
    for key, val in updates.items():
        if key in table and type(table[key]) is type(val) and table[key] == val:
            continue
        if batch is None:
            batch = kernel_state.MapBatch(cast(Mapping[str, core.JSON], table))
        batch[key] = val
    return old if batch is None else batch.finish()


def fold_traded(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    今日买卖总量的一次持久化局部更新；无实际变化时原样返回 old。
    add 给一种资源加上一个数（缺失从 0 起），set 换掉给出各资源总量
    Keyword arguments:
    old -- 当前的 {资源id的字符串: 总量}
    op -- "add" 或 "set"，别的操作名报 ValueError
    operand -- add 时为 {"resource": 资源id的字符串, "by": 数量}，set 时为 {资源id的字符串: 新值}
    Return arguments:
    JSON -- 新的总量表或原表 old
    """
    table = cast(Mapping[str, int], old)
    if op == "add":
        args = cast(Mapping[str, int | str], operand)
        resource, by = str(args["resource"]), cast(int, args["by"])
        if by == 0 and resource in table and type(table[resource]) is int:
            return old
        return kernel_state.map_set(
            cast(Mapping[str, core.JSON], table),
            resource,
            table.get(resource, 0) + by,
        )
    if op == "set":
        return _update_int_map(old, cast(Mapping[str, int], operand))
    raise ValueError(f"{TRADED} has no op {op}")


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


schema.declare_scalar(INCOME, "global", schema.Int(0), fold=True)
schema.declare_scalar(SHOPS, "global", schema.Vec(schema.ColumnKind.ENUM))
schema.declare_family(SHELVES, "global", schema.Bag(kernel_state.EMPTY_DATA))
schema.declare_family(SUPPLY, "global", schema.Num(1))
schema.declare_family(TRADED, "global", schema.Int(0), fold=True)
schema.declare_family(TRADERS, "global", schema.Int(0))
schema.declare_family(AUTO_TRADE, "global", schema.Bag(kernel_state.EMPTY_DATA))


def income(game: _store.StateView | None = None) -> int:
    """
    今日各部门的龙门币总收入
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    int -- 收入
    """
    return cast(int, _store.get(None, INCOME, game))


def add_income(amount: int) -> None:
    """
    今日总收入加上 amount 并直接写入实时 World
    Keyword arguments:
    amount -- 金额
    """
    _require_writable()
    old = _store.get(None, INCOME)
    updated = fold_income(old, "add", amount)
    if updated is not old:
        _store.put(None, INCOME, updated)


def set_income(amount: int) -> None:
    """
    今日总收入换成 amount 并直接写入实时 World
    Keyword arguments:
    amount -- 金额
    """
    _require_writable()
    old = _store.get(None, INCOME)
    updated = fold_income(old, "set", amount)
    if updated is not old:
        _store.put(None, INCOME, updated)


def shops_open(game: _store.StateView | None = None) -> tuple[str, ...]:
    """
    已开放的贸易区商店名，按开放的先后排列
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    tuple -- 商店名
    """
    return cast(tuple[str, ...], _store.get(None, SHOPS, game))


def open_shop(name: str) -> None:
    """
    在已开放的商店名末尾加上 name 并直接写入实时 World
    Keyword arguments:
    name -- 商店名
    """
    _require_writable()
    _store.put(None, SHOPS, (*shops_open(), name))


def shelf_table(game: _store.StateView | None = None) -> Mapping[str, Shelf]:
    """
    全部商店的货架
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    Mapping -- 商店名（餐馆id的字符串或 STALL）到这家商店的货架
    """
    return cast(Mapping[str, Shelf], _store.get(None, SHELVES, game))


def shelf(shop: int | str, game: _store.StateView | None = None) -> Shelf:
    """
    一家商店的货架
    Keyword arguments:
    shop -- 餐馆id或 STALL
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    Shelf -- 食谱id的字符串 -> 食物uid的字符串 -> 品质，商店不在表里时为空表
    """
    return shelf_table(game).get(
        str(shop), cast(Shelf, kernel_state.EMPTY_DATA)
    )


def has_shelf(shop: int | str) -> bool:
    """
    商店在 base.food_shelves 里有没有一项
    Keyword arguments:
    shop -- 餐馆id或 STALL
    Return arguments:
    bool -- 有时为 True
    """
    return str(shop) in shelf_table()


def stock(shop: int | str, foods: Shelf) -> None:
    """
    把一家商店的货架整个换成 foods 并直接写入实时 World
    Keyword arguments:
    shop -- 餐馆id或 STALL
    foods -- 食谱id的字符串 -> 食物uid的字符串 -> 品质
    """
    _require_writable()
    shelves = shelf_table()
    key = str(shop)
    frozen_foods = core.frozen(cast(core.JSON, foods))
    if key in shelves and _store.same(shelves[key], frozen_foods):
        return
    _store.set_family_entry(None, SHELVES, key, frozen_foods)


def food(recipe: str, uid: str, quality: int) -> game_type.Food:
    """
    货架上的一份食物对应的食物对象。uid 取自货架，不另取。其余属性与 cooking.cook 不带制作者做出的食物相同
    Keyword arguments:
    recipe -- 食谱id的字符串
    uid -- 食物uid的字符串
    quality -- 品质
    Return arguments:
    Food -- 食物
    """
    made = game_type.Food(UUID(uid))
    made.quality = quality
    made.recipe = int(recipe)
    made.name = game_config.config_recipes[made.recipe].name
    return made


def take(shop: int | str, recipe: str, uid: str) -> game_type.Food | None:
    """
    从商店的货架上拿走一份食物，按三层持久化局部更新写进当前缓冲区
    Keyword arguments:
    shop -- 餐馆id或 STALL
    recipe -- 食谱id的字符串
    uid -- 食物uid的字符串
    Return arguments:
    Food | None -- 拿走的食物。货架上没有这份食物时为 None，什么也不写
    """
    foods = shelf(shop)
    row = foods.get(recipe)
    if row is None or uid not in row:
        return None
    quality = row[uid]
    updated_row = kernel_state.map_delete(
        cast(Mapping[str, core.JSON], row), uid
    )
    updated_shop = kernel_state.map_set(
        cast(Mapping[str, core.JSON], foods), recipe, updated_row
    )
    stock(shop, cast(Shelf, updated_shop))
    return food(recipe, uid, quality)


def supply_demand(game: _store.StateView | None = None) -> dict[int, float]:
    """
    表里记下的供需系数
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    dict -- 资源id到供需系数，只含表里有的资源。调用方把表里没有的资源按 1 算
    """
    stored = cast(Mapping[str, float], _store.get(None, SUPPLY, game))
    return {int(rid): value for rid, value in stored.items()}


def set_supply_demand(table: Mapping[int, float]) -> None:
    """
    把供需系数表整个换成 table 并直接写入实时 World
    Keyword arguments:
    table -- 资源id到供需系数
    """
    _require_writable()
    batch = kernel_state.MapBatch()
    for rid, value in table.items():
        batch[str(rid)] = value
    _store.put(None, SUPPLY, batch.finish())


def traded_today(game: _store.StateView | None = None) -> dict[int, int]:
    """
    今日各资源的买入卖出总量
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    dict -- 资源id到总量，只含表里有的资源。表里没有的资源总量为 0
    """
    stored = cast(Mapping[str, int], _store.get(None, TRADED, game))
    return {int(rid): count for rid, count in stored.items()}


def add_traded(rid: int, quantity: int) -> None:
    """
    资源 rid 的今日买卖总量加上 quantity 并直接写入实时 World
    Keyword arguments:
    rid -- 资源id
    quantity -- 数量
    """
    _require_writable()
    table = cast(Mapping[str, int], _store.get(None, TRADED))
    resource = str(rid)
    if quantity == 0 and resource in table and type(table[resource]) is int:
        return
    _store.set_family_entry(
        None, TRADED, resource, table.get(resource, 0) + quantity
    )


def set_traded(counts: Mapping[int, int]) -> None:
    """
    把 counts 里各资源的今日买卖总量换成新值并直接写入实时 World。别的资源不变
    Keyword arguments:
    counts -- 资源id到新值
    """
    _require_writable()
    old = _store.get(None, TRADED)
    operand = {str(rid): count for rid, count in counts.items()}
    updated = fold_traded(old, "set", cast(core.JSON, operand))
    if updated is not old:
        _store.put(None, TRADED, updated)


def main_traders(game: _store.StateView | None = None) -> dict[str, int]:
    """
    表里记下的主交易员
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    dict -- 新的字典：资源类型到角色id，0 为空缺，只含表里有的类型
    """
    return dict(cast(Mapping[str, int], _store.get(None, TRADERS, game)))


def main_trader(res_type: str) -> int:
    """
    一种资源类型的主交易员
    Keyword arguments:
    res_type -- 资源类型
    Return arguments:
    int -- 角色id，空缺或表里没有这种类型时为 0
    """
    stored = cast(Mapping[str, int], _store.get(None, TRADERS))
    return stored.get(res_type, 0)


def lead_trader(res_type: str) -> int:
    """
    返回指定资源类型的有效主交易员，经 work.effective_lead 将 TRADER_WORK 岗位上的 GONE 折算为 0
    Keyword arguments:
    res_type -- 资源类型
    Return arguments:
    int -- 有效主交易员的角色id，空缺或离任时为 0，在岗与暂离保持原值
    """
    return work.effective_lead(main_trader(res_type), TRADER_WORK)


def set_main_trader(res_type: str, chara_id: int) -> None:
    """
    任命或清空一种资源类型的主交易员并直接写入实时 World
    Keyword arguments:
    res_type -- 资源类型
    chara_id -- 角色id，0 为清空
    """
    _require_writable()
    stored = cast(Mapping[str, int], _store.get(None, TRADERS))
    if (
        res_type in stored
        and type(stored[res_type]) is type(chara_id)
        and stored[res_type] == chara_id
    ):
        return
    _store.set_family_entry(None, TRADERS, res_type, chara_id)


def drop_invalid_traders() -> None:
    """
    把无效的主交易员设为 0（空缺），表有变化时直接写入实时 World。
    主交易员在 TRADER_WORK 岗位上的 work.lead_state 为 GONE 时设为 0（含类型非 int 的槽位值）。
    处于 ON_DUTY 或 AWAY 的主交易员留任。
    """
    stored = _store.get(None, TRADERS)
    table = cast(Mapping[str, int], stored)
    updates = {
        res_type: 0
        for res_type, main_id in table.items()
        if work.lead_state(main_id, TRADER_WORK) is work.LeadState.GONE
    }
    updated = _update_int_map(stored, updates)
    if updated is not stored:
        _require_writable()
        _store.put(None, TRADERS, updated)


def remap_traders(old_to_new: Mapping[int, int]) -> None:
    """
    角色换id时，把主交易员表里的旧id换成新id。表有变化时才写入实时 World
    Keyword arguments:
    old_to_new -- 旧id到新id，这里没有的id不变
    """
    stored = _store.get(None, TRADERS)
    table = cast(Mapping[str, int], stored)
    updates = {
        t: old_to_new[cid] for t, cid in table.items() if cid in old_to_new
    }
    updated = _update_int_map(stored, updates)
    if updated is not stored:
        _require_writable()
        _store.put(None, TRADERS, updated)


def trade_operator_ids() -> list[int]:
    """
    返回在编交易员名单，由 work.roster(TRADER_WORK) 实时算出并按角色id升序排列
    Return arguments:
    list -- 按角色id升序排列的交易员角色id列表
    """
    return list(work.roster(TRADER_WORK))


def auto_trade(rid: int) -> dict[str, bool | int]:
    """
    一种资源的自动交易设置。没有设置过的资源读 DEFAULT_AUTO_TRADE。设置过的资源缺的键读 0
    Keyword arguments:
    rid -- 资源id
    Return arguments:
    dict -- 新的字典，含 AUTO_TRADE_KEYS 的六个键，存的设置里多出的键也在。改它不改状态，要用 set_auto_trade 写回
    """
    table = cast(
        Mapping[str, Mapping[str, bool | int]], _store.get(None, AUTO_TRADE)
    )
    stored = table.get(str(rid))
    if stored is None:
        return dict(DEFAULT_AUTO_TRADE)
    result: dict[str, bool | int] = dict.fromkeys(AUTO_TRADE_KEYS, 0)
    result.update(stored)
    return result


def auto_trade_table(
    game: _store.StateView | None = None,
) -> dict[int, dict[str, bool | int]]:
    """
    表里记下的自动交易设置，原样读出，不补缺的键
    Keyword arguments:
    game -- 给出时只读这个状态视图，不给时读实时 World
    Return arguments:
    dict -- 资源id到设置
    """
    table = cast(
        Mapping[str, Mapping[str, bool | int]],
        _store.get(None, AUTO_TRADE, game),
    )
    return {int(rid): dict(setting) for rid, setting in table.items()}


def set_auto_trade(rid: int, setting: Mapping[str, bool | int]) -> None:
    """
    把一种资源的自动交易设置整个换成 setting 并直接写入实时 World
    Keyword arguments:
    rid -- 资源id
    setting -- 设置
    """
    _require_writable()
    table = cast(Mapping[str, core.JSON], _store.get(None, AUTO_TRADE))
    key = str(rid)
    frozen_setting = core.frozen(cast(core.JSON, setting))
    if key in table and _store.same(table[key], frozen_setting):
        return
    _store.set_family_entry(None, AUTO_TRADE, key, frozen_setting)
