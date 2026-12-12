from __future__ import annotations

import os
import random
from collections.abc import Mapping
from typing import NamedTuple, cast

from Script.Core import constant
from Script.Kernel import core, journal, state
from Script.Modules.domains import _store, action_info, activity, flags
from Script.Modules.domains import roster, scene_state
from Script.Modules.gameplay_resolution import derived_registry

INDEX = "scene.interaction"
LOCATIONS = "scene.interaction_locations"
END_INFO = "interacting_character_end_info"
COLUMNS = (
    (activity.BEHAVIOR, "behavior_id"),
    (flags.KEY, "is_h"),
    (flags.KEY, "hidden_sex_mode"),
    (action_info.KEY, END_INFO),
)

type _Entry = tuple[int, int | None]


class _Node(NamedTuple):
    """编号段按最高不同位分叉，子段用持久映射共享。最早两项用于排除发起者。"""

    low: int
    high: int
    size: int
    always: int
    earliest: tuple[tuple[int, int], ...]
    latest: int | None
    children: state.StateData

    def split(self) -> tuple[_Node, _Node]:
        return _node(self.children["left"]), _node(self.children["right"])


def _node(raw: core.JSON) -> _Node:
    return _Node._make(cast(tuple[core.JSON, ...], raw))


def _join(left: _Node | None, right: _Node | None) -> _Node | None:
    if not left:
        return right
    if not right:
        return left
    return _Node(
        left.low,
        right.high,
        left.size + right.size,
        left.always + right.always,
        tuple(sorted(left.earliest + right.earliest)[:2]),
        max(
            (t for t in (left.latest, right.latest) if t is not None),
            default=None,
        ),
        state.frozen_data({"left": left, "right": right}),
    )


def _replace(node: _Node | None, cid: int, leaf: _Node | None) -> _Node | None:
    if node is None or node.low == node.high == cid:
        return leaf
    level = (node.low ^ node.high).bit_length()
    if (cid ^ node.low).bit_length() > level:
        return _join(leaf, node) if cid < node.low else _join(node, leaf)
    left, right = node.split()
    if cid & (1 << (level - 1)):
        return _join(left, _replace(right, cid, leaf))
    return _join(_replace(left, cid, leaf), right)


def _entry(cid: int, hidden: int, game: _store.StateView) -> _Entry | None:
    if hidden in (4, 2 if cid else 3) or activity.behavior_id(cid, game) in (
        constant.Behavior.MOVE,
        constant.Behavior.SLEEP,
    ):
        return None
    partner, end = cast(
        _Entry,
        _store.get_field(str(cid), action_info.KEY, END_INFO, (-1, None), game),
    )
    return (-1, None) if partner == -1 or end is None else (partner, end)


def _start(cid: int) -> int | None:
    return cast(
        int | None,
        _store.get_field(str(cid), activity.BEHAVIOR, "start_time", None),
    )


class Room(NamedTuple):
    visible: state.StateData = core.EMPTY_DATA
    candidates: state.StateData = core.EMPTY_DATA
    partners: state.StateData = core.EMPTY_DATA
    tree: _Node | None = None
    size: int = 0

    def update(
        self, cid: int, game: _store.StateView | None, entering: bool = True
    ) -> Room:
        size = self.size - 1 if game is None else self.size + entering
        visible = False
        entry = None
        if game is not None:
            hidden = flags.get(cid, "hidden_sex_mode", game)
            if flags.get(cid, "is_h", game):
                visible = cid != 0 and hidden == 0
            else:
                entry = _entry(cid, hidden, game)
        key = str(cid)
        witnesses, candidates, partners, tree, _ = self
        if visible != (key in witnesses):
            witnesses = (
                state.map_set(witnesses, key, True)
                if visible
                else state.map_delete(witnesses, key)
            )
        old = cast(_Entry | None, candidates.get(key))
        if old == entry:
            return (
                self
                if witnesses is self.visible and size == self.size
                else self._replace(visible=witnesses, size=size)
            )
        for record, delta in ((old, -1), (entry, 1)):
            if record and record[1] is not None:
                partner = str(record[0])
                count = cast(int, partners.get(partner, 0)) + delta
                partners = (
                    state.map_set(partners, partner, count)
                    if count
                    else state.map_delete(partners, partner)
                )
        leaf = None
        if entry is None:
            candidates = state.map_delete(candidates, key)
        else:
            candidates = state.map_set(candidates, key, entry)
            end = entry[1]
            leaf = _Node(
                cid,
                cid,
                1,
                int(end is None),
                () if end is None else ((end, cid),),
                end,
                core.EMPTY_DATA,
            )
        return Room(
            witnesses, candidates, partners, _replace(tree, cid, leaf), size
        )

    def has_free(self, cid: int) -> bool:
        tree = self.tree
        if not tree:
            return False
        key = str(cid)
        own = cast(_Entry | None, self.candidates.get(key))
        if tree.always > (own == (-1, None)):
            return True
        if cast(int, self.partners.get(key, 0)) > bool(own and own[0] == cid):
            return True
        start = _start(cid)
        return start is not None and any(
            who != cid and end <= start for end, who in tree.earliest
        )

    def choose(self, cid: int) -> int:
        """按编号升序抽一个名次，只展开期限跨过发起时刻或需要核对伙伴的编号段。"""
        node = self.tree
        if not node:
            return -1
        start = _start(cid)
        own = cast(_Entry | None, self.candidates.get(str(cid)))
        exclude = own is not None and (
            own[0] == cid
            or own[1] is None
            or (start is not None and own[1] <= start)
        )
        partner = str(cid) in self.partners
        counts: dict[tuple[int, int], int] = {}

        def count(part: _Node) -> int:
            skip = int(exclude and part.low <= cid <= part.high)
            if part.latest is None or (
                start is not None and part.latest <= start
            ):
                return part.size - skip
            if not partner and (start is None or part.earliest[0][0] > start):
                return part.always - skip
            if part.size == 1:
                entry = cast(_Entry, self.candidates[str(part.low)])
                return int(entry[0] == cid and part.low != cid)
            key = (part.low, part.high)
            if key not in counts:
                left, right = part.split()
                counts[key] = count(left) + count(right)
            return counts[key]

        total = count(node)
        if not total:
            return -1
        rank = random.choice(range(total))
        while node.size > 1:
            left, right = node.split()
            n = count(left)
            if rank < n:
                node = left
            else:
                node = right
                rank -= n
        return node.low


