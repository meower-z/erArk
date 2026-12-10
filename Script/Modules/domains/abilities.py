"""
角色的能力、经验、宝珠与素质：角色的键 abilities.ability、abilities.experience、abilities.juel、abilities.talent
==============================================================================================================
每个键的值是一张表 {编号的字符串: 数值}，编号见 Ability.csv、Experience.csv、Juel.csv 与 Talent.csv。
角色没有某个键时读到空表。本模块给四个键各登记一条规则，规则用 fold 把一串操作依次套到当前的表上。
代码经 ability、experience、juel、talent 取到角色的一张 Table，像 dict[int, int] 一样读写。
读版本 16 之前的存档时，adopt_old_save 把角色对象上的四张表搬进这四个键。
"""

from collections.abc import (
    ItemsView,
    Iterator,
    KeysView,
    Mapping,
    MutableMapping,
    ValuesView,
)
from fractions import Fraction
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import dirty, pregnancy
from plugins import character_predicate_index, working_buffer as working

ABILITY = "abilities.ability"
""" 能力表的键名 """
EXPERIENCE = "abilities.experience"
""" 经验表的键名 """
JUEL = "abilities.juel"
""" 宝珠表的键名 """
TALENT = "abilities.talent"
""" 素质表的键名 """
PICKLED = {
    "ability": ABILITY,
    "experience": EXPERIENCE,
    "juel": JUEL,
    "talent": TALENT,
}
""" 四张表的属性名（版本 16 之前的存档里角色对象上的属性名）到键名 """
GONE_TALENTS = (6, 7)
""" Talent.csv 里没有的素质编号，adopt_old_save 从旧存档的素质表里去掉它们 """


