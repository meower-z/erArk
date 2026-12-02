# -*- coding: UTF-8 -*-
"""
测试用的合成角色模板表
======================
读档给存档里没有角色的每个静态模板建一个角色（old_chara_to_new.update_new_character），
新周目重建也给每个模板建角色。真实配置有三百多个模板，测这两段逻辑的快速层测试用 only()
把模板表换成一两个合成模板，template() 造合成模板。
本模块顶部不导入游戏模块，以免收集慢速层测试时提前载入游戏。
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING
from unittest import mock

if TYPE_CHECKING:
    from collections.abc import Generator

    from Script.Core import game_type

STAND_IN = 8001
""" template() 默认的模板编号：不与真实模板（1-6666 内）、局内生成模板（9000-9999）和测试角色撞号 """


def template(
    adv: int = STAND_IN, name: str = "", **fields: object
) -> game_type.NpcTem:
    """
    以 character_handle.create_empty_character_tem 为底造一个合成角色模板
    Keyword arguments:
    adv -- 模板编号（AdvNpc），读档补建的角色以它为角色id
    name -- 角色名，空时取 f"模板{adv}"
    fields -- 其余要改的 NpcTem 字段，字段名须已存在
    Return arguments:
    game_type.NpcTem -- 合成模板
    """
    from Script.Design import character_handle

    tem = character_handle.create_empty_character_tem()
    tem.AdvNpc = adv
    tem.Name = name or f"模板{adv}"
    for key, value in fields.items():
        if not hasattr(tem, key):
            raise AttributeError(f"NpcTem 没有字段 {key}")
        setattr(tem, key, value)
    return tem


@contextlib.contextmanager
def only(*templates: game_type.NpcTem) -> Generator[None]:
    """
    在 with 块内把 character_config.character_tem_list 换成 templates（不给时为空表），退出时还原
    Keyword arguments:
    templates -- 合成模板，按给出的顺序排在表里
    Return arguments:
    Generator[None] -- 上下文管理器
    """
    from Script.Config import character_config

    table = {tem.AdvNpc: tem for tem in templates}
    with mock.patch.dict(
        character_config.character_tem_list, table, clear=True
    ):
        yield
