"""
食堂货架的全局键 base.dining_hall
=================================
值是两层嵌套持久化映射 {食谱id的字符串: {食物uid的字符串: 食物记录}}，食物记录见 record。没有这个键时读空表。
读出时食谱按编号升序、架内食物按品质降序（带制作者优先、uid 升序兜底）排列。卖空的货架作为空表保留。
上架与取餐对内外两层做持久化局部更新，读出的食物是按记录新建的 Food 对象，改它不改货架。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

from Script.Core import game_type
from Script.Kernel import core, schema, state as kernel_state
from plugins import working_buffer as working

KEY = "base.dining_hall"
""" 食堂货架在全局数据里的键 """

type Shelves = Mapping[str, Mapping[str, Mapping[str, core.JSON]]]
""" 存下的货架：食谱id的字符串到食物uid的字符串到食物记录 """

working.register(KEY, kernel_state.EMPTY_DATA)
schema.declare_family(
    KEY, "global", schema.Bag(kernel_state.EMPTY_DATA), sparse=True
)


def _stored(game: core.GameState | None = None) -> Shelves:
    return cast(Shelves, working.get(None, KEY, game))


@dataclass(frozen=True, slots=True)
class FoodView:
    """
    食物的只读视图，使用 slots 且实例不可变。视图包含 uid 与 game_type.Food 的九个字段。
    这九个字段的默认值与 Food() 相同。仅关键字字段 stored 原样保留原始存储记录，不参与比较与 repr。
    """

    uid: UUID
    id: str = ""
    name: str = ""
    quality: int = 0
    maker: str = ""
    recipe: int = -1
    special_seasoning: int = 0
    special_seasoning_amount: int = 0
    milk_ml: int = 0
    urine_ml: int = 0
    stored: Mapping[str, core.JSON] = field(
        kw_only=True, compare=False, repr=False
    )


_VIEW_FIELDS = frozenset(f.name for f in fields(FoodView)) - {"stored"}


def food_view(uid: str, stored: Mapping[str, core.JSON]) -> FoodView:
    """
    按食物记录构造只读的 FoodView。九个食物字段从记录同名键取值。stored 字段保留整条记录的只读副本
    Keyword arguments:
    uid -- 食物uid的字符串
    stored -- 食物记录映射
    Return arguments:
    FoodView -- 对应的只读食物视图，uid 为 UUID(uid)，缺失的食物字段取 FoodView 默认值，stored 为整条记录的只读副本
    """
    kept = {k: v for k, v in stored.items() if k in _VIEW_FIELDS}
    frozen = MappingProxyType(dict(stored))
    return FoodView(UUID(uid), **cast(Mapping[str, Any], kept), stored=frozen)


def record(food: game_type.Food | FoodView) -> dict[str, core.JSON]:
    """
    取出食物记录字典。传入 Food 时原样复制除 uid 外的全部属性。传入 FoodView 时原样返回其 stored 记录的新字典副本
    Keyword arguments:
    food -- 食物对象或只读食物视图
    Return arguments:
    dict -- 食物记录字典（键名到值）
    """
    if isinstance(food, FoodView):
        return dict(food.stored)
    return {name: v for name, v in vars(food).items() if name != "uid"}


def food(uid: str, stored: Mapping[str, core.JSON]) -> game_type.Food:
    """
    按食物记录新建 Food 对象
    Keyword arguments:
    uid -- 食物uid的字符串
    stored -- 食物记录
    Return arguments:
    game_type.Food -- 属性与记录相同的食物，uid 为 UUID(uid)
    """
    # 不调 Food()，因为它会取一个用不上的 uuid4
    made = object.__new__(game_type.Food)
    vars(made).update(stored)
    made.uid = UUID(uid)
    return made


def _recipe_order(recipe: str) -> tuple[int, int, str]:
    if recipe.isascii() and recipe.isdigit():
        return (0, int(recipe), recipe)
    return (1, 0, recipe)


def _food_order(
    foods: Mapping[str, Mapping[str, core.JSON]], uid: str
) -> tuple[int, bool, str]:
    kept = foods[uid]
    raw_quality = kept.get("quality", 0)
    quality = int(raw_quality) if isinstance(raw_quality, int | float) else 0
    return (-quality, not bool(kept.get("maker", "")), uid)


def shelves(
    game: core.GameState | None = None,
) -> dict[str, dict[UUID, game_type.Food]]:
    """
    食堂的全部货架
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 食谱id的字符串到 {食物uid: Food}，按食谱编号升序、架内按品质降序（带制作者优先、uid升序兜底）排列，Food 都是新建的对象
    """
    stored = _stored(game)
    return {
        recipe: {
            UUID(uid): food(uid, stored[recipe][uid])
            for uid in sorted(
                stored[recipe], key=lambda u: _food_order(stored[recipe], u)
            )
        }
        for recipe in sorted(stored, key=_recipe_order)
    }


def shelf(
    recipe: str, game: core.GameState | None = None
) -> dict[UUID, game_type.Food]:
    """
    一种食谱的货架
    Keyword arguments:
    recipe -- 食谱id的字符串
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 食物uid到按记录新建的 Food，按品质降序（带制作者优先、uid升序兜底）排列，没有这个货架时为空表
    """
    foods = _stored(game).get(recipe, {})
    return {
        UUID(uid): food(uid, foods[uid])
        for uid in sorted(foods, key=lambda u: _food_order(foods, u))
    }


def find(
    recipe: str, uid: str, game: core.GameState | None = None
) -> game_type.Food | None:
    """
    一种食谱的货架上的一份食物
    Keyword arguments:
    recipe -- 食谱id的字符串
    uid -- 食物uid的字符串
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    game_type.Food | None -- 按记录新建的食物，货架上没有这份食物时为 None
    """
    kept = _stored(game).get(recipe, {}).get(uid)
    return None if kept is None else food(uid, kept)


def stock(recipe: str, new_food: game_type.Food) -> None:
    """
    把食物的记录放上 recipe 的货架，按两层持久化局部更新写入
    Keyword arguments:
    recipe -- 食谱id的字符串
    new_food -- 食物
    """
    current = _stored()
    inner = cast(
        Mapping[str, core.JSON],
        current.get(recipe, kernel_state.EMPTY_DATA),
    )
    updated_shelf = kernel_state.map_set(
        inner, str(new_food.uid), cast(core.JSON, record(new_food))
    )
    working.put(
        None,
        KEY,
        kernel_state.map_set(
            cast(Mapping[str, core.JSON], current), recipe, updated_shelf
        ),
    )


def take(recipe: str, uid: str) -> game_type.Food:
    """
    从货架上拿走一份食物，按两层持久化局部更新写入。货架卖空时作为空表保留
    Keyword arguments:
    recipe -- 食谱id的字符串
    uid -- 食物uid的字符串
    Return arguments:
    game_type.Food -- 拿走的食物，按记录新建
    """
    current = _stored()
    inner = current[recipe]
    kept = inner[uid]
    updated_shelf = kernel_state.map_delete(
        cast(Mapping[str, core.JSON], inner), uid
    )
    working.put(
        None,
        KEY,
        kernel_state.map_set(
            cast(Mapping[str, core.JSON], current), recipe, updated_shelf
        ),
    )
    return food(uid, kept)


def clear() -> None:
    """撤掉全部货架，空货架也撤掉"""
    if _stored():
        working.put(None, KEY, kernel_state.EMPTY_DATA)


PICKLED = "dining_hall_data"
""" 版本 8 之前的存档里，罗德岛对象上的食堂货架属性名 """


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从罗德岛对象上删掉 PICKLED 属性。它是不空的 dict 时，把其中的食物记录写进当前缓冲区的 base.dining_hall
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 版本 8 之前的存档里缺了这个属性或它不是 dict 时为 1，计法同 save_handle.update_dict_with_default，其余为 0
    """
    attrs = vars(loaded_dict["rhodes_island"])
    shelves = attrs.pop(PICKLED, None)
    if type(shelves) is not dict:
        return 1 if version < 8 else 0
    if shelves:
        hall = {
            str(recipe): {str(uid): record(f) for uid, f in foods.items()}
            for recipe, foods in shelves.items()
        }
        working.put(None, KEY, cast(core.JSON, hall))
    return 0