def _same_int(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b


def fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    规则的一次持久化局部更新，交回新表，不改 old；无实际变化时原样返回 old
    Keyword arguments:
    old -- 当前的表 {编号的字符串: 数值}
    op -- "set"、"drop"（缺键报 KeyError）或 "replace"，别的名字报 ValueError
    operand -- set 与 replace 时为 {编号的字符串: 数值}，drop 时为编号字符串序列
    Return arguments:
    JSON -- 新的持久化表或原表 old
    """
    table = cast(Mapping[str, int], old)
    if op == "replace":
        if kernel_state.same_map(operand, old):
            return old
        target = cast(Mapping[str, int], operand)
        if len(table) == len(target) and all(
            tid in table and _same_int(table[tid], val)
            for tid, val in target.items()
        ):
            return old
        return kernel_state.frozen_data(cast(Mapping[str, core.JSON], target))
    if op == "set":
        updates = cast(Mapping[str, int], operand)
        if len(updates) == 1:
            ((tid, val),) = updates.items()
            if tid in table and _same_int(table[tid], val):
                return old
            return kernel_state.map_set(
                cast(Mapping[str, core.JSON], table), tid, val
            )
        batch: kernel_state.MapBatch | None = None
        for tid, val in updates.items():
            if tid in table and _same_int(table[tid], val):
                continue
            if batch is None:
                batch = kernel_state.MapBatch(
                    cast(Mapping[str, core.JSON], table)
                )
            batch[tid] = val
        return old if batch is None else batch.finish()
    if op == "drop":
        tids = cast(tuple[str, ...], operand)
        if not tids:
            return old
        if len(tids) == 1:
            tid = tids[0]
            if tid not in table:
                raise KeyError(tid)
            return kernel_state.map_delete(
                cast(Mapping[str, core.JSON], table), tid
            )
        batch = kernel_state.MapBatch(cast(Mapping[str, core.JSON], table))
        for tid in tids:
            if tid not in batch:
                raise KeyError(tid)
            batch.pop(tid)
        return batch.finish()
    raise ValueError(f"abilities has no op {op}")


def _apply(game: core.GameState, change: core.Change) -> core.GameState:
    return working.apply_folded(game, change)


for _key in PICKLED.values():
    working.register(_key, kernel_state.EMPTY_DATA, fold, direct_commit=True)
    core.rule(_key)(_apply)


class Table(MutableMapping[int, int]):
    """
    一个角色的一张表，像 dict[int, int] 一样读写，编号为 int。
    读经 working.get，读得到当前缓冲区里还没套用的写入。写一项、删一项、merge 与 replace 各在当前缓冲区记一次操作。
    不在一步、玩家选择或 based_on 的缓冲区里写时，working 报 RuntimeError
    """

    __slots__ = ("_who", "_key", "_game")

    def __init__(
        self, cid: int, key: str, game: core.GameState | None = None
    ) -> None:
        """
        指向角色 cid 在键 key 下的表，建时不读数据
        Keyword arguments:
        cid -- 角色id
        key -- 键名，PICKLED 里的一个值
        game -- 给出时只读这个状态，没有时读当前缓冲区
        """
        self._who = str(cid)
        self._key = key
        self._game = game

    def _raw(self) -> Mapping[str, int]:
        return cast(
            Mapping[str, int], working.get(self._who, self._key, self._game)
        )

    def __getitem__(self, tid: int) -> int:
        """编号 tid 的数值，表里没有时报 KeyError"""
        return self._raw()[str(tid)]

    def __setitem__(self, tid: int, value: int) -> None:
        """把编号 tid 的数值写成 value，表里没有这一项时加上"""
        working.change(self._who, self._key, "set", {str(tid): value})

    def __delitem__(self, tid: int) -> None:
        """去掉编号 tid，表里没有时报 KeyError"""
        if str(tid) not in self._raw():
            raise KeyError(tid)
        working.change(self._who, self._key, "drop", (str(tid),))

    def __iter__(self) -> Iterator[int]:
        """惰性依次给出此刻表里的编号，不复制整张表"""
        return map(int, self._raw())

    def __len__(self) -> int:
        """此刻表里的项数"""
        return len(self._raw())

    def __contains__(self, tid: object) -> bool:
        """表里有编号为 tid 的项时为 True"""
        return (
            type(tid) is int
            or (isinstance(tid, int) and not isinstance(tid, bool))
        ) and str(tid) in self._raw()

    def __repr__(self) -> str:
        """角色id、键名与此刻表里的内容"""
        return f"Table({self._who}, {self._key}, {self.copy()!r})"

    def copy(self) -> dict[int, int]:
        """
        此刻的表的副本
        Return arguments:
        dict -- 编号（int）到数值
        """
        return {int(tid): value for tid, value in self._raw().items()}

    def keys(self) -> KeysView[int]:
        """表里编号的惰性视图，遍历时不复制整张表"""
        return _KeysView(self)

    def items(self) -> ItemsView[int, int]:
        """表里 (编号, 数值) 的惰性视图，遍历时不复制整张表"""
        return _ItemsView(self)

    def values(self) -> ValuesView[int]:
        """表里数值的惰性视图，遍历时不复制整张表"""
        return _ValuesView(self)

    def merge(self, values: Mapping[int, int]) -> None:
        """
        把 values 的各项写进这张表，在当前缓冲区记作一次 set 操作
        Keyword arguments:
        values -- 编号到数值
        """
        table = {str(tid): value for tid, value in values.items()}
        working.change(self._who, self._key, "set", table)

    def replace(self, values: Mapping[int, int]) -> None:
        """
        把整张表换成 values，在当前缓冲区记作一次 replace 操作
        Keyword arguments:
        values -- 编号到数值
        """
        if isinstance(values, Table):
            working.change(
                self._who,
                self._key,
                "replace",
                cast(core.JSON, values._raw()),
            )
            return
        if not values:
            working.change(
                self._who, self._key, "replace", kernel_state.EMPTY_DATA
            )
            return
        batch = kernel_state.MapBatch()
        for tid, value in values.items():
            batch[str(tid)] = value
        working.change(self._who, self._key, "replace", batch.finish())


class _KeysView(KeysView[int]):
    """Table.keys 的惰性只读视图，直接映射底层冻结映射的键而不经过 Python 生成器"""

    __slots__ = ("_table",)

    def __init__(self, table: Table) -> None:
        """
        指向 table 的键视图
        Keyword arguments:
        table -- 所属的能力、经验、宝珠或素质表
        """
        super().__init__(table)
        self._table = table

    def __iter__(self) -> Iterator[int]:
        """惰性依次给出此刻表里的编号"""
        return map(int, self._table._raw())


class _ItemsView(ItemsView[int, int]):
    """Table.items 的惰性只读视图，直接遍历底层冻结映射而不复制整张表"""

    __slots__ = ("_table",)

    def __init__(self, table: Table) -> None:
        """
        指向 table 的键值对视图
        Keyword arguments:
        table -- 所属的能力、经验、宝珠或素质表
        """
        super().__init__(table)
        self._table = table

    def __contains__(self, item: object) -> bool:
        """item 为表里存在的 (int 编号, 数值) 时为 True"""
        if not isinstance(item, tuple) or len(item) != 2:
            return False
        tid, value = item
        if type(tid) is not int and (
            not isinstance(tid, int) or isinstance(tid, bool)
        ):
            return False
        raw = self._table._raw()
        key = str(tid)
        return key in raw and raw[key] == value

    def __iter__(self) -> Iterator[tuple[int, int]]:
        """惰性依次给出此刻表里的 (编号, 数值)"""
        raw = self._table._raw()
        return zip(map(int, raw), raw.values(), strict=True)


class _ValuesView(ValuesView[int]):
    """Table.values 的惰性只读视图，直接遍历底层冻结映射的值而不复制整张表"""

    __slots__ = ("_table",)

    def __init__(self, table: Table) -> None:
        """
        指向 table 的值视图
        Keyword arguments:
        table -- 所属的能力、经验、宝珠或素质表
        """
        super().__init__(table)
        self._table = table

    def __contains__(self, value: object) -> bool:
        """value 在此刻表的值里时为 True"""
        return value in self._table._raw().values()

    def __iter__(self) -> Iterator[int]:
        """惰性依次给出此刻表里的数值"""
        return iter(self._table._raw().values())


def ability(cid: int, game: core.GameState | None = None) -> Table:
    """
    角色的能力表
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区，含还没套用的写入
    Return arguments:
    Table -- 能力编号到等级
    """
    return Table(cid, ABILITY, game)


def experience(cid: int, game: core.GameState | None = None) -> Table:
    """
    角色的经验表
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区，含还没套用的写入
    Return arguments:
    Table -- 经验编号到经验值
    """
    return Table(cid, EXPERIENCE, game)


def juel(cid: int, game: core.GameState | None = None) -> Table:
    """
    角色的宝珠表
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区，含还没套用的写入
    Return arguments:
    Table -- 宝珠编号到数量
    """
    return Table(cid, JUEL, game)


def talent(cid: int, game: core.GameState | None = None) -> Table:
    """
    角色的素质表
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区，含还没套用的写入
    Return arguments:
    Table -- 素质编号到数值
    """
    return Table(cid, TALENT, game)


def talent_snapshot(
    cid: int, game: core.GameState | None = None
) -> Mapping[str, int]:
    """零拷贝读取角色素质的底层只读映射（字符串键到整数值），供高频只读批量查询复用。"""
    raw = working.get(str(cid), TALENT, game)
    if kernel_state.is_mapping(raw):
        out: Any = raw
        return out
    return {}


def clear(cid: int) -> None:
    """
    把角色的四张表都换成空表，在当前缓冲区记操作。建角色时用它让四张表从空开始
    Keyword arguments:
    cid -- 角色id
    """
    who = str(cid)
    for key in PICKLED.values():
        working.change(who, key, "replace", kernel_state.EMPTY_DATA)


def copy_tables(old_cid: int, new_cid: int) -> None:
    """
    把 old_cid 的四张持久化表引用直接抄给 new_cid，在当前缓冲区记操作
    Keyword arguments:
    old_cid -- 抄出的角色id
    new_cid -- 抄入的角色id
    """
    src, dst = str(old_cid), str(new_cid)
    for key in PICKLED.values():
        working.change(dst, key, "replace", working.get(src, key))


def carry(cids: list[int], game: core.GameState) -> dict[str, core.JSON]:
    """
    读出给出的角色在 game 里的四张表。新周目从空的 GameState 开始，要继承的表经它带过去
    Keyword arguments:
    cids -- 角色id的列表
    game -- 结束的周目的状态
    Return arguments:
    dict -- {角色id的字符串: {属性名: {编号的字符串: 数值}}}，属性名为 PICKLED 的键
    """
    return {
        str(cid): {
            name: working.get(str(cid), key, game)
            for name, key in PICKLED.items()
        }
        for cid in cids
    }


def carried(
    carry_data: Mapping[str, Any], cid: int, name: str
) -> dict[int, int]:
    """
    从 carry 交回的数据里取一个角色的一张表
    Keyword arguments:
    carry_data -- carry 交回的数据
    cid -- 角色id
    name -- 属性名，PICKLED 的键
    Return arguments:
    dict -- 编号（int）到数值，carry_data 里没有这个角色时为空表
    """
    tables = carry_data.get(str(cid), {})
    return {int(tid): value for tid, value in tables.get(name, {}).items()}


def adopt_old_save(loaded_dict: dict[str, Any]) -> int:
    """
    读档时把存档缓存里角色对象上的四张表搬进当前缓冲区，要在角色替换与重建角色之前调用。
    角色对象带着 PICKLED 里的属性时（版本 16 之前的存档），删掉这些属性，按 loaded_dict 里的角色id 写成整张表。
    素质表先去掉 GONE_TALENTS 再写。不带这些属性的角色对象不改
    Keyword arguments:
    loaded_dict -- 存档缓存（文件 "1"）解开后的属性表
    Return arguments:
    int -- 去掉的素质项数
    """
    dropped = 0
    for cid, character in loaded_dict.get("character_data", {}).items():
        attrs = vars(character)
        for name, key in PICKLED.items():
            if name not in attrs:
                continue
            table = dict(attrs.pop(name))
            if key == TALENT:
                for tid in GONE_TALENTS:
                    dropped += int(table.pop(tid, None) is not None)
            Table(cid, key).replace(table)
    return dropped


PRED_SPECIAL_TALENT_DUE = "abilities.special_talent_due"
""" 稀疏谓词：可能触发精液膨腹、饮精绝顶或酒量素质变化的在编角色 """
PRED_LACTATING_CANDIDATE = "abilities.lactating_candidate"
""" 稀疏谓词：具备泌乳素质或处于涨奶标记的在编角色 """

_CUMFLATION_PARTS = ("6", "7", "8", "15")


def _pred_special_talent_due(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_data = ch.data
    talent_raw = ch_data.get(TALENT)
    talent: Mapping[str, Any] = (
        talent_raw if kernel_state.is_mapping(talent_raw) else {}
    )
    exp_raw = ch_data.get(EXPERIENCE)
    exp: Mapping[str, Any] = exp_raw if kernel_state.is_mapping(exp_raw) else {}

    if not talent.get("31") and exp.get("111", 0) >= 50:
        return True

    drink_exp = exp.get("94", 0)
    if drink_exp >= 30:
        if talent.get("360"):
            return True
        if drink_exp >= 100 and talent.get("353"):
            return True
        if drink_exp >= 300 and not talent.get("354"):
            return True

    has_cumflation = bool(talent.get("32"))
    abdomen_semen: int | Fraction = 0
    ch_dirty = ch_data.get(dirty.KEY)
    if kernel_state.is_mapping(ch_dirty):
        bs = ch_dirty.get("body_semen")
        if kernel_state.is_mapping(bs):
            for part_key in _CUMFLATION_PARTS:
                entry = bs.get(part_key)
                if (
                    isinstance(entry, (tuple, list))
                    and entry
                    and isinstance(entry[0], (int, Fraction))
                ):
                    abdomen_semen += entry[0]
    return (abdomen_semen >= 6000) != has_cumflation


def _pred_lactating_candidate(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_data = ch.data
    talent_raw = ch_data.get(TALENT)
    if kernel_state.is_mapping(talent_raw) and talent_raw.get("27"):
        return True
    preg_raw = ch_data.get(pregnancy.KEY)
    return kernel_state.is_mapping(preg_raw) and bool(
        preg_raw.get("lactation_flag", False)
    )


character_predicate_index.register_group(
    (
        character_predicate_index.PredicateSpec(
            name=PRED_SPECIAL_TALENT_DUE,
            predicate=_pred_special_talent_due,
            char_keys=(TALENT, EXPERIENCE, dirty.KEY),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_LACTATING_CANDIDATE,
            predicate=_pred_lactating_candidate,
            char_keys=(TALENT, pregnancy.KEY),
            order_key=int,
        ),
    )
)


def special_talent_due(cid: int) -> bool:
    """结合稀疏谓词索引与当前缓冲区脏键，以 O(1) 判断是否可能触发精液膨腹、饮精绝顶或酒量素质变更。"""
    if dirty.has_open_edits():
        return True
    keys = (TALENT, EXPERIENCE, dirty.KEY)
    _, base, revs = working.revision(*keys)
    if type(base) is not core.GameState:
        return True
    who = str(cid)
    if who not in base.characters:
        return True
    if any(revs):
        for idx, key in enumerate(keys):
            if revs[idx] and who in working.pending_values(key):
                return True
    due = character_predicate_index.members(base, PRED_SPECIAL_TALENT_DUE)
    if due is None:
        return True
    return who in due


def lactating_candidate(cid: int) -> bool:
    """结合稀疏谓词索引与当前缓冲区脏键，以 O(1) 判断是否需要执行涨奶罩杯变更检查。"""
    if pregnancy.has_open_edits():
        return True
    keys = (TALENT, pregnancy.KEY)
    _, base, revs = working.revision(*keys)
    if type(base) is not core.GameState:
        return True
    who = str(cid)
    if who not in base.characters:
        return True
    if any(revs):
        for idx, key in enumerate(keys):
            if revs[idx] and who in working.pending_values(key):
                return True
    lactating = character_predicate_index.members(
        base, PRED_LACTATING_CANDIDATE
    )
    if lactating is None:
        return True
    return who in lactating
