# -*- coding: UTF-8 -*-
"""
静态检查系统 - 核心示例检查
提供最基础的角色索引一致性检查 CORE-01，用于验证静态检查框架自身管线可用，
后续领域检查模块可参照本文件的纯 CheckContext 与 CheckDeps 写法接入。
"""

from Script.Modules.domains import identity
from ..check_registry import (
    CharacterUniverse,
    CheckDeps,
    CheckFailure,
    CheckScope,
    make_failure,
    register_check,
)
from ..context import CheckContext, resolve_ctx


@register_check(
    "CORE-01",
    "角色索引一致性",
    deps=CheckDeps(
        scope=CheckScope.CROSS_CHARACTER,
        universe=CharacterUniverse.ACTIVE_NPCS,
        global_keys=frozenset({identity.KEY}),
        reads_roster=True,
    ),
)
def check_npc_id_got_consistency(
    ctx: CheckContext | None = None,
) -> list[CheckFailure]:
    """
    校验在编名单中的每个角色 id 都存在于身份表 identity.characters 中，
    避免出现「在编但无角色身份」的野指针状态。
    """
    resolved = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for character_id in resolved.active_cids:
        if not resolved.exists(character_id):
            failures.append(
                make_failure(
                    "CORE-01",
                    "角色索引一致性",
                    f"npc_id_got中的角色id={character_id}在character_data中不存在",
                    [character_id],
                )
            )
    return failures
