from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from Script.Kernel import core, journal
from plugins.condition_filter import (
    Condition,
    FilterCursor,
    IncrementalFilter,
)

if TYPE_CHECKING:
    from Script.Design.npc_ai_target_filter import TargetSnapshot

type _Target = tuple[int, str]
type _Subscription = tuple[journal.RowChanges, FilterCursor[_Target]]


class TargetTier:
    def __init__(
        self,
        rules: list[tuple[list[Condition], _Target]],
        columns: dict[str, tuple[str, str | None]],
    ) -> None:
        self._index = IncrementalFilter(rules, columns)
        self._inputs: dict[tuple[str, str | None], list[str]] = {}
        for name, key in columns.items():
            self._inputs.setdefault(key, []).append(name)
        self._rows: WeakKeyDictionary[core.World, dict[int, _Subscription]] = (
            WeakKeyDictionary()
        )
        self._size = len(rules)

    def __len__(self) -> int:
        return self._size

    def _bind(
        self, character_id: int
    ) -> tuple[FilterCursor[_Target], list[str]]:
        if core.has_read_view() or core.world_read_view() is not None:
            return self._index.bind(), []
        world = core.world()
        who = str(character_id)
        if not world.has_character(who):
            return self._index.bind(), []
        row = world.row_of(who)
        rows = self._rows.setdefault(world, {})
        previous = rows.get(row)
        if previous is not None:
            stream, cursor = previous
            columns = world.layout.character.columns
            changed: list[str] = []
            for scope, slot in stream.take():
                if scope == journal.SCOPE_ROSTER:
                    break
                if scope == journal.SCOPE_CHARACTER and 0 <= slot < len(
                    columns
                ):
                    col = columns[slot]
                    changed.extend(self._inputs.get((col.table, col.field), ()))
            else:
                return cursor, changed
        cursor = self._index.bind()
        rows[row] = world.journal.watch_row(row), cursor
        return cursor, []

    def match(
        self,
        snapshot: TargetSnapshot,
        predicate_eval: Callable[[TargetSnapshot, str], bool],
        *,
        attr_cache: dict[str, Any] | None = None,
        pred_cache: dict[str, bool] | None = None,
    ) -> list[_Target]:
        cursor, changed = self._bind(snapshot.character_id)
        return cursor.match(
            snapshot,
            predicate_eval,
            changed=changed,
            attr_cache=attr_cache,
            pred_cache=pred_cache,
        )
