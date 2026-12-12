from __future__ import annotations

import random
from collections.abc import Mapping
from typing import NamedTuple, cast

from Script.Core import constant
from Script.Kernel import core, state
from Script.Modules.domains import _store, action_info, activity, flags

INDEX = "scene.interaction"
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

    def update(self, cid: int, game: _store.StateView | None) -> Room:
        visible = False
        entry = None
        if game is not None:
            hidden = flags.get(cid, "hidden_sex_mode", game)
            if flags.get(cid, "is_h", game):
                visible = cid != 0 and hidden == 0
            else:
                entry = _entry(cid, hidden, game)
        key = str(cid)
        witnesses, candidates, partners, tree = self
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
                if witnesses is self.visible
                else self._replace(visible=witnesses)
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
        return Room(witnesses, candidates, partners, _replace(tree, cid, leaf))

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
