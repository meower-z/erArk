from collections.abc import Mapping

from Script.Kernel import core, journal
from Script.Modules.domains import action_info, roster
from Script.Modules.gameplay_resolution import derived_registry

SHOWN = "have_shown_waiting_in_now_instruct"
INDEX = "chara.waiting_shown"


def _shown(world: core.World, who: str) -> bool:
    return world.has_character(who) and bool(
        world.get_struct_field(who, action_info.KEY, SHOWN)
    )


def _rebuild(world: core.World) -> None:
    marked = {
        who: True
        for who in world.character_keys()
        if roster.is_npc_key(who) and _shown(world, who)
    }
    world.set_index(INDEX, marked)


derived_registry.register_derived(INDEX, _rebuild)


@core.on_load
def _on_load() -> None:
    core.world().delete_index(INDEX)


@core.on_unload
def _on_unload() -> None:
    core.world().delete_index(INDEX)


@core.on_world_commit(tables=(action_info.KEY,), roster=True)
def _maintain(
    world: core.World,
    feed: tuple[tuple[int, int, int], ...],
    roster_touched: frozenset[str],
    _cause: core.CommitCause,
) -> None:
    if world.get_index(INDEX) is None:
        _rebuild(world)
        return
    touched = set(roster_touched)
    slot = world.layout.character.column_index.get((action_info.KEY, SHOWN))
    for scope, row, field in feed:
        if scope == journal.SCOPE_CHARACTER and field == slot:
            try:
                touched.add(world.key_of(row))
            except (IndexError, KeyError):
                continue
    if touched:
        world.update_index_map(
            INDEX,
            {
                who: True if _shown(world, who) else core.DELETE
                for who in touched
                if roster.is_npc_key(who)
            },
        )


def reset() -> None:
    core.sync_world_derived()
    world = core.world()
    marked = world.get_index(INDEX)
    if marked is None:
        _rebuild(world)
        marked = world.get_index(INDEX)
    assert isinstance(marked, Mapping)
    for who in marked:
        action_info.set(int(who), SHOWN, False)
