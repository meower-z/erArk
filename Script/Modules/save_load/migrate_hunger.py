from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from plugins.hunger import KEY, LEVEL, PLUGIN as PLUGIN, clamp_level
from Script.Kernel import contract

if TYPE_CHECKING:
    from Script.Modules.save_load.plugin_migrations import ClaimContext


def claim(ctx: ClaimContext) -> None:
    """将旧档 body.needs["hunger"] 迁移至 hunger.level（覆盖在编与离场角色）并清理旧子键"""
    for who in ctx.characters():
        raw_needs = ctx.get_legacy("body.needs", who)
        if isinstance(raw_needs, Mapping) and "hunger" in raw_needs:
            if not ctx.has_field(LEVEL, who):
                ctx.set_field(LEVEL, clamp_level(raw_needs["hunger"]), who)
            ctx.delete_legacy_field("body.needs", "hunger", who)
        if ctx.is_offstage(who) and ctx.has_field(LEVEL, who):
            raw_level = ctx.get_legacy(KEY, who)
            clamped = clamp_level(raw_level)
            if type(raw_level) is not int or raw_level != clamped:
                ctx.set_field(LEVEL, clamped, who)


def adopt(view: contract.BaseView) -> contract.Changes:
    """幂等接管在编角色的饥饿度值，将越界或损坏值拉回合法定点区间"""
    changes: list[contract.Change] = []
    for who in view.characters():
        raw_level = view.get(LEVEL, who)
        clamped = clamp_level(raw_level)
        if type(raw_level) is not int or raw_level != clamped:
            changes.append(LEVEL.set(who, clamped))
    return tuple(changes)
