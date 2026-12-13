from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from Script.Modules.domains import hunger

if TYPE_CHECKING:
    from Script.Modules.save_load.plugin_migrations import ClaimContext


def migrate(ctx: ClaimContext) -> None:
    for who in ctx.characters():
        has_level = ctx.has_field(hunger.KEY, who)
        needs = ctx.get_legacy("body.needs", who)
        raw = ctx.get_legacy(hunger.KEY, who)
        if isinstance(needs, Mapping) and "hunger" in needs:
            if not has_level:
                raw = needs["hunger"]
            ctx.delete_legacy_field("body.needs", "hunger", who)
        elif not has_level:
            continue
        level = min(max(raw, 0), hunger.MAX_LEVEL) if type(raw) is int else 0
        if not has_level or type(raw) is not int or level != raw:
            ctx.set_field(hunger.KEY, level, who)
