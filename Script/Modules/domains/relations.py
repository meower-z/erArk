"""
角色的社会关系：角色键 social.*
===============================
本模块存每个角色的 trust、对其他角色的 favorability、助理id、作为助理的服务选项、父母、孩子、朋友、出生地与势力。
每项一个角色键，KEYS 列出全部角色键。
"""

from collections.abc import Mapping
from typing import Any, cast

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import chara_key
from Script.Modules.domains.chara_key import CharaKey
from Script.Modules.gameplay_resolution import working

favorability: CharaKey[dict[int, int]] = CharaKey(
    "social.favorability",
    {},
    "favorability",
    chara_key.int_table,
    chara_key.int_table_of,
)
""" 好感度 角色id:好感度 """
trust: CharaKey[float] = CharaKey("social.trust", 0, "trust")
""" 信赖度 """
assistant_character_id: CharaKey[int] = CharaKey(
    "social.assistant_character_id", 0, "assistant_character_id"
)
""" 助理角色id """
assistant_services: CharaKey[dict[int, int]] = CharaKey(
    "social.assistant_services",
    {},
    "assistant_services",
    chara_key.int_table,
    chara_key.int_table_of,
)
""" 作为助理的服务 服务id:选项 """
father_id: CharaKey[int] = CharaKey(
    "social.father_id", -1, "relationship.father_id"
)
""" 父亲id """
mother_id: CharaKey[int] = CharaKey(
    "social.mother_id", -1, "relationship.mother_id"
)
""" 母亲id """
child_id_list: CharaKey[list[int]] = CharaKey(
    "social.child_id_list",
    [],
    "relationship.child_id_list",
    chara_key.sequence,
    chara_key.list_of,
)
""" 孩子id列表 """
firend_id_list: CharaKey[list[int]] = CharaKey(
    "social.firend_id_list",
    [],
    "relationship.firend_id_list",
    chara_key.sequence,
    chara_key.list_of,
)
""" 朋友id列表 """
birthplace: CharaKey[int] = CharaKey(
    "social.birthplace", 0, "relationship.birthplace"
)
""" 出生地 """
nation: CharaKey[int] = CharaKey("social.nation", 0, "relationship.nation")
""" 势力 """

KEYS: tuple[CharaKey[Any], ...] = (
    favorability,
    trust,
    assistant_character_id,
    assistant_services,
    father_id,
    mother_id,
    child_id_list,
    firend_id_list,
    birthplace,
    nation,
)
""" 本模块的角色键 """


def favor(cid: int, target: int = 0, game: core.GameState | None = None) -> int:
    """
    读取角色 cid 对目标角色 target 的单条好感度，缺失时返回 0
    Keyword arguments:
    cid -- 角色id
    target -- 目标角色id，默认为 0（玩家）
    game -- 给出时只读这个状态，不给时读当前缓冲区
    Return arguments:
    int -- 好感度值
    """
    stored = cast(
        Mapping[str, int], working.get(str(cid), favorability.key, game)
    )
    return stored.get(str(target), 0)


def ensure_favor(cid: int, target: int, default: int = 0) -> None:
    """
    确保角色 cid 的好感表里存在目标角色 target，缺失时局部写入 default，已有时不写
    Keyword arguments:
    cid -- 角色id
    target -- 目标角色id
    default -- 缺失时写入的初始好感度，默认为 0
    """
    stored = cast(
        Mapping[str, core.JSON], working.get(str(cid), favorability.key)
    )
    key = str(target)
    if key not in stored:
        working.put(
            str(cid),
            favorability.key,
            kernel_state.map_set(stored, key, default),
        )


def set_favor(cid: int, target: int, value: int) -> None:
    """
    以持久化单键更新设置角色 cid 对目标角色 target 的好感度，值与类型均相同时不写
    Keyword arguments:
    cid -- 角色id
    target -- 目标角色id
    value -- 新好感度值
    """
    stored = cast(
        Mapping[str, core.JSON], working.get(str(cid), favorability.key)
    )
    key = str(target)
    if (
        key in stored
        and type(stored[key]) is type(value)
        and stored[key] == value
    ):
        return
    working.put(
        str(cid),
        favorability.key,
        kernel_state.map_set(stored, key, value),
    )


def add_favor(
    cid: int, target: int, delta: int, *, cap: int | None = None
) -> int:
    """
    以持久化单键更新把角色 cid 对目标角色 target 的好感度增加 delta，给出 cap 时封顶于 cap
    Keyword arguments:
    cid -- 角色id
    target -- 目标角色id
    delta -- 增量（可为负）
    cap -- 可选上限，不为 None 时结果不超过 cap
    Return arguments:
    int -- 更新后的好感度值
    """
    stored = cast(
        Mapping[str, core.JSON], working.get(str(cid), favorability.key)
    )
    key = str(target)
    current = cast(int, stored.get(key, 0))
    new_value = current + delta
    if cap is not None and new_value > cap:
        new_value = cap
    if (
        key in stored
        and type(stored[key]) is type(new_value)
        and stored[key] == new_value
    ):
        return new_value
    working.put(
        str(cid),
        favorability.key,
        kernel_state.map_set(stored, key, new_value),
    )
    return new_value


def adopt_old_save(loaded_dict: dict[str, Any]) -> None:
    """
    读档时把版本 21 之前存档的角色对象上本模块的数据导入角色键
    导入后从对象上删掉 favorability、trust、assistant_character_id、assistant_services 与 relationship 属性
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    """
    chara_key.adopt(loaded_dict, KEYS)
