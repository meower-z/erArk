"""
图书馆的全局键 base.book_holders 与 base.book_recommend
=======================================================
base.book_holders 采用稀疏持久化映射存 {书id的字符串: 借书人}，只存当前已借出的书（借书人 != FREE）；
0 为博士，其余为角色id；未存的书视为 FREE（-1，没有借出）。
读出的整张借阅表按书籍配置的顺序列出配置里的全部书（未存记作 FREE），再按编号升序列出配置外存着的书。
单本查询经 holder(book_id) 直接 O(1) 读取。
base.book_recommend 是博士推荐阅读的书籍类型id，从小到大排列。没有这个键时读空表。
借还单本书时对 base.book_holders 做持久化单键增改或删键，新值与旧值相同时不写。
"""

from collections.abc import Iterable, Mapping
from typing import Any, cast

from Script.Config import game_config
from Script.Kernel import core, state as kernel_state
from Script.Modules.gameplay_resolution import working

HOLDERS = "base.book_holders"
""" 借阅表在全局数据里的键 """
RECOMMEND = "base.book_recommend"
""" 推荐阅读的书籍类型在全局数据里的键 """
FREE = -1
""" 借阅表里没有借出的书的借书人 """

working.register(HOLDERS, kernel_state.EMPTY_DATA)
working.register(RECOMMEND, ())


def _stored_holders(
    game: core.GameState | None = None,
) -> Mapping[str, int]:
    return cast(Mapping[str, int], working.get(None, HOLDERS, game))


def holder(book_id: int, game: core.GameState | None = None) -> int:
    """
    查询单本书的借书人，O(1) 读取稀疏表
    Keyword arguments:
    book_id -- 书id
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 借书人，未借出时为 FREE
    """
    return _stored_holders(game).get(str(book_id), FREE)


def holders(game: core.GameState | None = None) -> dict[int, int]:
    """
    借阅表。返回新建的 dict
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 书id 到借书人，按书籍配置表顺序在前、配置外存着的书按编号升序在后，未借出记作 FREE
    """
    stored = _stored_holders(game)
    out: dict[int, int] = {
        book: stored.get(str(book), FREE) for book in game_config.config_book
    }
    for book_str in sorted(stored, key=int):
        book = int(book_str)
        if book not in out:
            out[book] = stored[book_str]
    return out


def put_holders(new: Mapping[int, int]) -> None:
    """
    换掉借阅表，只稀疏保存借书人不是 FREE 的项
    Keyword arguments:
    new -- 书id 到借书人
    """
    batch = kernel_state.MapBatch()
    for book, borrower in new.items():
        if borrower != FREE:
            batch[str(book)] = borrower
    sparse = batch.finish()
    if not working.same(sparse, _stored_holders()):
        working.put(None, HOLDERS, sparse)


def set_holder(book_id: int, holder: int) -> None:
    """
    换一本书的借书人。holder 为 FREE 时删掉稀疏表中的键，其余值局部更新单键
    Keyword arguments:
    book_id -- 书id
    holder -- 借书人，FREE 为还回
    """
    stored = cast(Mapping[str, core.JSON], _stored_holders())
    key = str(book_id)
    if holder == FREE:
        if key in stored:
            working.put(None, HOLDERS, kernel_state.map_delete(stored, key))
        return
    if (
        key in stored
        and type(stored[key]) is type(holder)
        and stored[key] == holder
    ):
        return
    working.put(None, HOLDERS, kernel_state.map_set(stored, key, holder))


def recommended(game: core.GameState | None = None) -> set[int]:
    """
    推荐阅读的书籍类型。返回新建的 set
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    set -- 书籍类型id
    """
    return set(cast(Iterable[int], working.get(None, RECOMMEND, game)))


def set_recommended(type_ids: Iterable[int]) -> None:
    """
    换掉推荐阅读的书籍类型
    Keyword arguments:
    type_ids -- 书籍类型id
    """
    new = tuple(sorted(set(type_ids)))
    if new != working.get(None, RECOMMEND):
        working.put(None, RECOMMEND, new)


def remap(old_to_new: Mapping[int, int]) -> None:
    """
    角色换id时，把借书人的旧id换成新id，并顺带清理遗留的 FREE 条目
    Keyword arguments:
    old_to_new -- 旧id到新id，表里没有的id不变
    """
    stored = _stored_holders()
    batch: kernel_state.MapBatch | None = None
    for book_str, borrower in stored.items():
        if borrower == FREE:
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], stored)
                )
            batch.pop(book_str, None)
            continue
        mapped = old_to_new.get(borrower, borrower)
        if mapped != borrower or type(mapped) is not type(borrower):
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], stored)
                )
            if mapped == FREE:
                batch.pop(book_str, None)
            else:
                batch[book_str] = mapped
    if batch is not None:
        working.put(None, HOLDERS, batch.finish())


PICKLED = {"book_borrow_dict": dict, "recommend_book_type_set": set}
""" 版本 11 之前的存档里，罗德岛对象上这两项的属性名与应有的类型。类型不是这一种的值不导入 """


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从罗德岛对象上删掉 PICKLED 里的属性，把类型相符的值写进当前缓冲区
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 版本 11 之前的存档里缺了或类型不符的属性个数，计法同 save_handle.update_dict_with_default
    """
    attrs = vars(loaded_dict["rhodes_island"])
    found = {name: attrs.pop(name) for name in PICKLED if name in attrs}
    kept = {n: v for n, v in found.items() if type(v) is PICKLED[n]}
    if "book_borrow_dict" in kept:
        put_holders(kept["book_borrow_dict"])
    if "recommend_book_type_set" in kept:
        set_recommended(kept["recommend_book_type_set"])
    return len(PICKLED) - len(kept) if version < 11 else 0
