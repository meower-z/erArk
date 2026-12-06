# -*- coding: UTF-8 -*-
"""
测试用的合成口上表
==================
真实口上表来自 data/talk 下的全部口上，载入很慢。测选句逻辑的快速层测试用 only()
把口上表换成几行合成口上，row() 造合成口上行。
only() 照 game_config.load_talk 的做法换掉四张口上索引：按口上id、按行为、
按行为与角色版本，以及每句口上的前提集合。
本模块顶部不导入游戏模块，以免收集慢速层测试时提前载入游戏。
"""

from __future__ import annotations

import contextlib
import sys
from typing import TYPE_CHECKING
from unittest import mock

if TYPE_CHECKING:
    from collections.abc import Generator

    from Script.Config import config_def


def row(
    behavior_id: str,
    context: str,
    *,
    premise: str = "high_1",
    adv_id: int = 0,
    cid: str = "",
) -> config_def.Talk:
    """
    造一行合成口上，版本为 1（与载入的口上默认版本相同）
    Keyword arguments:
    behavior_id -- 触发口上的行为id
    context -- 口上内容
    premise -- 前提id，多个前提用 & 连接
    adv_id -- 口上限定的剧情npc编号，0 为通用口上
    cid -- 口上id，空时取 f"合成_{behavior_id}_{adv_id}"
    Return arguments:
    config_def.Talk -- 合成口上
    """
    from Script.Config import config_def

    talk = config_def.Talk()
    vars(talk).update(
        cid=cid or f"合成_{behavior_id}_{adv_id}",
        behavior_id=behavior_id,
        adv_id=adv_id,
        premise=premise,
        context=context,
        version=1,
    )
    return talk


def _invalidate_talk_pools() -> None:
    """若口上池模块已载入，则使其配置同步缓存失效，不主动触发导入。"""
    talk_pools = sys.modules.get(
        "Script.Modules.gameplay_resolution.talk_pools"
    )
    if talk_pools is not None:
        talk_pools.invalidate()


@contextlib.contextmanager
def only(*rows: config_def.Talk) -> Generator[None]:
    """
    在 with 块内把口上表换成 rows（不给时为空表），退出时还原
    Keyword arguments:
    rows -- 合成口上，按给出的顺序排在各索引里
    Return arguments:
    Generator[None] -- 上下文管理器
    """
    from Script.Config import game_config

    by_behavior: dict[str, set[str]] = {}
    by_adv: dict[str, dict[int, dict[int, list[str]]]] = {}
    for talk in rows:
        by_behavior.setdefault(talk.behavior_id, set()).add(talk.cid)
        versions = by_adv.setdefault(talk.behavior_id, {})
        versions.setdefault(talk.adv_id, {}).setdefault(1, []).append(talk.cid)
    tables = (
        (game_config.config_talk, {talk.cid: talk for talk in rows}),
        (game_config.config_talk_data, by_behavior),
        (game_config.config_talk_data_by_chara_adv, by_adv),
        (
            game_config.config_talk_premise_data,
            {talk.cid: set(talk.premise.split("&")) for talk in rows},
        ),
    )
    try:
        with contextlib.ExitStack() as stack:
            for table, value in tables:
                stack.enter_context(mock.patch.dict(table, value, clear=True))
            _invalidate_talk_pools()
            yield
    finally:
        _invalidate_talk_pools()
