from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from Script.Kernel import contract, core
from Script.Kernel.state import EMPTY_DATA, JSON, map_delete, map_set
from Script.Modules.domains import _store
from Script.Modules.save_load import migrate_hunger


@dataclass(frozen=True, slots=True)
class ClaimContext:
    _world: core.World

    def _offstage(self) -> Mapping[str, JSON]:
        raw = _store.stored_value(None, _store.OFFSTAGE, self._world)
        return raw if isinstance(raw, Mapping) else EMPTY_DATA

    def characters(self) -> tuple[str, ...]:
        return tuple(sorted({*self._world.character_keys(), *self._offstage()}))

    def get_legacy(self, key: str, who: str | None = None) -> JSON:
        return _store.stored_value(who, key, self._world)

    def has_field(self, key: str, who: str | None = None) -> bool:
        if who is None or self._world.has_character(who):
            return self._world.has_table(who, key)
        entry = self._offstage().get(who)
        return isinstance(entry, Mapping) and key in entry

    def set_field(self, key: str, value: JSON, who: str | None = None) -> None:
        if who is None or self._world.has_character(who):
            self._world.set_table(who, key, value)
            return
        off = self._offstage()
        entry = off[who]
        base = entry if isinstance(entry, Mapping) else EMPTY_DATA
        self._world.set_table(
            None, _store.OFFSTAGE, map_set(off, who, map_set(base, key, value))
        )

    def delete_legacy(self, key: str, who: str | None = None) -> None:
        if who is None or self._world.has_character(who):
            self._world.delete_table(who, key)
            return
        off = self._offstage()
        entry = off.get(who)
        if isinstance(entry, Mapping) and key in entry:
            self._world.set_table(
                None,
                _store.OFFSTAGE,
                map_set(off, who, map_delete(entry, key)),
            )

    def delete_legacy_field(
        self, key: str, subkey: str, who: str | None = None
    ) -> None:
        current = self.get_legacy(key, who)
        if not isinstance(current, Mapping) or subkey not in current:
            return
        if updated := map_delete(current, subkey):
            self.set_field(key, updated, who)
        else:
            self.delete_legacy(key, who)


type Migration = Callable[[ClaimContext], None]

MIGRATIONS: Mapping[str, Migration] = {"hunger": migrate_hunger.migrate}


def run_claim_and_adopt(
    world: core.World,
    migrations: Mapping[str, Migration] = MIGRATIONS,
) -> None:
    ctx = ClaimContext(world)
    for plugin in contract.active_plugins():
        if migrate := migrations.get(plugin.id):
            migrate(ctx)
