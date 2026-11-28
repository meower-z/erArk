"""
角色的称呼、个人设置与口上作者变量：角色键 profile.*
====================================================
本模块存他人对角色的称呼、角色对玩家的称呼、角色的个人设置与口上作者的 int 变量。
每项一个角色键，KEYS 列出全部角色键。DROPPED 列出读档时从旧存档角色对象上直接删掉的属性。
另提供 NICK_NAMES、cycle_setting 与 set_nick_name 轮换设置并维护称呼。
"""

from typing import Any

from Script.Modules.domains import chara_key
from Script.Modules.domains.chara_key import CharaKey

DROPPED = ("collection_character",)
""" 读档时从旧存档角色对象上删掉、不搬进角色键的属性。没有代码读写这些属性 """

nick_name: CharaKey[str] = CharaKey("profile.nick_name", "", "nick_name")
""" 他人对角色的称呼 """
nick_name_to_pl: CharaKey[str] = CharaKey(
    "profile.nick_name_to_pl", "", "nick_name_to_pl"
)
""" 角色对玩家的称呼 """
chara_setting: CharaKey[dict[int, int]] = CharaKey(
    "profile.chara_setting",
    {},
    "chara_setting",
    chara_key.int_table,
    chara_key.int_table_of,
)
""" 角色的个人设置 设置id:选项 """
author_flag: CharaKey[dict[int, int]] = CharaKey(
    "profile.author_flag",
    {},
    "author_flag.chara_int_flag_dict",
    chara_key.int_table,
    chara_key.int_table_of,
)
""" 口上作者的 int 变量 变量id:值，没有的变量为 0 """

KEYS: tuple[CharaKey[Any], ...] = (
    nick_name,
    nick_name_to_pl,
    chara_setting,
    author_flag,
)
""" 本模块的角色键 """
NICK_NAMES: dict[int, CharaKey[str]] = {3: nick_name_to_pl, 4: nick_name}
""" 称呼设置编号到称呼键的映射：3 为角色对玩家称呼，4 为玩家对角色称呼。 """


def adopt_old_save(loaded_dict: dict[str, Any]) -> None:
    """
    读档时把版本 21 之前存档的角色对象上本模块的数据导入角色键
    导入后从对象上删掉 nick_name、nick_name_to_pl、chara_setting 与 author_flag 属性，也删掉 DROPPED 里的属性。
    author_flag 上的 str、float 与 bool 变量表没有对应的键，随 author_flag 一起删掉
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    """
    chara_key.adopt(loaded_dict, KEYS, DROPPED)


def cycle_setting(cid: int, setting_id: int, option_len: int) -> bool:
    """
    将角色指定个人设置项推进一档，当前档位不小于 option_len - 1 时回到 0。
    设置表中缺少 setting_id 时视为当前档位 0。
    对 NICK_NAMES 中的称呼设置（3 或 4），新档位非 1 时清空称呼并返回 False，
    新档位为 1 时返回 True 提示调用方询问称呼。
    不在 NICK_NAMES 中的设置项均返回 False，且不改动称呼键。
    Keyword arguments:
    cid -- int，目标角色编号
    setting_id -- int，个人设置项编号
    option_len -- int，该设置项的选项总数
    Return arguments:
    bool -- 称呼设置切到档位 1 需询问称呼时返回 True，否则返回 False
    """
    with chara_setting.editing(cid) as setting:
        level = setting.get(setting_id, 0)
        setting[setting_id] = level + 1 if level < option_len - 1 else 0
        named = setting[setting_id] == 1
    if setting_id not in NICK_NAMES:
        return False
    if not named:
        NICK_NAMES[setting_id].set(cid, "")
    return named


def set_nick_name(cid: int, setting_id: int, name: str) -> None:
    """
    按称呼设置编号（3 或 4）为角色写入对应的专属称呼键。
    setting_id 为 3 时写入 nick_name_to_pl，为 4 时写入 nick_name。
    Keyword arguments:
    cid -- int，目标角色编号
    setting_id -- int，称呼设置编号（NICK_NAMES 中的键：3 或 4）
    name -- str，要写入的称呼文本
    Return arguments:
    None -- 无返回值
    """
    NICK_NAMES[setting_id].set(cid, name)
