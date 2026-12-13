from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from Script.Kernel import contract, core
from Script.Kernel._contract_fields import validate_column_value
from Script.Kernel._contract_runtime import _check_changes
from Script.Kernel._world_boundary import Boundary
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
        names = set(self._world.character_keys())
        names.update(self._offstage())
        return tuple(sorted(names))

    def is_offstage(self, who: str) -> bool:
        return not self._world.has_character(who) and who in self._offstage()

    def get_legacy(self, key: str, who: str | None = None) -> JSON:
        return _store.stored_value(who, key, self._world)

    def has_field(
        self,
        field: contract.CharacterField | contract.GlobalField,
        who: str | None = None,
    ) -> bool:
        if who is None or self._world.has_character(who):
            return self._world.has_table(who, field.key)
        entry = self._offstage().get(who)
        return isinstance(entry, Mapping) and field.key in entry

    def _set(self, key: str, value: JSON, who: str | None) -> None:
        if who is None or self._world.has_character(who):
            self._world.set_table(who, key, value)
            return
        off = self._offstage()
        entry = off[who]
        base = entry if isinstance(entry, Mapping) else EMPTY_DATA
        updated = map_set(base, key, value)
        self._world.set_table(None, _store.OFFSTAGE, map_set(off, who, updated))

    def set_field(
        self,
        field: contract.CharacterField | contract.GlobalField,
        value: JSON,
        who: str | None = None,
    ) -> None:
        checked = validate_column_value(
            field.column,
            value,
            min_value=field.min_value,
            max_value=field.max_value,
        )
        self._set(field.key, checked, who)

    def delete_legacy(self, key: str, who: str | None = None) -> None:
        if who is None or self._world.has_character(who):
            self._world.delete_table(who, key)
            return
        off = self._offstage()
        entry = off.get(who)
        if isinstance(entry, Mapping) and key in entry:
            updated = map_delete(entry, key)
            self._world.set_table(
                None, _store.OFFSTAGE, map_set(off, who, updated)
            )

    def delete_legacy_field(
        self, key: str, subkey: str, who: str | None = None
    ) -> None:
        current = self.get_legacy(key, who)
        if not isinstance(current, Mapping) or subkey not in current:
            return
        updated = map_delete(current, subkey)
        if updated:
            self._set(key, updated, who)
        else:
            self.delete_legacy(key, who)


@dataclass(frozen=True, slots=True)
class Migration:
    claims: tuple[Callable[[ClaimContext], None], ...] = ()
    adopts: tuple[Callable[[contract.BaseView], contract.Changes], ...] = ()


_MIGRATIONS = {
    migrate_hunger.PLUGIN: Migration(
        claims=(migrate_hunger.claim,), adopts=(migrate_hunger.adopt,)
    ),
}


def run_claim_and_adopt(
    world: core.World,
    migrations: Mapping[contract.Plugin, Migration] = _MIGRATIONS,
) -> None:
    plugins = contract.active_plugins()
    order = {plugin.id: i for i, plugin in enumerate(plugins)}
    ctx = ClaimContext(world)
    for plugin in plugins:
        migration = migrations.get(plugin)
        if migration is None:
            continue
        for claim in migration.claims:
            claim(ctx)
        for adopt in migration.adopts:
            view = contract.View(
                world,
                Boundary(world),
                sub=world.sub,
                plugin_id=plugin.id,
                legacy_reads=contract.legacy_reads_of(plugin.id),
            )
            changes = _check_changes(adopt(view), f"{plugin.id}.adopt")
            if changes:
                contract.commit_changes(world, changes, order)