def lookup(rooms: Mapping[str, core.JSON], path: str) -> Room:
    raw = rooms.get(path)
    if raw is None:
        return Room()
    room = Room._make(cast(tuple[core.JSON, ...], raw))
    return room._replace(tree=_node(room.tree)) if room.tree else room


def interactions(cid: int) -> Room:
    game = _store.reader()
    if isinstance(game, core.World) and game.read_only_depth == 0:
        core.sync_world_derived()
    path = os.sep.join(activity.position_tuple(cid, game))
    index = (
        game.get_index(INDEX)
        if isinstance(game, core.WorldReader)
        else core.index_value(game, INDEX)
    )
    if isinstance(index, Mapping):
        return lookup(index, path)
    room = Room()
    for who in scene_state.occupants_view(path, game):
        room = room.update(who, game)
    return room


def has_other_non_hidden_h(cid: int) -> bool:
    room = interactions(cid)
    return room.size > 2 and len(room.visible) > (str(cid) in room.visible)


def rebuild_world(world: core.World) -> None:
    if __name__ not in core.loaded_plugins():
        return
    rooms: dict[str, Room] = {}
    locations = state.MapBatch()
    npc_ids = (int(k) for k in world.character_keys() if roster.is_npc_key(k))
    for cid in (0, *npc_ids):
        path = scene_state.room_of(cid, world)
        if path is None:
            continue
        locations[str(cid)] = path
        rooms[path] = rooms.get(path, Room()).update(cid, world)
    world.set_index(LOCATIONS, locations.finish())
    world.set_index(INDEX, state.frozen_data(rooms))


derived_registry.register_derived(INDEX, rebuild_world)
derived_registry.register_derived(LOCATIONS)


@core.on_load
def _on_load() -> None:
    rebuild_world(core.world())


@core.on_unload
def _on_unload() -> None:
    core.world().delete_index(INDEX)
    core.world().delete_index(LOCATIONS)


@core.on_world_commit(
    tables=(
        activity.POSITION,
        _store.OFFSTAGE,
        *(table for table, _ in COLUMNS),
    ),
    roster=True,
)
def _maintain(
    world: core.World,
    feed: tuple[tuple[int, int, int], ...],
    roster_touched: frozenset[str],
    _cause: core.CommitCause,
) -> None:
    touched = scene_state.location_changes(world, feed, roster_touched)
    columns = world.layout.character.column_index
    slots = {columns.get(field) for field in COLUMNS}
    for scope, row, slot in feed:
        if scope == journal.SCOPE_CHARACTER and slot in slots:
            try:
                who = world.key_of(row)
            except (IndexError, KeyError):
                continue
            if who == "0" or roster.is_npc_key(who):
                touched.add(int(who))
    if not touched:
        return
    raw = world.get_index(INDEX)
    locations = world.get_index(LOCATIONS)
    if not isinstance(raw, Mapping) or not isinstance(locations, Mapping):
        rebuild_world(world)
        return
    interaction = cast(core.StateData, raw)
    changed: dict[str, Room] = {}
    moves: dict[str, core.JSON | state._DeleteSentinel] = {}

    def update(
        room: str, cid: int, source: core.World | None, entering: bool
    ) -> None:
        before = changed.get(room)
        if before is None:
            before = lookup(interaction, room)
        after = before.update(cid, source, entering)
        if after is not before:
            changed[room] = after

    for cid in touched:
        key = str(cid)
        old_room = cast(str | None, locations.get(key))
        new_room = scene_state.room_of(cid, world)
        if old_room != new_room:
            moves[key] = new_room if new_room is not None else core.DELETE
            if old_room is not None:
                update(old_room, cid, None, False)
        if new_room is not None:
            update(new_room, cid, world, old_room != new_room)
    if moves:
        world.update_index_map(LOCATIONS, moves)
    if changed:
        world.update_index_map(
            INDEX,
            {
                path: room if room.size else core.DELETE
                for path, room in changed.items()
            },
        )
